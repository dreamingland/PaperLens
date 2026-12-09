"""Phase 1b enrichment: paper_enrich_cache round trip (key priority, TTL,
main-thread batch writes), field application rules, post-enrichment re-dedup,
and the cascade over a small candidate set."""

from __future__ import annotations

import httpx
import pytest

from app.db import db_session, init_db
from app.seed.common import normalize_title
from app.services import crossref as _crossref
from app.services import discovery_service as ds
from app.services import enrich_cache


def _ctx():
    return ds.SearchContext(query="q", keywords=[], regime="B")


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()


def _candidate(title="Cached Paper", **overrides):
    base = {
        "title": title,
        "authors": [],
        "abstract": None,
        "venue": "ICSE 2024",
        "venue_name": "ICSE",
        "year": 2024,
        "doi": None,
        "arxiv_id": None,
        "url": None,
        "pdf_url": None,
        "citation_count": None,
        "source": "dblp",
    }
    base.update(overrides)
    base.setdefault("sources", [base["source"]] if base.get("source") else [])
    return base


def test_cache_key_priority_doi_then_arxiv_then_title():
    assert enrich_cache.cache_key(doi="10.1/X", arxiv_id="2401.1").startswith("doi:")
    assert enrich_cache.cache_key(arxiv_id=" 2401.00001v2 ") == "arxiv:2401.00001"
    assert (
        enrich_cache.cache_key(title="A  Fancy  Title!", year=2024)
        == f"title:{normalize_title('A  Fancy  Title!')}:2024"
    )
    assert enrich_cache.cache_key(title="A  Fancy  Title!") == (
        f"title:{normalize_title('A  Fancy  Title!')}:na"
    )
    assert enrich_cache.cache_key() is None


def test_store_and_load_round_trip_with_ttl():
    enrich_cache.store(
        {
            "doi:10.9999/cache.a": ({"abstract": "A"}, "openalex"),
            "doi:10.9999/cache.b": ({"citation_count": 3}, "crossref"),
        }
    )
    loaded = enrich_cache.load(["doi:10.9999/cache.a", "doi:10.9999/cache.b", "doi:missing"])
    assert loaded["doi:10.9999/cache.a"] == {"abstract": "A"}
    assert loaded["doi:10.9999/cache.b"] == {"citation_count": 3}
    assert "doi:missing" not in loaded

    # TTL expiry: an old fetched_at row is ignored (and does not crash).
    with db_session() as db:
        db.execute(
            "UPDATE paper_enrich_cache SET fetched_at = '2020-01-01T00:00:00+00:00'"
            " WHERE key = 'doi:10.9999/cache.a'"
        )
        db.commit()
    assert enrich_cache.load(["doi:10.9999/cache.a"]) == {}
    assert enrich_cache.load([]) == {}


def test_apply_enrichment_fills_missing_only_and_never_touches_venue():
    candidate = _candidate(url="https://dblp.org/ee", doi=None)
    changed = ds._apply_enrichment(
        candidate,
        {
            "abstract": "Fresh abstract",
            "citation_count": 9,
            "url": "https://openalex.org/landing",
            "doi": "10.9999/new.doi",
            "venue": "SHOULD NOT APPLY",
        },
    )
    assert changed is True
    assert candidate["abstract"] == "Fresh abstract"
    assert candidate["citation_count"] == 9
    assert candidate["url"] == "https://dblp.org/ee"  # DBLP ee wins (§7.3)
    assert candidate["doi"] == "10.9999/new.doi"
    assert candidate["venue"] == "ICSE 2024"
    assert ds._apply_enrichment(candidate, {"abstract": "Fresh abstract"}) is False


def test_dedup_by_ids_merges_after_identifiers_appear():
    dblp = _candidate("Twin Paper", source="dblp", dblp_key="conf/icse/X1")
    preprint = _candidate("Twin  paper", source="arxiv", arxiv_id="2401.00001")
    # Same paper under different titles, no shared identifiers yet.
    kept = ds._dedup_by_ids([dblp, preprint])
    assert len(kept) == 2

    dblp["doi"] = "10.9999/twin"
    preprint["doi"] = "10.9999/twin"  # enrichment revealed the shared DOI
    kept = ds._dedup_by_ids([dblp, preprint])
    assert len(kept) == 1
    assert kept[0]["sources"] == ["dblp", "arxiv"]
    assert kept[0]["dblp_key"] == "conf/icse/X1"  # §10 field survives the merge

    # Reverse order: the DBLP record merges into the first-seen twin and
    # still donates its key.
    kept = ds._dedup_by_ids([preprint, dblp])
    assert len(kept) == 1
    assert kept[0]["dblp_key"] == "conf/icse/X1"


