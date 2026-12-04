from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timezone
from typing import Any


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def make_paper_id(source_key: str) -> str:
    digest = hashlib.sha1(source_key.encode("utf-8")).hexdigest()[:12]
    return f"p_{digest}"


def normalize_title(title: str) -> str:
    text = title.lower()
    text = re.sub(r"[^\w一-鿿]+", " ", text, flags=re.UNICODE)
    return re.sub(r"\s+", " ", text).strip()


def clean_markdown(text: str) -> str:
    text = (text or "").replace("\\|", "|")
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = text.replace("**", "").replace("__", "").replace("`", "")
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    return re.sub(r"\s+", " ", text).strip()


def shorten_text(text: str, limit: int = 120) -> str:
    text = clean_markdown(text)
    if len(text) <= limit:
        return text
    head = text[:limit]
    cut = max(head.rfind(mark) for mark in "。；;.!？!?")
    if cut >= int(limit * 0.45):
        return head[: cut + 1].strip()
    space = head.rfind(" ")
    if space >= int(limit * 0.6):
        return head[:space].rstrip(",，;；") + "…"
    return head.rstrip() + "…"


def split_authors(raw: str) -> list[str]:
    raw = clean_markdown(raw)
    if not raw:
        return []
    parts = [part.strip() for part in re.split(r"[,，、]", raw) if part.strip()]
    return parts


def upsert_venue(conn: sqlite3.Connection, venue: dict[str, Any]) -> None:
    from app.services.ccf import classify_venue, load_catalog

    values = (
        venue["id"],
        venue["name"],
        venue["year"],
        venue["display_order"],
        venue.get("color"),
    )
    if load_catalog().available:
        field, rank = classify_venue(venue["name"])
        conn.execute(
            """
            INSERT INTO venues(id, name, year, display_order, color, field, ccf_rank)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET
                name = excluded.name,
                year = excluded.year,
                display_order = excluded.display_order,
                color = excluded.color,
                field = excluded.field,
                ccf_rank = excluded.ccf_rank
            """,
            (*values, field, rank),
        )
        return
    conn.execute(
        """
        INSERT INTO venues(id, name, year, display_order, color)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            name = excluded.name,
            year = excluded.year,
            display_order = excluded.display_order,
            color = excluded.color
        """,
        values,
    )


def upsert_paper(conn: sqlite3.Connection, data: dict[str, Any]) -> str:
    """Insert/update metadata while preserving user-owned state and local PDF."""
    source_key = data["source_key"]
    existing = conn.execute(
        "SELECT * FROM papers WHERE source_key = ?", (source_key,)
    ).fetchone()

    authors = data.get("authors") or []
    tags = data.get("tags") or []
    links = data.get("links") or []
    now = now_iso()

    provenance = data.get("provenance") or {}
    if existing and isinstance(provenance, dict):
        # User-owned fetch/discovery provenance must survive re-seeding.
        try:
            old_provenance = json.loads(existing["provenance_json"] or "{}")
        except (TypeError, ValueError):
            old_provenance = {}
        if isinstance(old_provenance, dict):
            for preserved_key in ("pdf_fetch", "discovery"):
                if isinstance(old_provenance.get(preserved_key), dict):
                    provenance = {
                        **provenance,
                        preserved_key: old_provenance[preserved_key],
                    }

    payload = {
        "venue_id": data["venue_id"],
        "title": data["title"],
        "title_norm": normalize_title(data["title"]),
        "authors_json": json.dumps(authors, ensure_ascii=False),
        "authors_raw": data.get("authors_raw") or ", ".join(authors),
        "abstract": data.get("abstract"),
        "summary_short": data.get("summary_short"),
        "core_content": data.get("core_content"),
        "track": data.get("track"),
        "session": data.get("session"),
        "relevance": data.get("relevance", "core"),
        "is_recommended": 1 if data.get("is_recommended") else 0,
        "tags_json": json.dumps(tags, ensure_ascii=False),
        "source": data.get("source", "manual"),
        "doi": data.get("doi"),
        "arxiv_id": data.get("arxiv_id"),
        "external_url": data.get("external_url"),
        "links_json": json.dumps(links, ensure_ascii=False),
        "needs_review": 1 if data.get("needs_review") else 0,
        "provenance_json": json.dumps(provenance, ensure_ascii=False),
        "updated_at": now,
    }

    if existing:
        paper_id = existing["id"]
        assignments = ", ".join(f"{key} = ?" for key in payload)
        values = list(payload.values()) + [paper_id]
        try:
            conn.execute(f"UPDATE papers SET {assignments} WHERE id = ?", values)
        except sqlite3.IntegrityError:
            payload["doi"] = None
            assignments = ", ".join(f"{key} = ?" for key in payload)
            values = list(payload.values()) + [paper_id]
            conn.execute(f"UPDATE papers SET {assignments} WHERE id = ?", values)

        if data.get("pdf_path") and existing["pdf_status"] != "local":
            conn.execute(
                """
                UPDATE papers SET pdf_status = 'local', pdf_path = ?, pdf_filename = ?,
                    pdf_sha256 = ?, page_count = ?
                WHERE id = ?
                """,
                (
                    data["pdf_path"],
                    data.get("pdf_filename"),
                    data.get("pdf_sha256"),
                    data.get("page_count"),
                    paper_id,
                ),
            )
        return paper_id

    paper_id = data.get("id") or make_paper_id(source_key)
    conn.execute(
        """
        INSERT INTO papers(
            id, source_key, venue_id, title, title_norm, authors_json, authors_raw,
            abstract, summary_short, core_content, track, session, relevance,
            reading_status, priority, is_recommended, tags_json, source, doi,
            arxiv_id, external_url, links_json, pdf_status, pdf_path, pdf_filename,
            pdf_sha256, page_count, needs_review, provenance_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                  ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            paper_id,
            source_key,
            payload["venue_id"],
            payload["title"],
            payload["title_norm"],
            payload["authors_json"],
            payload["authors_raw"],
            payload["abstract"],
            payload["summary_short"],
            payload["core_content"],
            payload["track"],
            payload["session"],
            payload["relevance"],
            data.get("reading_status", "unread"),
            data.get("priority", 3),
            payload["is_recommended"],
            payload["tags_json"],
            payload["source"],
            payload["doi"],
            payload["arxiv_id"],
            payload["external_url"],
            payload["links_json"],
            "local" if data.get("pdf_path") else "none",
            data.get("pdf_path"),
            data.get("pdf_filename"),
            data.get("pdf_sha256"),
            data.get("page_count"),
            payload["needs_review"],
            payload["provenance_json"],
            now,
            now,
        ),
    )
    return paper_id
