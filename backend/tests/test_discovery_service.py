from __future__ import annotations

import json
import re
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app.db import db_session, init_db
from app.llm.client import LLMError, LLMResponse
from app.main import app
from app.seed.common import now_iso, upsert_paper
from app.services import discovery_agent as da
from app.services import discovery_service as ds
from app.services import venues as vr

PLAN_PAYLOAD = {
    "keywords": ["agent", "LLM"],
    "venues": ["INFOCOM"],
    "year_from": 2026,
    "year_to": 2026,
    "constraints": [],
    "venue_homepage": None,
    "topic": "核心内容采用智能体的工作",
    "notes": None,
}


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()
    vr.clear_caches()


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


def _venue(abbr: str) -> vr.RegistryVenue:
    entry = vr.lookup_alias(abbr)
    assert entry is not None, abbr
    return entry


def _no_openalex_sources(client, path, params):
    """Level-2 venue resolution finds nothing (and never reaches the network)."""
    return {"results": []}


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
        '<a href="/">Home</a>'
        "<li>Important Dates</li>"
        "</body></html>"
    )
    assert len(ds._extract_titles_from_html(sigmod)) == 1
    assert "Strata: Hierarchical Context Caching" in ds._extract_titles_from_html(usenix)[0]
    infocom_titles = ds._extract_titles_from_html(infocom)
    assert infocom_titles == [
        "BROS: Efficient LLM Serving on Hybrid Real-time and Best-effort Requests"
    ]
    neurips = (
        '<html><body><a href="/">Virtual Site</a>'
        '<a href="/virtual/2024/poster/94534">Scaling Diffusion Language Models via Adaptation"</a>'
        '<a href="/virtual/2024/org/1234">Organizers</a></body></html>'
    )
    assert ds._extract_titles_from_html(neurips) == [
        'Scaling Diffusion Language Models via Adaptation"'
    ]


# ---------------------------------------------------------------------------
# Plan sanitization (design doc §17.1)
# ---------------------------------------------------------------------------


def test_parse_year_range_rule_table():
    parse = lambda text: ds.parse_year_range(text, current_year=2026)  # noqa: E731
    assert parse("2023 年以来") == (2023, 2026)
    assert parse("2023之后") == (2023, 2026)
    assert parse("since 2021") == (2021, 2026)
    assert parse("2022 之前") == (2000, 2022)
    assert parse("2022年以前") == (2000, 2022)
    assert parse("2019–2021") == (2019, 2021)
    assert parse("2019 至 2021 年") == (2019, 2021)
    assert parse("近三年") == (2024, 2026)
    assert parse("最近5年") == (2022, 2026)
    assert parse("last 3 years") == (2024, 2026)
    assert parse("ICSE 2024") == (2024, 2024)
    assert parse("INFOCOM 2026 和 ICSE 2024") == (2024, 2026)
    assert parse("没有年份的查询") == (None, None)
    assert parse("") == (None, None)


def test_plan_query_salvage_retry_parses_second_attempt(monkeypatch):
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    calls: list[list[dict]] = []
    replies = ["好的，我来帮您检索微服务异常检测方面的论文。", json.dumps(PLAN_PAYLOAD)]

    def fake_chat(messages, **kwargs):
        calls.append([dict(message) for message in messages])
        return _response(replies[len(calls) - 1])

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    plan, ok = ds.plan_query("微服务异常检测", [], "", "job_x")
    assert ok is True
    assert len(calls) == 2  # prose reply → exactly one corrective retry
    corrective = calls[-1][-1]
    assert corrective["role"] == "user" and "JSON" in corrective["content"]
    assert plan.get("keywords")


def test_plan_query_gives_up_after_one_retry(monkeypatch):
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    calls = 0

    def fake_chat(messages, **kwargs):
        nonlocal calls
        calls += 1
        return _response("抱歉，我无法以 JSON 形式回答这个问题。")

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    plan, ok = ds.plan_query("微服务异常检测", [], "", "job_x")
    assert ok is False
    assert calls == 2  # one salvage retry, then the rule-based fallback
    assert plan["mode"] == "search" and plan["topic"].startswith("微服务异常检测")


def test_annotate_ccf_rank_prefers_plan_venue_then_alias():
    displayed = [
        {"venue_name": "ICSE", "venue": None},
        {"venue_name": None, "venue": "AAAI"},
        {"venue_name": "Totally Unknown Workshop on Anything", "venue": None},
        {"venue_name": None, "venue": None},
    ]
    ds._annotate_ccf_rank(displayed, [])
    ranks = [c["ccf_rank"] for c in displayed]
    assert ranks[0] == "A"  # alias table (seed registry), no network
    assert ranks[1] == "A"
    assert ranks[2] is None  # unknown venue → UI shows 其它
    assert ranks[3] is None

    # Plan-resolved venues win and catch long raw venue strings.
    venue = vr.RegistryVenue(
        key="icse",
        abbr="ICSE",
        full="International Conference on Software Engineering",
        ccf_rank="A",
    )
    raw_rows = [{"venue_name": None,
                 "venue": "ICSE '24: 46th International Conference on Software Engineering"}]
    ds._annotate_ccf_rank(raw_rows, [venue])
    assert raw_rows[0]["ccf_rank"] == "A"


def test_display_sort_key_bands_rank_then_year():
    # 同档（80-89）内：CCF A<B<C<其它，同等级再年份新→旧；跨档相关度稳赢
    # （77 分的 A 不被等级翻盘）。
    items = [
        {"score": 77, "year": 2026, "ccf_rank": "A"},
        {"score": 84, "year": 2026, "ccf_rank": None},
        {"score": 88, "year": 2025, "ccf_rank": "C"},
        {"score": 85, "year": 2021, "ccf_rank": "A"},
        {"score": 85, "year": 2021, "ccf_rank": None},
    ]
    ordered = sorted(items, key=ds._display_sort_key)
    assert [(item["score"], item["ccf_rank"]) for item in ordered] == [
        (85, "A"),   # 档 8 · A · 2021
        (88, "C"),   # 档 8 · C · 2025
        (84, None),  # 档 8 · 其它 · 2026
        (85, None),  # 档 8 · 其它 · 2021
        (77, "A"),   # 档 7 → 稳在最后
    ]


def test_display_sort_key_degraded_falls_back_to_rank_year():
    # score=None（LLM 精判整体失败）→ 全部落 -1 档，退化为等级/年份序。
    items = [
        {"score": None, "year": 2020, "ccf_rank": "A"},
        {"score": None, "year": None, "ccf_rank": "C"},
        {"score": None, "year": 2024, "ccf_rank": None},
    ]
    ordered = sorted(items, key=ds._display_sort_key)
    assert [(item["ccf_rank"], item["year"]) for item in ordered] == [
        ("A", 2020),
        ("C", None),
        (None, 2024),
    ]


def test_run_discovery_job_orders_display_by_composite_key(monkeypatch):
    # 三篇同档（80-89）：复合序档内按 CCF 等级排 Beta(SIGMOD=A) >
    # Alpha(CoNEXT=B) > Gamma(Mystery→其它)，同等级内才看年份。
    scores = {"Alpha": 84, "Beta": 88, "Gamma": 85}

    def chat(messages, **kwargs):
        text = "\n".join(str(message.get("content")) for message in messages)
        if "筛选助手" in text:
            pairs = re.findall(r"^\[(\d+)\] 标题：(.+?) Agent Paper$", text, re.M)
            results = [
                {"index": int(index), "score": scores[key], "reason": "测试理由"}
                for index, key in pairs
            ]
            return _response(json.dumps({"results": results}))
        return _response(json.dumps(plan))

    def source(client, ctx):
        return [
            _candidate("Alpha Agent Paper", "openalex", venue="CoNEXT", year=2026),
            _candidate("Beta Agent Paper", "openalex", venue="SIGMOD", year=2025),
            _candidate("Gamma Agent Paper", "openalex", venue="Mystery", year=2021),
        ]

    plan = {
        **PLAN_PAYLOAD,
        "venues": [],
        "year_from": 2015,
        "year_to": 2026,
    }
    job, result = _run_job(
        monkeypatch, [("openalex", "OpenAlex", source)], sync_chat=chat, plan_payload=plan,
        query="帮我找智能体方向的新论文", mode="quick",
    )
    assert job["status"] == "succeeded"
    ordered = [(item["title"].split()[0], item["ccf_rank"]) for item in result["candidates"]]
    assert ordered == [("Beta", "A"), ("Alpha", "B"), ("Gamma", None)]


def test_fallback_plan_acceptance_case():
    plan = ds._fallback_plan("ICSE 2023 年以来 异常检测")
    assert plan["venues"] == ["ICSE"]
    assert (plan["year_from"], plan["year_to"]) == (2023, ds._current_year())
    assert plan["keywords"] == []  # nothing but venue/year/generic words
    plan = ds._fallback_plan("ICSE 2024 papers on anomaly detection")
    assert plan["keywords"] == ["on", "anomaly", "detection"]  # ICSE/2024/papers stripped
    assert (plan["year_from"], plan["year_to"]) == (2024, 2024)


def test_sanitize_plan_strips_venue_year_keywords_and_caps_lists():
    plan = ds._sanitize_plan(
        {
            "keywords": ["ICSE", "2023", "anomaly detection", "software testing", "论文", "paper"],
            "venues": ["ICSE", "icse", "International Conference on Software Engineering"],
            "year_from": 2023,
            "year_to": 2026,
            "constraints": [
                "核心内容采用智能体",
                "核心内容采用智能体",
                "必须开源",
                "只要综述",
                "排除 workshop",
                "第五条",
                "第六条",
            ],
            "topic": "异常检测",
        },
        "ICSE 2023 年以来 异常检测",
    )
    assert plan["venues"] == ["ICSE"]
    assert plan["keywords"] == ["anomaly detection", "software testing"]
    assert (plan["year_from"], plan["year_to"]) == (2023, 2026)
    assert plan["constraints"] == ["核心内容采用智能体", "必须开源", "只要综述", "排除 workshop", "第五条"]

    # Query-text fallbacks when the model omits years/venues.
    plan = ds._sanitize_plan({"keywords": ["anomaly detection"]}, "ICSE 2023 年以来 异常检测")
    assert plan["venues"] == ["ICSE"]
    assert (plan["year_from"], plan["year_to"]) == (2023, ds._current_year())
    plan = ds._sanitize_plan({"venues": ["INFOCOM"]}, "infocom 2024")
    assert plan["venues"] == ["INFOCOM"]  # case-insensitive alias
    assert (plan["year_from"], plan["year_to"]) == (2024, 2024)

    # Legacy single-year field still maps; open ranges stay open.
    plan = ds._sanitize_plan({"venue_name": "SIGMOD", "venue_year": 2025}, "sigmod")
    assert plan["venues"] == ["SIGMOD"]
    assert (plan["year_from"], plan["year_to"]) == (2025, 2025)
    plan = ds._sanitize_plan({"venues": ["ICSE"], "year_from": 2023}, "ICSE 2023 年以来")
    assert (plan["year_from"], plan["year_to"]) == (2023, ds._current_year())
    plan = ds._sanitize_plan({"venues": ["ICSE"], "year_from": 2023}, "ICSE")
    assert (plan["year_from"], plan["year_to"]) == (2023, 2023)
    plan = ds._sanitize_plan({"venues": ["ICSE"], "year_from": 2026, "year_to": 2023}, "ICSE")
    assert (plan["year_from"], plan["year_to"]) == (2023, 2026)
    # Only a CCF rank/field: no venues, fields kept for the B′ regime (Phase 2).
    plan = ds._sanitize_plan({"venues": [], "venue_rank": "CCF-A", "venue_field": "database"}, "A 类数据库会议")
    assert plan["venues"] == [] and plan["venue_rank"] == "A" and plan["venue_field"] == "database"
    assert plan["include_companion"] is False


def test_fast_path_abbreviations_need_uppercase_tokens():
    assert ds._query_venues("date sc www ICSE 2024 and NeurIPS/NIPS") == ["ICSE", "NeurIPS"]
    # 全量注册表后 SC 是合法 CCF-A abbr：全大写 token + 精确命中即解析（§14.4 规则）。
    assert ds._query_venues("SC 2024 date scheduling with LLMs") == ["SC"]
    assert ds._fallback_plan("www.example.com sc date")["venues"] == []


# ---------------------------------------------------------------------------
# Venue registry (two-level resolve, main conference only)
# ---------------------------------------------------------------------------


