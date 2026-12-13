"""Local DBLP index over the official XML dump.

Design: docs/DESIGN_DISCOVERY.md §5/§6.2/§8.1. The dump
(``https://dblp.org/xml/dblp.xml.gz``, CC0, ~1.1 GB, regenerated daily) is the
only DBLP route that is not behind Anubis — the search API and the SPARQL
endpoint serve a bot challenge, so they are never fetched. ``scripts/`` owns
fetching the dump; this module owns parsing it into a sqlite database and
querying that database:

- ``build`` updates the index from a dump: when a compatible index exists, an
  **incremental ``mdate`` diff** upserts changed records and deletes merged
  ones in a single transaction; otherwise a full rebuild streams the dump with
  ``iterparse`` into a temp database moved into place with ``os.replace`` (a
  crashed full build never leaves a half written index behind);
- ``enumerate`` lists a venue's papers (volume patterns, optional title FTS);
- ``lookup_dois`` resolves DOIs back to dump records (registry generation).

``catalog`` scope keeps only venues present in the registry (tens of MB);
``all`` — the default, because the registry itself is generated from the
index — keeps every conference/journal article in the dump (GBs).
"""

from __future__ import annotations

import gzip
import html
import json
import os
import re
import sqlite3
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.config import DBLP_DUMP_PATH, DBLP_INDEX_PATH, DBLP_INDEX_SCOPE, DBLP_MAX_AGE_DAYS
from app.services.openalex import normalize_doi
from app.services.venues import load_registry

SCHEMA_VERSION = "1"
RECORD_TAGS = {"inproceedings", "article"}
_INSERT_BATCH = 2000
_PROGRESS_EVERY = 25_000  # parse-progress tick（此前 200k，前 30 s 进度条不动）
_QUERY_TOKEN_RE = re.compile(r"[a-z0-9]{2,}")
_FTS_QUERY_LIMIT = 500
_ENUMERATE_LIMIT = 5000
# Booktitle markers of sibling volumes sharing the venue key (measured on the
# real dump, §6.2: "ICSE (Companion Volume)" / "ICSE (Workshops)" live under
# conf/icse). SQL LIKE patterns, ASCII case-insensitive.
_COMPANION_MARKS = (
    "companion",
    "workshop",
    "poster",
    "demo",
    "tutorial",
    "doctoral",
    "panel",
)

_SCHEMA = """
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE pubs (
    key TEXT UNIQUE NOT NULL,
    venue_key TEXT NOT NULL,
    volume_key TEXT NOT NULL,
    year INTEGER NOT NULL,
    title TEXT NOT NULL,
    authors TEXT NOT NULL,
    booktitle TEXT,
    journal TEXT,
    doi TEXT,
    ee TEXT,
    mdate TEXT NOT NULL
);
CREATE INDEX idx_pubs_venue_year ON pubs(venue_key, year);
CREATE INDEX idx_pubs_volume ON pubs(volume_key);
CREATE INDEX idx_pubs_doi ON pubs(doi) WHERE doi IS NOT NULL;
CREATE VIRTUAL TABLE pubs_fts USING fts5(
    title,
    content='pubs',
    content_rowid='rowid',
    tokenize='porter unicode61'
);
"""


@dataclass(frozen=True)
class BuildReport:
    scope: str
    dump_records: int
    kept: int
    duration_s: float
    etag: str | None = None
    dump_date: str | None = None
    built_at: str = ""
    mode: str = "full"  # "full" | "incremental" (mdate diff) | "unchanged" (ETag hit)
    inserted: int = 0
    updated: int = 0
    deleted: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "dump_records": self.dump_records,
            "kept": self.kept,
            "duration_s": round(self.duration_s, 1),
            "etag": self.etag,
            "dump_date": self.dump_date,
            "built_at": self.built_at,
            "mode": self.mode,
            "inserted": self.inserted,
            "updated": self.updated,
            "deleted": self.deleted,
        }


