from __future__ import annotations

import asyncio
import json
import sqlite3

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app.db import db_session, get_db
from app.services.job_events import drain_job_events
from app.services.jobs import get_job

router = APIRouter(prefix="/jobs", tags=["jobs"])


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/{job_id}")
def job_snapshot(job_id: str, conn: sqlite3.Connection = Depends(get_db)) -> dict:
    job = get_job(conn, job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


@router.get("/{job_id}/events")
async def job_events(job_id: str) -> StreamingResponse:
    async def generator():
        last: tuple | None = None
        idle = 0
        last_seq = 0
        while True:
            with db_session() as conn:
                job = get_job(conn, job_id)
            if job is None:
                yield _sse("error", {"message": "任务不存在"})
                return

            # 分析任务的细粒度事件（delta/tool/status）先补发；轮询间隔在
            # 事件流活跃时缩短，让文字增量接近逐字出现。
            events = drain_job_events(job_id, last_seq)
            for event in events:
                last_seq = event["seq"]
                yield _sse(event["type"], event["data"])

            snapshot = (job["status"], job["stage"], job["progress"], job["message"])
            if snapshot != last:
                last = snapshot
                idle = 0
                yield _sse(
                    "progress",
                    {
                        "job_id": job_id,
                        "status": job["status"],
                        "stage": job["stage"],
                        "progress": job["progress"],
                        "message": job["message"],
                    },
                )
            else:
                idle += 1
                if idle % 10 == 0:
                    yield ": keep-alive\n\n"

            if job["status"] == "succeeded":
                yield _sse(
                    "done",
                    {
                        "job_id": job_id,
                        "result": json.loads(job["result_json"]) if job["result_json"] else {},
                    },
                )
                return
            if job["status"] in ("failed", "interrupted"):
                yield _sse(
                    "error",
                    {
                        "job_id": job_id,
                        "message": job["message"] or "任务失败",
                        "error": job["error"],
                    },
                )
                return
            await asyncio.sleep(0.25 if events else 0.8)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )
