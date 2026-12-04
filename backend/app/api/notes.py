from __future__ import annotations

import sqlite3
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from fastapi.responses import Response

from app.db import get_db
from app.schemas import NoteSaveRequest
from app.services import notes_service
from app.services.notes_service import (
    InvalidNoteAssetError,
    InvalidNoteImportError,
    MAX_NOTE_ASSET_BYTES,
    MAX_NOTE_IMPORT_BYTES,
    NoteAssetTooLargeError,
    NoteConflictError,
)

router = APIRouter(prefix="/papers", tags=["notes"])

_CHUNK = 1024 * 1024


async def _read_upload_bounded(upload: UploadFile, limit: int, message: str) -> bytes:
    data = bytearray()
    try:
        while True:
            chunk = await upload.read(_CHUNK)
            if not chunk:
                break
            data.extend(chunk)
            if len(data) > limit:
                raise HTTPException(status_code=413, detail=message)
    finally:
        await upload.close()
    return bytes(data)


def _commit(conn: sqlite3.Connection) -> None:
    conn.commit()


@router.get("/{paper_id}/note")
def get_note(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict:
    try:
        return notes_service.get_note(conn, paper_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.put("/{paper_id}/note")
def save_note(
    paper_id: str,
    payload: NoteSaveRequest,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    try:
        note = notes_service.save_note(
            conn,
            paper_id,
            payload.content_md,
            payload.expected_updated_at,
            force_snapshot=payload.snapshot,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NoteConflictError as exc:
        raise HTTPException(
            status_code=409,
            detail={
                "code": "conflict",
                "message": "笔记已在其他窗口更新，请选择保留哪个版本。",
                "updated_at": exc.updated_at,
                "word_count": exc.word_count,
            },
        ) from exc
    _commit(conn)
    return note


@router.get("/{paper_id}/note/revisions")
def list_revisions(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict:
    try:
        return notes_service.list_revisions(conn, paper_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{paper_id}/note/revisions/{revision_id}")
def get_revision(
    paper_id: str,
    revision_id: str,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    try:
        return notes_service.get_revision(conn, paper_id, revision_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/{paper_id}/note/revisions/{revision_id}/restore")
def restore_revision(
    paper_id: str,
    revision_id: str,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    try:
        note = notes_service.restore_revision(conn, paper_id, revision_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    _commit(conn)
    return note


@router.post("/{paper_id}/note/assets")
async def upload_note_asset(
    paper_id: str,
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    data = await _read_upload_bounded(
        file, MAX_NOTE_ASSET_BYTES, "图片超过 20MB 限制"
    )
    try:
        asset = notes_service.save_note_asset(conn, paper_id, data)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except NoteAssetTooLargeError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except InvalidNoteAssetError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _commit(conn)
    return asset


@router.post("/{paper_id}/note/import")
async def import_note(
    paper_id: str,
    file: UploadFile = File(...),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    filename = (file.filename or "").lower()
    content_type = (file.content_type or "").lower()
    if not filename.endswith((".md", ".markdown")) and "markdown" not in content_type:
        raise HTTPException(status_code=400, detail="仅支持导入 .md 文件")
    data = await _read_upload_bounded(
        file, MAX_NOTE_IMPORT_BYTES, "Markdown 文件超过 5MB 限制"
    )
    try:
        text = notes_service.decode_markdown_upload(data)
        note = notes_service.import_note_content(conn, paper_id, text)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except InvalidNoteImportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    _commit(conn)
    return note


@router.get("/{paper_id}/note/export")
def export_note(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> Response:
    try:
        filename, media_type, content = notes_service.build_note_export(conn, paper_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return Response(
        content=content,
        media_type=media_type,
        headers={
            "Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"
        },
    )
