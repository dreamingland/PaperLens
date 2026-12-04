from __future__ import annotations

import re
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.config import FIGURES_DIR, NOTE_ASSETS_DIR

router = APIRouter(prefix="/assets", tags=["assets"])

SAFE_ID = re.compile(r"^[a-zA-Z0-9_\-]{3,64}$")
SAFE_FILE = re.compile(r"^[a-zA-Z0-9_\-]+\.(png|jpg|jpeg|gif|webp)$", re.IGNORECASE)

NOTE_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}


@router.get("/figures/{paper_id}/{filename}")
def figure_asset(paper_id: str, filename: str) -> FileResponse:
    if not SAFE_ID.match(paper_id) or not SAFE_FILE.match(filename):
        raise HTTPException(status_code=400, detail="非法资源路径")
    path = (FIGURES_DIR / paper_id / filename).resolve()
    root = FIGURES_DIR.resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(status_code=404, detail="图表不存在")
    return FileResponse(path)


@router.get("/notes/{paper_id}/{filename}")
def note_asset(paper_id: str, filename: str) -> FileResponse:
    if not SAFE_ID.match(paper_id) or not SAFE_FILE.match(filename):
        raise HTTPException(status_code=400, detail="非法资源路径")
    path = (NOTE_ASSETS_DIR / paper_id / filename).resolve()
    root = NOTE_ASSETS_DIR.resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise HTTPException(status_code=404, detail="笔记图片不存在")
    media_type = NOTE_MIME.get(filename.rsplit(".", 1)[-1].lower())
    return FileResponse(path, media_type=media_type)
