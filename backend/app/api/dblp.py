"""DBLP local-index admin endpoints (docs/DESIGN_DISCOVERY.md §6.2).

``GET /api/dblp/index`` reports index freshness and whether a background
refresh is running; ``POST /api/dblp/index/refresh`` starts one manually (same
pipeline as the automatic startup refresh — ETag reuse, segmented download,
atomic swap; search keeps working during the whole rebuild).
"""

from __future__ import annotations

from fastapi import APIRouter

from app.services import index_refresh

router = APIRouter(prefix="/dblp", tags=["dblp"])


@router.get("/index")
def index_state() -> dict:
    return index_refresh.refresh_state()


@router.post("/index/refresh")
def start_refresh() -> dict:
    """Manual trigger (always allowed; auto-refresh is a separate switch)."""
    job_id = index_refresh.maybe_start_refresh(force=True)
    if job_id is not None:
        return {"status": "started", "job_id": job_id}
    return {"status": "already_running"}