def index_path() -> Path:
    return DBLP_INDEX_PATH


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _read_meta(db: sqlite3.Connection) -> dict[str, str]:
    try:
        rows = db.execute("SELECT key, value FROM meta").fetchall()
    except sqlite3.OperationalError:
        return {}
    return {str(key): str(value) for key, value in rows}


def _connect_ro() -> sqlite3.Connection | None:
    if not DBLP_INDEX_PATH.exists():
        return None
    db = sqlite3.connect(f"file:{DBLP_INDEX_PATH}?mode=ro", uri=True)
    db.execute("SELECT 1 FROM pubs LIMIT 1")  # raises if the schema is absent
    return db


def status() -> dict[str, Any]:
    """Index freshness for the API and the build script."""
    result: dict[str, Any] = {
        "status": "missing",
        "path": str(DBLP_INDEX_PATH),
        "max_age_days": DBLP_MAX_AGE_DAYS,
    }
    try:
        db = _connect_ro()
    except sqlite3.Error:
        db = None
    if db is None:
        return result
    try:
        meta = _read_meta(db)
    finally:
        db.close()
    if not meta:
        return result
    age_days: float | None = None
    try:
        built = datetime.fromisoformat(meta["built_at"])
        age_days = max(
            0.0, (datetime.now(timezone.utc) - built).total_seconds() / 86400
        )
    except (KeyError, ValueError):
        pass
    fresh = age_days is not None and age_days <= DBLP_MAX_AGE_DAYS
    result.update(
        status="ready" if fresh else "stale",
        built_at=meta.get("built_at"),
        age_days=round(age_days, 1) if age_days is not None else None,
        record_count=int(meta.get("record_count") or 0),
        dump_records=int(meta.get("dump_records") or 0),
        dump_date=meta.get("dump_date"),
        etag=meta.get("etag"),
        scope=meta.get("scope"),
    )
    return result


def _check_no_entities(dump_path: Path) -> None:
    """Reject DTD entity *declarations* at byte level: Billion-laughs
    expansion must never reach the XML parser (§6.2). DBLP publishes without a
    DTD; it only *references* HTML entities like ``&uuml;``, which
    ``_entity_safe_chunks`` neutralizes."""
    with gzip.open(dump_path, "rb") as handle:
        head = handle.read(1 << 16)
    if b"<!ENTITY" in head or b"<!DOCTYPE" in head and b"ENTITY" in head:
        raise ValueError(f"{dump_path}: DTD entity declarations are not allowed")


_ENTITY_RE = re.compile(rb"&([A-Za-z][A-Za-z0-9]{1,31});")
_PREDEFINED_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}
# "&" + up to 31 name chars + ";" — no reference may ever be split at a seam.
_ENTITY_SPAN = 33
_READ_SIZE = 1 << 22


def _entity_safe_chunks(dump_path: Path) -> Any:
    """Yield decompressed chunks in which undeclared entity *references*
    (``&uuml;``) are escaped to literal text (``&amp;uuml;``) — otherwise the
    parser rejects them ("undefined entity"). The five predefined XML entities
    pass through untouched; ``_clean_text`` unescapes the literal afterwards.
    A reference that reaches the chunk seam is held back whole (from its ``&``)
    and rescanned with the next chunk — emitting a bare ``&`` would let the
    parser reassemble the reference across the seam and reject it."""
    buf = b""
    with gzip.open(dump_path, "rb") as handle:
        while True:
            chunk = handle.read(_READ_SIZE)
            if not chunk:
                yield _ENTITY_RE.sub(_escape_entity, buf)
                return
            buf += chunk
            emit = len(buf) - _ENTITY_SPAN
            if emit <= 0:
                continue
            # A reference starting near the seam may complete beyond it; the
            # last "&" without a closing ";" in that window starts one.
            amp = buf.rfind(b"&", max(0, emit - _ENTITY_SPAN + 1), emit)
            if amp != -1 and b";" not in buf[amp:emit]:
                emit = amp
            yield _ENTITY_RE.sub(_escape_entity, buf[:emit])
            buf = buf[emit:]


