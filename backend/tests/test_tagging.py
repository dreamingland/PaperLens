"""文献主题标签：解析/校验、会话上下文、导入后异步打标、导读内嵌标签提取。

覆盖：
- parse_tags 的 <标签> 块/纯行回退、去重、长度过滤、年份过滤、上限；
- build_session_context 的稳定性与空值省略；
- plan_keywords_from_job 从 jobs.result_json 取关键词；
- tag_one / run_tag_job：假 LLM 写入 tags_json、已有标签跳过、失败回落领域标签；
- 导入 API 触发 schedule_tagging；
- 导读 extract_guide_tags 剔除标签行与缺行保留。
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.db import db_session, init_db
from app.llm.client import LLMResponse
from app.main import app
from app.seed.common import now_iso
from app.services import tagging
from app.services.ccf import field_meta
from app.services.guide_service import extract_guide_tags
from app.services.jobs import create_job, get_job


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


def _seed_paper(paper_id: str, title: str, *, tags: list[str] | None = None) -> None:
    with db_session() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO venues(id, name, year, field) "
            "VALUES ('tagv', 'TagVenue', 2024, 'ai')"
        )
        conn.execute(
            """
            INSERT INTO papers(id, venue_id, title, title_norm, abstract,
                tags_json, created_at, updated_at)
            VALUES (?, 'tagv', ?, ?, 'test abstract', ?, ?, ?)
            """,
            (
                paper_id,
                title,
                title.lower(),
                json.dumps(tags or [], ensure_ascii=False),
                now_iso(),
                now_iso(),
            ),
        )


def _fake_response(content: str) -> LLMResponse:
    return LLMResponse(
        content=content,
        provider="subquery",
        model="fake-tagger",
        prompt_tokens=100,
        completion_tokens=10,
        latency_ms=5,
    )


# ---------------------------------------------------------------------------
# 解析与校验
# ---------------------------------------------------------------------------

def test_parse_tag_block_valid_and_filtered():
    tags = tagging.parse_tags(
        "结论……\n<标签>异常检测|云监控|X|超长的标签句子内容|2023|异常检测</标签>"
    )
    assert tags == ["异常检测", "云监控"]  # 1 字/17 字/年份/重复 全部过滤


def test_parse_tags_fallback_last_line_and_cap():
    tags = tagging.parse_tags("说明文字\n甲一|乙二|丙三|丁四|戊五|己六|庚七")
    assert tags == ["甲一", "乙二", "丙三", "丁四", "戊五"]


def test_parse_tags_empty():
    assert tagging.parse_tags(None) == []
    assert tagging.parse_tags("没有任何标签") == []


def test_build_session_context_stable_and_omits_empty():
    context = tagging.build_session_context("云环境 异常检测", ["anomaly detection", "cloud"])
    assert context == "用户检索意图：云环境 异常检测\n主题关键词：anomaly detection、cloud"
    assert tagging.build_session_context(None, []) is None
    assert tagging.build_session_context("  ", ["  "]) is None


def test_plan_keywords_from_job():
    with db_session() as conn:
        job_id = create_job(conn, None, "discovery_search")
        conn.execute(
            "UPDATE jobs SET result_json = ? WHERE id = ?",
            (json.dumps({"plan": {"keywords": ["a", "b", "c", "d", "e", "f", "g"]}}), job_id),
        )
        conn.commit()
    with db_session() as conn:
        assert tagging.plan_keywords_from_job(conn, job_id) == ["a", "b", "c", "d", "e", "f"]
        assert tagging.plan_keywords_from_job(conn, None) == []
        assert tagging.plan_keywords_from_job(conn, "job_missing") == []


# ---------------------------------------------------------------------------
# 打标执行
# ---------------------------------------------------------------------------

def test_tag_one_writes_tags(monkeypatch):
    _seed_paper("p_tag_ok", "Tag Paper OK")
    monkeypatch.setattr(
        tagging, "sync_chat",
        lambda *a, **k: _fake_response("<标签>异常检测|概念漂移|云监控</标签>"),
    )
    with db_session() as conn:
        tags, wrote = tagging.tag_one(conn, "p_tag_ok", None)
        row = conn.execute(
            "SELECT tags_json FROM papers WHERE id = 'p_tag_ok'"
        ).fetchone()
        call = conn.execute(
            "SELECT purpose, prompt_cache_hit_tokens FROM llm_calls "
            "WHERE paper_id = 'p_tag_ok' ORDER BY created_at DESC LIMIT 1"
        ).fetchone()
    assert wrote is True
    assert tags == ["异常检测", "概念漂移", "云监控"]
    assert json.loads(row["tags_json"]) == tags
    assert call["purpose"] == "paper_tagging"


def test_tag_one_skips_existing(monkeypatch):
    _seed_paper("p_tag_has", "Tag Paper Has", tags=["已有标签"])
    called = []
    monkeypatch.setattr(
        tagging, "sync_chat",
        lambda *a, **k: called.append(1) or _fake_response("<标签>甲一|乙二</标签>"),
    )
    with db_session() as conn:
        tags, wrote = tagging.tag_one(conn, "p_tag_has", None)
    assert tags == ["已有标签"]
    assert wrote is False
    assert called == []


def test_tag_one_falls_back_to_venue_field(monkeypatch):
    _seed_paper("p_tag_bad", "Tag Paper Bad")
    monkeypatch.setattr(
        tagging, "sync_chat", lambda *a, **k: _fake_response("抱歉，我无法生成标签")
    )
    with db_session() as conn:
        tags, wrote = tagging.tag_one(conn, "p_tag_bad", None)
    assert wrote is True
    assert tags == [field_meta("ai").label]


def test_run_tag_job_updates_job(monkeypatch):
    _seed_paper("p_job_1", "Job Paper 1")
    _seed_paper("p_job_2", "Job Paper 2", tags=["已有标签"])
    monkeypatch.setattr(
        tagging, "sync_chat",
        lambda *a, **k: _fake_response("<标签>甲一|乙二</标签>"),
    )
    with db_session() as conn:
        job_id = create_job(conn, None, tagging.TAG_JOB_KIND)
    tagging.run_tag_job(job_id, ["p_job_1", "p_job_2"], None)
    with db_session() as conn:
        job = get_job(conn, job_id)
    assert job["status"] == "succeeded"
    assert json.loads(job["result_json"]) == {"tagged": 1, "skipped": 1}


# ---------------------------------------------------------------------------
# 导入接入 & 导读内嵌标签
# ---------------------------------------------------------------------------

def test_import_endpoint_schedules_tagging(client, monkeypatch):
    captured = {}
    monkeypatch.setattr(
        "app.api.discovery.schedule_tagging",
        lambda paper_ids, **kwargs: captured.update(ids=paper_ids, **kwargs),
    )
    response = client.post(
        "/api/discovery/import",
        json={
            "items": [{"title": "Scheduled Tagging Paper", "abstract": "abs"}],
            "query": "云环境 异常检测",
            "job_id": "job_x",
        },
    )
    assert response.status_code == 200
    assert captured["ids"], "import should schedule tagging for new papers"
    assert captured["query"] == "云环境 异常检测"
    assert captured["search_job_id"] == "job_x"


def test_extract_guide_tags_strips_block():
    markdown = "# 精读\n\n正文内容……\n\n<标签>异常检测|云监控</标签>\n"
    cleaned, tags = extract_guide_tags(markdown)
    assert tags == ["异常检测", "云监控"]
    assert "<标签>" not in cleaned
    assert cleaned.endswith("正文内容……")


def test_extract_guide_tags_missing_keeps_markdown():
    markdown = "# 精读\n\n正文内容……\n"
    cleaned, tags = extract_guide_tags(markdown)
    assert tags == []
    assert cleaned == markdown
