from __future__ import annotations

import secrets
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile

from app.config import TMP_DIR
from app.db import get_db
from app.schemas import PdfAttachRequest
from app.services.pdf import (
    InvalidPdfError,
    PdfTooLargeError,
    TitleMismatchError,
    attach_pdf,
    extract_pdf_info,
    find_candidates,
    save_upload_to_temp,
)

router = APIRouter(prefix="/pdf-import", tags=["pdf-import"])


@router.post("/analyze")
async def analyze_pdf(
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    token = secrets.token_hex(16)
    tmp_path = None
    try:
        tmp_path, filename = await save_upload_to_temp(file, token)
        info = extract_pdf_info(tmp_path)
        candidates = find_candidates(conn, info["title"], info.get("doi"))
        return {
            "token": token,
            "filename": filename,
            "extracted": info,
            "candidates": candidates,
        }
    except PdfTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InvalidPdfError as exc:
        if tmp_path:
            tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/attach")
def attach_imported_pdf(
    payload: PdfAttachRequest,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    tmp_path = TMP_DIR / f"{payload.token}.pdf"
    if not tmp_path.exists():
        raise HTTPException(
            status_code=410,
            detail="临时 PDF 已过期，请重新上传文件。",
        )
    try:
        return attach_pdf(
            conn,
            payload.paper_id,
            tmp_path,
            payload.filename or "imported.pdf",
            force=payload.force,
        )
    except TitleMismatchError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "title_mismatch",
                "message": "PDF 首页标题与所选文献差异较大，请确认。",
                "extracted_title": exc.extracted_title,
                "similarity": exc.similarity,
            },
        ) from exc
    except InvalidPdfError as exc:
        tmp_path.unlink(missing_ok=True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
