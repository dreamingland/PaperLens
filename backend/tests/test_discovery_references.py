from __future__ import annotations

import json
import re
from types import SimpleNamespace

import fitz
import pytest
from fastapi.testclient import TestClient

from app.db import db_session, init_db
from app.llm.client import LLMResponse
from app.main import app
from app.seed.common import upsert_paper
from app.services import citations as cs
from app.services import discovery_agent as da
from app.services import discovery_service as ds
from app.services.jobs import create_job

REFTEST_TITLE = (
    "RefMode: Adaptive Planning for Efficient LLM Tool Calling in Edge Computing"
)
REFTEST_QUERY = (
    f"本地论文，{REFTEST_TITLE}。它引用的文献中，哪些和云边端环境下大模型使用相关。"
)


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()


@pytest.fixture(scope="module")
def client():
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def _response(content: str) -> LLMResponse:
    return LLMResponse(
        content=content,
        provider="main",
        model="deepseek-test",
        prompt_tokens=10,
        completion_tokens=10,
        latency_ms=1,
    )


def _insert_reference_paper(
    title: str = REFTEST_TITLE,
    *,
    doi: str | None = "10.9999/reftest.1",
    arxiv_id: str | None = None,
    pdf_status: str = "local",
) -> str:
    key = title.casefold()
    with db_session() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO venues(id,name,year,display_order,color) "
            "VALUES ('v_reftest','RefTestConf',2093,99,'#345678')"
        )
        paper_id = upsert_paper(
            conn,
            {
                "source_key": f"reftest:{key}",
                "venue_id": "v_reftest",
                "title": title,
                "authors": ["Ref Author"],
                "doi": doi,
                "arxiv_id": arxiv_id,
            },
        )
        conn.execute(
            "UPDATE papers SET pdf_status = ? WHERE id = ?", (pdf_status, paper_id)
        )
        conn.commit()
    return paper_id


def _candidate(title: str, **overrides):
    base = {
        "title": title,
        "authors": ["Test Author"],
        "abstract": "An LLM agent system for edge computing.",
        "venue": "TestConf",
        "venue_name": None,
        "year": 2024,
        "doi": None,
        "arxiv_id": None,
        "url": None,
        "pdf_url": None,
        "citation_count": 3,
        "source": "references",
        "sources": ["references"],
    }
    base.update(overrides)
    return base


def _fake_rerank_chat(messages, **kwargs):
    text = "\n".join(str(message.get("content")) for message in messages)
    assert "筛选助手" in text
    indices = [int(value) for value in re.findall(r"^\[(\d+)\]", text, re.M)]
    results = [
        {
            "index": index,
            "score": 90 if index == 1 else 10,
            "reason": "与边缘 LLM 相关",
        }
        for index in indices
    ]
    return _response(json.dumps({"results": results}))


# ---------------------------------------------------------------------------
# Intent + plan sanitization
# ---------------------------------------------------------------------------


def test_citation_intent_regex():
    positives = [
        "它引用的文献中，哪些和云边端环境下大模型使用相关",
        "这篇论文的参考文献有哪些",
        "papers cited by RAP",
        "references of this paper",
        "which papers does it cite",
    ]
    negatives = [
        "找一些高引用量的论文",
        "citation count 大于 100",
        "引用次数最多的论文",
        "highly cited papers",
    ]
    for text in positives:
        assert cs.has_citation_intent(text), text
    for text in negatives:
        assert not cs.has_citation_intent(text), text


def test_plan_sanitize_reference_fields():
    plan = ds._sanitize_plan(
        {
            "mode": "References",
            "local_paper_title": "  RefMode: Adaptive Planning  ",
            "keywords": ["edge", "agent"],
            "topic": "边缘 LLM",
        },
        REFTEST_QUERY,
    )
    assert plan["mode"] == "references"
    assert plan["local_paper_title"] == "RefMode: Adaptive Planning"

    fallback = ds._sanitize_plan({"mode": "unknown"}, "普通检索")
    assert fallback["mode"] == "search"
    assert fallback["local_paper_title"] is None

    long_title = ds._sanitize_plan(
        {"mode": "references", "local_paper_title": "x" * 500}, "q"
    )
    assert len(long_title["local_paper_title"]) == 300


