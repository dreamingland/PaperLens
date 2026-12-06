from __future__ import annotations

import asyncio
import json
import sqlite3
import uuid
from typing import Any

from app.db import db_session
from app.seed.common import now_iso

_TASKS: set[asyncio.Task] = set()


def create_job(conn: sqlite3.Connection, paper_id: str | None, kind: str) -> str:
    job_id = "job_" + uuid.uuid4().hex[:16]
    conn.execute(
        """
        INSERT INTO jobs(id, paper_id, kind, status, stage, progress, message, created_at)
        VALUES (?, ?, ?, 'queued', 'queued', 0, '排队中…', ?)
        """,
        (job_id, paper_id, kind, now_iso()),
    )
    conn.commit()
    return job_id


def get_job(conn: sqlite3.Connection, job_id: str) -> dict[str, Any] | None:
    row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def update_job(
    conn: sqlite3.Connection,
    job_id: str,
    *,
    status: str | None = None,
    stage: str | None = None,
    progress: int | None = None,
    message: str | None = None,
    result: dict[str, Any] | None = None,
    error: str | None = None,
    started: bool = False,
    finished: bool = False,
) -> None:
    fields = []
    values: list[Any] = []
    if status is not None:
        fields.append("status = ?")
        values.append(status)
    if stage is not None:
        fields.append("stage = ?")
        values.append(stage)
    if progress is not None:
        fields.append("progress = ?")
        values.append(progress)
    if message is not None:
        fields.append("message = ?")
        values.append(message)
    if result is not None:
        fields.append("result_json = ?")
        values.append(json.dumps(result, ensure_ascii=False))
    if error is not None:
        fields.append("error = ?")
        values.append(error)
    if started:
        fields.append("started_at = ?")
        values.append(now_iso())
    if finished:
        fields.append("finished_at = ?")
        values.append(now_iso())
    if not fields:
        return
    values.append(job_id)
    conn.execute(f"UPDATE jobs SET {', '.join(fields)} WHERE id = ?", values)
    conn.commit()


def mark_interrupted_jobs() -> int:
    with db_session() as conn:
        cursor = conn.execute(
            "UPDATE jobs SET status = 'interrupted', message = '服务重启，任务已中断', finished_at = ? "
            "WHERE status IN ('queued', 'running')",
            (now_iso(),),
        )
        conn.commit()
        return cursor.rowcount


def _run_guide(paper_id: str, job_id: str) -> None:
    from app.services.guide_service import run_guide_job

    try:
        run_guide_job(paper_id, job_id)
    except Exception as exc:  # last-resort guard; service normally handles errors
        with db_session() as conn:
            update_job(
                conn,
                job_id,
                status="failed",
                progress=100,
                message="生成失败",
                error=f"{type(exc).__name__}: {exc}",
                finished=True,
            )


def start_guide_job(paper_id: str, job_id: str) -> None:
    """Run the synchronous guide pipeline in a worker thread."""
    task = asyncio.create_task(asyncio.to_thread(_run_guide, paper_id, job_id))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _run_pdf_fetch(paper_id: str, job_id: str) -> None:
    from app.services.pdf_fetch import run_fetch_job

    try:
        run_fetch_job(paper_id, job_id)
    except Exception as exc:  # last-resort guard; service handles resolver errors
        with db_session() as conn:
            update_job(
                conn,
                job_id,
                status="failed",
                progress=100,
                message="获取 PDF 失败",
                error=f"{type(exc).__name__}: {exc}",
                finished=True,
            )


def start_pdf_fetch_job(paper_id: str, job_id: str) -> None:
    """Run the open-access PDF fetch pipeline in a worker thread."""
    task = asyncio.create_task(asyncio.to_thread(_run_pdf_fetch, paper_id, job_id))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)


def _run_discovery(
    job_id: str,
    query: str,
    history: list[dict[str, str]],
    mode: str = "balanced",
) -> None:
    from app.services.discovery_service import run_discovery_job

    try:
        run_discovery_job(job_id, query, history, mode)
    except Exception as exc:  # last-resort guard; service normally handles errors
        with db_session() as conn:
            update_job(
                conn,
                job_id,
                status="failed",
                progress=100,
                message="文献发现失败",
                error=f"{type(exc).__name__}: {exc}",
                finished=True,
            )


def start_discovery_job(
    job_id: str, query: str, history: list[dict[str, str]], mode: str = "balanced"
) -> None:
    """Run the literature discovery pipeline in a worker thread."""
    task = asyncio.create_task(asyncio.to_thread(_run_discovery, job_id, query, history, mode))
    _TASKS.add(task)
    task.add_done_callback(_TASKS.discard)
