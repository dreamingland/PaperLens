from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.config import TMP_DIR
from app.db import get_db
from app.schemas import PdfFetchCancelRequest, PdfFetchConfirmRequest
from app.services.jobs import create_job, start_pdf_fetch_job
from app.services.pdf import (
    InvalidPdfError,
    PdfTooLargeError,
    TitleMismatchError,
    attach_pdf,
)

router = APIRouter(prefix="/papers", tags=["pdf-fetch"])


def _paper_exists(conn: sqlite3.Connection, paper_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT id, pdf_status FROM papers WHERE id = ?", (paper_id,)
    ).fetchone()


def _load_candidate(paper_id: str, token: str) -> tuple[Any, Any]:
    pdf_path = TMP_DIR / f"{token}.pdf"
    meta_path = TMP_DIR / f"{token}.json"
    if not pdf_path.exists() or not meta_path.exists():
        raise HTTPException(
            status_code=410,
            detail="候选 PDF 已过期，请重新发起获取。",
        )
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise HTTPException(status_code=410, detail="候选 PDF 元数据无效。") from exc
    if meta.get("paper_id") != paper_id:
        raise HTTPException(status_code=410, detail="候选 PDF 与文献不匹配。")
    return meta, pdf_path


@router.post("/{paper_id}/pdf/fetch")
async def start_pdf_fetch(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    paper = _paper_exists(conn, paper_id)
    if paper is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    if paper["pdf_status"] == "local":
        raise HTTPException(
            status_code=409,
            detail="该文献已有本地 PDF。如需替换，请先移除或使用上传替换。",
        )

    running = conn.execute(
        """
        SELECT id FROM jobs WHERE paper_id = ? AND kind = 'fetch_pdf'
          AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1
        """,
        (paper_id,),
    ).fetchone()
    if running:
        return {"job_id": running["id"], "existing": True}

    job_id = create_job(conn, paper_id, "fetch_pdf")
    start_pdf_fetch_job(paper_id, job_id)
    return {"job_id": job_id, "existing": False}


@router.post("/{paper_id}/pdf/fetch/confirm")
def confirm_fetched_pdf(
    paper_id: str,
    payload: PdfFetchConfirmRequest,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    meta, pdf_path = _load_candidate(paper_id, payload.token)
    meta_path = TMP_DIR / f"{payload.token}.json"
    try:
        result = attach_pdf(
            conn,
            paper_id,
            pdf_path,
            meta.get("filename") or "fetched.pdf",
            force=payload.force,
            provenance=meta.get("provenance") or {},
        )
    except TitleMismatchError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "title_mismatch",
                "message": "PDF 首页标题与文献标题差异较大，请确认。",
                "extracted_title": exc.extracted_title,
                "similarity": exc.similarity,
            },
        ) from exc
    except (InvalidPdfError, PdfTooLargeError) as exc:
        pdf_path.unlink(missing_ok=True)
        meta_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    meta_path.unlink(missing_ok=True)
    return result


@router.post("/{paper_id}/pdf/fetch/cancel")
def cancel_fetched_pdf(
    paper_id: str,
    payload: PdfFetchCancelRequest,
) -> dict[str, Any]:
    try:
        _load_candidate(paper_id, payload.token)
    except HTTPException:
        return {"ok": True}
    (TMP_DIR / f"{payload.token}.pdf").unlink(missing_ok=True)
    (TMP_DIR / f"{payload.token}.json").unlink(missing_ok=True)
    return {"ok": True}
