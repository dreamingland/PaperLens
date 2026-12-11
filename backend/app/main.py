from __future__ import annotations

import sqlite3
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api import (
    assets,
    chat,
    dblp,
    discovery,
    guides,
    jobs,
    notes,
    pdf_fetch,
    pdf_import,
    papers,
    usage,
    venues,
)
from app.config import ALLOWED_ORIGINS, PROJECT_DIR, load_model_config
from app.db import db_session, get_db, init_db
from app.llm.client import resolve_task_models
from app.services.ccf import refresh_venue_classification
from app.services.index_refresh import maybe_start_refresh
from app.services.jobs import mark_interrupted_jobs
from app.services.pdf import cleanup_tmp


@asynccontextmanager
async def lifespan(_: FastAPI):
    init_db()
    with db_session() as conn:
        refresh_venue_classification(conn)
    cleanup_tmp()
    mark_interrupted_jobs()
    maybe_start_refresh()  # background DBLP dump fetch; discovery works meanwhile
    yield


app = FastAPI(
    title="PaperLens API",
    version="0.1.0",
    description="Local-first literature library and reading companion",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(venues.router, prefix="/api")
app.include_router(papers.router, prefix="/api")
app.include_router(notes.router, prefix="/api")
app.include_router(guides.router, prefix="/api")
app.include_router(chat.router, prefix="/api")
app.include_router(jobs.router, prefix="/api")
app.include_router(pdf_import.router, prefix="/api")
app.include_router(pdf_fetch.router, prefix="/api")
app.include_router(discovery.router, prefix="/api")
app.include_router(dblp.router, prefix="/api")
app.include_router(assets.router, prefix="/api")
app.include_router(usage.router, prefix="/api")


@app.get("/api/health", tags=["system"])
def health(conn: sqlite3.Connection = Depends(get_db)) -> dict:
    total = conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0]
    local_pdf = conn.execute(
        "SELECT COUNT(*) FROM papers WHERE pdf_status = 'local'"
    ).fetchone()[0]
    recommended = conn.execute(
        "SELECT COUNT(*) FROM papers WHERE is_recommended = 1"
    ).fetchone()[0]
    models = load_model_config(redact=True)
    return {
        "status": "ok",
        "papers": total,
        "local_pdfs": local_pdf,
        "recommended": recommended,
        "models": {
            "configured": models["configured"],
            "tasks": resolve_task_models(models["models"]),
            "providers": {
                name: {
                    "display_name": cfg["display_name"],
                    "model": cfg["model"],
                    "vision": cfg["vision"],
                    "configured": cfg["configured"],
                }
                for name, cfg in models["models"].items()
            },
        },
    }


# Serve the built SPA in production (after `npm run build`).
FRONTEND_DIST = PROJECT_DIR / "frontend" / "dist"
if FRONTEND_DIST.exists():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=assets_dir), name="frontend-assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str):
        # index.html 不发 Cache-Control 时 Safari 会启发式缓存且普通刷新不绕过，
        # 重建后容易白屏；hash 命名的 /assets 由 StaticFiles 自行长期缓存。
        no_cache = {"Cache-Control": "no-cache"}
        if full_path.startswith("api/"):
            return FileResponse(
                FRONTEND_DIST / "index.html", status_code=404, headers=no_cache
            )
        candidate = (FRONTEND_DIST / full_path).resolve()
        if (
            full_path
            and candidate.is_relative_to(FRONTEND_DIST.resolve())
            and candidate.is_file()
        ):
            return FileResponse(candidate)
        return FileResponse(FRONTEND_DIST / "index.html", headers=no_cache)
