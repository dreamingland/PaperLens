from __future__ import annotations

import json
import re

import pytest
from fastapi.testclient import TestClient

from app.db import db_session, init_db
from app.llm.client import LLMError, LLMResponse
from app.main import app
from app.seed.common import now_iso, upsert_paper
from app.services import discovery_service as ds

PLAN_PAYLOAD = {
    "keywords": ["agent", "LLM"],
    "venue_name": "INFOCOM",
    "venue_year": 2026,
    "venue_homepage": None,
    "topic": "核心内容采用智能体的工作",
    "notes": None,
}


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
        provider="deepseek",
        model="deepseek-test",
        prompt_tokens=10,
        completion_tokens=10,
        latency_ms=1,
    )


def _fake_sync_chat(messages, **kwargs):
    text = "\n".join(str(message.get("content")) for message in messages)
    if "筛选助手" in text:
        indices = [int(value) for value in re.findall(r"^\[(\d+)\]", text, re.M)]
        results = [
            {"index": index, "score": 90 if index == 1 else 10, "reason": "测试理由"}
            for index in indices
        ]
        return _response(json.dumps({"results": results}))
    return _response(json.dumps(PLAN_PAYLOAD))


def _candidate(title: str, source: str, **overrides):
    base = {
        "title": title,
        "authors": ["Test Author"],
        "abstract": "An LLM agent system.",
        "venue": "INFOCOM",
        "venue_name": None,
        "year": 2026,
        "doi": None,
        "arxiv_id": None,
        "url": None,
        "pdf_url": None,
        "citation_count": None,
        "source": source,
    }
    base.update(overrides)
    return base


# ---------------------------------------------------------------------------
# Parsers
# ---------------------------------------------------------------------------


def test_openalex_work_parsing_and_abstract_reconstruction():
    work = {
        "id": "https://openalex.org/W123",
        "doi": "https://doi.org/10.1109/INFOCOM.2026.1",
        "title": "Agentic Scheduling for Test Networks.",
        "publication_year": 2026,
        "authorships": [{"author": {"display_name": "Alice Wang"}}],
        "primary_location": {
            "raw_source_name": "IEEE INFOCOM 2026 - IEEE Conference on Computer Communications",
            "landing_page_url": "https://doi.org/10.1109/INFOCOM.2026.1",
            "source": {"display_name": "INFOCOM"},
        },
        "best_oa_location": {"pdf_url": "https://example.org/paper.pdf"},
        "cited_by_count": 7,
        "abstract_inverted_index": {"Agent": [0], "based": [1], "scheduling": [2]},
    }
    candidate = ds._candidate_from_openalex_work(work)
    assert candidate is not None
    assert candidate["title"] == "Agentic Scheduling for Test Networks"
    assert candidate["doi"] == "10.1109/infocom.2026.1"
    assert candidate["authors"] == ["Alice Wang"]
    assert candidate["abstract"] == "Agent based scheduling"
    assert candidate["pdf_url"] == "https://example.org/paper.pdf"
    assert candidate["citation_count"] == 7
    assert candidate["source"] == "openalex"


def test_arxiv_feed_parsing_without_similarity_filter():
    feed = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
  <entry>
    <id>http://arxiv.org/abs/2501.01234v2</id>
    <title>Agentic Data Systems: A Survey</title>
    <summary>We survey agentic data systems.</summary>
    <published>2025-01-02T00:00:00Z</published>
    <author><name>Alice</name></author>
    <author><name>Bob</name></author>
    <link title="pdf" href="http://arxiv.org/pdf/2501.01234v2" type="application/pdf"/>
    <arxiv:doi>10.9999/survey.1</arxiv:doi>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2502.05678v1</id>
    <title>Unrelated Physics Result</title>
    <summary>Not related to the query at all.</summary>
    <published>2025-02-03T00:00:00Z</published>
    <author><name>Carol</name></author>
  </entry>