# ---------------------------------------------------------------------------
# Local paper matching
# ---------------------------------------------------------------------------


def test_find_reference_target_from_query():
    paper_id = _insert_reference_paper()
    warnings: list[str] = []
    with db_session() as conn:
        target = cs.find_reference_target(conn, REFTEST_QUERY, [], None, warnings)
    assert target is not None
    assert target.id == paper_id
    assert target.has_pdf is True
    assert target.matched_from == "query"
    assert target.matched_by == "title"
    assert target.similarity >= 0.85


def test_find_reference_target_from_history_and_plan():
    with db_session() as conn:
        from_history = cs.find_reference_target(
            conn,
            "它引用的文献里哪些和边缘有关？",
            [{"role": "user", "content": REFTEST_TITLE}],
            None,
            [],
        )
        from_plan = cs.find_reference_target(
            conn, "它引用的文献里哪些和边缘有关？", [], REFTEST_TITLE, []
        )
        fabricated = cs.find_reference_target(
            conn, "它的参考文献里有哪些", [], "A Completely Fabricated Paper Title", []
        )
    assert from_history is not None and from_history.matched_from == "history"
    assert from_plan is not None and from_plan.matched_from == "plan"
    assert fabricated is None


def test_find_reference_target_doi_without_pdf():
    doi = "10.9999/reftest.nopdf"
    title = "NoPdf Reference Test Paper on Cloud Edge LLM Serving"
    paper_id = _insert_reference_paper(title, doi=doi, pdf_status="none")
    with db_session() as conn:
        target = cs.find_reference_target(
            conn, f"请看 {doi} 这篇论文的参考文献", [], None, []
        )
    assert target is not None
    assert target.id == paper_id
    assert target.matched_by == "doi"
    assert target.has_pdf is False


# ---------------------------------------------------------------------------
# OpenAlex references
# ---------------------------------------------------------------------------


def test_fetch_openalex_references_batches_cap_and_self_exclusion(monkeypatch):
    calls: list[list[str]] = []

    def fake_request(client, path, params):
        ids = params["filter"].split(":", 1)[1].split("|")
        calls.append(ids)
        results = []
        for wid in ids:
            title = "Source Paper Title" if wid == "W200" else f"Referenced Work {wid}"
            results.append(
                {
                    "id": f"https://openalex.org/{wid}",
                    "title": title,
                    "authorships": [{"author": {"display_name": "A. Author"}}],
                    "primary_location": {"source": {"display_name": "TestConf"}},
                    "publication_year": 2024,
                    "doi": None,
                    "cited_by_count": 5,
                }
            )
        return {"results": results}

    monkeypatch.setattr(cs, "openalex_request", fake_request)
    targets = {
        "title": "Source Paper Title",
        "doi": None,
    }
    referenced = [f"https://openalex.org/W{index}" for index in range(1, 251)]
    warnings: list[str] = []
    candidates = cs.fetch_openalex_references(None, referenced, targets, warnings)

    assert [len(call) for call in calls] == [50, 50, 50, 50]
    assert sum(len(call) for call in calls) == 200
    assert len(candidates) == 199  # W200 is the source paper itself
    assert all(candidate["sources"] == ["references"] for candidate in candidates)
    assert all(candidate["reference_of"] == "Source Paper Title" for candidate in candidates)
    assert any("仅处理前 200 篇" in warning for warning in warnings)


# ---------------------------------------------------------------------------
# PDF reference fallback
# ---------------------------------------------------------------------------


def test_verify_reference_titles_drops_hallucination():
    raw = (
        "REFERENCES\n"
        '[1] A. Author, "Cloud-Edge Collabo-\nration for LLM Serving," IEEE TMC, 2024.\n'
        '[2] B. Author, "Another Real Paper," 2023.\n'
    )
    entries = [
        {"title": "Cloud-Edge Collaboration for LLM Serving"},
        {"title": "Another Real Paper"},
        {"title": "Fabricated Title That Never Appears In The Source"},
    ]
    kept, dropped = cs.verify_reference_titles(entries, raw)
    assert [item["title"] for item in kept] == [
        "Cloud-Edge Collaboration for LLM Serving",
        "Another Real Paper",
    ]
    assert dropped == 1