def _escape_entity(match: re.Match[bytes]) -> bytes:
    name = match.group(1)
    if name.lower() in _PREDEFINED_ENTITIES:
        return match.group(0)
    return b"&amp;" + name + b";"


def _clean_text(value: str | None) -> str:
    # DBLP writes HTML entities (&uuml; in Müller) without declaring a DTD;
    # the parser sees them as literal text (see _entity_safe_chunks), so the
    # final unescape restores the real characters.
    return re.sub(r"\s+", " ", html.unescape(value or "")).strip()


def _flip_author(raw: str) -> str:
    """DBLP stores ``Last, First``; the rest of the app uses ``First Last``."""
    if "," in raw:
        last, _, first = raw.partition(",")
        return f"{first.strip()} {last.strip()}".strip()
    return raw.strip()


_EE_DOI_RE = re.compile(r"^https?://(dx\.)?doi\.org/", re.IGNORECASE)


def _ee_doi(ee: str | None) -> str | None:
    """DOI derived from the ``ee`` link — the dump has **no** ``<doi>``
    elements (verified 2026-12-05: zero in 8.5M records), only ``<ee>`` links.
    Guarded to doi.org URLs: other ee targets (dl.acm.org, dblp.org) must not
    leak into the doi column."""
    if ee and _EE_DOI_RE.match(ee):
        return normalize_doi(ee)
    return None


def _record_row(elem: ET.Element) -> tuple[Any, ...] | None:
    key = (elem.get("key") or "").strip()
    if not key:
        return None
    parts = key.split("/")
    if len(parts) < 2:
        return None
    year_text = _clean_text(elem.findtext("year"))
    try:
        year = int(year_text)
    except ValueError:
        return None
    if year <= 1900:
        return None
    title = _clean_text("".join(elem.find("title").itertext()) if elem.find("title") is not None else "")
    if not title:
        return None
    authors = [
        _flip_author(_clean_text(author.text))
        for author in elem.findall("author")
        if author.text
    ]
    doi = normalize_doi(_clean_text(elem.findtext("doi"))) or _ee_doi(
        _clean_text(elem.findtext("ee"))
    )
    return (
        key,
        "/".join(parts[:2]),
        "/".join(parts[:-1]),
        year,
        title,
        json.dumps(authors, ensure_ascii=False),
        _clean_text(elem.findtext("booktitle")) or None,
        _clean_text(elem.findtext("journal")) or None,
        doi or None,
        _clean_text(elem.findtext("ee")) or None,
        (elem.get("mdate") or "").strip(),
    )


def _allowed_keys() -> set[str] | None:
    keys: set[str] = set()
    for venue in load_registry().venues:
        keys.update(venue.dblp_venue_keys)
    return keys or None


