"""venue_index: dump → index build (synthetic dump), enumerate / lookup_dois,
and the venues resolve persistence in ``venue_resolve_cache``."""

from __future__ import annotations

import gzip
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.db import db_session, init_db
from app.services import venue_index, venues
from app.services.openalex import normalize_doi

TINY_XML = """<?xml version="1.0" encoding="UTF-8"?>
<dblp>
  <inproceedings key="conf/icse/2024/WanZSLD24" mdate="2024-03-10">
    <author>Zhang, Elvin</author>
    <author>Plain Name</author>
    <title>Mining <i>Specification</i> Data in Logs</title>
    <booktitle>Proceedings of the 46th International Conference on Software Engineering, ICSE 2024</booktitle>
    <year>2024</year>
    <doi>10.1145/3597503.359AAAA</doi>
    <ee>https://doi.org/10.1145/3597503.359AAAA</ee>
  </inproceedings>
  <inproceedings key="conf/icse/OldA09" mdate="2009-01-01">
    <author>M&#252;ller, J&#252;rgen</author>
    <title>Legacy Log Analysis Revisited &uuml;ber Graphs</title>
    <booktitle>ICSE 2009 &amp; Friends</booktitle>
    <year>2009</year>
  </inproceedings>
  <inproceedings key="conf/icse/EeOnly21" mdate="2021-06-01">
    <author>Only, Ee</author>
    <title>Deriving Identifiers From Links</title>
    <booktitle>ICSE 2021</booktitle>
    <year>2021</year>
    <ee>https://doi.org/10.1109/ICSE43990.2021.00050</ee>
  </inproceedings>
  <article key="journals/pvldb/GPX23" mdate="2023-06-01">
    <author>Author, Second</author>
    <title>Scalable Charts for Everyone</title>
    <journal>Proc. VLDB Endow.</journal>
    <volume>16</volume>
    <year>2023</year>
    <doi>https://doi.org/10.14778/3551793.3551843</doi>
  </article>
  <inproceedings key="conf/zzzz/NotInRegistry22" mdate="2022-01-01">
    <author>Nobody, Some</author>
    <title>Unrelated Venue Paper</title>
    <booktitle>Nowhere 2022</booktitle>
    <year>2022</year>
  </inproceedings>
  <proceedings key="conf/icse/2024" mdate="2024-01-01">
    <title>ICSE 2024 volume entity</title>
    <year>2024</year>
  </proceedings>
</dblp>
"""


def _write_dump(path: Path, xml: str) -> Path:
    with gzip.open(path, "wt", encoding="utf-8") as handle:
        handle.write(xml)
    return path


def _bulk_rec(name: str, title: str, mdate: str = "2024-01-01") -> str:
    return (
        f'<inproceedings key="conf/icse/2024/{name}" mdate="{mdate}">'
        "<author>Bulk, Author</author>"
        f"<title>{title}</title>"
        "<booktitle>ICSE 2024</booktitle><year>2024</year>"
        f"<ee>https://doi.org/10.1145/3597503.{name}</ee></inproceedings>"
    )


_D12 = "<dblp>" + "".join(
    _bulk_rec(f"A{i:02d}", f"Bulk Paper Number {i:02d} On Fuzzing")
    for i in range(12)
) + "</dblp>"

_D12_MODIFIED = "<dblp>" + "".join(
    _bulk_rec(f"A{i:02d}", f"Bulk Paper Number {i:02d} On Fuzzing")
    for i in range(12)
    if i not in (5, 11)
) + _bulk_rec("A05", "Bulk Paper Number 05 On Symbolic Execution", mdate="2024-06-01") + _bulk_rec(
    "B01", "Freshly Merged Record On Fuzzing", mdate="2024-07-01"
) + "</dblp>"


@pytest.fixture(scope="module")
def index(tmp_path_factory):
    init_db()
    dump = _write_dump(tmp_path_factory.mktemp("dump") / "dblp.xml.gz", TINY_XML)
    return venue_index.build(
        dump_path=dump, etag='"433c1f1b-test"', dump_date="Sat, 05 Dec 2026 03:56:51 GMT"
    )


