"""index_refresh: startup gating, job plumbing, the worker build, state.

The real refresh runs in a spawned process; these tests exercise the worker
in-process against the synthetic dump with the network stubbed out.
"""

from __future__ import annotations

import os

import pytest

from app import config
from app.db import db_session, init_db
from app.services import dblp_dump, index_refresh, venue_index

import test_venue_index as helpers


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    init_db()
    monkeypatch.setattr(venue_index, "DBLP_INDEX_PATH", tmp_path / "dblp" / "index.sqlite")
    monkeypatch.setattr(config, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(index_refresh, "_JOB_ID", None)
    return tmp_path


def _fake_spawn(monkeypatch):
    calls: list[tuple] = []

    def spawn(target, args):
        calls.append((target, args))

        class _Proc:
            pid = os.getpid()  # definitely alive: gates the second start

        return _Proc()

    monkeypatch.setattr(index_refresh, "_spawn", spawn)
    return calls


def _job_row(job_id: str) -> dict:
    with db_session() as db:
        row = db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else {}


def test_env_gate_disables_refresh(isolated):
    # conftest sets PAPERLENS_DBLP_AUTO_REFRESH=0: even a missing index must
    # not start anything.
    assert config.DBLP_AUTO_REFRESH is False
    assert index_refresh.maybe_start_refresh() is None
    state = index_refresh.refresh_state()
    assert state["index"]["status"] == "missing"
    assert state["auto_refresh_enabled"] is False
    assert state["refresh_running"] is False


def test_start_when_missing(isolated, monkeypatch):
    monkeypatch.setattr(config, "DBLP_AUTO_REFRESH", True)
    calls = _fake_spawn(monkeypatch)
    job_id = index_refresh.maybe_start_refresh()
    assert job_id
    assert len(calls) == 1
    assert calls[0][0] is index_refresh._refresh_worker
    row = _job_row(job_id)
    assert row["kind"] == "venue_index_build"
    assert row["stage"] == "queued"
    assert "缺失" in row["message"]
    assert index_refresh._pidfile().read_text(encoding="utf-8").strip() == str(os.getpid())
    # A refresh is already "running" (live pid file): no second start.
    assert index_refresh.maybe_start_refresh() is None
    assert len(calls) == 1


def test_ready_index_does_not_refresh(isolated, monkeypatch):
    dump = helpers._write_dump(isolated / "dump.gz", helpers.TINY_XML)
    venue_index.build(dump_path=dump)
    monkeypatch.setattr(config, "DBLP_AUTO_REFRESH", True)
    calls = _fake_spawn(monkeypatch)
    assert index_refresh.maybe_start_refresh() is None
    assert calls == []


def test_stale_index_triggers_refresh(isolated, monkeypatch):
    dump = helpers._write_dump(isolated / "dump.gz", helpers.TINY_XML)
    venue_index.build(dump_path=dump)
    monkeypatch.setattr(venue_index, "DBLP_MAX_AGE_DAYS", -1)
    assert venue_index.status()["status"] == "stale"
    monkeypatch.setattr(config, "DBLP_AUTO_REFRESH", True)
    _fake_spawn(monkeypatch)
    job_id = index_refresh.maybe_start_refresh()
    assert job_id
    assert "过期" in _job_row(job_id)["message"]


def test_worker_builds_and_completes_job(isolated, monkeypatch):
    init_db()
    from app.services.jobs import create_job

    with db_session() as conn:
        job_id = create_job(conn, None, "venue_index_build")
    dump_path = venue_index.DBLP_DUMP_PATH
    helpers._write_dump(dump_path, helpers.TINY_XML)

    def fake_ensure_dump(**kwargs):
        return {"etag": '"abc-etag"', "size": 1, "last_modified": "Sat, 05 Dec 2026", "url": "u"}

    monkeypatch.setattr(
        index_refresh.dblp_dump,
        "head_dump",
        lambda: {"etag": '"abc-etag"', "size": 1, "last_modified": "Sat, 05 Dec 2026", "url": "u"},
    )
    monkeypatch.setattr(index_refresh.dblp_dump, "ensure_dump", fake_ensure_dump)
    index_refresh._refresh_worker(job_id)

    row = _job_row(job_id)
    assert row["status"] == "completed"
    assert row["progress"] == 100
    assert row["result_json"] is not None and "abc-etag" in row["result_json"]
    status = venue_index.status()
    assert status["status"] == "ready"
    assert status["etag"] == '"abc-etag"'
    assert not dump_path.exists()  # cleaned up after a successful build
    assert not index_refresh._pidfile().exists()


def test_worker_failure_lands_on_job(isolated, monkeypatch):
    init_db()
    from app.services.jobs import create_job

    with db_session() as conn:
        job_id = create_job(conn, None, "venue_index_build")

    monkeypatch.setattr(
        index_refresh.dblp_dump,
        "head_dump",
        lambda: {"etag": '"abc-etag"', "size": 1, "last_modified": "Sat, 05 Dec 2026", "url": "u"},
    )

    def failing_ensure_dump(**kwargs):
        raise RuntimeError("host unreachable")

    monkeypatch.setattr(index_refresh.dblp_dump, "ensure_dump", failing_ensure_dump)
    index_refresh._refresh_worker(job_id)
    row = _job_row(job_id)
    assert row["status"] == "failed"
    assert "host unreachable" in row["error"]
    assert not index_refresh._pidfile().exists()


def test_worker_skips_when_etag_unchanged(isolated, monkeypatch):
    """远端 ETag 与索引一致：不下载、不建库，秒级完成并如实报「已是最新」。"""
    init_db()
    from app.services.jobs import create_job

    # 第一轮：正常构建出带 ETag 的索引（同 test_worker_builds… 的桩）。
    with db_session() as conn:
        job_id = create_job(conn, None, "venue_index_build")
    helpers._write_dump(venue_index.DBLP_DUMP_PATH, helpers.TINY_XML)
    monkeypatch.setattr(
        index_refresh.dblp_dump,
        "head_dump",
        lambda: {"etag": '"abc-etag"', "size": 1, "last_modified": "Sat, 05 Dec 2026", "url": "u"},
    )

    def fake_ensure_dump(**kwargs):
        return {"etag": '"abc-etag"', "size": 1, "last_modified": "Sat, 05 Dec 2026", "url": "u"}

    monkeypatch.setattr(index_refresh.dblp_dump, "ensure_dump", fake_ensure_dump)
    index_refresh._refresh_worker(job_id)
    assert _job_row(job_id)["status"] == "completed"

    # 第二轮：ETag 未变 → 跳过；ensure_dump 若被调用即为失败。
    with db_session() as conn:
        job_id2 = create_job(conn, None, "venue_index_build")

    def no_download(**kwargs):
        raise AssertionError("unchanged ETag must not download")

    monkeypatch.setattr(index_refresh.dblp_dump, "ensure_dump", no_download)
    index_refresh._refresh_worker(job_id2)
    row = _job_row(job_id2)
    assert row["status"] == "completed"
    assert row["stage"] == "done"
    assert "已是最新" in row["message"]
    assert "unchanged" in row["result_json"]


def test_build_skips_when_etag_unchanged(isolated):
    """build 层的 ETag 短路：dump 文件无需在盘；ETag 变化回落正常路径。"""
    dump_path = venue_index.DBLP_DUMP_PATH
    helpers._write_dump(dump_path, helpers.TINY_XML)
    report = venue_index.build(etag='"same-etag"')
    assert report.mode == "full"
    dump_path.unlink()
    unchanged = venue_index.build(etag='"same-etag"')
    assert unchanged.mode == "unchanged"
    assert unchanged.kept == report.kept
    with pytest.raises(FileNotFoundError):
        venue_index.build(etag='"other-etag"')


def test_fetch_lock_is_exclusive(isolated):
    with dblp_dump.fetch_lock():
        with pytest.raises(RuntimeError, match="已在运行"):
            with dblp_dump.fetch_lock():
                pass


def test_api_reports_index_state(isolated, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    monkeypatch.setattr(config, "DBLP_AUTO_REFRESH", True)
    calls = _fake_spawn(monkeypatch)
    with TestClient(app) as client:
        state = client.get("/api/dblp/index").json()
    assert state["index"]["status"] == "missing"
    assert state["auto_refresh_enabled"] is True
    assert state["max_age_days"] == venue_index.DBLP_MAX_AGE_DAYS
    # Startup auto-refresh fired for the missing index (fake spawn).
    assert len(calls) == 1


def test_api_manual_refresh_start_and_dedup(isolated, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import app

    calls = _fake_spawn(monkeypatch)
    # conftest disables auto-refresh: startup must NOT spawn anything, so the
    # manual POST below is what starts the refresh.
    with TestClient(app) as client:
        assert client.get("/api/dblp/index").json()["refresh_running"] is False
        assert calls == []
        started = client.post("/api/dblp/index/refresh").json()
        assert started["status"] == "started"
        assert started["job_id"] == index_refresh._JOB_ID
        assert _job_row(started["job_id"])["kind"] == "venue_index_build"
        again = client.post("/api/dblp/index/refresh").json()
        assert again == {"status": "already_running"}
        assert len(calls) == 1
        state = client.get("/api/dblp/index").json()
        assert state["refresh_running"] is True


def test_api_manual_refresh_bypasses_auto_switch(isolated, monkeypatch):
    """PAPERLENS_DBLP_AUTO_REFRESH=0 blocks the *startup* refresh only — a
    manual POST still starts one (fake spawn, no network)."""
    from fastapi.testclient import TestClient

    from app.main import app

    calls = _fake_spawn(monkeypatch)
    assert config.DBLP_AUTO_REFRESH is False
    with TestClient(app) as client:
        assert client.get("/api/dblp/index").json()["auto_refresh_enabled"] is False
        assert calls == []  # startup: gated
        started = client.post("/api/dblp/index/refresh").json()
        assert started["status"] == "started"  # manual: bypasses the switch
        assert len(calls) == 1