</feed>"""
    candidates = ds._candidates_from_arxiv_feed(feed)
    assert len(candidates) == 2
    first = candidates[0]
    assert first["arxiv_id"] == "2501.01234"
    assert first["authors"] == ["Alice", "Bob"]
    assert first["year"] == 2025
    assert first["pdf_url"] == "http://arxiv.org/pdf/2501.01234v2"
    assert first["doi"] == "10.9999/survey.1"
    assert candidates[1]["title"] == "Unrelated Physics Result"


def test_conference_title_extraction_three_structures():
    sigmod = (
        '<html><body><span class="paper-title">'
        "Cut Costs, Not Accuracy: LLM-Powered Data Processing with Guarantees"
        "</span><div class=\"authors\">Alice, Bob</div></body></html>"
    )
    usenix = (
        '<html><body><ul><li>'
        '<a href="/conference/osdi26/presentation/strata">'
        "Strata: Hierarchical Context Caching for Long Context Language Model Serving"
        "</a></li></ul></body></html>"
    )
    infocom = (
        "<html><body><p><strong>"
        "55. BROS: Efficient LLM Serving on Hybrid Real-time and Best-effort Requests"
        "</strong><br>Borui Wan (University of Hong Kong)</p>"
        "<a href=\"/\">Home</a>"
        "<li>Important Dates</li>"
        "</body></html>"
    )
    assert len(ds._extract_titles_from_html(sigmod)) == 1
    assert "Strata: Hierarchical Context Caching" in ds._extract_titles_from_html(usenix)[0]
    infocom_titles = ds._extract_titles_from_html(infocom)
    assert infocom_titles == [
        "BROS: Efficient LLM Serving on Hybrid Real-time and Best-effort Requests"
    ]


def test_conference_homepage_resolution_and_skip():
    ctx = ds.SearchContext(
        query="q", keywords=["agent"], venue_name="INFOCOM", venue_year=2026
    )
    assert ds._conference_homepage(ctx) == "https://infocom2026.ieee-infocom.org/"
    ctx_osdi = ds.SearchContext(
        query="q", keywords=["agent"], venue_name="OSDI", venue_year=2026
    )
    assert "osdi26/technical-sessions" in ds._conference_homepage(ctx_osdi)
    with pytest.raises(ds.SourceSkipped):
        ds._conference_homepage(ds.SearchContext(query="q", keywords=["agent"]))
    with pytest.raises(ds.SourceSkipped):
        ds._conference_homepage(
            ds.SearchContext(query="q", keywords=["agent"], venue_name="UnknownConf", venue_year=2026)
        )


# ---------------------------------------------------------------------------
# Merge / venue
# ---------------------------------------------------------------------------


def test_merge_dedupes_by_title_and_doi():
    ctx = ds.SearchContext(
        query="q", keywords=["agent"], venue_name="INFOCOM", venue_year=2026
    )
    batch_one = [
        _candidate(
            "Agentic Scheduling for Networks.",
            "openalex",
            abstract="long abstract about agents and networks",
            doi="10.1109/infocom.1",
            citation_count=12,
            url="https://doi.org/10.1109/infocom.1",
        )
    ]
    batch_two = [
        _candidate(
            "Agentic scheduling for networks",
            "arxiv",
            abstract=None,
            pdf_url="https://arxiv.org/pdf/2501.00001",
        )
    ]
    merged = ds._merge_candidates([batch_one, batch_two], ctx)
    assert len(merged) == 1
    assert set(merged[0]["sources"]) == {"openalex", "arxiv"}
    assert merged[0]["pdf_url"] == "https://arxiv.org/pdf/2501.00001"
    assert merged[0]["abstract"].startswith("long abstract")
    assert merged[0]["citation_count"] == 12
    assert merged[0]["venue_name"] == "INFOCOM"

    # Second pass: same DOI under a different title merges too.
    batch_three = [
        _candidate(
            "A Slightly Different Title",
            "semantic_scholar",
            doi="https://doi.org/10.1109/INFOCOM.1",
            abstract="x",
        )
    ]
    merged = ds._merge_candidates([batch_one, batch_three], ctx)
    assert len(merged) == 1


def test_venue_canonicalization_and_ensure_venue():
    assert (
        ds.canonical_venue_name(
            "IEEE INFOCOM 2026 - IEEE Conference on Computer Communications", None
        )
        == "INFOCOM"
    )
    assert ds.canonical_venue_name("Proceedings of the VLDB Endowment") == "VLDB"
    assert ds.canonical_venue_name(None, None) is None
    assert ds.canonical_venue_name("Custom Workshop on Testing (CWT)") == "CWT"

    with db_session() as conn:
        first = ds._ensure_venue(conn, "TestVenueX", 2090)
        second = ds._ensure_venue(conn, "testvenuex", 2090)
        row = conn.execute(
            "SELECT name, display_order FROM venues WHERE id = ?", (first,)
        ).fetchone()
    assert first == second == "testvenuex-2090"
    assert row["display_order"] == 99


def test_mark_in_library():
    with db_session() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO venues(id,name,year,display_order,color) "
            "VALUES ('v_inlib','InLibConf',2091,0,'#123456')"
        )
        upsert_paper(
            conn,
            {
                "source_key": "test:inlib:1",
                "venue_id": "v_inlib",
                "title": "In Library Unit Test Paper",
                "authors": ["A"],
                "doi": "10.9999/inlib.1",
                "arxiv_id": "2503.11111",
            },
        )
    candidates = [
        _candidate("In Library Unit Test Paper", "openalex"),
        _candidate("Other Title", "openalex", doi="10.9999/inlib.1"),
        _candidate("Third Title", "arxiv", arxiv_id="http://arxiv.org/abs/2503.11111v3"),
        _candidate("Not In Library Paper", "openalex"),
    ]
    ds._mark_in_library(candidates)
    assert candidates[0]["in_library"] is True
    assert candidates[1]["in_library"] is True
    assert candidates[2]["in_library"] is True
    assert candidates[3]["in_library"] is False
    assert candidates[0]["library_paper_id"]


# ---------------------------------------------------------------------------
# Import API
# ---------------------------------------------------------------------------


def test_import_api_creates_venue_and_paper(client):
    item = {
        "title": "Discovery Import Test Paper Gamma",
        "authors": ["Bob", "Carol"],
        "abstract": "We present an agentic scheduling system for test workloads.",
        "venue": "IEEE INFOCOM 2026 - IEEE Conference on Computer Communications",
        "venue_name": "INFOCOM",
        "year": 2026,
        "doi": "10.9999/unit.gamma",
        "url": "https://doi.org/10.9999/unit.gamma",
        "sources": ["conference", "openalex"],
        "score": 88,
        "reason": "以智能体为核心方法",
    }
    response = client.post(
        "/api/discovery/import",
        json={
            "items": [item],
            "relevance": "core",
            "query": "INFOCOM 2026 agent",
            "job_id": "job_test_import",
        },
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["imported"] == 1
    paper_id = payload["papers"][0]["id"]

    with db_session() as conn:
        row = conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
        venue = conn.execute(
            "SELECT * FROM venues WHERE id = ?", (row["venue_id"],)
        ).fetchone()
    assert row["source"] == "discovery"
    assert row["title_norm"] == "discovery import test paper gamma"
    assert row["summary_short"]
    assert row["external_url"] == "https://doi.org/10.9999/unit.gamma"
    links = json.loads(row["links_json"])
    assert any(link["label"] == "DOI" for link in links)
    provenance = json.loads(row["provenance_json"])
    assert provenance["discovery"]["query"] == "INFOCOM 2026 agent"
    assert provenance["discovery"]["score"] == 88
    assert venue["name"] == "INFOCOM"
    assert venue["year"] == 2026
    assert venue["display_order"] == 99

    again = client.post(
        "/api/discovery/import",
        json={"items": [item], "relevance": "core", "query": "INFOCOM 2026 agent"},
    )
    payload_again = again.json()
    assert payload_again["imported"] == 0
    assert "已在库中" in payload_again["skipped"][0]["reason"]


def test_import_skips_duplicates_and_doi_conflicts(client):
    with db_session() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO venues(id,name,year,display_order,color) "
            "VALUES ('v_doi_test','DoiTestConf',2099,0,'#111111')"
        )
        upsert_paper(
            conn,
            {
                "source_key": "test:doi:existing",
                "venue_id": "v_doi_test",
                "title": "Existing DOI Test Paper",
                "authors": ["A"],
                "doi": "10.9999/unit.existing",
            },
        )

    conflict_item = {
        "title": "Another Paper With Same DOI",
        "venue_name": "Unused Venue",
        "year": 2099,
        "doi": "https://doi.org/10.9999/UNIT.EXISTING",
        "sources": ["openalex"],
    }
    response = client.post(
        "/api/discovery/import", json={"items": [conflict_item], "relevance": "core"}
    )
    payload = response.json()
    assert payload["imported"] == 0
    assert "DOI 相同" in payload["skipped"][0]["reason"]

    batch = [
        {
            "title": "Batch Duplicate Delta One",
            "authors": ["X"],
            "venue_name": "BatchConf",
            "year": 2092,
            "doi": "10.9999/unit.batch",
            "sources": ["openalex"],
        },
        {
            "title": "Batch Duplicate Delta Two",
            "authors": ["Y"],
            "venue_name": "BatchConf",
            "year": 2092,
            "doi": "10.9999/unit.batch",
            "sources": ["semantic_scholar"],
        },
    ]
    response = client.post(
        "/api/discovery/import", json={"items": batch, "relevance": "boundary"}
    )
    payload = response.json()
    assert payload["imported"] == 1
    assert len(payload["skipped"]) == 1
    assert "DOI 相同" in payload["skipped"][0]["reason"]


def test_seed_preserves_discovery_provenance():
    with db_session() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO venues(id,name,year,display_order,color) "
            "VALUES ('v_prov','ProvConf',2093,0,'#222222')"
        )
        data = {
            "source_key": "test:prov:1",
            "venue_id": "v_prov",
            "title": "Provenance Preserve Test Paper",
            "authors": ["A"],
            "provenance": {
                "importer": "test",
                "discovery": {"query": "q", "score": 77, "imported_at": now_iso()},
            },
        }
        upsert_paper(conn, data)
        data["provenance"] = {"importer": "test-rerun"}
        upsert_paper(conn, data)
        row = conn.execute(
            "SELECT provenance_json FROM papers WHERE source_key = 'test:prov:1'"
        ).fetchone()
    provenance = json.loads(row["provenance_json"])
    assert provenance["discovery"]["score"] == 77


# ---------------------------------------------------------------------------
# Job pipeline
# ---------------------------------------------------------------------------


def _run_job(monkeypatch, sources, sync_chat=None):
    from app.services.jobs import create_job, get_job

    monkeypatch.setattr(ds, "SEARCH_SOURCES", sources)
    monkeypatch.setattr(ds, "sync_chat", sync_chat or _fake_sync_chat)
    with db_session() as conn:
        job_id = create_job(conn, None, "discovery_search")
    ds.run_discovery_job(job_id, "从 INFOCOM 2026 找智能体工作", [])
    with db_session() as conn:
        job = get_job(conn, job_id)
    return job, json.loads(job["result_json"])


def test_run_discovery_job_full_pipeline(monkeypatch):
    def source_one(client, ctx):
        return [
            _candidate(
                "Discovery Unit Test Paper Alpha",
                "openalex",
                abstract="An agent-based network system.",
                doi="10.9999/unit.alpha",
                citation_count=5,
                url="https://doi.org/10.9999/unit.alpha",
            ),
            _candidate(
                "Discovery Unit Test Paper Beta",
                "openalex",
                abstract="Unrelated datacenter cooling.",
                doi="10.9999/unit.beta",
            ),
        ]

    def source_two(client, ctx):
        return [
            _candidate(
                "Discovery unit test paper alpha",
                "arxiv",
                abstract=None,
                pdf_url="https://arxiv.org/pdf/2501.99999",
            )
        ]

    job, result = _run_job(
        monkeypatch,
        [("fake_one", "Fake One", source_one), ("fake_two", "Fake Two", source_two)],
    )
    assert job["status"] == "succeeded"
    assert result["plan"]["venue_name"] == "INFOCOM"
    assert result["ranking_fallback"] is False
    assert result["stats"]["fetched"] == 3
    assert len(result["candidates"]) == 1
    top = result["candidates"][0]
    assert top["score"] == 90
    assert top["reason"] == "测试理由"
    assert set(top["sources"]) == {"openalex", "arxiv"}
    assert top["cid"] == "c1"
    assert top["in_library"] is False
    statuses = {attempt["source"]: attempt["status"] for attempt in result["attempts"]}
    assert statuses["fake_one"] == "ok"


def test_run_discovery_job_rerank_fallback(monkeypatch):
    def source(client, ctx):
        return [
            _candidate(
                "Discovery Fallback Test Paper",
                "openalex",
                abstract="agent things",
                doi="10.9999/unit.fallback",
            )
        ]

    def failing_chat(messages, **kwargs):
        text = "\n".join(str(message.get("content")) for message in messages)
        if "筛选助手" in text:
            raise LLMError("rerank down")
        return _response(json.dumps(PLAN_PAYLOAD))

    job, result = _run_job(
        monkeypatch, [("fake", "Fake", source)], sync_chat=failing_chat
    )
    assert job["status"] == "succeeded"
    assert result["ranking_fallback"] is True
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["score"] is None
    assert any("智能排序不可用" in warning for warning in result["warnings"])


def test_run_discovery_job_skips_arxiv_for_venue_queries(monkeypatch):
    called = {"arxiv": False}

    def fake_arxiv(client, ctx):
        called["arxiv"] = True
        return []

    def fake_openalex(client, ctx):
        return [_candidate("Venue Constrained Paper", "openalex", doi="10.9999/unit.vc")]

    job, result = _run_job(
        monkeypatch,
        [("openalex", "OpenAlex", fake_openalex), ("arxiv", "arXiv", fake_arxiv)],
    )
    assert job["status"] == "succeeded"
    assert called["arxiv"] is False
    assert "arxiv" not in {attempt["source"] for attempt in result["attempts"]}


def test_run_discovery_job_source_error_isolation(monkeypatch):
    def bad_source(client, ctx):
        raise RuntimeError("source down")

    def good_source(client, ctx):
        return [_candidate("Healthy Source Paper", "openalex", doi="10.9999/unit.ok")]

    job, result = _run_job(
        monkeypatch,
        [("bad", "Bad", bad_source), ("good", "Good", good_source)],
    )
    assert job["status"] == "succeeded"
    statuses = {attempt["source"]: attempt["status"] for attempt in result["attempts"]}
    assert statuses["bad"] == "error"
    assert statuses["good"] == "ok"
    assert len(result["candidates"]) == 1