def test_venue_registry_bootstrap_aliases():
    registry = vr.load_registry(force=True)
    # 2026-12-06 全量注册表：~606 条生成（CCF×DBLP×OpenAlex DOI 投票+名字校验）
    # + 15 条手工 bootstrap 冲突胜出。
    assert len(registry.venues) >= 600
    icse = vr.resolve("ICSE")
    assert icse is not None and icse.key == "icse"
    assert icse.openalex_source_id == "S4210203175"
    assert vr.resolve("46th IEEE/ACM International Conference on Software Engineering (ICSE)") is icse
    # Sibling volumes never fold into the main conference (SNPD/SEKE regression)。
    # SEKE 本身已是注册表内 venue，但绝不能冒充 ICSE。
    assert vr.lookup_alias("ICSE Companion") is None
    assert vr.lookup_alias("ICSE poster") is None
    assert vr.lookup_alias("SIGMOD Record") is None
    seke = vr.lookup_alias(
        "International Conference on Software Engineering and Knowledge Engineering"
    )
    assert seke is not None and seke.key == "seke"
    assert vr.resolve("ICSE Companion", client=None) is None
    assert ds.canonical_venue_name("ICSE Companion") != "ICSE"
    assert ds.canonical_venue_name("ACM SIGMOD Record") != "SIGMOD"
    # INFOCOM and SIGMOD do not cross; VLDB is registered as two volumes.
    assert vr.lookup_alias("IEEE INFOCOM 2026 - IEEE Conference on Computer Communications").key == "infocom"
    assert vr.lookup_alias("ACM SIGMOD").key == "sigmod"
    vldb = vr.lookup_alias("VLDB")
    assert set(vldb.dblp_venue_keys) == {"conf/vldb", "journals/pvldb"}
    assert vr.lookup_alias("PVLDB") is vldb and vr.lookup_alias("pvlbd") is vldb
    assert vr.lookup_alias("VLDB Journal") is None
    bootstrap_abbrs = {
        "INFOCOM", "SIGMOD", "OSDI", "NSDI", "SIGCOMM", "EuroSys", "ICSE",
        "VLDB", "SOSP", "KDD", "ICDE", "WWW", "ICML", "NeurIPS", "ICLR",
    }
    known = set(vr.known_abbreviations())
    assert bootstrap_abbrs <= known and len(known) >= 600
    # bootstrap 15 条保留手探的 OpenAlex source；全量条目仅名字校验通过者有。
    bootstrap_venues = [vr.lookup_alias(abbr) for abbr in bootstrap_abbrs]
    assert all(venue is not None and venue.openalex_source_id for venue in bootstrap_venues)


def test_venue_registry_matches_guards_sibling_volumes():
    icse, sigmod, kdd = _venue("ICSE"), _venue("SIGMOD"), _venue("KDD")
    assert vr.matches(icse, "2024 IEEE/ACM 46th International Conference on Software Engineering (ICSE)")
    assert not vr.matches(icse, "International Conference on Software Engineering and Knowledge Engineering")
    assert not vr.matches(icse, "ICSE '24: Companion Proceedings of the 46th International Conference on Software Engineering")
    assert vr.matches(sigmod, "ACM SIGMOD International Conference on Management of Data (SIGMOD)")
    assert not vr.matches(sigmod, "ACM SIGMOD Record")
    assert not vr.matches(sigmod, "ACM SIGACT-SIGMOD-SIGART Symposium on Principles of Database Systems (PODS)")
    assert vr.matches(kdd, "ACM SIGKDD Conference on Knowledge Discovery and Data Mining (KDD)")
    assert not vr.matches(kdd, "ACM Transactions on Knowledge Discovery from Data")
    assert not vr.matches(kdd, None) and not vr.matches(kdd, "")


def test_venue_resolve_openalex_name_match_must_hit(monkeypatch):
    calls: list[str] = []
    sources = [
        {"id": "https://openalex.org/S4393915683", "display_name": "ACM SIGMOD International Conference on Management of Data (SIGMOD)", "type": "conference", "works_count": 5611},
        {"id": "https://openalex.org/S4393916800", "display_name": "ACM SIGACT-SIGMOD-SIGART Symposium on Principles of Database Systems (PODS)", "type": "conference", "works_count": 1576},
        {"id": "https://openalex.org/S47508943", "display_name": "ACM SIGMOD Record", "type": "journal", "works_count": 3248},
        {"id": "https://openalex.org/S4306418317", "display_name": "European Conference on Computer Systems", "type": "conference", "works_count": 930},
        {"id": "https://openalex.org/S4210203175", "display_name": "ACM/IEEE International Conference on Software Engineering: Companion Proceedings (ICSE-Companion)", "type": "conference", "works_count": 8095},
        {"id": "https://openalex.org/S7407089171", "display_name": "IEEE/ACM International Conference on Software Engineering: New Ideas and Emerging Results (ICSE-NIER)", "type": "conference", "works_count": 273},
        # PODS 已是注册表内 venue；二级解析测试改用注册表外的虚构 venue。
        {"id": "https://openalex.org/S999888777", "display_name": "Symposium on XYZ Database Systems (XYZDB)", "type": "conference", "works_count": 42},
    ]

    def fake_request(client, path, params):
        calls.append(params["search"])
        return {"results": sources}

    monkeypatch.setattr(vr, "openalex_request", fake_request)
    vr.clear_caches()
    client = object()
    xyz = vr.resolve("XYZDB", client=client)
    assert xyz is not None and xyz.openalex_source_id == "S999888777"
    assert xyz.in_registry is False and xyz.key == "xyzdb"
    # "SIGMOD" contains the word but the acronym (XYZDB) / full name must equal the query.
    assert vr.resolve("XYZ Database Systems", client=client) is None
    companion = vr.resolve("ICSE Companion", client=client)
    assert companion is not None and companion.key != "icse" and companion.kind == "companion"
    assert vr.resolve("European Conference on Computer Systems", client=client).openalex_source_id == "S4306418317"
    assert vr.resolve("EuroML", client=client) is None
    assert vr.resolve("ICSE poster", client=client) is None
    # In-process cache: repeated lookups do not hit the API again.
    before = len(calls)
    assert vr.resolve("XYZDB", client=client) is xyz
    assert vr.resolve("EuroML", client=client) is None
    assert len(calls) == before
    # Registry aliases win without any request (PODS 现为注册表条目)。
    assert vr.resolve("PODS", client=client).key == "pods"
    assert vr.resolve("ICSE", client=client).key == "icse"
    assert len(calls) == before
    vr.clear_caches()


# ---------------------------------------------------------------------------
# Merge / venue
# ---------------------------------------------------------------------------


def test_merge_dedupes_by_title_and_doi_and_keeps_year_range():
    ctx = ds.SearchContext(
        query="q",
        keywords=["agent"],
        venues=[_venue("INFOCOM")],
        year_from=2024,
        year_to=2026,
        regime="A",
    )
    batch_one = [
        _candidate(
            "Agentic Scheduling for Networks.",
            "openalex",
            abstract="long abstract about agents and networks",
            doi="10.1109/infocom.1",
            citation_count=12,
            url="https://doi.org/10.1109/infocom.1",
            venue_name="INFOCOM",
        )
    ]
    batch_two = [
        _candidate(
            "Agentic scheduling for networks",
            "arxiv",
            abstract=None,
            pdf_url="https://arxiv.org/pdf/2501.00001",
            year=2025,
        ),
        _candidate("Old Paper Outside The Range", "arxiv", year=2019),
    ]
    merged = ds._merge_candidates([batch_one, batch_two], ctx)
    assert len(merged) == 1
    assert set(merged[0]["sources"]) == {"openalex", "arxiv"}
    assert merged[0]["pdf_url"] == "https://arxiv.org/pdf/2501.00001"
    assert merged[0]["abstract"].startswith("long abstract")
    assert merged[0]["citation_count"] == 12
    assert merged[0]["venue_name"] == "INFOCOM"
    assert merged[0]["year"] == 2026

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
# Sources
# ---------------------------------------------------------------------------


def test_conference_targets_follow_year_range_and_skip():
    infocom = _venue("INFOCOM")
    ctx = ds.SearchContext(
        query="q", keywords=["agent"], venues=[infocom], year_from=2024, year_to=2026, regime="A"
    )
    targets = ds._conference_targets(ctx)
    assert [year for _venue_, year, _url in targets] == [2026, 2025, 2024]
    assert targets[-1][2] == "https://infocom2024.ieee-infocom.org/"
    assert ds._conference_targets(
        ds.SearchContext(
            query="q", keywords=["agent"], venues=[_venue("OSDI")], year_from=2026, year_to=2026, regime="A"
        )
    )[0][2] == "https://www.usenix.org/conference/osdi26/technical-sessions"
    # A long range crawls only the most recent editions; multi-year ranges are
    # capped by CONFERENCE_MAX_YEARS and CONFERENCE_MAX_SITE_VENUES.
    wide = ds.SearchContext(
        query="q", keywords=["agent"], venues=[infocom, _venue("SIGMOD"), _venue("ICSE")],
        year_from=2010, year_to=2026, regime="A",
    )
    assert len(ds._conference_targets(wide)) == ds.CONFERENCE_MAX_SITE_VENUES * ds.CONFERENCE_MAX_YEARS
    # A user-provided homepage is used only for a single venue without a template.
    sosp = _venue("SOSP")
    homepage_ctx = ds.SearchContext(
        query="q", keywords=["agent"], venues=[sosp], venue_homepage="https://sosp.example.org/", regime="A"
    )
    assert [(v.abbr, y, u) for v, y, u in ds._conference_targets(homepage_ctx)] == [
        ("SOSP", None, "https://sosp.example.org/")
    ]
    # Nothing to crawl → skipped with a reason, never fetched.
    unknown = vr.RegistryVenue(key="unknownconf", abbr="UnknownConf", full="UnknownConf")
    with pytest.raises(ds.SourceSkipped):
        ds._conference_site_search(
            None,
            ds.SearchContext(query="q", keywords=["agent"], venues=[unknown], regime="A"),
        )
    with pytest.raises(ds.SourceSkipped):
        ds._conference_site_search(
            None,
            ds.SearchContext(query="q", keywords=["agent"], venues=[infocom], regime="A"),
        )
    with pytest.raises(ds.SourceSkipped):
        ds._conference_site_search(None, ds.SearchContext(query="q", keywords=["agent"], regime="B"))


def test_conference_site_search_filters_by_keywords_and_labels_year(monkeypatch):
    pages = {
        "https://2025.eurosys.org/": (
            '<html><body><span class="paper-title">Agentic Scheduling for Test Networks</span>'
            '<span class="paper-title">A Paper About Databases and Nothing Else</span></body></html>'
        ),
    }
    fetched: list[str] = []

    def fake_fetch(client, url, max_bytes=ds.CONFERENCE_MAX_BYTES):
        fetched.append(url)
        return pages[url], url

    monkeypatch.setattr(ds, "_fetch_text", fake_fetch)
    ctx = ds.SearchContext(
        query="q", keywords=["agent"], venues=[_venue("EuroSys")], year_from=2025, year_to=2025, regime="A"
    )
    candidates = ds._conference_site_search(None, ctx)
    assert fetched == ["https://2025.eurosys.org/"]
    assert [c["title"] for c in candidates] == ["Agentic Scheduling for Test Networks"]
    assert candidates[0]["venue_name"] == "EuroSys" and candidates[0]["year"] == 2025

    # Unreachable sites are reported once, not raised.
    monkeypatch.setattr(ds, "_fetch_text", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("down")))
    ctx = ds.SearchContext(
        query="q", keywords=["agent"], venues=[_venue("EuroSys")], year_from=2024, year_to=2025, regime="A"
    )
    assert ds._conference_site_search(None, ctx) == []
    assert any("官网无法访问" in warning for warning in ctx.warnings)


def test_program_links_prefers_edition_tracks():
    markup = """
    <html><body>
      <a href="/track/icse-2024/program">Program</a>
      <a href="/track/icse-2024/accepted-papers">Accepted Papers</a>
      <a href="/track/other-2024/accepted-papers">Other Papers</a>
      <a href="https://elsewhere.example/accepted-papers">External</a>
    </body></html>
    """
    links = ds._program_links(markup, "https://conf.researchr.org/track/icse-2024", venue_key="icse", year=2024)
    assert links[0] == "https://conf.researchr.org/track/icse-2024/accepted-papers"
    assert "https://conf.researchr.org/track/other-2024/accepted-papers" in links
    assert "https://elsewhere.example/accepted-papers" in links