def test_build_report(index):
    assert index.kept == 5  # proceedings entities are not papers
    assert index.dump_records == 5
    assert index.scope == "all"
    status = venue_index.status()
    assert status["status"] == "ready"
    assert status["record_count"] == 5
    assert status["etag"] == '"433c1f1b-test"'


def test_enumerate_year_filter_and_hygiene(index):
    rows = venue_index.enumerate(["conf/icse"], year_from=2023)
    assert len(rows) == 1
    pub = rows[0]
    assert pub["dblp_key"] == "conf/icse/2024/WanZSLD24"
    assert pub["venue_key"] == "conf/icse"
    assert pub["volume_key"] == "conf/icse/2024"  # year-bearing key shape
    assert pub["title"] == "Mining Specification Data in Logs"  # <i> stripped
    assert pub["authors"] == ["Elvin Zhang", "Plain Name"]  # Last, First flipped
    assert pub["doi"] == "10.1145/3597503.359aaaa"  # normalized


def test_enumerate_sorted_and_unpinned(index):
    rows = venue_index.enumerate(["conf/icse"])
    assert [row["year"] for row in rows] == [2024, 2021, 2009]
    # Flat keys keep venue_key as their volume (modern dump shape); the
    # year-bearing key keeps its year segment.
    assert venue_index.enumerate(["conf/icse"], volume_keys=["conf/icse"])[0][
        "dblp_key"
    ] == "conf/icse/EeOnly21"
    assert venue_index.enumerate(["conf/icse"], volume_keys=["conf/icse/2024"])[0][
        "dblp_key"
    ] == "conf/icse/2024/WanZSLD24"
    # Undeclared HTML entity restored; predefined &amp; and numeric refs pass.
    assert rows[2]["title"] == "Legacy Log Analysis Revisited über Graphs"
    assert rows[2]["booktitle"] == "ICSE 2009 & Friends"
    assert rows[2]["authors"] == ["Jürgen Müller"]


def test_enumerate_fts(index):
    hits = venue_index.enumerate(["conf/icse"], query="mining specifications")
    assert [row["dblp_key"] for row in hits] == ["conf/icse/2024/WanZSLD24"]
    assert venue_index.enumerate(["journals/pvldb"], query="scalable charts")[0][
        "year"
    ] == 2023
    assert venue_index.enumerate(["conf/icse"], query="quantum") == []


def test_enumerate_keyword_buckets(index):
    # any = OR：任一命中即可
    hits = venue_index.enumerate(
        ["conf/icse"], any_keywords=["mining", "legacy"]
    )
    assert {row["dblp_key"] for row in hits} == {
        "conf/icse/2024/WanZSLD24",
        "conf/icse/OldA09",
    }
    # must = AND（token 级）：两篇各命中一个词 → 0 条
    assert (
        venue_index.enumerate(
            ["conf/icse"], must_keywords=["mining"], any_keywords=["legacy"]
        )
        == []
    )
    # (must…) AND (any…)：同一篇同时命中两个桶
    hits = venue_index.enumerate(
        ["conf/icse"], must_keywords=["mining"], any_keywords=["logs"]
    )
    assert [row["dblp_key"] for row in hits] == ["conf/icse/2024/WanZSLD24"]


def test_journal_column(index):
    rows = venue_index.enumerate(["journals/pvldb"])
    assert rows[0]["journal"] == "Proc. VLDB Endow."
    assert rows[0]["volume_key"] == "journals/pvldb"


def test_lookup_dois(index):
    found = venue_index.lookup_dois(
        [
            "10.1145/3597503.359AAAA",
            "https://doi.org/10.14778/3551793.3551843",
            "10.1109/ICSE43990.2021.00050",
        ]
    )
    assert normalize_doi("10.1145/3597503.359AAAA") in found
    assert normalize_doi("https://doi.org/10.14778/3551793.3551843") in found
    # The dump has no <doi> elements: ee-only records contribute their DOI.
    assert "10.1109/icse43990.2021.00050" in found
    assert "10.9999/missing" not in found
    assert venue_index.lookup_dois([]) == {}


