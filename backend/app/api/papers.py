from __future__ import annotations

import json
import secrets
import sqlite3
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse

from app.db import get_db
from app.schemas import PaperPatch
from app.services.ccf import field_meta
from app.services.notes_service import search_note_paper_ids
from app.services.pdf import (
    InvalidPdfError,
    PdfTooLargeError,
    TitleMismatchError,
    attach_pdf,
    delete_paper,
    resolve_pdf_path,
    save_upload_to_temp,
    unbind_pdf,
)

router = APIRouter(prefix="/papers", tags=["papers"])

BASE_SELECT = """
SELECT p.*, v.name AS venue_name, v.year AS venue_year, v.color AS venue_color,
       v.field AS venue_field, v.ccf_rank AS venue_ccf_rank,
       EXISTS(SELECT 1 FROM guides g WHERE g.paper_id = p.id
              AND g.status = 'ready' AND g.is_current = 1) AS has_guide,
       EXISTS(SELECT 1 FROM notes n WHERE n.paper_id = p.id
              AND length(trim(n.content_md)) > 0) AS has_note
FROM papers p
JOIN venues v ON v.id = p.venue_id
"""


def _json(value: str | None, default: Any) -> Any:
    if not value:
        return default
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return default


def _serialize(row: sqlite3.Row, note_match: bool = False) -> dict[str, Any]:
    item = dict(row)
    authors = _json(item.get("authors_json"), [])
    tags = _json(item.get("tags_json"), [])
    links = _json(item.get("links_json"), [])
    provenance = _json(item.get("provenance_json"), {})
    pdf_provenance = (
        provenance.get("pdf_fetch")
        if isinstance(provenance, dict) and isinstance(provenance.get("pdf_fetch"), dict)
        else None
    )
    has_pdf = item.get("pdf_status") == "local" and bool(item.get("pdf_path"))
    venue_field = item.get("venue_field") or "other"
    venue_meta = field_meta(venue_field)
    return {
        "id": item["id"],
        "title": item["title"],
        "authors": authors,
        "authors_raw": item.get("authors_raw"),
        "venue": {
            "id": item["venue_id"],
            "name": item["venue_name"],
            "year": item["venue_year"],
            "color": item.get("venue_color"),
            "display_name": f"{item['venue_name']} {item['venue_year']}",
            "field": venue_meta.slug,
            "field_label": venue_meta.label,
            "ccf_rank": item.get("venue_ccf_rank"),
        },
        "relevance": item["relevance"],
        "track": item.get("track"),
        "session": item.get("session"),
        "summary_short": item.get("summary_short"),
        "core_content": item.get("core_content"),
        "abstract": item.get("abstract"),
        "tags": tags,
        "is_recommended": bool(item.get("is_recommended")),
        "priority": item.get("priority", 3),
        "reading_status": item.get("reading_status", "unread"),
        "needs_review": bool(item.get("needs_review")),
        "source": item.get("source"),
        "doi": item.get("doi"),
        "arxiv_id": item.get("arxiv_id"),
        "external_url": item.get("external_url"),
        "links": links,
        "pdf_status": item.get("pdf_status", "none"),
        "has_pdf": has_pdf,
        "pdf_url": f"/api/papers/{item['id']}/pdf" if has_pdf else None,
        "pdf_filename": item.get("pdf_filename"),
        "pdf_provenance": pdf_provenance if has_pdf else None,
        "page_count": item.get("page_count"),
        "has_guide": bool(item.get("has_guide")),
        "has_note": bool(item.get("has_note")),
        "note_match": note_match,
        "created_at": item.get("created_at"),
        "updated_at": item.get("updated_at"),
    }


def _filters(
    *,
    venue_id: str | None,
    field: str | None = None,
    ccf_rank: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    relevance: str | None,
    q: str | None,
    pdf: str | None,
    recommended: bool | None,
    reading_status: str | None,
    tag: str | None,
) -> tuple[list[str], list[Any]]:
    where = ["1 = 1"]
    params: list[Any] = []
    if venue_id:
        where.append("p.venue_id = ?")
        params.append(venue_id)
    if field:
        where.append("v.field = ?")
        params.append(field)
    if ccf_rank:
        ranks: list[str] = []
        include_other = False
        for value in ccf_rank.split(","):
            token = value.strip().upper()
            if token in {"A", "B", "C"}:
                ranks.append(token)
            elif token in {"OTHER", "其他"}:
                include_other = True
        clauses: list[str] = []
        if ranks:
            placeholders = ",".join("?" for _ in ranks)
            clauses.append(f"v.ccf_rank IN ({placeholders})")
            params.extend(ranks)
        if include_other:
            clauses.append("v.ccf_rank IS NULL")
        if clauses:
            where.append("(" + " OR ".join(clauses) + ")")
    if year_from is not None:
        where.append("v.year >= ?")
        params.append(year_from)
    if year_to is not None:
        where.append("v.year <= ?")
        params.append(year_to)
    if relevance:
        values = [value for value in relevance.split(",") if value]
        if values:
            placeholders = ",".join("?" for _ in values)
            where.append(f"p.relevance IN ({placeholders})")
            params.extend(values)
    if q and q.strip():
        needle = q.strip()
        where.append(
            "(instr(lower(COALESCE(p.title, '') || ' ' || COALESCE(p.authors_raw, '')"
            " || ' ' || COALESCE(p.summary_short, '') || ' ' || COALESCE(p.core_content, '')"
            " || ' ' || COALESCE(p.tags_json, '')), lower(?)) > 0"
            " OR EXISTS(SELECT 1 FROM notes n WHERE n.paper_id = p.id"
            " AND instr(lower(n.content_md), lower(?)) > 0))"
        )
        params.extend([needle, needle])
    if pdf:
        if pdf in {"local", "has"}:
            where.append("p.pdf_status = 'local'")
        elif pdf in {"none", "missing"}:
            where.append("p.pdf_status != 'local'")
        elif pdf == "external":
            where.append("p.pdf_status = 'external'")
    if recommended is not None:
        where.append("p.is_recommended = ?")
        params.append(1 if recommended else 0)
    if reading_status:
        where.append("p.reading_status = ?")
        params.append(reading_status)
    if tag:
        where.append("instr(lower(COALESCE(p.tags_json, '')), lower(?)) > 0")
        params.append(tag)
    return where, params