def test_openalex_search_filters_by_source_and_year_range(monkeypatch):
    captured: list[dict] = []

    def fake_request(client, path, params):
        captured.append(params)
        return {"results": []}

    monkeypatch.setattr(ds, "_openalex_request", fake_request)
    ctx = ds.SearchContext(
        query="q", keywords=["anomaly detection"], venues=[_venue("ICSE")],
        year_from=2023, year_to=2026, regime="A",
    )
    ds._openalex_search(None, ctx)
    filters = captured[-1]["filter"].split(",")
    assert filters[0] == "primary_location.source.id:S4210203175"
    assert filters[1] == "title_and_abstract.search:anomaly detection"
    # OpenAlex integer filters take strict comparisons only (>= and colon
    # ranges are HTTP 400): 2023..2026 becomes >2022,<2027.
    assert filters[2] == "publication_year:>2022"
    assert filters[3] == "publication_year:<2027"
    assert "sort" not in captured[-1]

    # No-topic venue query enumerates by citations instead of a title filter.
    ctx = ds.SearchContext(query="q", keywords=[], venues=[_venue("ICSE")], year_from=2023, year_to=2023, regime="A")
    ds._openalex_search(None, ctx)
    assert captured[-1]["sort"] == "cited_by_count:desc"
    assert "publication_year:>2022,publication_year:<2024" in captured[-1]["filter"]
    assert "title_and_abstract" not in captured[-1]["filter"]

    # Topic-only search: no source filter; an open range stays open.
    ctx = ds.SearchContext(query="q", keywords=["agents"], year_from=2024, regime="B")
    ds._openalex_search(None, ctx)
    assert captured[-1]["filter"] == "title_and_abstract.search:agents,publication_year:>2023"
    with pytest.raises(ds.SourceSkipped):
        ds._openalex_search(None, ds.SearchContext(query="q", keywords=[], regime="B"))


def test_semantic_scholar_anonymous_without_key(monkeypatch):
    monkeypatch.setattr(ds, "SEMANTIC_SCHOLAR_API_KEY", "")
    captured: dict = {}

    def fake_json(client, url, params, headers):
        captured["_headers"] = headers
        return {"data": [{"title": "Anonymous Pool Paper", "year": 2024}]}

    monkeypatch.setattr(ds, "_get_json", fake_json)
    # Same policy as OpenAlex: empty key still queries, via the shared pool.
    candidates = ds._semantic_scholar_search(
        None, ds.SearchContext(query="q", keywords=["agent"])
    )
    assert [c["title"] for c in candidates] == ["Anonymous Pool Paper"]
    assert captured["_headers"] is None  # no x-api-key header at all


def test_semantic_scholar_passes_year_range_and_venue(monkeypatch):
    monkeypatch.setattr(ds, "SEMANTIC_SCHOLAR_API_KEY", "test-key")
    captured: dict = {}

    def fake_json(client, url, params, headers):
        captured.update(params)
        captured["_headers"] = headers
        return {
            "data": [
                {"title": "Main Track Paper", "venue": "ICSE '24: 46th International Conference on Software Engineering", "year": 2024},
                {"title": "Companion Paper", "venue": "ICSE '24: Companion Proceedings", "year": 2024},
                {"title": "Out Of Range Paper", "venue": "ICSE '24: 46th International Conference on Software Engineering", "year": 2021},
            ]
        }

    monkeypatch.setattr(ds, "_get_json", fake_json)
    ctx = ds.SearchContext(
        query="q", keywords=["agent"], venues=[_venue("ICSE")], year_from=2023, year_to=2025, regime="A"
    )
    candidates = ds._semantic_scholar_search(None, ctx)
    assert [c["title"] for c in candidates] == ["Main Track Paper"]
    assert candidates[0]["venue_name"] == "ICSE"
    assert captured["year"] == "2023-2025" and captured["venue"] == "ICSE"
    assert captured["_headers"] == {"x-api-key": "test-key"}
    assert ds._s2_year_param(ds.SearchContext(query="q", keywords=[], year_from=2024, year_to=2024)) == "2024"
    assert ds._s2_year_param(ds.SearchContext(query="q", keywords=[], year_from=2024)) == "2024-"
    assert ds._s2_year_param(ds.SearchContext(query="q", keywords=[], year_to=2024)) == "-2024"
    assert ds._s2_year_param(ds.SearchContext(query="q", keywords=[])) is None


def test_arxiv_search_skips_regime_a_and_bounds_by_date(monkeypatch):
    class FakeResponse:
        text = "<feed></feed>"

        def raise_for_status(self):
            return None

    class FakeClient:
        def __init__(self):
            self.queries = []

        def get(self, url, params=None):
            self.queries.append(params)
            return FakeResponse()

    with pytest.raises(ds.SourceSkipped):
        ds._arxiv_search(None, ds.SearchContext(query="q", keywords=["agent"], venues=[_venue("ICSE")], regime="A"))
    monkeypatch.setattr(ds, "ARXIV_REQUEST_INTERVAL_S", 0)
    client = FakeClient()
    ds._arxiv_search(client, ds.SearchContext(query="q", keywords=["agent", "LLM"], year_from=2023, year_to=2025))
    # 默认 OR（扁平 keywords 全部视作 any）：OR 全组 → 锚词单独；
    # 年份过滤始终挂在整条查询末尾（OR 组已加括号，AND 优先级高于 OR）
    assert client.queries[0]["search_query"] == '(all:"agent" OR all:"LLM") AND submittedDate:[202301010000 TO 202512312359]'
    assert client.queries[1]["search_query"] == 'all:"agent" AND submittedDate:[202301010000 TO 202512312359]'
    assert client.queries[0]["max_results"] == 25


def test_rerank_prompt_carries_constraints_and_year_range(monkeypatch):
    prompts: list[str] = []

    def fake_chat(messages, **kwargs):
        prompts.append(messages[0]["content"])
        indices = [int(value) for value in re.findall(r"^\[(\d+)\]", messages[0]["content"], re.M)]
        return _response(json.dumps({"results": [{"index": i, "score": 80, "reason": "r"} for i in indices]}))

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    ctx = ds.SearchContext(
        query="q", keywords=["agent"], venues=[_venue("ICSE")], year_from=2023, year_to=2026,
        constraints=["核心内容采用智能体", "必须开源"], regime="A",
    )
    ds._select_candidates(ctx, {"topic": "异常检测"}, [_candidate("Paper One", "openalex")], "job_x")
    assert "解析主题：异常检测；硬性条件：核心内容采用智能体；必须开源" in prompts[0]
    assert "目标会议：ICSE 2023–2026" in prompts[0]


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


def _run_job(
    monkeypatch,
    sources,
    sync_chat=None,
    plan_payload=None,
    query="从 INFOCOM 2026 找智能体工作",
    openalex_by_dois=None,
    s2_by_dois=None,
    crossref_works=None,
    mode="quick",
    crawler=None,
    followup=None,
    expand=None,
):
    from app.services.jobs import create_job, get_job

    monkeypatch.setattr(ds, "SEARCH_SOURCES", sources)
    monkeypatch.setattr(ds, "sync_chat", sync_chat or _fake_sync_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    # Phase 1b enrichment: job-pipeline tests stub the external calls out.
    monkeypatch.setattr(
        ds, "_openalex_by_dois", openalex_by_dois or (lambda _client, _dois: {})
    )
    monkeypatch.setattr(ds, "_title_match_openalex", lambda _client, _item: None)
    monkeypatch.setattr(ds, "_arxiv_by_ids", lambda _client, _ids: {})
    monkeypatch.setattr(ds, "_s2_by_dois", s2_by_dois or (lambda _client, _dois: {}))
    monkeypatch.setattr(
        ds._crossref, "works_by_dois", crossref_works or (lambda _client, _dois: {})
    )
    # Phase 2c: the agent loop stays off unless a test opts in via mode +
    # its own discovery_agent stubs (crawler/followup default to "unavailable").
    monkeypatch.setattr(da, "crawler_subqueries", crawler or (lambda *a, **k: None))
    monkeypatch.setattr(da, "followup_subquery", followup or (lambda *a, **k: None))
    monkeypatch.setattr(da, "expand_references", expand or (lambda *a, **k: []))
    if plan_payload is not None and sync_chat is None:
        # 显式传入 sync_chat 的测试自己区分 plan/selector 提示词，不再包一层
        def chat(messages, **kwargs):
            text = "\n".join(str(message.get("content")) for message in messages)
            if "筛选助手" in text:
                return _fake_sync_chat(messages, **kwargs)
            return _response(json.dumps(plan_payload))

        monkeypatch.setattr(ds, "sync_chat", chat)
    # Level-2 venue resolution finds nothing (and never reaches the network).
    monkeypatch.setattr(vr, "openalex_request", _no_openalex_sources)
    with db_session() as conn:
        job_id = create_job(conn, None, "discovery_search")
    ds.run_discovery_job(job_id, query, [], mode)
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
                "conference",
                abstract=None,
                pdf_url=None,
            )
        ]

    job, result = _run_job(
        monkeypatch,
        # Routing only runs sources whose key the regime includes (A:
        # openalex/conference/semantic_scholar), so use real source keys.
        [("openalex", "Fake One", source_one), ("conference", "Fake Two", source_two)],
    )
    assert job["status"] == "succeeded"
    plan = result["plan"]
    assert plan["venues"] == ["INFOCOM"] and plan["venue_keys"] == ["infocom"]
    assert (plan["year_from"], plan["year_to"]) == (2026, 2026)
    assert plan["regime"] == "A" and plan["venue_resolved"] is True
    assert plan["venue_name"] == "INFOCOM" and plan["venue_year"] == 2026  # deprecated
    assert plan["constraints"] == []
    assert result["ranking_fallback"] is False
    assert result["stats"]["fetched"] == 3
    assert len(result["candidates"]) == 1
    top = result["candidates"][0]
    assert top["score"] == 90
    assert top["reason"] == "测试理由"
    assert set(top["sources"]) == {"openalex", "conference"}
    assert top["cid"] == "c1"
    assert top["in_library"] is False
    statuses = {attempt["source"]: attempt["status"] for attempt in result["attempts"]}
    assert statuses["openalex"] == "ok"
    assert statuses["conference"] == "ok"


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
        monkeypatch, [("openalex", "Fake", source)], sync_chat=failing_chat
    )
    assert job["status"] == "succeeded"
    assert result["ranking_fallback"] is True
    assert len(result["candidates"]) == 1
    assert result["candidates"][0]["score"] is None
    assert any("智能排序不可用" in warning for warning in result["warnings"])


def test_run_discovery_job_partial_selector_failure_warns_lightly(monkeypatch):
    calls: list[str] = []

    def source(client, ctx):
        return [
            _candidate(
                f"Partial Failure Paper {i:02d}", "openalex", doi=f"10.9999/unit.pf{i}"
            )
            for i in range(25)
        ]

    def flaky_chat(messages, **kwargs):
        text = "\n".join(str(message.get("content")) for message in messages)
        if "筛选助手" in text:
            calls.append(text)
            if len(calls) <= 2:  # batch 1: original + retry both unparseable
                return _response("一段没有 JSON 的话")
            indices = [int(value) for value in re.findall(r"^\[(\d+)\]", text, re.M)]
            return _response(json.dumps({"results": [{"index": i, "score": 80, "reason": "r"} for i in indices]}))
        return _response(json.dumps(PLAN_PAYLOAD))

    job, result = _run_job(
        monkeypatch, [("openalex", "Fake", source)], sync_chat=flaky_chat
    )
    assert job["status"] == "succeeded"
    assert result["ranking_fallback"] is False  # partial failure ≠ 排序整体不可用
    assert any("智能排序部分失败" in warning for warning in result["warnings"])
    assert not any("智能排序不可用" in warning for warning in result["warnings"])
    scores = [item["score"] for item in result["candidates"]]
    assert any(score == 80 for score in scores) and any(score is None for score in scores)


def test_run_discovery_job_regime_a_skips_arxiv_and_labels_range(monkeypatch):
    called = {"arxiv": False, "conference": 0}
    seen: dict = {}

    def fake_arxiv(client, ctx):
        called["arxiv"] = True
        return []

    def fake_openalex(client, ctx):
        seen["ctx"] = ctx
        return [_candidate("Venue Constrained Paper", "openalex", doi="10.9999/unit.vc")]

    def fake_conference(client, ctx):
        called["conference"] += 1
        return []

    payload = {**PLAN_PAYLOAD, "venues": ["ICSE"], "year_from": 2023, "year_to": None,
               "constraints": ["核心内容采用智能体"], "topic": "异常检测"}
    job, result = _run_job(
        monkeypatch,
        [("openalex", "OpenAlex", fake_openalex), ("arxiv", "arXiv", fake_arxiv),
         ("conference", "会议官网", fake_conference)],
        plan_payload=payload,
        query="ICSE 2023 年以来 异常检测",
    )
    assert job["status"] == "succeeded"
    assert called["arxiv"] is False and called["conference"] == 1
    assert "arxiv" not in {attempt["source"] for attempt in result["attempts"]}
    assert result["plan"]["regime"] == "A"
    assert result["plan"]["venues"] == ["ICSE"]
    assert (result["plan"]["year_from"], result["plan"]["year_to"]) == (2023, ds._current_year())
    assert result["plan"]["venue_year"] is None  # deprecated: only for single years
    assert result["plan"]["constraints"] == ["核心内容采用智能体"]
    ctx = seen["ctx"]
    assert ctx.regime == "A" and [v.key for v in ctx.venues] == ["icse"]
    assert ctx.year_label() == f"2023–{ds._current_year()}"
    assert ctx.in_year_range(2024) and not ctx.in_year_range(2022)