def test_structure_reference_text_parses_llm_json(monkeypatch):
    def fake_chat(messages, **kwargs):
        return _response(
            json.dumps(
                {
                    "references": [
                        {
                            "title": "Cloud-Edge Collaboration for LLM Serving",
                            "authors": ["A. Author"],
                            "year": 2024,
                            "venue": "IEEE TMC",
                        },
                        {"title": "Another Real Paper", "authors": [], "year": 2023},
                    ]
                }
            )
        )

    monkeypatch.setattr(cs, "sync_chat", fake_chat)
    warnings: list[str] = []
    entries = cs.structure_reference_text(
        "REFERENCES\n[1] A. Author, ...\n[2] B. Author, ...",
        job_id=None,
        warnings=warnings,
    )
    assert len(entries) == 2
    assert entries[0]["title"] == "Cloud-Edge Collaboration for LLM Serving"
    assert warnings == []


def test_extract_reference_text_from_generated_pdf(tmp_path):
    path = tmp_path / "refs.pdf"
    doc = fitz.open()
    first = doc.new_page()
    first.insert_text((72, 72), "Body text only.", fontsize=12)
    second = doc.new_page()
    second.insert_text((72, 72), "REFERENCES", fontsize=12)
    second.insert_text(
        (72, 100), '[1] A. Author, "Test Reference Paper," 2024.', fontsize=10
    )
    doc.save(path)
    doc.close()

    result = cs.extract_reference_text(path)
    assert result["start_page"] == 2
    assert "REFERENCES" in result["text"]
    assert "[1]" in result["text"]
    assert "Test Reference Paper" in result["text"]


def test_reference_search_degrades_to_pdf(monkeypatch):
    target = {
        "id": "p_test",
        "title": "Source Paper",
        "doi": None,
        "arxiv_id": None,
        "has_pdf": True,
    }
    warnings: list[str] = []
    ctx = SimpleNamespace(
        reference_paper=target,
        warnings=warnings,
        job_id=None,
        reference_source_detail=None,
    )
    raw = 'REFERENCES\n[1] A. Author, "Cloud-Edge LLM Serving," 2024.'
    monkeypatch.setattr(
        cs,
        "_load_pdf_reference_text",
        lambda _target: {"text": raw, "truncated": False},
    )
    monkeypatch.setattr(cs, "resolve_openalex_work", lambda client, target: {"referenced_works": []})
    monkeypatch.setattr(
        cs,
        "structure_reference_text",
        lambda text, job_id, warns: [
            {"title": "Cloud-Edge LLM Serving"},
            {"title": "Fabricated Paper Title Not In Raw Text"},
        ],
    )
    refs = cs.reference_search(None, ctx)
    assert [ref["title"] for ref in refs] == ["Cloud-Edge LLM Serving"]
    assert refs[0]["sources"] == ["references"]
    assert "已改用本地 PDF 解析" in "；".join(warnings)
    assert any("核对" in warning for warning in warnings)
    assert "核对通过 1 条" in (ctx.reference_source_detail or "")


# ---------------------------------------------------------------------------
# Job pipeline
# ---------------------------------------------------------------------------


def _run_reference_job(monkeypatch, *, query, plan, reference_source, external_source=None):
    init_db()
    with db_session() as conn:
        job_id = create_job(conn, None, "discovery_search")
    monkeypatch.setattr(ds, "plan_query", lambda *args, **kwargs: (plan, True))
    monkeypatch.setattr(ds, "REFERENCE_SOURCE", ("references", "本地论文引文", reference_source))
    if external_source is not None:
        monkeypatch.setattr(
            ds, "SEARCH_SOURCES", [("openalex", "OpenAlex", external_source)]
        )
    monkeypatch.setattr(ds, "sync_chat", _fake_rerank_chat)
    # 与 test_discovery_service._discovery_env 一致：agent 循环默认关停，
    # 否则 crawler/followup 会在这类路由测试里打到真实 LLM（agent 路径
    # 由 test_discovery_agent 自己覆盖）。
    monkeypatch.setattr(da, "crawler_subqueries", lambda *a, **k: None)
    monkeypatch.setattr(da, "followup_subquery", lambda *a, **k: None)
    monkeypatch.setattr(da, "expand_references", lambda *a, **k: [])
    ds.run_discovery_job(job_id, query, [])
    with db_session() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return job_id, row


