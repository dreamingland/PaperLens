from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.db import get_db
from app.schemas import (
    DiscoveryFeedbackRequest,
    DiscoveryImportRequest,
    DiscoverySearchRequest,
)
from app.services import feedback as feedback_store
from app.services.discovery_service import import_candidates
from app.services.jobs import create_job, start_discovery_job

router = APIRouter(prefix="/discovery", tags=["discovery"])


@router.post("/search")
async def start_discovery_search(
    payload: DiscoverySearchRequest, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    query = payload.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="检索需求不能为空")
    history = [message.model_dump() for message in payload.history][-8:]
    job_id = create_job(conn, None, "discovery_search")
    start_discovery_job(job_id, query, history, payload.mode)
    return {"job_id": job_id, "existing": False}


@router.post("/import")
def import_discovery(
    payload: DiscoveryImportRequest, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    items = [item.model_dump() for item in payload.items]
    return import_candidates(
        conn, items, payload.relevance, payload.query, payload.job_id
    )


@router.post("/feedback")
def record_discovery_feedback(
    payload: DiscoveryFeedbackRequest, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    # §6.5/§17-10：append-only 偏好记录；不合法条目在 store 层静默跳过。
    items = [item.model_dump() for item in payload.items]
    recorded = feedback_store.record_feedback(conn, items, payload.job_id)
    return {"recorded": recorded}
