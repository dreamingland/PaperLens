from __future__ import annotations

import json
import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from app.db import get_db
from app.schemas import (
    DiscoveryFeedbackRequest,
    DiscoveryImportRequest,
    DiscoverySearchRequest,
    DiscoverySessionCreate,
    DiscoverySessionRename,
    DiscoveryTurnRequest,
)
from app.services import feedback as feedback_store
from app.services import discovery_analysis as analysis_store
from app.services import discovery_sessions as sessions_store
from app.services import jobs as jobs_store
from app.services.discovery_service import import_candidates
from app.services.jobs import create_job, start_analysis_job, start_discovery_job
from app.services.tagging import schedule_tagging

router = APIRouter(prefix="/discovery", tags=["discovery"])


@router.post("/search")
async def start_discovery_search(
    payload: DiscoverySearchRequest, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    query = payload.query.strip()
    if not query:
        raise HTTPException(status_code=400, detail="检索需求不能为空")
    history = [message.model_dump() for message in payload.history][-8:]
    session_id = payload.session_id
    if session_id is not None:
        if sessions_store.get_session(conn, session_id) is None:
            raise HTTPException(status_code=404, detail="会话不存在")
        # 首次检索且未改名时，用查询作会话标题（折叠空白、截断 60 字）。
        if (
            sessions_store.message_count(conn, session_id) == 0
            and sessions_store.get_session(conn, session_id)["title"]
            == sessions_store.DEFAULT_TITLE
        ):
            sessions_store.rename_session(conn, session_id, query)
        job_id = create_job(conn, None, "discovery_search")
        # user 与 assistant 各一条；assistant 挂 job_id，结果本体在 jobs.result_json。
        sessions_store.append_message(conn, session_id, "user", query)
        sessions_store.append_message(
            conn, session_id, "assistant", query, job_id=job_id
        )
    else:
        job_id = create_job(conn, None, "discovery_search")
    start_discovery_job(job_id, query, history, payload.mode, session_id=session_id)
    return {"job_id": job_id, "session_id": session_id, "existing": False}


def _search_history_from_session(
    conn: sqlite3.Connection, session_id: str
) -> list[dict[str, str]]:
    """重新检索传给检索计划的历史：检索轮用现有摘要，分析轮取回答前 100 字。"""
    history: list[dict[str, str]] = []
    for message in sessions_store.session_messages(conn, session_id):
        if message["role"] == "user":
            history.append({"role": "user", "content": message["content"]})
        elif message.get("job_kind") == "discovery_analysis" and message.get("job_id"):
            job = jobs_store.get_job(conn, message["job_id"])
            answer = ""
            if job and job.get("result_json"):
                try:
                    answer = str(json.loads(job["result_json"]).get("answer") or "")
                except ValueError:
                    answer = ""
            history.append({"role": "assistant", "content": (answer or message["content"])[:100]})
        elif message["role"] == "assistant":
            history.append({"role": "assistant", "content": message["content"]})
    return history[-8:]


@router.post("/sessions/{session_id}/turn")
async def turn_discovery_session(
    session_id: str,
    payload: DiscoveryTurnRequest,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """会话内的一条消息：首轮/「重新检索」类词/一次性开关 → 检索（留在本会
    话），其余追问 → 结果内分析。同一会话同时只跑一个任务。须为 async：
    start_analysis_job/start_discovery_job 依赖事件循环调度任务。"""
    text = payload.text.strip()
    if not text:
        raise HTTPException(status_code=400, detail="消息不能为空")
    if sessions_store.get_session(conn, session_id) is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    if sessions_store.session_has_running_job(conn, session_id):
        raise HTTPException(status_code=409, detail="上一条任务还在运行，等它结束再发")
    base = analysis_store.latest_search(conn, session_id)

    # 路由（方案 §3）：intent=search 强制检索；触发词否定排除后命中也走检索。
    research_query = (
        None if payload.intent == "search" else analysis_store.extract_research_query(text)
    )
    if payload.intent == "search" or research_query is not None:
        if payload.intent == "search":
            query = text
        else:
            # 关键词后无文字、去掉关键词也无文字 → 按上一次的查询重跑。
            query = research_query or ""
            if not query:
                query = str((base or {}).get("result", {}).get("query") or "")
            if not query:
                raise HTTPException(status_code=400, detail="没有可重跑的检索，请写出新的检索需求")
        if sessions_store.message_count(conn, session_id) == 0 and sessions_store.get_session(
            conn, session_id
        )["title"] == sessions_store.DEFAULT_TITLE:
            sessions_store.rename_session(conn, session_id, query)
        history = _search_history_from_session(conn, session_id)
        job_id = create_job(conn, None, "discovery_search")
        sessions_store.append_message(conn, session_id, "user", text)
        sessions_store.append_message(conn, session_id, "assistant", query, job_id=job_id)
        start_discovery_job(job_id, query, history, payload.mode, session_id=session_id)
        return {"job_id": job_id, "session_id": session_id, "route": "search"}

    if base is None:
        raise HTTPException(status_code=400, detail="该会话还没有成功的检索结果")
    job_id = create_job(conn, None, "discovery_analysis")
    sessions_store.append_message(conn, session_id, "user", text)
    sessions_store.append_message(conn, session_id, "assistant", text, job_id=job_id)
    start_analysis_job(job_id, session_id, text)
    return {"job_id": job_id, "session_id": session_id, "route": "analysis"}


@router.get("/sessions")
def list_discovery_sessions(
    limit: int = 100, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    return {"sessions": sessions_store.list_sessions(conn, limit)}


@router.post("/sessions", status_code=201)
def create_discovery_session(
    payload: DiscoverySessionCreate, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    return sessions_store.create_session(conn, payload.title)


@router.get("/sessions/{session_id}")
def get_discovery_session(
    session_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    session = sessions_store.get_session(conn, session_id)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return {
        "session": session,
        "messages": sessions_store.session_messages(conn, session_id),
    }


@router.patch("/sessions/{session_id}")
def rename_discovery_session(
    session_id: str,
    payload: DiscoverySessionRename,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    session = sessions_store.rename_session(conn, session_id, payload.title)
    if session is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return session


@router.delete("/sessions/{session_id}")
def delete_discovery_session(
    session_id: str, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    if not sessions_store.delete_session(conn, session_id):
        raise HTTPException(status_code=404, detail="会话不存在")
    return {"deleted": True}


@router.post("/import")
def import_discovery(
    payload: DiscoveryImportRequest, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    items = [item.model_dump() for item in payload.items]
    result = import_candidates(
        conn, items, payload.relevance, payload.query, payload.job_id
    )
    # 新导入的文献异步打标（后台线程，不阻塞导入响应；已有标签的论文跳过）。
    paper_ids = [paper["id"] for paper in result.get("papers") or []]
    if paper_ids:
        schedule_tagging(paper_ids, query=payload.query, search_job_id=payload.job_id)
    return result


@router.post("/feedback")
def record_discovery_feedback(
    payload: DiscoveryFeedbackRequest, conn: sqlite3.Connection = Depends(get_db)
) -> dict[str, Any]:
    # §6.5/§17-10：append-only 偏好记录；不合法条目在 store 层静默跳过。
    items = [item.model_dump() for item in payload.items]
    recorded = feedback_store.record_feedback(conn, items, payload.job_id)
    return {"recorded": recorded}