def test_run_discovery_job_reference_mode(monkeypatch):
    paper_id = _insert_reference_paper()

    def fake_reference_source(client, ctx):
        assert ctx.reference_paper["id"] == paper_id
        ctx.reference_source_detail = "OpenAlex 引文图谱 2 篇；OpenAlex 返回 2 篇"
        return [
            _candidate("Cloud-Edge LLM Serving Paper"),
            _candidate("Unrelated Scheduling Paper"),
        ]

    def fail_external(client, ctx):
        raise AssertionError("external sources must not run in reference mode")

    plan = {
        "mode": "references",
        "local_paper_title": REFTEST_TITLE,
        "keywords": ["edge", "agent"],
        "venues": [],
        "year_from": None,
        "year_to": None,
        "venue_homepage": None,
        "topic": "云边端 LLM",
        "notes": None,
    }
    job_id, row = _run_reference_job(
        monkeypatch,
        query=REFTEST_QUERY,
        plan=plan,
        reference_source=fake_reference_source,
        external_source=fail_external,
    )
    result = json.loads(row["result_json"])
    assert result["plan"]["mode"] == "references"
    assert result["plan"]["reference_paper"]["id"] == paper_id
    assert result["plan"]["venues"] == []
    assert result["plan"]["regime"] == "references"
    assert result["plan"]["venue_name"] is None
    assert result["plan"]["venue_year"] is None
    assert [attempt["source"] for attempt in result["attempts"]] == ["references"]
    assert result["attempts"][0]["detail"].startswith("OpenAlex 引文图谱 2 篇")
    assert all(item["reference_of"] == REFTEST_TITLE for item in result["candidates"])
    assert len(result["candidates"]) == 1  # second candidate scored 10 < threshold 30
    assert result["candidates"][0]["sources"] == ["references"]
    assert "参考文献中找到 1 篇" in row["message"]


def test_run_discovery_job_intent_without_target_falls_back(monkeypatch):
    called = {"openalex": False}

    # The v2 pipeline title-matches no-DOI candidates; that network path is
    # covered by the enrichment tests, not this routing test.
    monkeypatch.setattr(ds, "_title_match_openalex", lambda _client, _item: None)

    def normal_source(client, ctx):
        called["openalex"] = True
        return [_candidate("Normal External Candidate", source="openalex", sources=["openalex"])]

    def fail_reference(client, ctx):
        raise AssertionError("reference source must not run without a target")

    plan = {
        "mode": "search",
        "local_paper_title": None,
        "keywords": ["edge", "llm"],
        "venues": [],
        "year_from": None,
        "year_to": None,
        "venue_homepage": None,
        "topic": "边缘 LLM",
        "notes": None,
    }
    job_id, row = _run_reference_job(
        monkeypatch,
        query="它引用的文献中，哪些和边缘计算相关？",
        plan=plan,
        reference_source=fail_reference,
        external_source=normal_source,
    )
    result = json.loads(row["result_json"])
    assert called["openalex"] is True
    assert result["plan"]["mode"] == "search"
    assert any("未能" in warning and "匹配" in warning for warning in result["warnings"])
    assert [attempt["source"] for attempt in result["attempts"]] == ["openalex"]


# ---------------------------------------------------------------------------
# Import provenance
# ---------------------------------------------------------------------------


def test_import_records_reference_of(client):
    title = "Imported Reference Paper With Source Provenance"
    response = client.post(
        "/api/discovery/import",
        json={
            "items": [
                {
                    "title": title,
                    "authors": ["Ref Author"],
                    "venue": "TestConf",
                    "year": 2024,
                    "sources": ["references"],
                    "score": 80,
                    "reason": "与主题相关",
                    "reference_of": REFTEST_TITLE,
                }
            ],
            "relevance": "core",
            "query": REFTEST_QUERY,
            "job_id": "job_test_reference_import",
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["imported"] == 1
    paper_id = payload["papers"][0]["id"]
    with db_session() as conn:
        row = conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
    provenance = json.loads(row["provenance_json"])
    assert provenance["discovery"]["reference_of"] == REFTEST_TITLE
    assert provenance["discovery"]["sources"] == ["references"]
