"""Phase 2c: Crawler/Follow-Up/引用扩展（§8.4/§9/§11.3）。

所有 agent 函数必须只降级不抛错：LLM 失败/输出不合法 → None/[]，由调用方
回退单查询流程。这里用假的 sync_chat / OpenAlex 验证校验、重生成与降级。
"""

from __future__ import annotations

import json

import httpx
import pytest

from app.config import CRAWLER_PROVIDER
from app.db import init_db
from app.llm.client import LLMError, LLMResponse
from app.services import citations
from app.services import discovery_agent as da

_PLAN = {
    "keywords": ["agent", "LLM"],
    "venues": [],
    "year_from": 2025,
    "year_to": 2026,
    "constraints": [],
    "topic": "以智能体为核心的工作",
}


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()


@pytest.fixture(autouse=True)
def _no_llm_log(monkeypatch):
    monkeypatch.setattr(da, "_log_llm", lambda *a, **k: None)


def _response(content: str) -> LLMResponse:
    return LLMResponse(
        content=content,
        provider="test",
        model="test",
        prompt_tokens=1,
        completion_tokens=1,
        latency_ms=1,
    )


def _chat_factory(payloads):
    """按调用次序返回预设 payload 的 sync_chat 替身，记录调用参数。"""
    calls: list[dict] = []

    def chat(messages, **kwargs):
        calls.append({"kwargs": kwargs})
        payload = payloads[min(len(calls) - 1, len(payloads) - 1)]
        if isinstance(payload, Exception):
            raise payload
        return _response(json.dumps(payload))

    return chat, calls


# ---------------------------------------------------------------------------
# 解析与校验（§11.3）
# ---------------------------------------------------------------------------


def test_parse_subqueries_rejects_urls_duplicates_and_caps():
    payload = {
        "queries": [
            {"text": "Valid agent survey", "research_goal": "综述", "keywords": ["agent"]},
            {"text": "See http://evil.example/path", "keywords": ["x"]},  # URL 剔除
            {"text": "Valid agent survey", "keywords": ["x"]},  # 重复剔除
            {"text": "x" * 90, "keywords": ["x"]},  # 超长剔除
            {"text": "", "keywords": []},  # 空剔除
            {"text": "Query A", "keywords": []},
            {"text": "Query B", "keywords": []},
            {"text": "Query C", "keywords": []},
            {"text": "Query D", "keywords": []},
            {"text": "Query E", "keywords": []},
            {"text": "Query F", "keywords": []},  # 超过 5 条截断
        ]
    }
    subs = da._parse_subqueries(payload)
    assert [sub.text for sub in subs] == [
        "Valid agent survey",
        "Query A",
        "Query B",
        "Query C",
        "Query D",
    ]


def test_parse_subqueries_keyword_cleanup_and_survey_bias():
    payload = {
        "queries": [
            {
                "text": "Robust agents",
                "research_goal": "找综述论文",
                "keywords": ["LLM  agent!!", "llm  Agent", "多智能体@#$"],
            }
        ]
    }
    subs = da._parse_subqueries(payload)
    assert len(subs) == 1
    sub = subs[0]
    # 非法字符剥掉、大小写去重；research_goal 提到综述 → prefer_survey + 补 survey
    assert sub.keywords == ["LLM agent", "多智能体", "survey"]
    assert sub.prefer_survey is True


# ---------------------------------------------------------------------------
# Crawler
# ---------------------------------------------------------------------------


def test_crawler_regenerates_once_then_succeeds(monkeypatch):
    chat, calls = _chat_factory(
        [{"queries": []}, {"queries": [{"text": "Agent evaluation", "keywords": ["eval"]}]}]
    )
    monkeypatch.setattr(da, "sync_chat", chat)
    subs = da.crawler_subqueries("agent query", _PLAN)
    assert subs is not None and len(subs) == 1
    assert len(calls) == 2  # 第一次不合法 → 重生成一次（§11.3）


def test_crawler_returns_none_when_both_attempts_invalid(monkeypatch):
    chat, calls = _chat_factory([{"queries": []}, {"queries": []}])
    monkeypatch.setattr(da, "sync_chat", chat)
    assert da.crawler_subqueries("agent query", _PLAN) is None
    assert len(calls) == 2


def test_crawler_llm_error_returns_none(monkeypatch):
    chat, calls = _chat_factory([LLMError("flash down")])
    monkeypatch.setattr(da, "sync_chat", chat)
    assert da.crawler_subqueries("agent query", _PLAN) is None
    assert len(calls) == 1


def test_crawler_routes_to_configured_provider(monkeypatch):
    chat, calls = _chat_factory([{"queries": [{"text": "Q", "keywords": ["q"]}]}])
    monkeypatch.setattr(da, "sync_chat", chat)
    da.crawler_subqueries("q", _PLAN)
    assert calls[0]["kwargs"]["provider"] == CRAWLER_PROVIDER


