from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.db import db_session, init_db
from app.main import app
from app.services import discovery_service as ds
from app.services import feedback as fb

# 复用 job 级测试的桩件（_run_job/_candidate/_fake_sync_chat），避免两处漂移。
from test_discovery_service import (
    _candidate,
    _fake_sync_chat,
    _response,
    _run_job,
)


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()


@pytest.fixture(scope="module")
def client():
    init_db()
    with TestClient(app) as test_client:
        yield test_client


# ---------------------------------------------------------------------------
# paper_key（§6.5：doi > arxiv > title 归一）
# ---------------------------------------------------------------------------


def test_paper_key_prefers_doi():
    assert (
        fb.paper_key(doi="10.1234/AbC.x", arxiv_id="2401.00001v2", title="Some Title")
        == "doi:10.1234/abc.x"
    )


def test_paper_key_arxiv_strips_version():
    assert fb.paper_key(arxiv_id="2401.00001v3") == "arxiv:2401.00001"
    assert fb.paper_key(arxiv_id="2401.00001") == "arxiv:2401.00001"


def test_paper_key_title_fallback_normalizes():
    assert fb.paper_key(title="  Attention   Is ALL  you Need! ") == (
        "title:attention is all you need"
    )


def test_paper_key_empty_when_no_identifiers():
    assert fb.paper_key() == ""
    assert fb.paper_key(title="   ") == ""
    assert fb.paper_key(doi="  ") == ""


# ---------------------------------------------------------------------------
# record_feedback / recent_examples
# ---------------------------------------------------------------------------


def test_record_feedback_skips_invalid_and_counts():
    with db_session() as conn:
        recorded = fb.record_feedback(
            conn,
            [
                {"title": "Alpha Feedback Paper", "action": "relevant"},
                {"title": "Beta Feedback Paper", "action": "bogus"},  # 非法 action
                {"title": "   ", "action": "relevant"},  # 无可用 paper_key
                {
                    "doi": "10.9999/gamma",
                    "action": "not_relevant",
                    "title": "Gamma Feedback Paper",
                },
                "not-a-dict",
            ],
            job_id="job-fb-record",
        )
        assert recorded == 2
        rows = conn.execute(
            "SELECT job_id, paper_key, action, title FROM discovery_feedback "
            "WHERE job_id = 'job-fb-record' ORDER BY id"
        ).fetchall()
    assert [dict(row) for row in rows] == [
        {
            "job_id": "job-fb-record",
            "paper_key": "title:alpha feedback paper",
            "action": "relevant",
            "title": "Alpha Feedback Paper",
        },
        {
            "job_id": "job-fb-record",
            "paper_key": "doi:10.9999/gamma",
            "action": "not_relevant",
            "title": "Gamma Feedback Paper",
        },
    ]


def test_recent_examples_orders_caps_and_excludes_ignored():
    with db_session() as conn:
        fb.record_feedback(
            conn,
            [
                {"title": "Oldest Relevant Paper", "action": "relevant"},
                {"title": "Ignored In The Middle", "action": "ignored"},
                {"doi": "10.9999/no-title", "action": "not_relevant"},  # 无标题
                {"title": "Newest Not Relevant Paper", "action": "not_relevant"},
            ],
            job_id="job-fb-order",
        )
        examples = fb.recent_examples(conn, 2)
    # 最新在前；ignored 与无标题条目都不进 few-shot。
    assert [item["title"] for item in examples] == [
        "Newest Not Relevant Paper",
        "Oldest Relevant Paper",
    ]
    assert all(item["action"] in ("relevant", "not_relevant") for item in examples)


def test_recent_examples_limit_zero_disables():
    with db_session() as conn:
        assert fb.recent_examples(conn, 0) == []


# ---------------------------------------------------------------------------
# Selector 提示词注入（§17-10）
# ---------------------------------------------------------------------------


def _capture_selector_chat(captured: list[str]):
    def chat(messages, **kwargs):
        text = "\n".join(str(message.get("content")) for message in messages)
        if "筛选助手" in text:
            captured.append(text)
        return _fake_sync_chat(messages, **kwargs)

    return chat


def test_selector_prompt_includes_feedback_examples(monkeypatch):
    with db_session() as conn:
        fb.record_feedback(
            conn,
            [
                {
                    "title": "AgentBench: A Benchmark for LLM Agents",
                    "action": "relevant",
                },
                {
                    "title": "Weather Forecasting with Plain Transformers",
                    "action": "not_relevant",
                },
            ],
            job_id="job-fb-prompt",
        )

    captured: list[str] = []

    def source_one(client, ctx):
        return [
            _candidate(
                "Discovery Feedback Probe Paper",
                "openalex",
                doi="10.9999/fb.probe",
            )
        ]

    job, result = _run_job(
        monkeypatch,
        [("openalex", "Fake", source_one)],
        sync_chat=_capture_selector_chat(captured),
    )
    assert job["status"] == "succeeded"
    assert captured, "Selector 提示词未被调用"
    prompt = "\n".join(captured)
    assert "用户历史反馈示例" in prompt
    assert "- [相关] AgentBench: A Benchmark for LLM Agents" in prompt
    assert "- [不相关] Weather Forecasting with Plain Transformers" in prompt
    # 表是模块间共享的：数量应等于 recent_examples 眼下的返回（含本测试插入的 2 条）。
    with db_session() as conn:
        expected = len(fb.recent_examples(conn, 12))
    assert result["funnel"]["feedback_examples"] == expected
    assert expected >= 2


def test_selector_prompt_omits_feedback_when_disabled(monkeypatch):
    monkeypatch.setattr(ds.config, "FEEDBACK_FEWSHOT", 0)
    captured: list[str] = []

    def source_one(client, ctx):
        return [
            _candidate(
                "Discovery Feedback Disabled Probe",
                "openalex",
                doi="10.9999/fb.disabled",
            )
        ]

    job, result = _run_job(
        monkeypatch,
        [("openalex", "Fake", source_one)],
        sync_chat=_capture_selector_chat(captured),
    )
    assert job["status"] == "succeeded"
    assert captured, "Selector 提示词未被调用"
    assert all("用户历史反馈示例" not in text for text in captured)
    assert "feedback_examples" not in result["funnel"]


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


def test_api_feedback_round_trip(client):
    resp = client.post(
        "/api/discovery/feedback",
        json={
            "job_id": "job-fb-api",
            "items": [
                {
                    "title": "API Feedback Paper One",
                    "action": "relevant",
                    "doi": "10.9999/api.one",
                },
                {"title": "API Feedback Paper Two", "action": "not_relevant"},
            ],
        },
    )
    assert resp.status_code == 200
    assert resp.json() == {"recorded": 2}
    with db_session() as conn:
        rows = conn.execute(
            "SELECT paper_key FROM discovery_feedback WHERE job_id = 'job-fb-api' "
            "ORDER BY id"
        ).fetchall()
    assert [row["paper_key"] for row in rows] == [
        "doi:10.9999/api.one",
        "title:api feedback paper two",
    ]


def test_api_feedback_rejects_invalid_action(client):
    resp = client.post(
        "/api/discovery/feedback",
        json={"items": [{"title": "Some Paper", "action": "meh"}]},
    )
    assert resp.status_code == 422


def test_api_feedback_requires_nonempty_items(client):
    resp = client.post("/api/discovery/feedback", json={"items": []})
    assert resp.status_code == 422