def test_enrich_candidates_cascade_and_cache_write():
    calls: dict = {}

    def fake_by_dois(_client, dois):
        calls["dois"] = list(dois)
        return {
            "10.9999/cascade.1": {
                "abstract": "From OpenAlex", "citation_count": 5, "pdf_url": None,
                "url": None, "doi": "10.9999/cascade.1", "arxiv_id": None,
                "authors": [], "title": "x",
            }
        }

    monkey_target = ds._openalex_by_dois
    ds._openalex_by_dois = fake_by_dois
    original_works = _crossref.works_by_dois
    _crossref.works_by_dois = lambda _client, _dois: {}
    original_title_match = ds._title_match_openalex
    ds._title_match_openalex = lambda _client, _item: None
    try:
        candidates = [
            _candidate("Cascade Paper One", doi="10.9999/cascade.1"),
            _candidate("Cascade Paper Two"),  # no DOI → title-match batch
        ]
        funnel: dict = {}
        ds._enrich_candidates(
            None, _ctx(), candidates, deadline=float("inf"), funnel=funnel
        )
    finally:
        ds._openalex_by_dois = monkey_target
        _crossref.works_by_dois = original_works
        ds._title_match_openalex = original_title_match

    assert calls["dois"] == ["10.9999/cascade.1"]
    assert candidates[0]["abstract"] == "From OpenAlex"
    assert candidates[0]["citation_count"] == 5
    assert funnel["enriched"] == 1

    # The payload was persisted and survives a fresh load.
    key = enrich_cache.key_for_candidate(candidates[0])
    assert enrich_cache.load([key])[key]["abstract"] == "From OpenAlex"
    # Second run: served from cache; the enriched fields count as changes, but
    # no provider is contacted (the candidate no longer needs enrichment).
    def no_network(*_args):
        raise AssertionError("cache hit must not reach the network")

    original_by_dois = ds._openalex_by_dois
    ds._openalex_by_dois = no_network
    try:
        funnel2: dict = {}
        ds._enrich_candidates(
            None, _ctx(), [_candidate("Cascade Paper One", doi="10.9999/cascade.1")],
            deadline=float("inf"), funnel=funnel2,
        )
    finally:
        ds._openalex_by_dois = original_by_dois
    assert funnel2["enrich_cache_hits"] == 1
    assert funnel2["enriched"] == 1


def test_enrich_candidates_skipped_when_budget_exhausted():
    called: dict = {"openalex": False}

    def fake_by_dois(_client, dois):
        called["openalex"] = True
        return {}

    original = ds._openalex_by_dois
    ds._openalex_by_dois = fake_by_dois
    try:
        candidates = [_candidate("No Budget Paper", doi="10.9999/nobudget")]
        funnel: dict = {}
        ds._enrich_candidates(
            None, None, candidates, deadline=-1.0, funnel=funnel
        )
    finally:
        ds._openalex_by_dois = original
    assert called["openalex"] is False
    assert funnel["budget_exceeded"] == ["enriching"]


def test_openalex_by_dois_parses_batch(monkeypatch):
    works = {
        "results": [
            {
                "id": "https://openalex.org/W1",
                "doi": "https://doi.org/10.9999/batch.1",
                "title": "Batch Paper",
                "publication_year": 2024,
                "authorships": [{"author": {"display_name": "Jane Doe"}}],
                "primary_location": {"source": {"display_name": "ICSE"}},
                "best_oa_location": {"pdf_url": "https://example.org/a.pdf"},
                "cited_by_count": 11,
                "abstract_inverted_index": {"Hello": [0], "world": [1]},
            }
        ]
    }
    monkeypatch.setattr(ds, "_openalex_request", lambda _client, _path, _params: works)
    payloads = ds._openalex_by_dois(None, ["10.9999/batch.1"])
    assert payloads["10.9999/batch.1"]["abstract"] == "Hello world"
    assert payloads["10.9999/batch.1"]["citation_count"] == 11
    assert payloads["10.9999/batch.1"]["pdf_url"] == "https://example.org/a.pdf"