def build(
    *,
    dump_path: Path | None = None,
    etag: str | None = None,
    dump_date: str | None = None,
    scope: str | None = None,
    progress: Callable[[int, int], None] | None = None,
    force_full: bool = False,
) -> BuildReport:
    """Update the index from ``dump_path`` (default ``DBLP_DUMP_PATH``).

    DBLP publishes only full snapshots — no official diffs — so incremental
    means an ``mdate`` diff against the existing index: unchanged records are
    skipped, changed ones upserted, and index keys the dump no longer contains
    (record merges/removals) deleted, all in one transaction so a crash rolls
    back to the previous index. A compatible index (same scope + schema) is
    updated in place; anything else — no index yet, scope/schema switch, or
    excessive churn — falls back to a full rebuild that swaps in atomically.
    """
    scope = (scope or DBLP_INDEX_SCOPE).strip() or DBLP_INDEX_SCOPE
    dump_path = Path(dump_path or DBLP_DUMP_PATH)
    started = time.monotonic()
    built_at = _now_iso()

    # ETag 与现有索引一致 ⇒ dump 内容不可能有变化（DBLP 只发全量快照，
    # 同一 ETag 即同一字节）。跳过整个流式解析比对——dump 文件甚至无需在盘
    # （每次成功建库后即清理）。mode 记 "unchanged" 供调用方区分消息。
    if not force_full and etag and _incremental_ready(scope):
        db = _connect_ro()
        if db is not None:
            try:
                meta = _read_meta(db)
            finally:
                db.close()
            if meta.get("etag") == etag:
                kept = int(meta.get("record_count") or 0)
                return BuildReport(
                    scope=scope,
                    dump_records=int(meta.get("dump_records") or kept),
                    kept=kept,
                    duration_s=round(time.monotonic() - started, 1),
                    etag=etag,
                    dump_date=meta.get("dump_date"),
                    built_at=built_at,
                    mode="unchanged",
                )

    if not dump_path.exists():
        raise FileNotFoundError(f"DBLP dump not found: {dump_path}")
    if scope not in {"catalog", "all"}:
        raise ValueError(f"unknown scope: {scope}")

    _check_no_entities(dump_path)
    DBLP_INDEX_PATH.parent.mkdir(parents=True, exist_ok=True)

    if not force_full and _incremental_ready(scope):
        try:
            return _build_incremental(
                dump_path=dump_path,
                etag=etag,
                dump_date=dump_date,
                scope=scope,
                built_at=built_at,
                started=started,
                progress=progress,
            )
        except Exception as exc:
            print(
                f"venue_index: incremental update failed, rebuilding fully: {exc}",
                flush=True,
            )
    return _build_full(
        dump_path=dump_path,
        etag=etag,
        dump_date=dump_date,
        scope=scope,
        built_at=built_at,
        started=started,
        progress=progress,
    )


def _incremental_ready(scope: str) -> bool:
    try:
        db = _connect_ro()
    except sqlite3.Error:
        return False
    if db is None:
        return False
    try:
        meta = _read_meta(db)
    finally:
        db.close()
    return meta.get("schema_version") == SCHEMA_VERSION and meta.get("scope") == scope


def _build_full(
    *,
    dump_path: Path,
    etag: str | None,
    dump_date: str | None,
    scope: str,
    built_at: str,
    started: float,
    progress: Callable[[int, int], None] | None,
) -> BuildReport:
    allowed = None if scope == "all" else _allowed_keys()
    tmp_path = DBLP_INDEX_PATH.with_name(DBLP_INDEX_PATH.name + ".tmp")
    for stale in (tmp_path, tmp_path.with_name(tmp_path.name + "-wal"), tmp_path.with_name(tmp_path.name + "-shm")):
        stale.unlink(missing_ok=True)

    db = sqlite3.connect(tmp_path)
    chunks: Any = None
    kept = 0
    seen = 0
    try:
        db.executescript(_SCHEMA)
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("PRAGMA synchronous=OFF")
        insert_sql = (
            "INSERT INTO pubs(key, venue_key, volume_key, year, title, authors,"
            " booktitle, journal, doi, ee, mdate) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
        )
        batch: list[tuple[Any, ...]] = []
        chunks = _entity_safe_chunks(dump_path)
        parser = ET.XMLPullParser(events=("start", "end"))
        root: ET.Element | None = None
        for chunk in chunks:
            parser.feed(chunk)
            for event, elem in parser.read_events():
                if root is None:
                    root = elem
                if event != "end" or elem.tag not in RECORD_TAGS:
                    continue
                seen += 1
                row = _record_row(elem)
                elem.clear()
                root.clear()  # drop already parsed siblings; keep memory flat
                if row is None:
                    continue
                if allowed is not None and row[1] not in allowed:
                    continue
                batch.append(row)
                kept += 1
                if len(batch) >= _INSERT_BATCH:
                    db.executemany(insert_sql, batch)
                    batch.clear()
                if progress and kept % _PROGRESS_EVERY == 0:
                    db.commit()
                    progress(seen, kept)
        parser.close()  # raises on malformed XML
        if batch:
            db.executemany(insert_sql, batch)
        db.commit()
        db.execute("INSERT INTO pubs_fts(pubs_fts) VALUES('rebuild')")
        db.executemany(
            "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
            [
                ("schema_version", SCHEMA_VERSION),
                ("built_at", built_at),
                ("etag", etag or ""),
                ("record_count", str(kept)),
                ("dump_records", str(seen)),
                ("dump_date", dump_date or ""),
                ("scope", scope),
            ],
        )
        db.commit()
        check = db.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            raise RuntimeError(f"index integrity check failed: {check}")
        db.close()
        os.replace(tmp_path, DBLP_INDEX_PATH)
    except BaseException:
        if chunks is not None:
            chunks.close()  # generator close releases the gzip file handle
        db.close()
        tmp_path.unlink(missing_ok=True)
        raise

    report = BuildReport(
        scope=scope,
        dump_records=seen,
        kept=kept,
        duration_s=time.monotonic() - started,
        etag=etag,
        dump_date=dump_date,
        built_at=built_at,
        mode="full",
    )
    return report