def test_is_indexed(index):
    assert venue_index.is_indexed("conf/icse")
    assert venue_index.is_indexed("journals/pvldb")
    assert not venue_index.is_indexed("conf/osdi")


def test_entity_dump_rejected(tmp_path):
    dump = _write_dump(
        tmp_path / "dblp.xml.gz",
        '<!DOCTYPE dblp [<!ENTITY boom "x">]><dblp><inproceedings key="conf/x/A">'
        "<title>t</title><year>2020</year></inproceedings></dblp>",
    )
    with pytest.raises(ValueError, match="entity"):
        venue_index.build(dump_path=dump)


def test_entity_refs_survive_read_seams(tmp_path, monkeypatch):
    """A reference straddling the read seam must be held back whole — a bare
    "&" emitted at the seam let the parser reassemble "&auml;" across chunks
    and reject it (real-dump failure at line 37,640,216)."""
    monkeypatch.setattr(venue_index, "DBLP_INDEX_PATH", tmp_path / "index.sqlite")
    monkeypatch.setattr(venue_index, "_READ_SIZE", 24)
    xml = "<dblp>" + "".join(
        f'<inproceedings key="conf/icse/2024/Pad{pad:02d}" mdate="2024-01-01">'
        f"<author>M&#252;ller, J&#252;rgen</author>"
        f"<title>{'x' * pad}Seam Test &auml;ber &ouml; Graphs</title>"
        f"<booktitle>ICSE 2024</booktitle><year>2024</year></inproceedings>"
        for pad in range(1, 17)  # shift entities through every seam phase
    ) + "</dblp>"
    dump = _write_dump(tmp_path / "dblp.xml.gz", xml)
    assert venue_index.build(dump_path=dump).kept == 16
    rows = venue_index.enumerate(["conf/icse"])
    assert len(rows) == 16
    for row in rows:
        assert "äber ö Graphs" in row["title"]
        assert "&" not in row["title"]  # escaped refs must not leak as text
        assert row["authors"] == ["Jürgen Müller"]


def test_catalog_scope_prunes(tmp_path, monkeypatch):
    monkeypatch.setattr(venue_index, "DBLP_INDEX_PATH", tmp_path / "index.sqlite")
    dump = _write_dump(tmp_path / "dblp.xml.gz", TINY_XML)
    report = venue_index.build(dump_path=dump, scope="catalog")
    # conf/zzzz is not in the committed registry → dropped.
    assert report.kept == 4
    assert venue_index.enumerate(["conf/zzzz"]) == []
    assert len(venue_index.enumerate(["conf/icse"])) == 3


def test_incremental_update(tmp_path, monkeypatch):
    """Second build over a changed dump diffs mdates: upsert changed, delete
    records the dump no longer contains; FTS follows the edits."""
    monkeypatch.setattr(venue_index, "DBLP_INDEX_PATH", tmp_path / "index.sqlite")
    first = venue_index.build(dump_path=_write_dump(tmp_path / "d1.gz", _D12))
    assert first.mode == "full"

    report = venue_index.build(dump_path=_write_dump(tmp_path / "d2.gz", _D12_MODIFIED))
    assert report.mode == "incremental"
    assert (report.inserted, report.updated, report.deleted) == (1, 1, 1)
    assert report.kept == 12  # 12 - 1 deleted + 1 inserted

    rows = venue_index.enumerate(["conf/icse"])
    titles = {row["dblp_key"]: row["title"] for row in rows}
    assert len(rows) == 12
    assert "conf/icse/2024/A11" not in titles  # deleted (dump no longer has it)
    assert titles["conf/icse/2024/A05"] == "Bulk Paper Number 05 On Symbolic Execution"
    assert titles["conf/icse/2024/B01"] == "Freshly Merged Record On Fuzzing"
    assert titles["conf/icse/2024/A00"] == "Bulk Paper Number 00 On Fuzzing"  # untouched
    # FTS tracks the upsert and the tombstone.
    assert venue_index.enumerate(["conf/icse"], query="symbolic execution")[0][
        "dblp_key"
    ] == "conf/icse/2024/A05"
    assert venue_index.enumerate(["conf/icse"], query="11") == []
    assert "10.1145/3597503.b01" in venue_index.lookup_dois(["10.1145/3597503.B01"])


