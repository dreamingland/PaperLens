"""阶段 3：人工反馈与 Selector few-shot 重排（设计 §6.5/§17-10）。

``discovery_feedback`` 表是 append-only 的偏好记录：候选条目上标记
relevant/not_relevant（ignored 仅入表，无 UI）。`recent_examples` 取最近
N 条 relevant/not_relevant 供 Selector 提示词注入；表为空时调用方拿到的
是空列表，行为与未开启一致（no-op）。任何 sqlite 错误由调用方吞掉降级。
"""

from __future__ import annotations

import re
import sqlite3
from datetime import datetime, timezone
from typing import Any

_ACTIONS = {"relevant", "not_relevant", "ignored"}
# 与发现侧标题归一口径一致（小写、非字母数字/中文折叠为单空格）。
_TITLE_NORM_RE = re.compile(r"[^0-9a-z一-鿿]+")
_ARXIV_VERSION_RE = re.compile(r"v\d+$")


def paper_key(
    *,
    doi: str | None = None,
    arxiv_id: str | None = None,
    title: str | None = None,
) -> str:
    """§6.5：paper_key 按 doi > arxiv（去 vN 后缀）> title 归一 优先级。"""
    doi_norm = str(doi or "").strip().casefold()
    if doi_norm:
        return f"doi:{doi_norm}"
    arxiv = _ARXIV_VERSION_RE.sub("", str(arxiv_id or "").strip().casefold())
    if arxiv:
        return f"arxiv:{arxiv}"
    norm = _TITLE_NORM_RE.sub(" ", str(title or "").casefold()).strip()
    return f"title:{norm}" if norm else ""


def record_feedback(
    conn: sqlite3.Connection,
    items: list[dict[str, Any]] | None,
    job_id: str | None = None,
) -> int:
    """批量写入反馈；action/paper_key 不合法的条目静默跳过，返回写入数。"""
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    recorded = 0
    for item in items or []:
        if not isinstance(item, dict):
            continue
        action = str(item.get("action") or "").strip()
        if action not in _ACTIONS:
            continue
        key = paper_key(
            doi=item.get("doi"),
            arxiv_id=item.get("arxiv_id"),
            title=item.get("title"),
        )
        if not key:
            continue
        title = str(item.get("title") or "").strip()[:300]
        conn.execute(
            "INSERT INTO discovery_feedback(job_id, paper_key, action, title, created_at) "
            "VALUES (?, ?, ?, ?, ?)",
            (job_id, key, action, title, now),
        )
        recorded += 1
    conn.commit()
    return recorded


def recent_examples(conn: sqlite3.Connection, limit: int) -> list[dict[str, str]]:
    """最近 N 条 relevant/not_relevant（ignored 不进 few-shot；无标题跳过）。"""
    if limit <= 0:
        return []
    rows = conn.execute(
        "SELECT action, title FROM discovery_feedback "
        "WHERE action IN ('relevant', 'not_relevant') AND title IS NOT NULL AND title != '' "
        "ORDER BY created_at DESC, id DESC LIMIT ?",
        (int(limit),),
    ).fetchall()
    return [{"action": row["action"], "title": row["title"]} for row in rows]
