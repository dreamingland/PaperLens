from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from app.db import get_db
from app.services.figures import list_figures
from app.services.guide_service import get_current_guide, list_guides
from app.services.jobs import create_job, start_guide_job
from app.services.pdf import resolve_pdf_path

router = APIRouter(prefix="/papers", tags=["guides"])


@router.post("/{paper_id}/guide")
async def generate_guide(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict:
    paper = conn.execute("SELECT id FROM papers WHERE id = ?", (paper_id,)).fetchone()
    if paper is None:
        raise HTTPException(status_code=404, detail="文献不存在")
    if resolve_pdf_path(conn, paper_id) is None:
        raise HTTPException(status_code=400, detail="请先为这篇论文导入 PDF")

    running = conn.execute(
        """
        SELECT id FROM jobs WHERE paper_id = ? AND kind = 'generate_guide'
          AND status IN ('queued', 'running') ORDER BY created_at DESC LIMIT 1
        """,
        (paper_id,),
    ).fetchone()
    if running:
        return {"job_id": running["id"], "existing": True}

    job_id = create_job(conn, paper_id, "generate_guide")
    start_guide_job(paper_id, job_id)
    return {"job_id": job_id, "existing": False}


@router.get("/{paper_id}/guide")
def current_guide(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict:
    guide = get_current_guide(conn, paper_id)
    if guide is None:
        raise HTTPException(status_code=404, detail="该论文还没有导读")
    return guide


@router.get("/{paper_id}/guides")
def guide_versions(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> list[dict]:
    return list_guides(conn, paper_id)


@router.get("/{paper_id}/figures")
def paper_figures(
    paper_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> list[dict]:
    return list_figures(conn, paper_id)