# Beyond this share of changed records the full rebuild is cheaper and safer.
_CHURN_RATIO = 0.4
_TOMBSTONE_BATCH = 50


def _build_incremental(
    *,
    dump_path: Path,
    etag: str | None,
    dump_date: str | None,
    scope: str,
    built_at: str,
    started: float,
    progress: Callable[[int, int], None] | None,
) -> BuildReport:
    allowed = None if scope == "all" else _allowed_keys()
    db = sqlite3.connect(DBLP_INDEX_PATH)
    db.isolation_level = None  # explicit BEGIN/COMMIT around the whole pass
    # key -> stored mdate; popping entries while the dump streams by doubles
    # as deletion detection — leftovers are keys the dump no longer contains.
    seen: dict[str, str] = {}
    for key, mdate in db.execute("SELECT key, mdate FROM pubs"):
        seen[key] = mdate
    insert_sql = (
        "INSERT INTO pubs(key, venue_key, volume_key, year, title, authors,"
        " booktitle, journal, doi, ee, mdate) VALUES(?,?,?,?,?,?,?,?,?,?,?)"
    )
    update_sql = (
        "UPDATE pubs SET venue_key=?, volume_key=?, year=?, title=?, authors=?,"
        " booktitle=?, journal=?, doi=?, ee=?, mdate=? WHERE key=?"
    )
    parser = ET.XMLPullParser(("start", "end"))
    root: ET.Element | None = None
    chunks: Any = None
    dump_records = 0
    inserts: list[tuple[Any, ...]] = []
    updates: list[tuple[Any, ...]] = []
    try:
        chunks = _entity_safe_chunks(dump_path)
        for chunk in chunks:
            parser.feed(chunk)
            for event, elem in parser.read_events():
                if root is None:
                    root = elem
                if event != "end" or elem.tag not in RECORD_TAGS:
                    continue
                dump_records += 1
                row = _record_row(elem)
                elem.clear()
                root.clear()
                if row is None:
                    continue
                if allowed is not None and row[1] not in allowed:
                    continue
                old = seen.pop(row[0], None)
                if old is not None and old == row[10]:
                    continue
                if old is None:
                    inserts.append(row)
                else:
                    updates.append(row)
                if progress and dump_records % _PROGRESS_EVERY == 0:
                    progress(dump_records, len(inserts) + len(updates))
        parser.close()  # raises on malformed XML

        changed = len(inserts) + len(updates) + len(seen)
        if dump_records and changed > dump_records * _CHURN_RATIO:
            raise RuntimeError(
                f"churn {changed:,}/{dump_records:,} too large for an incremental update"
            )

        db.execute("BEGIN")
        inserted = updated = deleted = 0
        for row in inserts:
            cursor = db.execute(insert_sql, row)
            db.execute(
                "INSERT INTO pubs_fts(rowid, title) VALUES(?, ?)",
                (cursor.lastrowid, row[4]),
            )
            inserted += 1
        for row in updates:
            old_row = db.execute(
                "SELECT rowid, title FROM pubs WHERE key = ?", (row[0],)
            ).fetchone()
            if old_row is not None:  # external-content FTS needs the old value
                db.execute(
                    "INSERT INTO pubs_fts(pubs_fts, rowid, title) VALUES('delete', ?, ?)",
                    (old_row[0], old_row[1]),
                )
                db.execute(
                    "INSERT INTO pubs_fts(rowid, title) VALUES(?, ?)",
                    (old_row[0], row[4]),
                )
            db.execute(update_sql, (*row[1:], row[0]))
            updated += 1
        # Record merges/removals: keys still in ``seen`` are gone from the dump.
        tombstones = list(seen)
        for start in range(0, len(tombstones), _TOMBSTONE_BATCH):
            batch = tombstones[start:start + _TOMBSTONE_BATCH]
            placeholders = ",".join("?" * len(batch))
            for rowid, title in db.execute(
                f"SELECT rowid, title FROM pubs WHERE key IN ({placeholders})", batch
            ):
                db.execute(
                    "INSERT INTO pubs_fts(pubs_fts, rowid, title) VALUES('delete', ?, ?)",
                    (rowid, title),
                )
            db.execute(f"DELETE FROM pubs WHERE key IN ({placeholders})", batch)
            deleted += len(batch)

        count = db.execute("SELECT COUNT(*) FROM pubs").fetchone()[0]
        db.executemany(
            "INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
            [
                ("schema_version", SCHEMA_VERSION),
                ("built_at", built_at),
                ("etag", etag or ""),
                ("record_count", str(count)),
                ("dump_records", str(dump_records)),
                ("dump_date", dump_date or ""),
                ("scope", scope),
                ("mode", "incremental"),
            ],
        )
        check = db.execute("PRAGMA integrity_check").fetchone()
        if not check or check[0] != "ok":
            raise RuntimeError(f"index integrity check failed: {check}")
        db.execute("COMMIT")
    except BaseException:
        if chunks is not None:
            chunks.close()  # generator close releases the gzip file handle
        try:
            db.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        db.close()
        raise
    db.close()
    return BuildReport(
        scope=scope,
        dump_records=dump_records,
        kept=count,
        duration_s=time.monotonic() - started,
        etag=etag,
        dump_date=dump_date,
        built_at=built_at,
        mode="incremental",
        inserted=inserted,
        updated=updated,
        deleted=deleted,
    )