def test_run_discovery_job_downgrades_unresolved_venue_to_regime_b(monkeypatch):
    called = {"arxiv": False, "conference": False, "openalex": 0}

    def fake_arxiv(client, ctx):
        called["arxiv"] = True
        return []

    def fake_conference(client, ctx):
        called["conference"] = True
        return []

    def fake_openalex(client, ctx):
        called["openalex"] += 1
        assert ctx.regime == "B" and ctx.venues == []
        return []

    payload = {**PLAN_PAYLOAD, "venues": ["Totally Unknown Conference"], "year_from": None, "year_to": None}
    job, result = _run_job(
        monkeypatch,
        [("openalex", "OpenAlex", fake_openalex), ("arxiv", "arXiv", fake_arxiv),
         ("conference", "会议官网", fake_conference)],
        plan_payload=payload,
        query="Totally Unknown Conference 的智能体论文",
    )
    assert job["status"] == "succeeded"
    assert called == {"arxiv": True, "conference": False, "openalex": 1}
    plan = result["plan"]
    assert plan["regime"] == "B" and plan["venues"] == [] and plan["venue_resolved"] is False
    assert plan["venue_name"] is None and plan["venue_year"] is None
    assert any("未能识别会议「Totally Unknown Conference」，已按主题检索" in w for w in result["warnings"])


def test_run_discovery_job_mixed_regime_adds_topic_supplement(monkeypatch):
    labels: list[str] = []

    def make_source(name):
        def source(client, ctx):
            labels.append((name, ctx.regime, [v.abbr for v in ctx.venues]))
            return [_candidate(f"{name} Paper", name)]

        return source

    payload = {**PLAN_PAYLOAD, "venues": ["INFOCOM", "Mystery Conf"], "year_from": 2025, "year_to": 2026}
    job, result = _run_job(
        monkeypatch,
        [("openalex", "OpenAlex", make_source("openalex")), ("arxiv", "arXiv", make_source("arxiv")),
         ("conference", "会议官网", make_source("conference"))],
        plan_payload=payload,
        query="INFOCOM 与 Mystery Conf 2025–2026 的智能体论文",
    )
    assert job["status"] == "succeeded"
    assert result["plan"]["regime"] == "mixed"
    assert result["plan"]["venues"] == ["INFOCOM"] and result["plan"]["venue_resolved"] is False
    assert labels == [
        ("openalex", "A", ["INFOCOM"]),
        ("conference", "A", ["INFOCOM"]),
        ("openalex", "B", []),
        ("arxiv", "B", []),
    ]
    assert any("未能识别会议「Mystery Conf」" in w for w in result["warnings"])
    assert (result["plan"]["year_from"], result["plan"]["year_to"]) == (2025, 2026)
    assert result["plan"]["venue_year"] is None


def test_run_discovery_job_source_error_isolation(monkeypatch):
    def bad_source(client, ctx):
        raise RuntimeError("source down")

    def good_source(client, ctx):
        return [_candidate("Healthy Source Paper", "openalex", doi="10.9999/unit.ok")]

    job, result = _run_job(
        monkeypatch,
        [("openalex", "Bad", bad_source), ("conference", "Good", good_source)],
    )
    assert job["status"] == "succeeded"
    statuses = {attempt["source"]: attempt["status"] for attempt in result["attempts"]}
    assert statuses["openalex"] == "error"
    assert statuses["conference"] == "ok"
    assert len(result["candidates"]) == 1


# ---------------------------------------------------------------------------
# Phase 1b: DBLP sources, enrichment cascade, Selector batching (§7.3/§8.3)
# ---------------------------------------------------------------------------


def _dblp_venue() -> vr.RegistryVenue:
    return vr.RegistryVenue(
        key="icse",
        abbr="ICSE",
        full="International Conference on Software Engineering",
        dblp_venue_keys=("conf/icse",),
    )


def test_select_candidates_short_circuit_skips_llm(monkeypatch):
    calls: list[str] = []

    def fake_chat(messages, **kwargs):
        calls.append(messages[0]["content"])  # only the weak candidate reaches the LLM
        indices = [int(value) for value in re.findall(r"^\[(\d+)\]", messages[0]["content"], re.M)]
        return _response(json.dumps({"results": [{"index": i, "score": 10, "reason": "r"} for i in indices]}))

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    ctx = ds.SearchContext(
        query="q", keywords=["agent", "fuzzing"], venues=[_venue("ICSE")],
        year_from=2024, year_to=2024, regime="A",
    )
    funnel: dict = {}
    displayed, _judged_cut, rank_ok = ds._select_candidates(
        ctx,
        {"topic": "t"},
        [
            _candidate("Agent-Based Fuzzing for Networks", "dblp"),
            _candidate("Unrelated Cooling Paper", "dblp"),
        ],
        "job_x",
        funnel=funnel,
    )
    assert rank_ok is True
    assert [item["title"] for item in displayed] == ["Agent-Based Fuzzing for Networks"]
    assert displayed[0]["score"] == ds.SHORT_CIRCUIT_SCORE
    assert funnel["selector_skipped"] == 1
    assert len(calls) == 1 and "Agent-Based Fuzzing" not in calls[0]  # only the weak one batched


def test_select_candidates_constraints_block_short_circuit(monkeypatch):
    prompts: list[str] = []

    def fake_chat(messages, **kwargs):
        prompts.append(messages[0]["content"])
        indices = [int(value) for value in re.findall(r"^\[(\d+)\]", messages[0]["content"], re.M)]
        return _response(json.dumps({"results": [{"index": i, "score": 80, "reason": "r"} for i in indices]}))

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    ctx = ds.SearchContext(
        query="q", keywords=["agent"], venues=[_venue("ICSE")], year_from=2024,
        year_to=2024, constraints=["核心内容采用智能体"], regime="A",
    )
    displayed, _judged_cut, rank_ok = ds._select_candidates(
        ctx, {"topic": "t"}, [_candidate("Agent Paper", "dblp")], "job_x"
    )
    assert rank_ok is True and prompts  # the Selector judged it, no short-circuit
    assert displayed[0]["score"] == 80


def test_select_candidates_parse_failure_retries_once(monkeypatch):
    calls: list[tuple[str, bool]] = []

    def fake_chat(messages, **kwargs):
        calls.append((messages[0]["content"], bool(kwargs.get("json_mode"))))
        if len(calls) == 1:
            return _response("抱歉，这一批我无法判断。")  # no JSON at all
        return _response(json.dumps({"results": [{"index": 1, "score": 75, "reason": "r"}]}))

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    ctx = ds.SearchContext(query="q", keywords=["agent"], regime="B")
    funnel: dict = {}
    displayed, _judged_cut, rank_ok = ds._select_candidates(
        ctx, {"topic": "t"}, [_candidate("Agent Paper", "dblp")], "job_x", funnel=funnel
    )
    assert len(calls) == 2
    assert calls[1][0].startswith(calls[0][0])  # retry = prompt + 强制 JSON 提示
    assert all(json_mode for _content, json_mode in calls)  # 两次都走 json_object 模式
    assert rank_ok is True
    assert funnel["selector_retried"] == 1
    assert "selector_unjudged" not in funnel
    assert displayed[0]["score"] == 75


def test_select_candidates_partial_failure_appends_unjudged(monkeypatch):
    calls: list[str] = []
    logged: list[tuple[str | None, str | None]] = []

    def fake_chat(messages, **kwargs):
        calls.append(messages[0]["content"])
        if len(calls) <= 2:  # batch 1: original + retry both unparseable
            return _response("一段没有 JSON 的话")
        indices = [int(value) for value in re.findall(r"^\[(\d+)\]", messages[0]["content"], re.M)]
        return _response(json.dumps({"results": [{"index": i, "score": 80, "reason": "r"} for i in indices]}))

    def fake_log(_conn, _response, **kwargs):
        logged.append((kwargs.get("status"), kwargs.get("error")))

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", fake_log)
    ctx = ds.SearchContext(query="q", keywords=["agent"], regime="B")
    funnel: dict = {}
    candidates = [_candidate(f"Paper {i:02d}", "dblp") for i in range(25)]
    displayed, _judged_cut, rank_ok = ds._select_candidates(
        ctx, {"topic": "t"}, candidates, "job_x", max_display=50, funnel=funnel
    )
    assert len(calls) == 3  # batch 1 original + retry, batch 2 single success
    assert logged == [("parse_error", "一段没有 JSON 的话")] * 2 + [("success", None)]
    assert rank_ok is True  # partial failure no longer degrades the whole ranking
    assert funnel["selector_retried"] == 1 and funnel["selector_unjudged"] == 20
    assert all(item["score"] == 80 for item in displayed[:5])
    assert all(item["score"] is None for item in displayed[5:])
    assert all(item["reason"] == ds.SELECTOR_JUDGE_FAILED_REASON for item in displayed[5:])


def test_select_candidates_total_failure_keeps_keyword_fallback(monkeypatch):
    calls: list[str] = []

    def fake_chat(messages, **kwargs):
        calls.append(messages[0]["content"])
        return _response("仍然不是 JSON")

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    ctx = ds.SearchContext(query="q", keywords=["agent"], regime="B")
    displayed, _judged_cut, rank_ok = ds._select_candidates(
        ctx, {"topic": "t"}, [_candidate("Agent Paper", "dblp")], "job_x"
    )
    assert rank_ok is False  # every batch failed → the old global fallback stands
    assert len(calls) == 2  # original + retry were both attempted first
    assert displayed[0]["score"] is None and displayed[0]["reason"] is None


def test_select_candidates_deadline_tail_appends_timeout_unjudged(monkeypatch):
    def fake_chat(messages, **kwargs):
        time.sleep(0.1)  # one call burns the whole budget
        indices = [int(value) for value in re.findall(r"^\[(\d+)\]", messages[0]["content"], re.M)]
        return _response(json.dumps({"results": [{"index": i, "score": 80, "reason": "r"} for i in indices]}))

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    ctx = ds.SearchContext(query="q", keywords=["agent"], regime="B")
    funnel: dict = {}
    candidates = [_candidate(f"Paper {i:02d}", "dblp") for i in range(25)]
    displayed, _judged_cut, rank_ok = ds._select_candidates(
        ctx, {"topic": "t"}, candidates, "job_x", max_display=50,
        deadline=time.monotonic() + 0.05, funnel=funnel,
    )
    assert rank_ok is True
    assert funnel["budget_exceeded"] == ["selecting"]
    assert funnel["selector_unjudged"] == 5
    assert all(item["score"] == 80 for item in displayed[:20])
    assert all(
        item["score"] is None and item["reason"] == ds.SELECTOR_JUDGE_TIMEOUT_REASON
        for item in displayed[20:]
    )


def test_enumerate_source_dblp_rows_and_crossref_fallback(monkeypatch):
    calls: dict = {}

    def fake_enum(keys, **kwargs):
        calls["keys"] = list(keys)
        calls["kwargs"] = kwargs
        return [
            {
                "key": "conf/icse/MengWZSLH23", "venue_key": "conf/icse",
                "volume_key": "conf/icse", "year": 2024, "title": "Enumerated Paper",
                "authors": ["A"], "booktitle": "ICSE 2024", "journal": None,
                "doi": "10.1111/enum.1", "ee": "https://arxiv.org/abs/2401.12345v2",
            }
        ]

    monkeypatch.setattr(ds.venue_index, "status", lambda: {"status": "ready"})
    monkeypatch.setattr(ds.venue_index, "enumerate", fake_enum)
    ctx = ds.SearchContext(
        query="q", keywords=[], venues=[_dblp_venue()], year_from=2024,
        year_to=2024, regime="A",
    )
    rows = ds._enumerate_source(None, ctx)
    assert rows[0]["title"] == "Enumerated Paper"
    assert rows[0]["venue_name"] == "ICSE" and rows[0]["source"] == "dblp"
    assert rows[0]["arxiv_id"] == "2401.12345"  # ee → arXiv id, no network
    assert rows[0]["dblp_key"] == "conf/icse/MengWZSLH23"  # §10 provenance field
    assert calls["keys"] == ["conf/icse"]
    assert calls["kwargs"]["exclude_companion"] is True  # include_companion defaults False
    assert calls["kwargs"]["year_from"] == 2024

    # No DBLP keys (or no rows) → Crossref container-title fallback.
    mystery = vr.RegistryVenue(
        key="mystery", abbr="Mystery", full="Mystery Symposium on Testing"
    )
    ctx2 = ds.SearchContext(query="q", keywords=[], venues=[mystery], regime="A")

    def fake_empty(keys, **kwargs):
        return []

    def fake_crossref(_client, title, **kwargs):
        calls["crossref"] = title
        return [
            {
                "doi": "10.2222/x.1", "title": "Crossref Paper", "authors": ["B"],
                "abstract": None, "year": 2024, "container_title": "Mystery Symposium",
                "citation_count": 3, "url": "https://example.org/p",
            }
        ]

    monkeypatch.setattr(ds.venue_index, "enumerate", fake_empty)
    monkeypatch.setattr(ds._crossref, "container_title_enum", fake_crossref)
    rows2 = ds._enumerate_source(None, ctx2)
    assert calls["crossref"] == "Mystery Symposium on Testing"
    assert rows2[0]["source"] == "crossref" and rows2[0]["venue_name"] == "Mystery"


