"""paper_enrich_cache (docs/DESIGN_DISCOVERY.md §6.4).

One external enrichment per candidate across search / follow-up / reference
expansion / import. Key priority: DOI → arXiv id → normalized title + year
(``title:<norm>:<year>``) so preprints and DOIs of the same paper share one
entry as soon as identifiers are known. TTL 30 days
(``PAPERLENS_ENRICH_CACHE_TTL_DAYS``).

Concurrency rule (§6.4): thread-pool workers never touch this table — reads
happen once before fan-out and writes happen on the main thread after each
gather, so four enrichment workers cannot collide on the SQLite lock.
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import Any

from app.config import ENRICH_CACHE_TTL_DAYS
from app.db import db_session
from app.seed.common import normalize_title

_ARXIV_VERSION_RE = re.compile(r"v\d+$")


def cache_key(
    *,
    doi: str | None = None,
    arxiv_id: str | None = None,
    title: str | None = None,
    year: int | None = None,
) -> str | None:
    normalized_doi = str(doi or "").strip().lower()
    if normalized_doi:
        return f"doi:{normalized_doi}"
    normalized_arxiv = str(arxiv_id or "").strip().lower()
    if normalized_arxiv:
        # v1/v2 of the same paper share one cache entry.
        return f"arxiv:{_ARXIV_VERSION_RE.sub('', normalized_arxiv)}"
    normalized_title = normalize_title(str(title or ""))
    if normalized_title:
        return f"title:{normalized_title}:{int(year) if year else 'na'}"
    return None


def key_for_candidate(candidate: dict[str, Any]) -> str | None:
    return cache_key(
        doi=candidate.get("doi"),
        arxiv_id=candidate.get("arxiv_id"),
        title=candidate.get("title"),
        year=candidate.get("year"),
    )


def _fresh(fetched_at: str) -> bool:
    try:
        stamp = datetime.fromisoformat(str(fetched_at))
    except ValueError:
        return False
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc) - stamp <= timedelta(days=ENRICH_CACHE_TTL_DAYS)


def load(keys: list[str] | tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """Payloads for the fresh subset of ``keys``; missing/stale keys absent.

    Best-effort: any database problem returns an empty mapping so callers
    degrade to live enrichment.
    """
    wanted = [key for key in dict.fromkeys(str(key) for key in keys or []) if key]
    found: dict[str, dict[str, Any]] = {}
    if not wanted:
        return found
    for start in range(0, len(wanted), 50):
        chunk = wanted[start : start + 50]
        placeholders = ",".join("?" * len(chunk))
        try:
            with db_session() as db:
                rows = db.execute(
                    f"SELECT key, payload, fetched_at FROM paper_enrich_cache"
                    f" WHERE key IN ({placeholders})",
                    chunk,
                ).fetchall()
        except sqlite3.Error:
            return found  # best-effort: keep whatever earlier chunks yielded
        for row in rows:
            if not _fresh(row["fetched_at"]):
                continue
            try:
                payload = json.loads(row["payload"])
            except ValueError:
                continue
            if isinstance(payload, dict):
                found[row["key"]] = payload
    return found


def store(entries: dict[str, tuple[dict[str, Any], str]]) -> None:
    """``INSERT OR REPLACE`` a batch; main thread only (§6.4). Best-effort."""
    if not entries:
        return
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rows = [
        (key, json.dumps(payload, ensure_ascii=False), source, now)
        for key, (payload, source) in entries.items()
        if key
    ]
    if not rows:
        return
    try:
        with db_session() as db:
            db.executemany(
                "INSERT OR REPLACE INTO paper_enrich_cache"
                "(key, payload, source, fetched_at) VALUES(?,?,?,?)",
                rows,
            )
            db.commit()
    except sqlite3.Error:
        pass  # the cache must never break a search