def _row_to_pub(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "dblp_key": row[0],
        "venue_key": row[1],
        "volume_key": row[2],
        "year": row[3],
        "title": row[4],
        "authors": json.loads(row[5]),
        "booktitle": row[6],
        "journal": row[7],
        "doi": row[8],
        "ee": row[9],
    }


def _match_tokens(keywords: list[str] | tuple[str, ...] | None) -> list[str]:
    """Keyword phrases → lowercase FTS tokens (deduped, ≤12)."""
    tokens: list[str] = []
    for keyword in keywords or []:
        for token in _QUERY_TOKEN_RE.findall(str(keyword).lower()):
            if len(token) >= 2 and token not in tokens:
                tokens.append(token)
    return tokens[:12]


def enumerate(
    venue_keys: list[str] | tuple[str, ...],
    *,
    year_from: int | None = None,
    year_to: int | None = None,
    volume_keys: list[str] | tuple[str, ...] | None = None,
    query: str | None = None,
    must_keywords: list[str] | tuple[str, ...] | None = None,
    any_keywords: list[str] | tuple[str, ...] | None = None,
    limit: int | None = None,
    exclude_companion: bool = False,
) -> list[dict[str, Any]]:
    """Papers of the given venues (optionally pinned volumes / years), ranked
    by bm25 when query keywords are given, newest first otherwise.

    Keyword semantics: ``must_keywords`` are AND-ed at token level,
    ``any_keywords`` are OR-ed, and the two buckets combine as
    ``(must…) AND (any…)`` — the search pipeline's two-bucket model.
    ``query`` is the legacy flat-OR form (tokens OR-ed); explicit buckets take
    precedence when either is non-empty.

    ``exclude_companion`` drops Companion/Workshop/Poster/Demo/Tutorial/Doctoral
    volumes by booktitle text (design §6.2): the dump's keys are flat, so the
    ICSE main proceedings and its companion volumes share ``conf/icse`` and
    only the booktitle tells them apart ("ICSE (Companion Volume)",
    "ICSE (Workshops)"). LIKE is case-insensitive for ASCII.
    """
    keys = [str(key) for key in venue_keys if key]
    if not keys:
        return []
    limit = min(max(1, int(limit or _ENUMERATE_LIMIT)), _ENUMERATE_LIMIT)
    sql = (
        "SELECT p.key, p.venue_key, p.volume_key, p.year, p.title, p.authors,"
        " p.booktitle, p.journal, p.doi, p.ee FROM pubs p"
    )
    params: list[Any] = []
    where = [f"p.venue_key IN ({','.join('?' * len(keys))})"]
    params.extend(keys)
    if exclude_companion:
        where.append(
            "(p.booktitle IS NULL OR "
            + " AND ".join("p.booktitle NOT LIKE ?" for _ in _COMPANION_MARKS)
            + ")"
        )
        params.extend(f"%{mark}%" for mark in _COMPANION_MARKS)
    if volume_keys:
        vols = [str(volume) for volume in volume_keys if volume]
        if vols:
            where.append(f"p.volume_key IN ({','.join('?' * len(vols))})")
            params.extend(vols)
    if year_from is not None:
        where.append("p.year >= ?")
        params.append(int(year_from))
    if year_to is not None:
        where.append("p.year <= ?")
        params.append(int(year_to))
    must_tokens = _match_tokens(must_keywords)
    any_tokens = _match_tokens(any_keywords)
    match_expr = ""
    if must_tokens or any_tokens:
        parts: list[str] = []
        if must_tokens:
            parts.append("(" + " AND ".join(f'"{token}"' for token in must_tokens) + ")")
        if any_tokens:
            parts.append("(" + " OR ".join(f'"{token}"' for token in any_tokens) + ")")
        match_expr = " AND ".join(parts)
    elif query:
        tokens = _match_tokens([query])
        if not tokens:
            return []
        match_expr = " OR ".join(f'"{token}"' for token in tokens)
    sql += " JOIN pubs_fts f ON f.rowid = p.rowid" if match_expr else ""
    if match_expr:
        where.append("pubs_fts MATCH ?")
        params.append(match_expr)
    sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY " + ("bm25(pubs_fts)" if match_expr else "p.year DESC, p.rowid DESC")
    sql += f" LIMIT {int(limit)}"
    try:
        db = _connect_ro()
    except sqlite3.Error:
        return []
    if db is None:
        return []
    try:
        return [_row_to_pub(row) for row in db.execute(sql, params)]
    finally:
        db.close()