# ---------------------------------------------------------------------------
# Follow-Up
# ---------------------------------------------------------------------------


def test_followup_returns_first_valid_subquery(monkeypatch):
    chat, calls = _chat_factory(
        [{"queries": [{"text": "Federated agents", "research_goal": "补联邦侧"}]}]
    )
    monkeypatch.setattr(da, "sync_chat", chat)
    sub = da.followup_subquery("agent query", _PLAN, ["Found Paper A"])
    assert sub is not None and sub.text == "Federated agents"
    assert len(calls) == 1


def test_followup_none_on_error_or_empty_titles(monkeypatch):
    chat, _ = _chat_factory([LLMError("down")])
    monkeypatch.setattr(da, "sync_chat", chat)
    assert da.followup_subquery("q", _PLAN, ["A"]) is None
    # 无已找到标题 → 不调用直接 None
    assert da.followup_subquery("q", _PLAN, []) is None


# ---------------------------------------------------------------------------
# 引用扩展（deep）
# ---------------------------------------------------------------------------


def _ref(title: str) -> dict:
    return {"title": title, "authors": ["A"], "year": 2024, "doi": None}


def test_expand_references_marks_and_dedupes(monkeypatch):
    monkeypatch.setattr(
        da,
        "openalex_request",
        lambda _client, _path, params: {
            "results": [{"id": "W1", "referenced_works": ["https://openalex.org/W9"]}]
        },
    )
    fetched: list[str] = []

    def fake_fetch(client, referenced, target, warnings):
        fetched.extend(referenced)
        return [_ref("Shared Ref"), _ref("Shared Ref"), _ref("Unique Ref")]

    monkeypatch.setattr(citations, "fetch_openalex_references", fake_fetch)
    top = [{"title": "Seed Paper", "doi": "10.9999/seed"}]
    out = da.expand_references(None, top, [], limit=1)
    assert fetched == ["https://openalex.org/W9"]
    assert [ref["title"] for ref in out] == ["Shared Ref", "Unique Ref"]
    assert all(ref["source"] == "expanded" for ref in out)


def test_expand_references_skips_no_doi_and_degrades(monkeypatch):
    def boom(*_args, **_kwargs):
        raise httpx.HTTPError("429")

    monkeypatch.setattr(da, "openalex_request", boom)
    warnings: list[str] = []
    top = [{"title": "No DOI Paper"}, {"title": "Has DOI", "doi": "10.1/x"}]
    out = da.expand_references(None, top, warnings)
    assert out == []
    assert any("引用扩展失败" in warning for warning in warnings)


def _status_error(status: int, body: str) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://api.openalex.org/works")
    response = httpx.Response(status, request=request, text=body)
    return httpx.HTTPStatusError(str(status), request=request, response=response)


_BUDGET_BODY = (
    '{"error":"Rate limit exceeded","message":"Insufficient budget. '
    'This request costs $0.0001 but you only have $0 remaining"}'
)


def test_expand_references_warning_includes_status_reason(monkeypatch):
    def boom(*_args, **_kwargs):
        raise _status_error(429, _BUDGET_BODY)

    monkeypatch.setattr(da, "openalex_request", boom)
    warnings: list[str] = []
    da.expand_references(None, [{"title": "P", "doi": "10.1/x"}], warnings)
    assert any("HTTP 429" in w and "Rate limit exceeded" in w for w in warnings)


def test_expand_references_budget_breaker(monkeypatch):
    calls = 0

    def boom(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise _status_error(429, _BUDGET_BODY)

    monkeypatch.setattr(da, "openalex_request", boom)
    warnings: list[str] = []
    top = [{"title": f"P{i}", "doi": f"10.1/{i}"} for i in range(8)]
    da.expand_references(None, top, warnings)
    assert calls == 3  # breaker trips on the third budget-429, loop stops
    assert sum("预算耗尽" in w for w in warnings) == 1  # single summary line
    assert len(warnings) == 3  # 2 per-item + 1 summary
    assert all("HTTP 429" in w for w in warnings)


def test_expand_references_breaker_resets_on_success(monkeypatch):
    calls = {"n": 0}

    def flaky(_client, _path, params):
        calls["n"] += 1
        if calls["n"] in (1, 2):
            raise _status_error(429, _BUDGET_BODY)
        return {"results": [{"id": "W1", "referenced_works": []}]}

    monkeypatch.setattr(da, "openalex_request", flaky)
    warnings: list[str] = []
    top = [{"title": f"P{i}", "doi": f"10.1/{i}"} for i in range(5)]
    da.expand_references(None, top, warnings)
    assert len(warnings) == 2  # two isolated failures, never trips
    assert not any("预算耗尽" in w for w in warnings)
