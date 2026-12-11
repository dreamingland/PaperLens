"""GET /api/usage/summary：「模型与用量」弹窗的只读用量聚合。

覆盖：calls/token/缓存命中四项总和、按任务聚合与排序、近 7 天窗口与每日
补零、旧行（无缓存字段 / hit+miss=0）剔除、最近调用列表、非法 range 校验。
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.db import db_session, init_db
from app.main import app


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def _insert_call(
    purpose: str,
    model: str,
    *,
    prompt: int,
    completion: int,
    hit: int | None,
    miss: int | None,
    created_at: str,
    status: str = "success",
) -> None:
    with db_session() as conn:
        conn.execute(
            """
            INSERT INTO llm_calls(id, job_id, paper_id, provider, model, purpose,
                prompt_tokens, completion_tokens, prompt_cache_hit_tokens,
                prompt_cache_miss_tokens, cost_estimate, latency_ms, status,
                error, created_at)
            VALUES (?, NULL, NULL, 'deepseek', ?, ?, ?, ?, ?, ?, NULL, 100, ?,
                NULL, ?)
            """,
            (
                "llm_" + uuid.uuid4().hex[:12],
                model,
                purpose,
                prompt,
                completion,
                hit,
                miss,
                status,
                created_at,
            ),
        )


def _iso(hours_ago: int = 0) -> str:
    moment = datetime.now(timezone.utc) - timedelta(hours=hours_ago)
    return moment.isoformat(timespec="seconds")


@pytest.fixture(scope="module")
def seeded(client):
    # 账本全局聚合，先清空再写入确定数据（其它测试都会 patch 掉真实记录）
    with db_session() as conn:
        conn.execute("DELETE FROM llm_calls")
    _insert_call(
        "discovery_analysis", "deepseek-v4-pro",
        prompt=1000, completion=100, hit=700, miss=300,
        created_at=_iso(0),
    )
    _insert_call(
        "discovery_rerank", "deepseek-v4-pro",
        prompt=2000, completion=200, hit=500, miss=1500,
        created_at=_iso(1),
    )
    _insert_call(
        "discovery_plan", "deepseek-v4-pro",
        prompt=500, completion=50, hit=100, miss=400,
        created_at="2020-01-01T00:00:00+00:00",
    )
    # 缓存字段上线前的旧行：两列 NULL，不参与统计
    _insert_call(
        "chat", "deepseek-v4-pro",
        prompt=999, completion=99, hit=None, miss=None,
        created_at=_iso(0),
    )
    # provider 未上报缓存（hit+miss = 0）：同样不算“有缓存数据”的调用
    _insert_call(
        "figure_vision", "deepseek-flash",
        prompt=50, completion=10, hit=0, miss=0,
        created_at=_iso(0),
    )
    return client


def test_all_range_totals_and_tasks(seeded):
    response = seeded.get("/api/usage/summary", params={"range": "all"})
    assert response.status_code == 200
    data = response.json()
    assert data["range"] == "all"
    assert data["calls"] == 3
    assert data["ok_calls"] == 3
    assert data["input_tokens"] == 3500
    assert data["output_tokens"] == 350
    assert data["hit_tokens"] == 1300
    assert data["miss_tokens"] == 2200
    # 任务按输入 token 降序
    purposes = [row["purpose"] for row in data["tasks"]]
    assert purposes == ["discovery_rerank", "discovery_analysis", "discovery_plan"]
    rerank = data["tasks"][0]
    assert rerank["calls"] == 1
    assert rerank["hit_tokens"] == 500
    assert rerank["miss_tokens"] == 1500
    # 每日序列按日期升序，含 2020 年那条
    days = [point["date"] for point in data["daily"]]
    assert days == sorted(days)
    assert "2020-01-01" in days


def test_recent_calls_ordered_and_limited(seeded):
    response = seeded.get("/api/usage/summary", params={"range": "all"})
    recent = response.json()["recent"]
    assert len(recent) == 3
    assert recent[0]["created_at"] >= recent[1]["created_at"] >= recent[2]["created_at"]
    assert recent[0]["created_at"] == _newest_today(recent)
    for call in recent:
        assert call["prompt_tokens"] > 0


def _newest_today(recent: list[dict]) -> str:
    today = [call["created_at"] for call in recent if call["created_at"].startswith(_today_utc_prefix())]
    assert today, "expected at least one call created today"
    return today[0]


def _today_utc_prefix() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def test_week_range_window_and_zero_fill(seeded):
    response = seeded.get("/api/usage/summary", params={"range": "week"})
    assert response.status_code == 200
    data = response.json()
    assert data["calls"] == 2  # 2020 年那条被窗口排除
    assert data["input_tokens"] == 3000
    assert len(data["daily"]) == 7
    assert data["daily"][-1]["date"] == date.today().isoformat()
    assert all(point["hit"] >= 0 and point["miss"] >= 0 for point in data["daily"])


def test_invalid_range_rejected(seeded):
    response = seeded.get("/api/usage/summary", params={"range": "month"})
    assert response.status_code == 422


def test_empty_ledger_is_zero(seeded):
    with db_session() as conn:
        conn.execute("DELETE FROM llm_calls")
    response = seeded.get("/api/usage/summary", params={"range": "week"})
    data = response.json()
    assert data["calls"] == 0
    assert data["hit_tokens"] == 0
    assert data["tasks"] == []
    assert len(data["daily"]) == 7