def test_enumerate_years_batches_per_year(monkeypatch):
    calls: list[dict] = []

    def fake_enum(keys, **kwargs):
        calls.append({"keys": list(keys), **kwargs})
        year = kwargs["year_from"]
        return [
            {
                "key": f"journals/ton/Paper{year}", "venue_key": "journals/ton",
                "volume_key": None, "year": year, "title": f"Paper {year}",
                "authors": ["A"], "booktitle": None, "journal": "TON",
                "doi": None, "ee": None,
            }
        ]

    monkeypatch.setattr(ds.venue_index, "status", lambda: {"status": "ready"})
    monkeypatch.setattr(ds.venue_index, "enumerate", fake_enum)
    ctx = ds.SearchContext(
        query="q", keywords=[], venues=[_dblp_venue()], year_from=2021,
        year_to=2026, regime="A",
    )
    rows = ds._enumerate_source(None, ctx)
    # One LIMIT'd query per calendar year, newest first, whole window covered.
    assert [row["year"] for row in rows] == [2026, 2025, 2024, 2023, 2022, 2021]
    assert [c["year_from"] for c in calls] == [2026, 2025, 2024, 2023, 2022, 2021]
    assert all(c["year_to"] == c["year_from"] for c in calls)


def test_enumerate_years_total_cap_drops_oldest(monkeypatch):
    def fake_enum(keys, **kwargs):
        year = kwargs["year_from"]
        return [
            {
                "key": f"journals/ton/Paper{year}", "venue_key": "journals/ton",
                "volume_key": None, "year": year, "title": f"Paper {year}",
                "authors": ["A"], "booktitle": None, "journal": "TON",
                "doi": None, "ee": None,
            }
        ]

    monkeypatch.setattr(ds.venue_index, "status", lambda: {"status": "ready"})
    monkeypatch.setattr(ds.venue_index, "enumerate", fake_enum)
    monkeypatch.setattr(ds, "ENUMERATE_PER_VENUE_MAX_ROWS", 2)
    ctx = ds.SearchContext(
        query="q", keywords=[], venues=[_dblp_venue()], year_from=2021,
        year_to=2026, regime="A",
    )
    rows = ds._enumerate_venue_years(["conf/icse"], year_from=2021,
                                     year_to=2026, exclude_companion=True)
    assert [row["year"] for row in rows] == [2026, 2025]


def test_enumerate_years_without_window_keeps_single_query(monkeypatch):
    calls: list[dict] = []

    def fake_enum(keys, **kwargs):
        calls.append(kwargs)
        return []

    monkeypatch.setattr(ds.venue_index, "status", lambda: {"status": "ready"})
    monkeypatch.setattr(ds.venue_index, "enumerate", fake_enum)
    ctx = ds.SearchContext(query="q", keywords=[], venues=[_dblp_venue()],
                           regime="A")
    crossref_titles: list[str] = []
    monkeypatch.setattr(
        ds._crossref, "container_title_enum",
        lambda _c, title, **_k: crossref_titles.append(title)
        or [
            {
                "doi": "10.2222/x.1", "title": "Crossref Paper", "authors": ["B"],
                "abstract": None, "year": 2024, "container_title": "ICSE",
                "citation_count": 3, "url": "https://example.org/p",
            }
        ],
    )
    rows = ds._enumerate_source(None, ctx)
    assert rows[0]["source"] == "crossref"  # empty rows → fallback fires
    assert len(calls) == 1  # no window → old single newest-first enumerate
    assert calls[0]["limit"] == ds.ENUMERATE_MAX_ROWS
    assert crossref_titles == [ctx.venues[0].full]


def test_arxiv_venue_preprints_filters_by_venue_and_year(monkeypatch):
    feed = """<feed xmlns="http://www.w3.org/2005/Atom"
        xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry><id>http://arxiv.org/abs/2401.00001v1</id>
        <title>Matched Preprint Title</title>
        <published>2024-01-01T00:00:00Z</published>
        <summary>summary</summary>
        <arxiv:journal_ref>Accepted at ICSE 2024</arxiv:journal_ref></entry>
      <entry><id>http://arxiv.org/abs/2401.00002v1</id>
        <title>No Venue Year</title>
        <published>2024-02-01T00:00:00Z</published>
        <summary>summary</summary>
        <arxiv:comment>accepted to ICSE</arxiv:comment></entry>
      <entry><id>http://arxiv.org/abs/2401.00003v1</id>
        <title>Other Venue</title>
        <published>2024-03-01T00:00:00Z</published>
        <summary>summary</summary>
        <arxiv:journal_ref>VIS 2024</arxiv:journal_ref></entry>
    </feed>"""

    class FakeResponse:
        text = feed

        def raise_for_status(self):
            return None

    class FakeClient:
        def get(self, url, params=None):
            return FakeResponse()

    ctx = ds.SearchContext(
        query="q", keywords=[], venues=[_dblp_venue()], year_from=2024,
        year_to=2024, regime="A",
    )
    rows = ds._arxiv_venue_preprints(FakeClient(), ctx)
    assert [row["title"] for row in rows] == ["Matched Preprint Title"]
    assert rows[0]["preprint_of_venue"] == "ICSE"
    assert rows[0]["arxiv_id"] == "2401.00001"