@router.get("")
def list_papers(
    conn: sqlite3.Connection = Depends(get_db),
    venue_id: str | None = None,
    field: str | None = None,
    ccf_rank: str | None = None,
    year_from: int | None = Query(None, ge=1900, le=2100),
    year_to: int | None = Query(None, ge=1900, le=2100),
    relevance: str | None = None,
    q: str | None = None,
    pdf: str | None = None,
    recommended: bool | None = None,
    reading_status: str | None = None,
    tag: str | None = None,
    sort: str = Query("venue"),
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=500),
) -> dict[str, Any]:
    if year_from is not None and year_to is not None and year_from > year_to:
        raise HTTPException(status_code=400, detail="year_from 不能大于 year_to")
    where, params = _filters(
        venue_id=venue_id,
        field=field,
        ccf_rank=ccf_rank,
        year_from=year_from,
        year_to=year_to,
        relevance=relevance,
        q=q,
        pdf=pdf,
        recommended=recommended,
        reading_status=reading_status,
        tag=tag,
    )
    where_sql = " AND ".join(where)

    order_map = {
        "venue": "v.display_order ASC, p.is_recommended DESC, p.priority ASC, p.title COLLATE NOCASE ASC",
        "priority": "p.priority ASC, p.is_recommended DESC, v.display_order ASC, p.title COLLATE NOCASE ASC",
        "title": "p.title COLLATE NOCASE ASC",
        "added": "p.created_at DESC, v.display_order ASC",
        "relevance": (
            "CASE p.relevance WHEN 'core' THEN 0 WHEN 'boundary' THEN 1 ELSE 2 END ASC, "
            "v.display_order ASC, p.priority ASC"
        ),
    }
    order_sql = order_map.get(sort, order_map["venue"])

    total = conn.execute(
        f"SELECT COUNT(*) FROM papers p JOIN venues v ON v.id = p.venue_id WHERE {where_sql}",
        params,
    ).fetchone()[0]

    offset = (page - 1) * page_size
    rows = conn.execute(
        f"{BASE_SELECT} WHERE {where_sql} ORDER BY {order_sql} LIMIT ? OFFSET ?",
        [*params, page_size, offset],
    ).fetchall()

    needle = q.strip() if q and q.strip() else None
    note_hits = search_note_paper_ids(conn, needle) if needle else set()

    return {
        "items": [_serialize(row, note_match=row["id"] in note_hits) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


@router.get("/{paper_id}")
def get_paper(paper_id: str, conn: sqlite3.Connection = Depends(get_db)) -> dict[str, Any]:
    row = conn.execute(f"{BASE_SELECT} WHERE p.id = ?", (paper_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    return _serialize(row)


@router.patch("/{paper_id}")
def patch_paper(
    paper_id: str,
    payload: PaperPatch,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    fields: list[str] = []
    values: list[Any] = []
    if payload.reading_status is not None:
        fields.append("reading_status = ?")
        values.append(payload.reading_status)
    if payload.priority is not None:
        fields.append("priority = ?")
        values.append(payload.priority)
    if payload.is_recommended is not None:
        fields.append("is_recommended = ?")
        values.append(1 if payload.is_recommended else 0)
    if payload.tags is not None:
        fields.append("tags_json = ?")
        values.append(json.dumps(payload.tags, ensure_ascii=False))

    if fields:
        from app.seed.common import now_iso

        fields.append("updated_at = ?")
        values.append(now_iso())
        values.append(paper_id)
        conn.execute(f"UPDATE papers SET {', '.join(fields)} WHERE id = ?", values)
        conn.commit()

    row = conn.execute(f"{BASE_SELECT} WHERE p.id = ?", (paper_id,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    return _serialize(row)


@router.post("/{paper_id}/pdf")
async def upload_paper_pdf(
    paper_id: str,
    file: UploadFile = File(...),
    force: bool = Form(False),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    tmp_path: Path | None = None
    try:
        token = secrets.token_hex(16)
        tmp_path, filename = await save_upload_to_temp(file, token)
        return attach_pdf(conn, paper_id, tmp_path, filename, force=force)
    except TitleMismatchError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "title_mismatch",
                "message": "PDF 首页标题与文献标题差异较大，请确认是否挂载。",
                "extracted_title": exc.extracted_title,
                "similarity": exc.similarity,
            },
        ) from exc
    except PdfTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InvalidPdfError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    finally:
        if tmp_path and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


@router.get("/{paper_id}/pdf")
def get_paper_pdf(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> FileResponse:
    resolved = resolve_pdf_path(conn, paper_id)
    if resolved is None:
        raise HTTPException(status_code=404, detail="该文献尚未挂载 PDF")
    path, filename = resolved
    return FileResponse(
        path,
        media_type="application/pdf",
        filename=filename,
        content_disposition_type="inline",
    )


@router.delete("/{paper_id}/pdf")
def delete_paper_pdf(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    try:
        unbind_pdf(conn, paper_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"paper_id": paper_id, "pdf_status": "none"}


@router.delete("/{paper_id}")
def remove_paper(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    try:
        return delete_paper(conn, paper_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
