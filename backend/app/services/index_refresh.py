"""Background DBLP index refresh (docs/DESIGN_DISCOVERY.md §6.2 刷新).

On startup the app calls :func:`maybe_start_refresh`: when the local index is
missing or older than ``DBLP_MAX_AGE_DAYS``, a worker **process** downloads the
official dump (reusing ETag-matched segments) and rebuilds the index while
discovery keeps serving from OpenAlex/S2/arXiv — the index file is swapped in
atomically by ``venue_index.build``, so queries pick DBLP up as soon as the
build lands. Nothing is downloaded while the index is fresh.
``PAPERLENS_DBLP_AUTO_REFRESH=0`` disables the *automatic* refresh (tests, CI);
the manual trigger from the UI always runs.

The refresh runs in a separate process, not a thread: the iterparse rebuild is
CPU-bound for minutes and would otherwise hold the GIL and stall API requests.
Progress is reported through the ``jobs`` table so the existing job UI/polling
can display it without new plumbing.
"""

from __future__ import annotations

import multiprocessing as mp
import os
from pathlib import Path
from typing import Any

from app import config
from app.db import db_session
from app.services import dblp_dump, venue_index

_JOB_ID: str | None = None  # in-process dedup


def _pidfile() -> Path:
    return config.CACHE_DIR / "dblp" / "refresh.pid"


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _refresh_running() -> tuple[bool, int | None]:
    """True when a previous refresh process (this or an earlier app run) is
    still alive; stale pid files are cleaned up."""
    try:
        pid = int(_pidfile().read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False, None
    if _pid_alive(pid):
        return True, pid
    _pidfile().unlink(missing_ok=True)
    return False, None


def _spawn(target, args) -> Any:
    proc = mp.Process(target=target, args=args, daemon=True)
    proc.start()
    return proc


def maybe_start_refresh(*, force: bool = False) -> str | None:
    """Start a background refresh if the index is missing/stale; returns the
    tracking job id or ``None``. ``force`` (the manual UI trigger) also runs
    when the index is fresh and ignores the auto-refresh switch — only an
    already running refresh blocks it."""
    global _JOB_ID
    if not force and not config.DBLP_AUTO_REFRESH:
        return None
    if _JOB_ID is not None:
        return None
    running, _pid = _refresh_running()
    if running:
        return None
    status = venue_index.status()
    if status["status"] == "ready" and not force:
        return None
    reason = (
        "DBLP 索引缺失，后台自动下载构建中…"
        if status["status"] == "missing"
        else f"DBLP 索引已过期（>{config.DBLP_MAX_AGE_DAYS} 天），后台自动更新中…"
    )
    from app.services.jobs import create_job, update_job

    with db_session() as conn:
        job_id = create_job(conn, None, "venue_index_build")
        update_job(conn, job_id, stage="queued", message=reason)
    _JOB_ID = job_id
    try:
        proc = _spawn(_refresh_worker, (job_id,))
        _pidfile().parent.mkdir(parents=True, exist_ok=True)
        _pidfile().write_text(f"{proc.pid}\n", encoding="utf-8")
    except Exception as exc:  # spawn failed: surface on the job row
        _JOB_ID = None
        _pidfile().unlink(missing_ok=True)
        with db_session() as conn:
            update_job(
                conn, job_id, status="failed", message="后台刷新启动失败", error=str(exc), finished=True
            )
        return None
    return job_id


def _live_job_id() -> str | None:
    """The queued/running venue_index_build job, so the UI can reattach to its
    progress stream after a reopen."""
    from app.db import db_session

    try:
        with db_session() as conn:
            row = conn.execute(
                "SELECT id FROM jobs WHERE kind = 'venue_index_build'"
                " AND status IN ('queued', 'running')"
                " ORDER BY created_at DESC LIMIT 1"
            ).fetchone()
    except Exception:
        return None
    return str(row["id"]) if row else None


def refresh_state() -> dict:
    running, pid = _refresh_running()
    return {
        "auto_refresh_enabled": bool(config.DBLP_AUTO_REFRESH),
        "refresh_running": running,
        "refresh_pid": pid,
        "job_id": _live_job_id(),
        "max_age_days": config.DBLP_MAX_AGE_DAYS,
        "index": venue_index.status(),
    }


def _cleanup_dump() -> None:
    dest = venue_index.DBLP_DUMP_PATH
    dest.unlink(missing_ok=True)
    dblp_dump.sidecar_path(dest).unlink(missing_ok=True)
    for stale in dest.parent.glob(f"{dest.name}*part*"):
        stale.unlink(missing_ok=True)


def _refresh_worker(job_id: str) -> None:
    """Runs in the spawned process: fetch dump → build index → finish job."""
    from app.services.jobs import update_job

    def _update(**fields) -> None:
        with db_session() as conn:
            update_job(conn, job_id, **fields)

    try:
        with dblp_dump.fetch_lock():
            # 先 HEAD 远端 ETag：与现有索引一致 ⇒ dump 内容零变化，整个
            # 下载+建库全部跳过（2026-12-06：此前未变也全量重解析 8.5M 条，
            # 且显示误导性的「下载完成/构建完成」）。手动刷新由此变成
            # 秒级「检查更新」。
            _update(status="running", stage="check", progress=1, message="检查 DBLP dump 更新…", started=True)
            head = dblp_dump.head_dump()
            index_state = venue_index.status()
            wanted_scope = (venue_index.DBLP_INDEX_SCOPE or "all").strip() or "all"
            if (
                index_state.get("status") == "ready"
                and index_state.get("etag")
                and index_state.get("etag") == head.get("etag")
                and index_state.get("scope") == wanted_scope
            ):
                _update(
                    status="completed",
                    stage="done",
                    progress=100,
                    message="DBLP 索引已是最新（dump ETag 未变化），无需下载与建库",
                    result={"mode": "unchanged", "etag": head.get("etag")},
                    finished=True,
                )
                return

            note = ""

            def on_download(fraction: float, message: str) -> None:
                nonlocal note
                note = message
                _update(stage="download", progress=max(1, min(49, int(fraction * 49))), message=message)

            head = dblp_dump.ensure_dump(on_progress=on_download, head=head)
            _update(stage="parse", progress=50, message=f"{note or 'dump 就绪'}，开始比对建库…")

            def on_parse(seen: int, kept: int) -> None:
                pct = 50 + min(45, int(seen / 10_000_000 * 45))
                _update(stage="parse", progress=pct, message=f"比对中（已处理 {seen:,} 条）…")

            report = venue_index.build(
                etag=head.get("etag"),
                dump_date=head.get("last_modified"),
                progress=on_parse,
            )
        _cleanup_dump()
        if report.mode == "unchanged":
            message = "DBLP 索引已是最新（dump 无变更），跳过重建"
        elif report.mode == "incremental":
            message = (
                f"DBLP 索引增量更新完成（新增 {report.inserted:,} / 更新 {report.updated:,}"
                f" / 删除 {report.deleted:,}，共 {report.kept:,} 条）"
            )
        else:
            message = f"DBLP 索引构建完成（{report.kept:,} 条）"
        _update(
            status="completed",
            stage="done",
            progress=100,
            message=message,
            result=report.as_dict(),
            finished=True,
        )
    except Exception as exc:  # any failure must land on the job row
        _cleanup_dump()
        _update(status="failed", message="DBLP 索引构建失败", error=str(exc), finished=True)
    finally:
        _pidfile().unlink(missing_ok=True)