def test_title_match_provider_error_leaves_candidate_bare(monkeypatch):
    # A rate-limited/broken provider must degrade to "no enrichment", not
    # kill the job (live smoke 2026-12-06: a 429 used to escape pool.map).
    def boom(_client, _item):
        raise httpx.HTTPError("429")

    monkeypatch.setattr(ds, "_title_match_openalex", boom)
    candidate = _candidate("Provider Down Paper")
    funnel: dict = {}
    ds._enrich_candidates(
        None, _ctx(), [candidate], deadline=float("inf"), funnel=funnel
    )
    assert candidate["abstract"] is None
    assert funnel["title_matched"] == 1


def test_title_match_openalex_similarity_gate(monkeypatch):
    exact = {
        "results": [
            {
                "id": "https://openalex.org/W2",
                "doi": "https://doi.org/10.9999/titled.1",
                "title": "Title Match Paper",
                "publication_year": 2024,
                "authorships": [],
                "primary_location": {},
                "best_oa_location": None,
                "cited_by_count": 2,
                "abstract_inverted_index": None,
            }
        ]
    }
    monkeypatch.setattr(ds, "_openalex_request", lambda _client, _path, _params: exact)
    payload = ds._title_match_openalex(None, _candidate("Title Match Paper"))
    assert payload["doi"] == "10.9999/titled.1"

    different = {"results": [{**exact["results"][0], "title": "Completely Other Work"}]}
    monkeypatch.setattr(ds, "_openalex_request", lambda _client, _path, _params: different)
    assert ds._title_match_openalex(None, _candidate("Title Match Paper")) is None


# ---------------------------------------------------------------------------
# Phase 2b: Semantic Scholar batch hop in the §7.3 cascade
# ---------------------------------------------------------------------------


class _FakeS2Client:
    """POST-only stand-in returning queued httpx responses in order."""

    def __init__(self, responses):
        self._responses = list(responses)
        self.calls = []

    def post(self, url, params=None, headers=None, json=None):
        self.calls.append(
            {"url": url, "params": params, "headers": headers, "json": json}
        )
        response = self._responses.pop(0)
        return httpx.Response(
            status_code=response[0],
            json=response[1] if len(response) > 1 else None,
            request=httpx.Request("POST", url),
        )


def test_apply_s2_payload_takes_larger_citation_count():
    candidate = _candidate("Cited Paper", citation_count=9)
    # Smaller S2 count changes nothing; larger one wins (2b: 取较大者).
    assert ds._apply_s2_payload(candidate, {"citation_count": 5}) is False
    assert candidate["citation_count"] == 9
    assert ds._apply_s2_payload(candidate, {"citation_count": 12}) is True
    assert candidate["citation_count"] == 12
    # Fills-missing still applies to the other fields.
    assert ds._apply_s2_payload(candidate, {"abstract": "From S2"}) is True
    assert candidate["abstract"] == "From S2"


def test_s2_by_dois_anonymous_single_try_no_retry(monkeypatch):
    # 无 key：匿名单次尝试、不重试（共享池实测 9/9 次 429，重试纯烧 deadline）。
    monkeypatch.setattr(ds, "SEMANTIC_SCHOLAR_API_KEY", "")
    client = _FakeS2Client([(429, {"message": "Too Many Requests"})])
    with pytest.raises(httpx.HTTPError):
        ds._s2_by_dois(client, ["10.9999/anon.1"])
    assert len(client.calls) == 1
    assert client.calls[0]["headers"] is None  # 不带任何凭据头


def test_s2_by_dois_anonymous_success_parses(monkeypatch):
    monkeypatch.setattr(ds, "SEMANTIC_SCHOLAR_API_KEY", "")
    rows = [
        {
            "title": "Free Pool Paper",
            "abstract": "Lucky hit",
            "citationCount": 3,
            "externalIds": {},
            "url": None,
            "authors": [],
            "openAccessPdf": None,
        }
    ]
    client = _FakeS2Client([(200, rows)])
    payloads = ds._s2_by_dois(client, ["10.9999/anon.ok"])
    assert payloads["10.9999/anon.ok"]["abstract"] == "Lucky hit"
    assert payloads["10.9999/anon.ok"]["arxiv_id"] is None
    assert client.calls[0]["headers"] is None