def test_incremental_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(venue_index, "DBLP_INDEX_PATH", tmp_path / "index.sqlite")
    dump = _write_dump(tmp_path / "d1.gz", _D12)
    venue_index.build(dump_path=dump)
    report = venue_index.build(dump_path=dump)
    assert report.mode == "incremental"
    assert (report.inserted, report.updated, report.deleted) == (0, 0, 0)
    assert report.kept == 12


def test_scope_switch_forces_full(tmp_path, monkeypatch):
    monkeypatch.setattr(venue_index, "DBLP_INDEX_PATH", tmp_path / "index.sqlite")
    dump = _write_dump(tmp_path / "d1.gz", _D12)
    venue_index.build(dump_path=dump)
    report = venue_index.build(dump_path=dump, scope="catalog")
    assert report.mode == "full"


def test_churn_forces_full(tmp_path, monkeypatch):
    monkeypatch.setattr(venue_index, "DBLP_INDEX_PATH", tmp_path / "index.sqlite")
    venue_index.build(dump_path=_write_dump(tmp_path / "d1.gz", _D12))
    replacement = "<dblp>" + "".join(
        _bulk_rec(f"B{i:02d}", f"Wholesale Replacement Number {i:02d}")
        for i in range(12)
    ) + "</dblp>"
    report = venue_index.build(dump_path=_write_dump(tmp_path / "d3.gz", replacement))
    assert report.mode == "full"
    assert report.kept == 12


def test_schema_mismatch_forces_full(tmp_path, monkeypatch):
    import sqlite3

    monkeypatch.setattr(venue_index, "DBLP_INDEX_PATH", tmp_path / "index.sqlite")
    dump = _write_dump(tmp_path / "d1.gz", _D12)
    venue_index.build(dump_path=dump)
    db = sqlite3.connect(tmp_path / "index.sqlite")
    db.execute("UPDATE meta SET value = '999' WHERE key = 'schema_version'")
    db.commit()
    db.close()
    report = venue_index.build(dump_path=dump)
    assert report.mode == "full"


class _StubClient:
    pass


def test_resolve_persists_to_cache(index):
    init_db()
    venues.clear_caches()
    name = "FOOBS"
    payload = {
        "results": [
            {
                "id": "https://openalex.org/S123",
                "display_name": "Foo Conference on Bar Systems (FOOBS)",
                "type": "conference",
                "works_count": 500,
            }
        ]
    }

    def fake_request(_client, _path, _params):
        return payload

    original = venues.openalex_request
    venues.openalex_request = fake_request
    try:
        found = venues.resolve(name, client=_StubClient())
        assert found is not None and found.openalex_source_id == "S123"
        with db_session() as db:
            row = db.execute(
                "SELECT venue_key, source_id FROM venue_resolve_cache WHERE name_norm = ?",
                ("foobs",),
            ).fetchone()
        assert row["source_id"] == "S123"

        # Second resolve is served from the persisted cache, no network.
        def forbidden(_client, _path, _params):
            raise AssertionError("network hit while a cached resolve exists")

        venues._RESOLVE_CACHE.clear()
        venues.openalex_request = forbidden
        again = venues.resolve(name, client=_StubClient())
        assert again is not None and again.openalex_source_id == "S123"
        assert again.in_registry is False

        # TTL expiry: stale rows are ignored and re-resolve against the stub.
        stale = (
            datetime.now(timezone.utc) - timedelta(days=venues.VENUE_RESOLVE_TTL_DAYS + 5)
        ).isoformat(timespec="seconds")
        with db_session() as db:
            db.execute(
                "UPDATE venue_resolve_cache SET resolved_at = ? WHERE name_norm = ?",
                (stale, "foobs"),
            )
        venues.clear_caches()
        venues.openalex_request = lambda _client, _path, _params: {"results": []}
        assert venues.resolve(name, client=_StubClient()) is None
    finally:
        venues.openalex_request = original
        venues.clear_caches()
