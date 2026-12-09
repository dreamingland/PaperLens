"""论文搜索会话存储（设计 §论文搜索 UI Phase A）。

会话（discovery_sessions）与消息（discovery_messages）两张表；检索结果本体在
jobs.result_json，assistant 消息只挂 job_id，前端经 /api/jobs/{id}/events
重放进度与完成事件，切换工作区或刷新页面都能接上。
"""

from __future__ import annotations

import sqlite3
import uuid
from typing import Any

from app.seed.common import now_iso

TITLE_MAX = 60
DEFAULT_TITLE = "新对话"
_LIST_LIMIT_MAX = 200


def _norm_title(title: str | None) -> str:
    cleaned = " ".join((title or "").split())
    return cleaned[:TITLE_MAX] or DEFAULT_TITLE


def create_session(conn: sqlite3.Connection, title: str | None = None) -> dict[str, Any]:
    session_id = "sess_" + uuid.uuid4().hex[:16]
    ts = now_iso()
    conn.execute(
        "INSERT INTO discovery_sessions(id, title, created_at, updated_at) VALUES (?, ?, ?, ?)",
        (session_id, _norm_title(title), ts, ts),
    )
    conn.commit()
    return get_session(conn, session_id)  # type: ignore[return-value]


def get_session(conn: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        "SELECT id, title, created_at, updated_at FROM discovery_sessions WHERE id = ?",
        (session_id,),
    ).fetchone()
    return dict(row) if row else None


def list_sessions(conn: sqlite3.Connection, limit: int = 100) -> list[dict[str, Any]]:
    """按最近更新倒序；running = 会话里还有排队/运行中的检索任务。"""
    limit = max(1, min(int(limit), _LIST_LIMIT_MAX))
    rows = conn.execute(
        """
        SELECT s.id, s.title, s.created_at, s.updated_at,
               (SELECT COUNT(*) FROM discovery_messages m
                 WHERE m.session_id = s.id) AS message_count,
               EXISTS(SELECT 1 FROM discovery_messages m
                 JOIN jobs j ON j.id = m.job_id
                 WHERE m.session_id = s.id
                   AND j.status IN ('queued', 'running')) AS running
        FROM discovery_sessions s
        ORDER BY s.updated_at DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()
    result = [dict(row) for row in rows]
    for item in result:
        item["running"] = bool(item["running"])
    return result


def message_count(conn: sqlite3.Connection, session_id: str) -> int:
    row = conn.execute(
        "SELECT COUNT(*) FROM discovery_messages WHERE session_id = ?", (session_id,)
    ).fetchone()
    return int(row[0]) if row else 0


def append_message(
    conn: sqlite3.Connection,
    session_id: str,
    role: str,
    content: str,
    *,
    job_id: str | None = None,
) -> dict[str, Any]:
    message_id = "msg_" + uuid.uuid4().hex[:16]
    ts = now_iso()
    conn.execute(
        """
        INSERT INTO discovery_messages(id, session_id, role, content, job_id, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (message_id, session_id, role, content, job_id, ts),
    )
    conn.execute(
        "UPDATE discovery_sessions SET updated_at = ? WHERE id = ?", (ts, session_id)
    )
    conn.commit()
    return {
        "id": message_id,
        "session_id": session_id,
        "role": role,
        "content": content,
        "job_id": job_id,
        "created_at": ts,
    }


def session_messages(conn: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    """按插入顺序返回消息；job_status/job_kind 来自 jobs 表（未落任务的为 NULL）。"""
    rows = conn.execute(
        """
        SELECT m.id, m.role, m.content, m.job_id, m.created_at,
               j.status AS job_status, j.kind AS job_kind
        FROM discovery_messages m
        LEFT JOIN jobs j ON j.id = m.job_id
        WHERE m.session_id = ?
        ORDER BY m.rowid
        """,
        (session_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def session_has_running_job(conn: sqlite3.Connection, session_id: str) -> bool:
    """会话里是否还有排队/运行中的任务（同一会话同时只跑一个）。"""
    row = conn.execute(
        """
        SELECT 1
        FROM discovery_messages m
        JOIN jobs j ON j.id = m.job_id
        WHERE m.session_id = ? AND j.status IN ('queued', 'running')
        LIMIT 1
        """,
        (session_id,),
    ).fetchone()
    return row is not None


def rename_session(
    conn: sqlite3.Connection, session_id: str, title: str
) -> dict[str, Any] | None:
    conn.execute(
        "UPDATE discovery_sessions SET title = ?, updated_at = ? WHERE id = ?",
        (_norm_title(title), now_iso(), session_id),
    )
    conn.commit()
    return get_session(conn, session_id)


def delete_session(conn: sqlite3.Connection, session_id: str) -> bool:
    cursor = conn.execute(
        "DELETE FROM discovery_sessions WHERE id = ?", (session_id,)
    )
    conn.commit()
    return cursor.rowcount > 0