def test_s2_by_dois_parses_batch(monkeypatch):
    monkeypatch.setattr(ds, "SEMANTIC_SCHOLAR_API_KEY", "test-key")
    rows = [
        {
            "title": "S2 Paper",
            "abstract": "S2 abstract",
            "citationCount": 42,
            "externalIds": {"DOI": "10.9999/s2.1", "ArXiv": "2401.00001v3"},
            "url": "https://www.semanticscholar.org/paper/1",
            "authors": [{"name": "Jane Doe"}, {"name": ""}, None],
            "openAccessPdf": {"url": "https://example.org/s2.pdf"},
        },
        None,  # 该 DOI S2 不收录
    ]
    client = _FakeS2Client([(200, rows)])
    payloads = ds._s2_by_dois(client, ["10.9999/s2.1", "10.9999/s2.missing"])

    call = client.calls[0]
    assert call["url"] == ds.S2_BATCH_URL
    assert call["headers"] == {"x-api-key": "test-key"}
    assert call["json"] == {"ids": ["DOI:10.9999/s2.1", "DOI:10.9999/s2.missing"]}
    assert "abstract" in call["params"]["fields"]

    assert payloads.keys() == {"10.9999/s2.1"}
    payload = payloads["10.9999/s2.1"]
    assert payload["abstract"] == "S2 abstract"
    assert payload["citation_count"] == 42
    assert payload["pdf_url"] == "https://example.org/s2.pdf"
    assert payload["arxiv_id"] == "2401.00001"  # 版本后缀剥掉
    assert payload["authors"] == ["Jane Doe"]
    assert payload["doi"] == "10.9999/s2.1"


def test_s2_by_dois_retries_429_once_then_parses(monkeypatch):
    monkeypatch.setattr(ds, "SEMANTIC_SCHOLAR_API_KEY", "test-key")
    sleeps: list[float] = []
    monkeypatch.setattr(ds.time, "sleep", sleeps.append)
    client = _FakeS2Client([(429, {"message": "Too Many Requests"}), (200, [])])
    assert ds._s2_by_dois(client, ["10.9999/retry.1"]) == {}
    assert sleeps == [2]
    assert len(client.calls) == 2


def test_s2_by_dois_gives_up_after_second_429(monkeypatch):
    monkeypatch.setattr(ds, "SEMANTIC_SCHOLAR_API_KEY", "test-key")
    monkeypatch.setattr(ds.time, "sleep", lambda _s: None)
    client = _FakeS2Client([(429, {}), (429, {})])
    with pytest.raises(httpx.HTTPError):
        ds._s2_by_dois(client, ["10.9999/limit.1"])
    assert len(client.calls) == 2


def test_s2_by_dois_chunks_over_limit(monkeypatch):
    monkeypatch.setattr(ds, "SEMANTIC_SCHOLAR_API_KEY", "test-key")
    dois = [f"10.9999/chunk.{i}" for i in range(501)]
    # 每批回一个与请求长度对齐的空列表（全部未收录）。
    client = _FakeS2Client([(200, [None] * 500), (200, [None] * 1)])
    assert ds._s2_by_dois(client, dois) == {}
    assert [len(call["json"]["ids"]) for call in client.calls] == [500, 1]


def test_enrich_candidates_s2_hop_fills_after_openalex(monkeypatch):
    order: list[str] = []

    def fake_openalex(_client, dois):
        order.append("openalex")
        return {
            "10.9999/hop.1": {
                "abstract": None, "citation_count": 5, "pdf_url": None,
                "url": None, "doi": "10.9999/hop.1", "arxiv_id": None,
                "authors": [], "title": "x",
            }
        }

    def fake_s2(_client, dois):
        order.append("s2")
        assert dois == ["10.9999/hop.1"]
        return {
            "10.9999/hop.1": {
                "abstract": "From S2", "citation_count": 9, "pdf_url": "https://x/y.pdf",
                "url": None, "doi": "10.9999/hop.1", "arxiv_id": None,
                "authors": ["Jane Doe"], "title": "x",
            }
        }

    monkeypatch.setattr(ds, "_openalex_by_dois", fake_openalex)
    monkeypatch.setattr(ds, "_s2_by_dois", fake_s2)
    monkeypatch.setattr(_crossref, "works_by_dois", lambda _client, _dois: {})
    monkeypatch.setattr(ds, "_title_match_openalex", lambda _client, _item: None)

    candidate = _candidate("Hop Paper", doi="10.9999/hop.1")
    funnel: dict = {}
    ds._enrich_candidates(
        None, _ctx(), [candidate], deadline=float("inf"), funnel=funnel
    )
    assert order == ["openalex", "s2"]  # S2 在 OpenAlex 之后、Crossref 之前
    assert candidate["abstract"] == "From S2"
    assert candidate["citation_count"] == 9  # S2 的更大引用数胜出
    assert candidate["pdf_url"] == "https://x/y.pdf"
    assert funnel["enriched"] == 2  # OpenAlex 补 citation_count、S2 补其余 + 取较大者

    key = enrich_cache.key_for_candidate(candidate)
    assert enrich_cache.load([key])[key]["abstract"] == "From S2"


