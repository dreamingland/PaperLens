"""Crossref helpers: container-title enumeration (cursor pagination, date
window) and batched DOI lookups."""

from __future__ import annotations

from app.services import crossref


def _item(doi: str, title: str, **overrides):
    base = {
        "DOI": doi,
        "title": [title],
        "author": [{"given": "Jane", "family": "Doe"}],
        "issued": {"date-parts": [[2024, 3, 1]]},
        "container-title": ["Some Venue"],
        "abstract": "<jats:p>An <jats:italic>agent</jats:italic> study.</jats:p>",
        "URL": "https://doi.org/unused",
        "resource": {"primary": {"URL": "https://example.org/landing"}},
        "is-referenced-by-count": 4,
    }
    base.update(overrides)
    return base


def test_container_title_enum_pages_by_cursor_and_filters_by_dates():
    pages = [
        {
            "message": {
                "items": [_item("10.1111/A.1", "Paper One"), _item("10.1111/A.2", "Paper Two")],
                "next-cursor": "cursor-1",
            }
        },
        {"message": {"items": [_item("10.1111/A.3", "Paper Three")], "next-cursor": ""}},
    ]
    calls: list[dict] = []

    def fake_request(_client, _path, params):
        calls.append(dict(params))  # copy: the loop mutates params["cursor"]
        return pages[len(calls) - 1]

    original = crossref.crossref_request
    crossref.crossref_request = fake_request
    try:
        rows = crossref.container_title_enum(
            None, "Proc. VLDB Endow.", year_from=2023, year_to=2024, max_records=10
        )
    finally:
        crossref.crossref_request = original

    assert len(rows) == 3
    assert calls[0]["filter"] == (
        "container-title:Proc. VLDB Endow.,from-pub-date:2023-01-01,"
        "until-pub-date:2024-12-31"
    )
    assert calls[0]["cursor"] == "*"
    assert calls[1]["cursor"] == "cursor-1"
    first = rows[0]
    assert first["doi"] == "10.1111/a.1"  # normalized
    assert first["title"] == "Paper One"
    assert first["authors"] == ["Jane Doe"]
    assert first["year"] == 2024
    assert first["abstract"] == "An agent study."  # JATS tags stripped
    assert first["url"] == "https://example.org/landing"
    assert first["citation_count"] == 4


def test_container_title_enum_stops_at_max_records():
    page = {
        "message": {
            "items": [_item(f"10.1111/B.{n}", f"Paper {n}") for n in range(50)],
            "next-cursor": "more",
        }
    }

    def fake_request(_client, _path, params):
        assert params["cursor"] == "*"
        return page

    original = crossref.crossref_request
    crossref.crossref_request = fake_request
    try:
        rows = crossref.container_title_enum(None, "A Venue", max_records=20)
    finally:
        crossref.crossref_request = original
    assert len(rows) == 20


def test_works_by_dois_chunks_at_fifty_and_normalizes():
    calls: list[dict] = []

    def fake_request(_client, _path, params):
        calls.append(params)
        requested = [value.removeprefix("doi:") for value in params["filter"].split(",")]
        return {
            "message": {
                "items": [
                    _item(
                        doi.upper().replace("10.2222/", "10.2222/"),
                        f"Paper {doi}",
                        abstract="",
                        resource={"primary": {"URL": ""}},
                        URL="https://example.org/fallback",
                    )
                    for doi in requested
                ]
            }
        }

    original = crossref.crossref_request
    crossref.crossref_request = fake_request
    try:
        dois = [f"https://doi.org/10.2222/paper.{n}" for n in range(60)]
        dois.append("10.2222/paper.0")  # duplicate after normalization
        found = crossref.works_by_dois(None, dois)
    finally:
        crossref.crossref_request = original

    assert [len(call["filter"].split(",")) for call in calls] == [50, 10]
    # Every filter value carries its own doi: prefix (a single shared prefix
    # like "doi:A,B" is rejected by Crossref with HTTP 400).
    assert all(part.startswith("doi:") for call in calls for part in call["filter"].split(","))
    assert len(found) == 60
    row = found["10.2222/paper.0"]
    assert row["title"].startswith("Paper 10.2222/paper")
    assert row["url"] == "https://example.org/fallback"  # empty resource → URL
    assert row["abstract"] is None
    assert "10.2222/missing" not in found
    assert crossref.works_by_dois(None, []) == {}
