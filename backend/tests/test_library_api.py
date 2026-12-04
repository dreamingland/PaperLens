from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from app.db import db_session, init_db
from app.main import app
from app.seed.common import upsert_paper, upsert_venue
from app.services import discovery_service as ds

TITLES = {
    "a": "CCFLIB AAAI 2096",
    "b": "CCFLIB EMNLP 2094",
    "c": "CCFLIB AISTATS 2092",
    "other": "CCFLIB OTHER 2095",
    "net": "CCFLIB INFOCOM 2096",
}


def _venue(venue_id: str, name: str, year: int) -> dict:
    return {
        "id": venue_id,
        "name": name,
        "year": year,
        "display_order": 0,
        "color": None,
    }


def _paper(source_key: str, venue_id: str, title: str) -> dict:
    return {
        "source_key": f"ccflib:{source_key}",
        "venue_id": venue_id,
        "title": title,
        "authors": ["CCF Test"],
        "relevance": "core",
    }


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()
    with db_session() as conn:
        for venue in (
            _venue("v_ccflib_aaai", "AAAI", 2096),
            _venue("v_ccflib_emnlp", "EMNLP", 2094),
            _venue("v_ccflib_aistats", "AISTATS", 2092),
            _venue("v_ccflib_other", "Unlisted Venue For CCF Library Test", 2095),
            _venue("v_ccflib_infocom", "INFOCOM", 2096),
        ):
            upsert_venue(conn, venue)
        for key, venue_id in (
            ("a", "v_ccflib_aaai"),
            ("b", "v_ccflib_emnlp"),
            ("c", "v_ccflib_aistats"),
            ("other", "v_ccflib_other"),
            ("net", "v_ccflib_infocom"),
        ):
            upsert_paper(conn, _paper(key, venue_id, TITLES[key]))
        conn.execute(
            "UPDATE papers SET pdf_status = 'local' WHERE title = ?", (TITLES["a"],)
        )


@pytest.fixture(scope="module")
def client():
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def test_venues_return_ccf_metadata(client):
    venues = client.get("/api/venues").json()
    aaai = next(venue for venue in venues if venue["id"] == "v_ccflib_aaai")
    assert aaai["field"] == "ai"
    assert aaai["field_label"] == "人工智能"
    assert aaai["field_full"] == "人工智能"
    assert aaai["field_order"] == 8
    assert aaai["ccf_rank"] == "A"

    other = next(venue for venue in venues if venue["id"] == "v_ccflib_other")
    assert other["field"] == "other"
    assert other["field_label"] == "其他"
    assert other["ccf_rank"] is None


def test_field_filter(client):
    items = client.get(
        "/api/papers", params={"field": "ai", "page_size": 500}
    ).json()["items"]
    titles = {item["title"] for item in items}
    assert TITLES["a"] in titles
    assert TITLES["b"] in titles
    assert TITLES["c"] in titles
    assert TITLES["other"] not in titles
    assert TITLES["net"] not in titles
    paper = next(item for item in items if item["title"] == TITLES["a"])
    assert paper["venue"]["field"] == "ai"
    assert paper["venue"]["ccf_rank"] == "A"


def test_year_windows(client):
    items = client.get(
        "/api/papers",
        params={"year_from": 2095, "year_to": 2096, "page_size": 500},
    ).json()["items"]
    titles = {item["title"] for item in items}
    assert TITLES["a"] in titles
    assert TITLES["other"] in titles
    assert TITLES["b"] not in titles
    assert TITLES["c"] not in titles

    items = client.get(
        "/api/papers",
        params={"field": "ai", "year_from": 2094, "year_to": 2096, "page_size": 500},
    ).json()["items"]
    titles = {item["title"] for item in items}
    assert TITLES["a"] in titles
    assert TITLES["b"] in titles
    assert TITLES["c"] not in titles

    invalid = client.get("/api/papers", params={"year_from": 2096, "year_to": 2095})
    assert invalid.status_code == 400


def test_combined_filters(client):
    items = client.get(
        "/api/papers",
        params={
            "field": "ai",
            "year_from": 2092,
            "year_to": 2096,
            "pdf": "local",
            "page_size": 500,
        },
    ).json()["items"]
    titles = {item["title"] for item in items}
    assert TITLES["a"] in titles
    assert TITLES["b"] not in titles
    assert TITLES["c"] not in titles


def test_filter_by_ccf_rank(client):
    def titles_for(rank: str) -> set[str]:
        items = client.get(
            "/api/papers", params={"ccf_rank": rank, "page_size": 500}
        ).json()["items"]
        return {item["title"] for item in items}

    assert TITLES["a"] in titles_for("A")
    assert TITLES["b"] not in titles_for("A")
    assert TITLES["b"] in titles_for("B")
    assert TITLES["c"] in titles_for("C")
    assert TITLES["other"] in titles_for("other")
    assert TITLES["a"] not in titles_for("other")
    combined = client.get(
        "/api/papers",
        params={"field": "ai", "ccf_rank": "A", "page_size": 500},
    ).json()["items"]
    assert {TITLES["a"]} <= {item["title"] for item in combined}
    assert TITLES["b"] not in {item["title"] for item in combined}


def test_legacy_filters_still_work(client):
    items = client.get(
        "/api/papers",
        params={"venue_id": "v_ccflib_infocom", "relevance": "core"},
    ).json()["items"]
    assert [item["title"] for item in items] == [TITLES["net"]]


def test_ensure_venue_classifies_new_venues():
    with db_session() as conn:
        known = ds._ensure_venue(conn, "INFOCOM", 2090)
        unknown = ds._ensure_venue(conn, "Unlisted Workshop On Testing", 2090)
        known_row = conn.execute(
            "SELECT field, ccf_rank FROM venues WHERE id = ?", (known,)
        ).fetchone()
        unknown_row = conn.execute(
            "SELECT field, ccf_rank FROM venues WHERE id = ?", (unknown,)
        ).fetchone()
    assert (known_row["field"], known_row["ccf_rank"]) == ("network", "A")
    assert (unknown_row["field"], unknown_row["ccf_rank"]) == ("other", None)