def test_enrich_candidates_s2_failure_stays_silent(monkeypatch):
    def broken_s2(_client, _dois):
        raise httpx.HTTPError("429 saturated pool")

    monkeypatch.setattr(ds, "_openalex_by_dois", lambda _client, _dois: {})
    monkeypatch.setattr(ds, "_s2_by_dois", broken_s2)
    monkeypatch.setattr(_crossref, "works_by_dois", lambda _client, _dois: {})
    monkeypatch.setattr(ds, "_title_match_openalex", lambda _client, _item: None)

    ctx = _ctx()
    candidate = _candidate("Silent S2 Paper", doi="10.9999/silent.1")
    funnel: dict = {}
    ds._enrich_candidates(None, ctx, [candidate], deadline=float("inf"), funnel=funnel)
    assert candidate["abstract"] is None
    assert ctx.warnings == []  # S2 跳缺席不写 warning（设计：静默降级）
    assert "budget_exceeded" not in funnel


def test_enrich_skips_hops_when_source_connection_dead(monkeypatch):
    """本任务某来源连接级失败（ConnectError/ConnectTimeout）→ 富集对同一
    endpoint 的跳次（OpenAlex 批/S2 批/标题补配/arXiv）全部不再发起。"""
    called: dict = {"openalex": False, "s2": False, "title": False, "arxiv": False}

    monkeypatch.setattr(
        ds, "_openalex_by_dois", lambda _c, _d: called.__setitem__("openalex", True)
    )
    monkeypatch.setattr(
        ds, "_s2_by_dois", lambda _c, _d: called.__setitem__("s2", True)
    )
    monkeypatch.setattr(
        ds, "_title_match_openalex", lambda _c, _i: called.__setitem__("title", True)
    )
    monkeypatch.setattr(
        ds, "_arxiv_by_ids", lambda _c, _i: called.__setitem__("arxiv", True)
    )
    monkeypatch.setattr(_crossref, "works_by_dois", lambda _c, _d: {})

    candidates = [
        _candidate("Dead OA Paper", doi="10.9999/dead.oa"),
        _candidate("Dead S2 Paper"),
        _candidate("Dead arXiv Paper", arxiv_id="2401.00001"),
    ]
    funnel: dict = {}
    ds._enrich_candidates(
        None,
        _ctx(),
        candidates,
        deadline=float("inf"),
        funnel=funnel,
        dead_sources={"openalex", "semantic_scholar", "arxiv", "arxiv_preprints"},
    )
    assert called == {"openalex": False, "s2": False, "title": False, "arxiv": False}
    assert funnel["enriched"] == 0
    assert "title_matched" not in funnel
    assert "budget_exceeded" not in funnel


def test_enrich_title_match_skips_fully_enriched_entries(monkeypatch):
    """无 DOI 但缓存已补全（有摘要+被引）的候选不再发起标题匹配。"""
    matched: list[str] = []

    monkeypatch.setattr(ds, "_openalex_by_dois", lambda _c, _d: {})
    monkeypatch.setattr(ds, "_s2_by_dois", lambda _c, _d: {})
    monkeypatch.setattr(_crossref, "works_by_dois", lambda _c, _d: {})

    def fake_title_match(_client, item):
        matched.append(item["title"])
        return None

    monkeypatch.setattr(ds, "_title_match_openalex", fake_title_match)

    candidates = [
        _candidate("Complete No-Doi Paper", abstract="done", citation_count=7),
        _candidate("Hungry No-Doi Paper"),
    ]
    funnel: dict = {}
    ds._enrich_candidates(
        None, _ctx(), candidates, deadline=float("inf"), funnel=funnel
    )
    assert matched == ["Hungry No-Doi Paper"]
    assert funnel["title_matched"] == 1