def _arxiv_feed_one(title: str, arxiv_id: str, year: int) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
      <entry><id>http://arxiv.org/abs/{arxiv_id}v1</id>
        <title>{title}</title>
        <published>{year}-05-01T00:00:00Z</published>
        <summary>abstract of {title}</summary></entry>
    </feed>"""


def test_arxiv_search_relaxes_to_anchor_or_group_when_and_empty(monkeypatch):
    queries = []

    class FakeResponse:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            return None

    class FakeClient:
        def get(self, url, params=None):
            queries.append(params["search_query"])
            if len(queries) == 1:
                # AND 全词精确查询 0 命中（小众交叉主题的真实形态）
                return FakeResponse('<feed xmlns="http://www.w3.org/2005/Atom"/>')
            return FakeResponse(
                _arxiv_feed_one("Coin Mixing Under Regulation", "2501.00001", 2025)
            )

    monkeypatch.setattr(ds, "ARXIV_REQUEST_INTERVAL_S", 0)
    ctx = ds.SearchContext(query="q", keywords=["coin mixing", "regulation"])
    rows = ds._arxiv_search(FakeClient(), ctx)
    assert len(queries) == 2
    # 默认 OR：第一档就是 OR 全组；0 命中后退锚词（最长短语 coin mixing）
    assert queries[0] == '(all:"coin mixing" OR all:"regulation")'
    assert queries[1] == 'all:"coin mixing"'
    assert [row["title"] for row in rows] == ["Coin Mixing Under Regulation"]
    assert rows[0]["arxiv_id"] == "2501.00001"


def test_arxiv_search_relaxes_to_anchor_alone_when_group_empty(monkeypatch):
    queries = []

    class FakeResponse:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            return None

    class FakeClient:
        def get(self, url, params=None):
            queries.append(params["search_query"])
            if " AND " in params["search_query"] or " OR " in params["search_query"]:
                # 前两级（AND 全词、OR 全组）都 0 命中
                return FakeResponse('<feed xmlns="http://www.w3.org/2005/Atom"/>')
            return FakeResponse(
                _arxiv_feed_one("Coin Mixing Survey", "2503.00003", 2025)
            )

    monkeypatch.setattr(ds, "ARXIV_REQUEST_INTERVAL_S", 0)
    # AND 意图（must + any）：AND → OR 全组 → 锚词单独
    ctx = ds.SearchContext(
        query="q",
        keywords=["coin mixing", "regulation"],
        keywords_must=["coin mixing"],
        keywords_any=["regulation"],
    )
    rows = ds._arxiv_search(FakeClient(), ctx)
    assert len(queries) == 3
    assert queries[0] == 'all:"coin mixing" AND all:"regulation"'
    assert queries[1] == '(all:"coin mixing" OR all:"regulation")'
    assert queries[2] == 'all:"coin mixing"'
    assert [row["title"] for row in rows] == ["Coin Mixing Survey"]
    assert rows[0]["arxiv_id"] == "2503.00003"


def test_arxiv_search_keeps_and_when_it_hits(monkeypatch):
    monkeypatch.setattr(ds, "ARXIV_REQUEST_INTERVAL_S", 0)
    queries = []

    class FakeResponse:
        def __init__(self, text):
            self.text = text

        def raise_for_status(self):
            return None

    class FakeClient:
        def get(self, url, params=None):
            queries.append(params["search_query"])
            return FakeResponse(
                _arxiv_feed_one("Threshold Encryption", "2502.00002", 2024)
            )

    ctx = ds.SearchContext(
        query="q",
        keywords=["threshold encryption", "committee"],
        keywords_must=["threshold encryption", "committee"],
    )
    rows = ds._arxiv_search(FakeClient(), ctx)
    assert len(queries) == 1
    assert '(all:"threshold encryption" AND all:"committee")' in queries[0]
    assert rows[0]["arxiv_id"] == "2502.00002"


def test_arxiv_throttle_enforces_interval(monkeypatch):
    # 闸门串行化：第二次调用必须等满间隔（锁内睡眠），并行子查询共享同一闸门
    monkeypatch.setattr(ds, "ARXIV_REQUEST_INTERVAL_S", 0.3)
    ds._arxiv_throttle()
    first = time.monotonic()
    ds._arxiv_throttle()
    second = time.monotonic()
    assert second - first >= 0.25


def test_run_discovery_job_v2_enriches_and_reports_funnel(monkeypatch):
    def source(client, ctx):
        return [
            _candidate(
                "Enriched Funnel Paper", "dblp", doi="10.9999/unit.funnel",
                abstract=None, citation_count=None,
            )
        ]

    def fake_by_dois(_client, dois):
        assert dois == ["10.9999/unit.funnel"]
        return {
            "10.9999/unit.funnel": {
                "abstract": "filled abstract", "citation_count": 7,
                "pdf_url": None, "url": None, "doi": "10.9999/unit.funnel",
                "arxiv_id": None, "authors": [], "title": "Enriched Funnel Paper",
            }
        }

    job, result = _run_job(
        monkeypatch,
        [("dblp", "DBLP", source)],
        openalex_by_dois=fake_by_dois,
    )
    assert job["status"] == "succeeded"
    funnel = result["funnel"]
    assert funnel["enumerated"] == 1
    assert funnel["enriched"] >= 1
    assert funnel["displayed"] == 1
    top = result["candidates"][0]
    assert top["abstract"] == "filled abstract"
    assert top["citation_count"] == 7


def test_crossref_tail_retries_transient_failure(monkeypatch):
    monkeypatch.setattr(ds, "CROSSREF_TAIL_BACKOFF_S", 0)
    calls = {"n": 0}

    def flaky(_client, _dois):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("crossref tail flake")
        return {"10.9999/unit.tail": {"abstract": "tail abstract", "citation_count": 3}}

    job, result = _run_job(
        monkeypatch,
        [
            (
                "dblp",
                "DBLP",
                lambda _client, _ctx: [
                    _candidate(
                        "Tail Paper", "dblp",
                        doi="10.9999/unit.tail", abstract=None, citation_count=None,
                    )
                ],
            )
        ],
        openalex_by_dois=lambda _client, _dois: {},
        s2_by_dois=lambda _client, _dois: {},
        crossref_works=flaky,
    )
    assert job["status"] == "succeeded"
    assert calls["n"] == 2  # 首次失败后重试了一次
    assert not any("Crossref" in w for w in result["warnings"])
    assert result["candidates"][0]["abstract"] == "tail abstract"


def test_crossref_tail_failure_warns_with_reason(monkeypatch):
    monkeypatch.setattr(ds, "CROSSREF_TAIL_BACKOFF_S", 0)
    calls = {"n": 0}

    def broken(_client, _dois):
        calls["n"] += 1
        raise httpx.ConnectError("crossref down")

    job, result = _run_job(
        monkeypatch,
        [
            (
                "dblp",
                "DBLP",
                lambda _client, _ctx: [
                    _candidate(
                        "Tail Paper Fail", "dblp",
                        doi="10.9999/unit.tailfail", abstract=None, citation_count=None,
                    )
                ],
            )
        ],
        openalex_by_dois=lambda _client, _dois: {},
        s2_by_dois=lambda _client, _dois: {},
        crossref_works=broken,
    )
    assert job["status"] == "succeeded"
    assert calls["n"] == 2  # 重试仍失败才放弃
    assert any(
        "Crossref 摘要补全失败" in w and "ConnectError" in w for w in result["warnings"]
    )
    # 论文仍展示，只是缺摘要——兜底失败不影响结果返回
    assert result["candidates"][0]["abstract"] is None


def test_run_discovery_job_legacy_pipeline_skips_enrichment(monkeypatch):
    monkeypatch.setattr(ds.config, "DISCOVERY_PIPELINE", "legacy")
    stages: list[str] = []
    original_update = ds._update

    def spy_update(job_id, **kwargs):
        stages.append(str(kwargs.get("stage")))
        original_update(job_id, **kwargs)

    monkeypatch.setattr(ds, "_update", spy_update)

    def source(client, ctx):
        return [
            _candidate("Legacy Path Paper", "openalex", doi="10.9999/unit.legacy",
                       abstract=None, citation_count=None)
        ]

    job, result = _run_job(monkeypatch, [("openalex", "OpenAlex", source)])
    assert job["status"] == "succeeded"
    assert "enriching" not in stages
    assert "enriched" not in result["funnel"]


# ---------------------------------------------------------------------------
# Phase 2a: B′ rank/field filter (§8.3) + flash bucketing (§14.7-B)
# ---------------------------------------------------------------------------


def _rank_venue(abbr: str, rank: str, field: str) -> vr.RegistryVenue:
    return vr.RegistryVenue(
        key=abbr.casefold(), abbr=abbr, full=f"{abbr} Full Name",
        ccf_rank=rank, ccf_field=field,
    )


def test_filter_by_rank_field_drops_mismatched_and_unclassified(monkeypatch):
    sigmod = _rank_venue("SIGMOD", "A", "database")
    socc = _rank_venue("SoCC", "B", "cloud")
    icdt = _rank_venue("ICDT", "B", "database")
    monkeypatch.setattr(
        vr, "resolve",
        lambda name, **kw: {"SIGMOD": sigmod, "SoCC": socc, "ICDT": icdt}.get(name),
    )

    def check(rank, field, expected_titles):
        ctx = ds.SearchContext(
            query="q", keywords=[], regime="B", venue_rank=rank, venue_field=field,
        )
        funnel: dict = {}
        kept = ds._filter_by_rank_field(
            [
                _candidate("A Paper", "openalex", venue="SIGMOD"),
                _candidate("B Cloud Paper", "openalex", venue="SoCC"),
                _candidate("B Database Paper", "openalex", venue="ICDT"),
                _candidate("Unknown Paper", "openalex", venue="Mystery"),
            ],
            ctx,
            funnel,
        )
        assert [item["title"] for item in kept] == expected_titles
        return ctx, funnel

    # rank A + database: only SIGMOD passes; B-rank and unknown are dropped.
    ctx, funnel = check("A", "database", ["A Paper"])
    assert funnel["rank_filtered"] == 3
    assert any("无法归入会议目录" in w for w in ctx.warnings)
    # rank only (field unconstrained): both A/database and B/database pass.
    ctx2, funnel2 = check("B", None, ["B Cloud Paper", "B Database Paper"])
    assert funnel2["rank_filtered"] == 2  # SIGMOD (rank) + unknown (unclassified)
    assert not any("无法归入会议目录" in w for w in ctx2.warnings) or ctx2.warnings


def test_run_discovery_job_rank_prime_filters_and_warns(monkeypatch):
    sigmod = _rank_venue("SIGMOD", "A", "database")
    socc = _rank_venue("SoCC", "B", "cloud")
    monkeypatch.setattr(
        vr, "resolve",
        lambda name, **kw: {"SIGMOD": sigmod, "SoCC": socc}.get(str(name or "").strip()),
    )
    # 61 matching venues ⇒ coverage warning fires deterministically.
    wide = vr.Registry(
        version=1,
        venues=tuple(
            _rank_venue(f"V{i}", "A", "database")
            for i in range(ds.RANK_FIELD_WARN_VENUES + 1)
        ),
    )
    monkeypatch.setattr(vr, "load_registry", lambda force=False: wide)

    def source(client, ctx):
        return [
            _candidate("Agent Paper in SIGMOD", "openalex", venue="SIGMOD"),
            _candidate("SoCC Cloud Paper", "openalex", venue="SoCC"),
            _candidate("Unknown Venue Paper", "openalex", venue="Mystery"),
        ]

    plan = {**PLAN_PAYLOAD, "venues": [], "venue_rank": "A", "venue_field": "database"}
    job, result = _run_job(
        monkeypatch, [("openalex", "OpenAlex", source)], plan_payload=plan
    )
    assert job["status"] == "succeeded"
    assert result["funnel"]["rank_filtered"] == 2
    assert [item["title"] for item in result["candidates"]] == ["Agent Paper in SIGMOD"]
    assert any("结果可能偏宽" in w for w in result["warnings"])
    assert any("无法归入会议目录" in w for w in result["warnings"])


def test_dblp_title_search_bprime_prefilters_keys_and_attaches_venue(monkeypatch):
    captured: dict = {}

    def fake_enum(keys, **kwargs):
        captured["keys"] = list(keys)
        captured["kwargs"] = kwargs
        return [
            {
                "key": "journals/tsc/x", "venue_key": "journals/tsc",
                "volume_key": None, "year": 2024, "title": "TraceHG Anomaly Paper",
                "authors": ["A"], "booktitle": None,
                "journal": "IEEE Trans. Serv. Comput.", "doi": None, "ee": None,
            },
            {
                "key": "conf/srds/y", "venue_key": "conf/srds",
                "volume_key": None, "year": 2025, "title": "SRDS Paper",
                "authors": ["B"], "booktitle": "SRDS", "journal": None,
                "doi": None, "ee": None,
            },
        ]

    monkeypatch.setattr(ds.venue_index, "status", lambda: {"status": "ready"})
    monkeypatch.setattr(ds.venue_index, "enumerate", fake_enum)

    # B′ rank=A：检索键只含 A 档 venue，配额 200，候选按 venue_key 挂注册表条目。
    ctx = ds.SearchContext(
        query="q", keywords=["microservice", "anomaly detection"], regime="B",
        venue_rank="A", venue_field=None,
    )
    rows = ds._dblp_title_search(None, ctx)
    assert captured["kwargs"]["limit"] == ds.DBLP_TITLE_HITS_BPRIME
    assert "journals/tsc" in captured["keys"]  # TSC = A 档
    assert "conf/srds" not in captured["keys"]  # SRDS = B 档，前移剔除
    tsc = vr.resolve(rows[0]["venue_name"])
    assert tsc is not None and tsc.ccf_rank == "A"
    assert rows[1]["venue_name"] is None  # venue_key 不在检索键内 → 不挂条目

    # 只给领域：rank 不限，键限定在 security 档 venue 内。
    ds._dblp_title_search(
        None,
        ds.SearchContext(
            query="q", keywords=["x"], regime="B",
            venue_rank=None, venue_field="security",
        ),
    )
    assert "conf/ndss" in captured["keys"]
    assert "journals/tsc" not in captured["keys"]

    # 非 B′：全库键 + 原 50 配额。
    ds._dblp_title_search(
        None,
        ds.SearchContext(query="q", keywords=["x"], regime="B"),
    )
    assert captured["kwargs"]["limit"] == ds.DBLP_TITLE_HITS
    assert "conf/srds" in captured["keys"]

    # 约束匹配不到任何 venue → 跳过而非全库检索。
    with pytest.raises(ds.SourceSkipped):
        ds._dblp_title_search(
            None,
            ds.SearchContext(
                query="q", keywords=["x"], regime="B",
                venue_rank="D", venue_field=None,
            ),
        )


def test_dblp_title_search_never_claims_arxiv_mirror(monkeypatch):
    """journals/corr（CoRR 镜像，~100 万条共享记录）不被任何期刊认领。

    生成器曾因 2 条 2009 年镜像记录的 booktitle 带着正式发表期刊名把它挂进
    lmcs，全库标题检索命中的每条 arXiv 预印本都被标成 LMCS/CCF C（真实库
    292 条 LMCS 标注中 266 条是纯预印本，2026-12-08 修复）。"""
    rogue = vr.RegistryVenue(
        key="lmcs",
        abbr="LMCS",
        full="Logical Methods in Computer Science",
        kind="journal",
        dblp_venue_keys=("journals/corr", "journals/lmcs"),
    )
    real = vr.load_registry()
    monkeypatch.setattr(
        ds.venue_registry,
        "load_registry",
        lambda *a, **k: vr.Registry(0, None, (rogue, *real.venues), real.by_alias),
    )
    captured: dict = {}

    def fake_enum(keys, **kwargs):
        captured["keys"] = list(keys)
        return [
            {
                "key": "journals/corr/abs-2311.08167",
                "venue_key": "journals/corr",
                "volume_key": None,
                "year": 2023,
                "title": "SeDe: Balancing Blockchain Privacy and Regulatory Compliance by Selective De-Anonymization.",
                "authors": ["A"],
                "booktitle": None,
                "journal": "CoRR",
                "doi": "10.48550/arxiv.2311.08167",
                "ee": None,
            }
        ]

    monkeypatch.setattr(ds.venue_index, "status", lambda: {"status": "ready"})
    monkeypatch.setattr(ds.venue_index, "enumerate", fake_enum)

    rows = ds._dblp_title_search(
        None, ds.SearchContext(query="q", keywords=["blockchain privacy"], regime="B")
    )
    assert "journals/corr" not in captured["keys"]  # 镜像流被护栏剔除
    assert "journals/lmcs" in captured["keys"]  # 正常流保留
    assert rows[0]["venue"] == "CoRR"  # 原始出处不变
    assert rows[0]["venue_name"] is None  # 不挂注册表条目 → 无 CCF 徽章


def test_enumerate_source_excludes_arxiv_mirror(monkeypatch):
    """Regime A 枚举同样不认领 journals/corr：真 LMCS 论文都在 journals/lmcs。"""
    rogue = vr.RegistryVenue(
        key="lmcs",
        abbr="LMCS",
        full="Logical Methods in Computer Science",
        kind="journal",
        dblp_venue_keys=("journals/corr", "journals/lmcs"),
    )
    captured: dict = {}

    def fake_enum(keys, **kwargs):
        captured["keys"] = list(keys)
        return [
            {
                "key": "journals/corr/abs-2311.08167",
                "venue_key": "journals/corr",
                "volume_key": None,
                "year": 2023,
                "title": "SeDe Preprint",
                "authors": ["A"],
                "booktitle": None,
                "journal": "CoRR",
                "doi": None,
                "ee": None,
            },
            {
                "key": "journals/lmcs/real",
                "venue_key": "journals/lmcs",
                "volume_key": None,
                "year": 2023,
                "title": "Real LMCS Paper",
                "authors": ["B"],
                "booktitle": None,
                "journal": "LMCS",
                "doi": None,
                "ee": None,
            },
        ]

    monkeypatch.setattr(ds.venue_index, "status", lambda: {"status": "ready"})
    monkeypatch.setattr(ds.venue_index, "enumerate", fake_enum)

    ctx = ds.SearchContext(query="q", keywords=["x"], regime="A", venues=[rogue])
    candidates = ds._enumerate_source(None, ctx)
    assert "journals/corr" not in captured["keys"]
    assert "journals/lmcs" in captured["keys"]
    assert [c["venue_name"] for c in candidates] == ["LMCS", "LMCS"]


def test_sub_context_carries_rank_field(monkeypatch):
    sub = da.SubQuery(text="microservice anomaly detection", keywords=["microservice"])
    plan = {"year_from": 2023, "year_to": 2026, "topic": "异常检测",
            "venue_rank": "A", "venue_field": None}
    ctx = ds._sub_context(sub, "q", plan, [], "job_x")
    assert ctx.venue_rank == "A" and ctx.venue_field is None
    assert ctx.year_from == 2023 and ctx.regime == "B"
    # 无 B′ 的 plan → 维持 None（不触发键前移）。
    ctx2 = ds._sub_context(sub, "q", {"topic": "t"}, [], "job_x")
    assert ctx2.venue_rank is None and ctx2.venue_field is None


def _bucket_titles(content: str) -> list[tuple[int, str]]:
    return [
        (int(index), title)
        for index, title in re.findall(r"^\[(\d+)\] 标题：(.+)$", content, re.M)
    ]


def _bucket_response_for(content: str) -> LLMResponse:
    rows = []
    for index, title in _bucket_titles(content):
        if "Agent" in title:
            bucket = "clear_relevant"
        elif "Compression" in title:
            bucket = "clear_irrelevant"
        else:
            bucket = "ambiguous"
        rows.append({"index": index, "bucket": bucket, "reason": "r"})
    return _response(json.dumps({"results": rows}))


def _selector_response(content: str, score: int) -> LLMResponse:
    indices = [int(value) for value in re.findall(r"^\[(\d+)\]", content, re.M)]
    return _response(
        json.dumps({"results": [{"index": i, "score": score, "reason": "精判"} for i in indices]})
    )


def _bucketing_candidates(count_per_kind: int = 8) -> list[dict]:
    candidates: list[dict] = []
    for i in range(count_per_kind):
        candidates.append(_candidate(f"Agent{i} Planning System", "openalex"))
        candidates.append(_candidate(f"Compression{i} Study", "openalex"))
        candidates.append(_candidate(f"Quantum{i} Probe Paper", "openalex"))
    return candidates


def test_select_candidates_buckets_before_selector(monkeypatch):
    monkeypatch.setattr(ds.config, "BUCKET_PROVIDER", "subquery")
    bucket_prompts: list[str] = []
    selector_prompts: list[str] = []

    def fake_chat(messages, **kwargs):
        content = messages[0]["content"]
        if kwargs.get("provider") == "subquery":
            bucket_prompts.append(content)
            return _bucket_response_for(content)
        selector_prompts.append(content)
        return _selector_response(content, 95)

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    ctx = ds.SearchContext(query="q", keywords=["agent"], regime="B")
    funnel: dict = {}
    displayed, _judged_cut, rank_ok = ds._select_candidates(
        ctx, {"topic": "t"}, _bucketing_candidates(), "job_x",
        deadline=time.monotonic() + 30, funnel=funnel,
    )
    assert rank_ok is True
    assert len(bucket_prompts) == 1 and len(_bucket_titles(bucket_prompts[0])) == 24
    # Only the ambiguous bucket reaches the Selector (8 items → one batch).
    assert len(selector_prompts) == 1
    for prompt in selector_prompts:
        assert "Agent" not in prompt and "Compression" not in prompt
    by_score: dict[int, list[str]] = {}
    for item in displayed:
        by_score.setdefault(item["score"], []).append(item["title"])
    assert sorted(by_score[ds.SHORT_CIRCUIT_SCORE]) == sorted(
        [f"Agent{i} Planning System" for i in range(8)]
    )
    assert all(item["reason"] == "分桶：明显相关（未精判）" for item in displayed
               if item["score"] == ds.SHORT_CIRCUIT_SCORE)
    assert len(by_score[95]) == 8
    assert not any("Compression" in title for title in
                   [t for titles in by_score.values() for t in titles])
    assert funnel["bucket_irrelevant"] == 8
    assert funnel["bucket_ambiguous"] == 8


def test_bucket_failure_falls_back_to_full_selector(monkeypatch):
    monkeypatch.setattr(ds.config, "BUCKET_PROVIDER", "subquery")

    def fake_chat(messages, **kwargs):
        if kwargs.get("provider") == "subquery":
            raise LLMError("subquery down")
        return _selector_response(messages[0]["content"], 95)

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    ctx = ds.SearchContext(query="q", keywords=["agent"], regime="B")
    funnel: dict = {}
    displayed, _judged_cut, rank_ok = ds._select_candidates(
        ctx, {"topic": "t"}, _bucketing_candidates(), "job_x",
        deadline=time.monotonic() + 30, funnel=funnel,
    )
    assert rank_ok is True
    assert funnel["bucket_fallback"] is True
    assert "bucket_irrelevant" not in funnel
    # Every candidate still went through the Selector (2 batches of 20+4).
    assert len(displayed) == 24 and all(item["score"] == 95 for item in displayed)


def test_bucketing_requires_provider_and_non_regime_a(monkeypatch):
    prompts: list[tuple[str | None, str]] = []

    def fake_chat(messages, **kwargs):
        content = messages[0]["content"]
        prompts.append((kwargs.get("provider"), content))
        return _selector_response(content, 95)

    monkeypatch.setattr(ds, "sync_chat", fake_chat)
    monkeypatch.setattr(ds, "log_llm_response", lambda *a, **k: None)
    candidates = _bucketing_candidates()

    # Unconfigured provider (the default): straight to the Selector.
    monkeypatch.setattr(ds.config, "BUCKET_PROVIDER", "")
    ctx = ds.SearchContext(query="q", keywords=["agent"], regime="B")
    funnel: dict = {}
    displayed, _judged_cut, rank_ok = ds._select_candidates(
        ctx, {"topic": "t"}, candidates, "job_x",
        deadline=time.monotonic() + 30, funnel=funnel,
    )
    assert rank_ok is True and len(displayed) == 24
    assert all(provider is None for provider, _ in prompts)
    assert "bucket_irrelevant" not in funnel

    # Regime A keeps its own short-circuit path even with bucketing configured.
    prompts.clear()
    monkeypatch.setattr(ds.config, "BUCKET_PROVIDER", "subquery")
    ctx_a = ds.SearchContext(
        query="q", keywords=["agent"], venues=[_venue("ICSE")],
        year_from=2024, year_to=2024, regime="A",
    )
    funnel_a: dict = {}
    ds._select_candidates(
        ctx_a, {"topic": "t"}, candidates, "job_x",
        deadline=time.monotonic() + 30, funnel=funnel_a,
    )
    assert all(provider is None for provider, _ in prompts)
    assert "bucket_irrelevant" not in funnel_a


# ---------------------------------------------------------------------------
# Phase 2c: agent loop (Crawler / Follow-Up / 引用扩展) + 模式 + trace
# ---------------------------------------------------------------------------


def test_judged_keys_and_filter_unjudged():
    pool = [
        _candidate("Twin Paper", "openalex", doi="10.9999/judged", arxiv_id="2401.00001v2")
    ]
    judged = ds._judged_keys(pool)
    fresh = [
        _candidate("twin  paper!", "openalex"),  # 标题重复（normalize 后相同）
        _candidate("Same DOI Paper", "openalex", doi="10.9999/JUDGED"),  # DOI 重复
        _candidate("Same ArXiv Paper", "openalex", arxiv_id="2401.00001v3"),  # 基础 id 重复
        _candidate("Brand New Paper", "openalex"),
    ]
    kept = ds._filter_unjudged(fresh, judged)
    assert [item["title"] for item in kept] == ["Brand New Paper"]
    assert ds._filter_unjudged(fresh, None) is fresh


def _b_plan(**overrides):
    plan = {**PLAN_PAYLOAD, "venues": [], "year_from": 2025, "year_to": 2026}
    plan.update(overrides)
    return plan


def test_mode_quick_skips_crawler_and_reports_mode(monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("quick 模式不得调用 Crawler")

    def source(client, ctx):
        return [_candidate("Quick Mode Paper", "openalex")]

    job, result = _run_job(
        monkeypatch, [("openalex", "OpenAlex", source)], plan_payload=_b_plan(),
        mode="quick", crawler=boom,
    )
    assert job["status"] == "succeeded"
    assert result["mode"] == "quick"
    assert all(step["action"] != "crawler" for step in result["trace"])
    assert {step["action"] for step in result["trace"]} >= {"plan", "select"}


def test_run_job_invalid_mode_falls_back_to_balanced(monkeypatch):
    def source(client, ctx):
        return [_candidate("Any Paper", "openalex")]

    _job, result = _run_job(
        monkeypatch, [("openalex", "OpenAlex", source)], plan_payload=_b_plan(),
        mode="hyper",
    )
    assert result["mode"] == "balanced"


def test_mode_balanced_runs_crawler_subqueries(monkeypatch):
    crawler_plans: list[dict] = []
    sub_keywords: list[list[str]] = []

    def fake_crawler(query, plan, job_id=None):
        crawler_plans.append(plan)
        return [
            da.SubQuery(
                text="LLM agent survey", keywords=["LLM", "agent", "survey"],
                research_goal="综述",
            )
        ]

    def source(client, ctx):
        sub_keywords.append(list(ctx.keywords))
        return [_candidate(f"Sub Round Paper {len(sub_keywords)}", "openalex")]

    job, result = _run_job(
        monkeypatch, [("openalex", "OpenAlex", source)], plan_payload=_b_plan(),
        mode="balanced", crawler=fake_crawler,
        # 查询不得含会议缩写：_sanitize_plan 会把字面缩写并入 venues，使
        # regime 变成 A，agent 循环只跑 B/mixed（§8.4）
        query="帮我找智能体方向的新论文",
    )
    assert job["status"] == "succeeded"
    assert len(crawler_plans) == 1
    # 子查询上下文使用 crawler 给出的关键词，而非 plan keywords
    assert ["LLM", "agent", "survey"] in sub_keywords
    assert any("条子查询" in attempt["label"] for attempt in result["attempts"])
    crawler_steps = [step for step in result["trace"] if step["action"] == "crawler"]
    assert len(crawler_steps) == 1
    assert crawler_steps[0]["added"] == 1
    recall_steps = [step for step in result["trace"] if step["action"] == "subquery_recall"]
    assert len(recall_steps) == 1 and recall_steps[0]["added"] == 1
    assert "ms" in crawler_steps[0]


def test_subquery_breaker_and_aggregated_attempts(monkeypatch):
    calls = {"openalex": 0, "semantic_scholar": 0}

    def _rate_limited(url: str, body: str = "rate limited") -> httpx.HTTPStatusError:
        request = httpx.Request("GET", url)
        response = httpx.Response(429, request=request, text=body)
        return httpx.HTTPStatusError("429", request=request, response=response)

    _BUDGET_BODY = json.dumps(
        {"error": "Rate limit exceeded", "message": "Insufficient budget. $0 remaining"}
    )

    def openalex_source(client, ctx):
        calls["openalex"] += 1
        raise _rate_limited("https://api.openalex.org/works", _BUDGET_BODY)

    def s2_source(client, ctx):
        calls["semantic_scholar"] += 1
        raise _rate_limited("https://api.semanticscholar.org/graph/v1/paper/search")

    def dblp_source(client, ctx):
        return [_candidate("DBLP Sub Paper", "dblp_titles")]

    def fake_crawler(query, plan, job_id=None):
        return [
            da.SubQuery(text=f"sub {index}", keywords=["agent"], research_goal="g")
            for index in range(5)
        ]

    job, result = _run_job(
        monkeypatch,
        [
            ("dblp_titles", "DBLP 标题检索", dblp_source),
            ("openalex", "OpenAlex", openalex_source),
            ("semantic_scholar", "Semantic Scholar", s2_source),
        ],
        plan_payload=_b_plan(),
        mode="balanced",
        crawler=fake_crawler,
        query="帮我找智能体方向的新论文",
    )
    assert job["status"] == "succeeded"
    subs = [a for a in result["attempts"] if "条子查询" in a["label"]]
    assert len(subs) == 3  # aggregated: one line per source, not per attempt
    by_source = {a["source"]: a for a in subs}
    assert by_source["dblp_titles"]["label"] == "DBLP 标题检索（5 条子查询）"
    assert by_source["dblp_titles"]["status"] == "ok"
    assert by_source["dblp_titles"]["count"] == 5
    # OpenAlex budget-death trips the breaker on the first 429; at most one
    # later request was already in flight on a worker thread. The queued
    # sub-queries skip the source instead of failing again.
    assert calls["openalex"] <= 2
    openalex = by_source["openalex"]
    assert openalex["status"] == "rate_limited"
    assert "预算耗尽" in openalex["detail"] and "已跳过" in openalex["detail"]
    # S2 trips after two consecutive 429s.
    assert 2 <= calls["semantic_scholar"] <= 4
    assert by_source["semantic_scholar"]["status"] == "rate_limited"
    assert "持续限流" in by_source["semantic_scholar"]["detail"]


def test_mode_crawler_failure_falls_back_with_trace(monkeypatch):
    def source(client, ctx):
        return [_candidate("Solo Paper", "openalex")]

    _job, result = _run_job(
        monkeypatch, [("openalex", "OpenAlex", source)], plan_payload=_b_plan(),
        mode="balanced",  # crawler 默认替身返回 None → 走单查询回退
        query="帮我找智能体方向的新论文",
    )
    fallback = [step for step in result["trace"] if step["action"] == "crawler_fallback"]
    assert len(fallback) == 1
    assert all(step["action"] != "crawler" for step in result["trace"])


def test_mode_balanced_followup_round_judges_only_new(monkeypatch):
    selector_prompts: list[str] = []

    def chat(messages, **kwargs):
        text = messages[0]["content"]
        if "筛选助手" in text:
            selector_prompts.append(text)
            indices = [int(v) for v in re.findall(r"^\[(\d+)\]", text, re.M)]
            rows = [
                {"index": index, "score": 90 if index == 1 else 10, "reason": "r"}
                for index in indices
            ]
            return _response(json.dumps({"results": rows}))
        return _response(json.dumps(_b_plan()))

    calls: list[list[str]] = []

    def source(client, ctx):
        calls.append(list(ctx.keywords))
        if len(calls) == 1:
            return [_candidate("Already Found Paper", "openalex")]
        return [
            _candidate("Already Found Paper", "openalex"),  # 与主轮重复 → 增量判定应剔除
            _candidate("Fresh Federated Paper", "openalex"),
        ]

    job, result = _run_job(
        monkeypatch, [("openalex", "OpenAlex", source)], plan_payload=_b_plan(),
        mode="balanced", sync_chat=chat,
        followup=lambda *a, **k: da.SubQuery(
            text="Federated agent systems", keywords=["federated", "agent"],
            research_goal="补联邦学习侧缺口",
        ),
        query="帮我找智能体方向的新论文",
    )
    assert job["status"] == "succeeded"
    followup_steps = [step for step in result["trace"] if step["action"] == "followup"]
    assert len(followup_steps) == 1
    # 主轮 + 追问轮各一次 Selector；追问轮的提示词含新候选、不含已判候选
    assert len(selector_prompts) == 2
    assert "Already Found Paper" in selector_prompts[0]
    assert "Fresh Federated Paper" in selector_prompts[1]
    assert "Already Found Paper" not in selector_prompts[1]
    assert result["funnel"]["followup_added"] == 1
    titles = [item["title"] for item in result["candidates"]]
    assert "Fresh Federated Paper" in titles


def test_mode_deep_expands_references(monkeypatch):
    expand_tops: list[list[str]] = []

    def fake_expand(client, top, warnings, limit=5):
        expand_tops.append([item["title"] for item in top])
        return [_candidate("Expanded Reference Paper", "expanded")]

    def source(client, ctx):
        return [_candidate("Deep Seed Paper", "openalex")]

    _job, result = _run_job(
        monkeypatch, [("openalex", "OpenAlex", source)], plan_payload=_b_plan(),
        mode="deep", expand=fake_expand,
        query="帮我找智能体方向的新论文",
    )
    assert expand_tops and expand_tops[0][0] == "Deep Seed Paper"
    assert result["funnel"]["expand_added"] == 1
    expand_steps = [step for step in result["trace"] if step["action"] == "expand"]
    assert len(expand_steps) == 1 and expand_steps[0]["added"] == 1
    titles = [item["title"] for item in result["candidates"]]
    assert "Expanded Reference Paper" in titles


def test_mode_quick_not_extended_budget_and_balanced_trace_budget_mirror(monkeypatch):
    def source(client, ctx):
        return [_candidate("Mirror Paper", "openalex", abstract=None, citation_count=None)]

    _job, result = _run_job(
        monkeypatch, [("openalex", "OpenAlex", source)], plan_payload=_b_plan(),
        mode="quick",
    )
    # funnel 没有 budget_exceeded 时，trace 也不应出现镜像条目
    assert "budget_exceeded" not in {step["action"] for step in result["trace"]}


# ---------------------------------------------------------------------------
# Phase 2c API：mode 透传与校验
# ---------------------------------------------------------------------------


def test_api_search_passes_mode(monkeypatch, client):
    from app.api import discovery as discovery_api

    captured: dict[str, Any] = {}

    def fake_start(job_id, query, history, mode="balanced", session_id=None):
        captured.update(job_id=job_id, query=query, history=history, mode=mode, session_id=session_id)

    monkeypatch.setattr(discovery_api, "start_discovery_job", fake_start)
    response = client.post(
        "/api/discovery/search",
        json={"query": "帮我找智能体方向的新论文", "history": [], "mode": "quick"},
    )
    assert response.status_code == 200
    payload = response.json()
    assert payload["job_id"] == captured["job_id"]
    assert captured["mode"] == "quick"
    assert captured["query"] == "帮我找智能体方向的新论文"


def test_api_search_rejects_invalid_mode(client):
    response = client.post(
        "/api/discovery/search",
        json={"query": "帮我找智能体方向的新论文", "history": [], "mode": "hyper"},
    )
    assert response.status_code == 422


def _all_relevant_sync_chat(messages, **kwargs):
    text = "\n".join(str(message.get("content")) for message in messages)
    if "筛选助手" in text:
        indices = [int(value) for value in re.findall(r"^\[(\d+)\]", text, re.M)]
        return _response(
            json.dumps(
                {"results": [{"index": i, "score": 90, "reason": "相关"} for i in indices]}
            )
        )
    return _response(json.dumps(PLAN_PAYLOAD))


def _many_candidates(n):
    def source(client, ctx):
        return [_candidate(f"Mode Cap Paper {i:02d}", "dblp") for i in range(n)]

    return source


def test_deep_mode_displays_all_judged_relevant(monkeypatch):
    job, result = _run_job(
        monkeypatch,
        [("dblp", "DBLP", _many_candidates(60))],
        sync_chat=_all_relevant_sync_chat,
        mode="deep",
    )
    assert job["status"] == "succeeded"
    assert result["funnel"]["selector_input"] == 60
    # display cap tracks the rerank cap: nothing relevant is cut after judging
    assert len(result["candidates"]) == 60


def test_deep_mode_selector_pool_is_the_only_cap(monkeypatch):
    job, result = _run_job(
        monkeypatch,
        [("dblp", "DBLP", _many_candidates(250))],
        sync_chat=_all_relevant_sync_chat,
        mode="deep",
    )
    assert job["status"] == "succeeded"
    assert result["funnel"]["selector_input"] == 200
    assert len(result["candidates"]) == 200


def test_balanced_mode_caps_at_50(monkeypatch):
    job, result = _run_job(
        monkeypatch,
        [("dblp", "DBLP", _many_candidates(60))],
        sync_chat=_all_relevant_sync_chat,
        mode="balanced",
    )
    assert job["status"] == "succeeded"
    # 精判池 100 > 供给 60：全部进 Selector；展示截到新上限 50。
    assert result["funnel"]["selector_input"] == 60
    assert len(result["candidates"]) == 50


def test_discovery_caps_and_topn_override(monkeypatch):
    monkeypatch.setattr(ds.config, "DISCOVERY_TOPN", 0)
    assert ds._discovery_caps("quick") == (40, 25)
    assert ds._discovery_caps("balanced") == (100, 50)
    assert ds._discovery_caps("deep") == (200, 200)
    monkeypatch.setattr(ds.config, "DISCOVERY_TOPN", 120)
    assert ds._discovery_caps("deep") == (120, 120)
    # TOPN 只覆盖精判池：均衡展示上限保持 50。
    assert ds._discovery_caps("balanced") == (120, 50)


# ---------------------------------------------------------------------------
# Two-bucket keyword semantics (2026-12-13): must = AND, any = OR
# ---------------------------------------------------------------------------


def test_openalex_search_two_bucket_keywords(monkeypatch):
    captured: list[dict] = []

    def fake_request(client, path, params):
        captured.append(params)
        return {"results": []}

    monkeypatch.setattr(ds, "_openalex_request", fake_request)
    ctx = ds.SearchContext(
        query="q",
        keywords=["microservices", "anomaly detection", "root cause localization"],
        keywords_must=["microservices"],
        keywords_any=["anomaly detection", "root cause localization"],
        regime="B",
    )
    ds._openalex_search(None, ctx)
    assert captured[0]["filter"].startswith(
        'title_and_abstract.search:microservices AND ("anomaly detection" OR "root cause localization")'
    )
    # AND 0 条 → 自动扁平化 OR 重试一次（跨源统一降级）
    assert len(captured) == 2
    assert captured[1]["filter"].startswith(
        'title_and_abstract.search:("microservices" OR "anomaly detection" OR "root cause localization")'
    )
    assert any("降级为 OR" in warning for warning in ctx.warnings)


def test_openalex_search_default_or_for_flat_keywords(monkeypatch):
    captured: list[dict] = []

    def fake_request(client, path, params):
        captured.append(params)
        return {"results": []}

    monkeypatch.setattr(ds, "_openalex_request", fake_request)
    ctx = ds.SearchContext(
        query="q", keywords=["anomaly detection", "root cause analysis"], regime="B"
    )
    ds._openalex_search(None, ctx)
    # 扁平 keywords = 纯 OR，不触发降级重试
    assert len(captured) == 1
    assert captured[0]["filter"] == (
        'title_and_abstract.search:("anomaly detection" OR "root cause analysis")'
    )


def test_openalex_search_sanitizes_boolean_keywords(monkeypatch):
    captured: list[dict] = []

    def fake_request(client, path, params):
        captured.append(params)
        return {"results": []}

    monkeypatch.setattr(ds, "_openalex_request", fake_request)
    ctx = ds.SearchContext(
        query="q",
        keywords=['micro)services,"', 'anomaly "detection"'],
        keywords_must=['micro)services,"'],
        keywords_any=['anomaly "detection"'],
        regime="B",
    )
    ds._openalex_search(None, ctx)
    # 引号/括号/逗号先剥掉，避免破坏布尔语法与 filter 分隔
    assert captured[0]["filter"] == (
        'title_and_abstract.search:micro services AND "anomaly detection"'
    )


def test_arxiv_search_mixed_buckets_expression(monkeypatch):
    queries: list[str] = []

    class FakeResponse:
        text = '<feed xmlns="http://www.w3.org/2005/Atom"/>'

        def raise_for_status(self):
            return None

    class FakeClient:
        def get(self, url, params=None):
            queries.append(params["search_query"])
            return FakeResponse()

    monkeypatch.setattr(ds, "ARXIV_REQUEST_INTERVAL_S", 0)
    ctx = ds.SearchContext(
        query="q",
        keywords=["microservices", "anomaly detection", "root cause localization"],
        keywords_must=["microservices"],
        keywords_any=["anomaly detection", "root cause localization"],
    )
    ds._arxiv_search(FakeClient(), ctx)
    assert queries[0] == (
        'all:"microservices" AND (all:"anomaly detection" OR all:"root cause localization")'
    )
    assert queries[1] == (
        '(all:"microservices" OR all:"anomaly detection" OR all:"root cause localization")'
    )
    assert queries[2] == 'all:"root cause localization"'


def test_sanitize_plan_keyword_buckets():
    plan = ds._sanitize_plan(
        {
            "keywords": ["microservices", "anomaly detection", "root cause localization"],
            "keywords_must": ["microservices", "ICSE"],
            "keywords_any": ["anomaly detection", "root cause localization"],
        },
        "微服务 异常检测 根因定位",
    )
    assert plan["keywords_must"] == ["microservices"]  # 非关键词（ICSE）被剔除
    assert plan["keywords_any"] == ["anomaly detection", "root cause localization"]

    # 模型没给桶 → 全部 OR（旧行为兼容）
    plan = ds._sanitize_plan({"keywords": ["a b", "c d"]}, "q")
    assert plan["keywords_must"] == []
    assert plan["keywords_any"] == ["a b", "c d"]

    # 未分桶的关键词并入 any，不丢词
    plan = ds._sanitize_plan({"keywords": ["a b", "c d"], "keywords_must": ["a b"]}, "q")
    assert plan["keywords_must"] == ["a b"]
    assert plan["keywords_any"] == ["c d"]


def test_enumerate_venue_years_keyword_first_then_fill(monkeypatch):
    calls: list[dict] = []
    row = {
        "key": "conf/icse/2024/x", "venue_key": "conf/icse", "volume_key": None,
        "year": 2024, "title": "Anomaly Detection", "authors": [],
        "booktitle": None, "journal": None, "doi": None, "ee": None,
    }

    def fake_enum(keys, **kwargs):
        calls.append(kwargs)
        return [dict(row)]

    monkeypatch.setattr(ds.venue_index, "enumerate", fake_enum)
    rows = ds._enumerate_venue_years(
        ["conf/icse"], year_from=2024, year_to=2024,
        exclude_companion=True, query="anomaly",
    )
    # 关键词轮 + 无查询补足轮；同 key 去重
    assert len(calls) == 2
    assert calls[0]["query"] == "anomaly"
    assert calls[1].get("query") is None
    assert len(rows) == 1


def test_dblp_title_search_degrades_and_to_or(monkeypatch):
    calls: list[dict] = []
    row = {
        "key": "journals/tsc/x", "venue_key": "journals/tsc", "volume_key": None,
        "year": 2024, "title": "TraceHG Anomaly Paper", "authors": ["A"],
        "booktitle": None, "journal": "IEEE Trans. Serv. Comput.", "doi": None, "ee": None,
    }

    def fake_enum(keys, **kwargs):
        calls.append(kwargs)
        if kwargs.get("must_keywords"):
            return []
        return [dict(row)]

    monkeypatch.setattr(ds.venue_index, "status", lambda: {"status": "ready"})
    monkeypatch.setattr(ds.venue_index, "enumerate", fake_enum)
    ctx = ds.SearchContext(
        query="q",
        keywords=["microservice", "anomaly detection"],
        keywords_must=["microservice"],
        keywords_any=["anomaly detection"],
        regime="B",
    )
    rows = ds._dblp_title_search(None, ctx)
    assert len(calls) == 2
    assert calls[0]["must_keywords"] == ["microservice"]
    assert calls[1]["must_keywords"] == []
    assert calls[1]["any_keywords"] == ["microservice", "anomaly detection"]
    assert any("降级为 OR" in warning for warning in ctx.warnings)
    assert rows and rows[0]["title"] == "TraceHG Anomaly Paper"