def lookup_dois(dois: list[str] | tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """Dump records for normalized DOIs (registry generation's anchor)."""
    wanted: dict[str, None] = {}
    for doi in dois:
        normalized = normalize_doi(str(doi or ""))
        if normalized:
            wanted.setdefault(normalized, None)
    found: dict[str, dict[str, Any]] = {}
    if not wanted:
        return found
    chunk: list[str] = []
    chunks = [chunk]
    for doi in wanted:
        chunk.append(doi)
        if len(chunk) >= 50:
            chunk = []
            chunks.append(chunk)
    sql = (
        "SELECT key, venue_key, volume_key, year, title, authors, booktitle,"
        " journal, doi, ee FROM pubs WHERE doi IN ({placeholders})"
    )
    try:
        db = _connect_ro()
    except sqlite3.Error:
        return found
    if db is None:
        return found
    try:
        for group in chunks:
            if not group:
                continue
            for row in db.execute(sql.format(placeholders=",".join("?" * len(group))), group):
                found[row[8]] = _row_to_pub(row)  # type: ignore[index]
    finally:
        db.close()
    return found


def is_indexed(venue_key: str) -> bool:
    try:
        db = _connect_ro()
    except sqlite3.Error:
        return False
    if db is None:
        return False
    try:
        row = db.execute("SELECT 1 FROM pubs WHERE venue_key = ? LIMIT 1", (venue_key,)).fetchone()
        return row is not None
    finally:
        db.close()
