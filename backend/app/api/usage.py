from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Query

from app.db import get_db

router = APIRouter(prefix="/usage", tags=["usage"])

# 只统计缓存字段上线（2026-12-11）之后的调用：旧行两列为 NULL，混进来会把
# 命中率的分母弄脏；hit+miss=0 的行（provider 未上报）同理不计。
_CACHE_ROWS = (
    "prompt_cache_miss_tokens IS NOT NULL "
    "AND COALESCE(prompt_cache_hit_tokens, 0) + COALESCE(prompt_cache_miss_tokens, 0) > 0"
)


def _zero(value: Any) -> int:
    """空区间 / 空表时 SUM 返回 NULL，统一归零。"""
    return int(value or 0)


@router.get("/summary")
def usage_summary(
    period: str = Query("week", alias="range", pattern="^(week|all)$"),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict[str, Any]:
    """只读用量汇总（「模型与用量」弹窗的用量页）：token 与缓存命中。

    token 数为本地账本统计，仅作估算；实际消耗以模型平台账单为准。
    （查询参数名保持 ``range``；函数内用 ``period`` 避免遮蔽内置 ``range``。）
    """
    where = _CACHE_ROWS
    if period == "week":
        # created_at 统一存 UTC ISO（+00:00）；按本地日期分桶，取最近 7 个自然日
        where += (
            " AND date(created_at, 'localtime') >= date('now', 'localtime', '-6 days')"
        )

    totals = conn.execute(
        f"""
        SELECT COUNT(*) AS calls,
               SUM(CASE WHEN status = 'success' THEN 1 ELSE 0 END) AS ok_calls,
               SUM(prompt_tokens) AS input_tokens,
               SUM(completion_tokens) AS output_tokens,
               SUM(prompt_cache_hit_tokens) AS hit_tokens,
               SUM(prompt_cache_miss_tokens) AS miss_tokens
        FROM llm_calls WHERE {where}
        """
    ).fetchone()

    daily_rows = conn.execute(
        f"""
        SELECT date(created_at, 'localtime') AS day,
               SUM(prompt_cache_hit_tokens) AS hit,
               SUM(prompt_cache_miss_tokens) AS miss
        FROM llm_calls WHERE {where}
        GROUP BY day ORDER BY day
        """
    ).fetchall()
    daily = {
        row["day"]: {"hit": _zero(row["hit"]), "miss": _zero(row["miss"])}
        for row in daily_rows
    }
    if period == "week":
        today = date.today()
        series = []
        for offset in range(6, -1, -1):
            day = (today - timedelta(days=offset)).isoformat()
            series.append({"date": day, **daily.get(day, {"hit": 0, "miss": 0})})
    else:
        series = [{"date": day, **daily[day]} for day in sorted(daily)]

    tasks = [
        {
            "purpose": row["purpose"],
            "model": row["model"],
            "calls": _zero(row["calls"]),
            "input_tokens": _zero(row["input_tokens"]),
            "output_tokens": _zero(row["output_tokens"]),
            "hit_tokens": _zero(row["hit_tokens"]),
            "miss_tokens": _zero(row["miss_tokens"]),
        }
        for row in conn.execute(
            f"""
            SELECT purpose, model, COUNT(*) AS calls,
                   SUM(prompt_tokens) AS input_tokens,
                   SUM(completion_tokens) AS output_tokens,
                   SUM(prompt_cache_hit_tokens) AS hit_tokens,
                   SUM(prompt_cache_miss_tokens) AS miss_tokens
            FROM llm_calls WHERE {where}
            GROUP BY purpose, model
            ORDER BY COALESCE(SUM(prompt_tokens), 0) DESC, purpose
            """
        ).fetchall()
    ]

    recent = [
        {
            "created_at": row["created_at"],
            "purpose": row["purpose"],
            "model": row["model"],
            "prompt_tokens": _zero(row["prompt_tokens"]),
            "completion_tokens": _zero(row["completion_tokens"]),
            "hit_tokens": _zero(row["prompt_cache_hit_tokens"]),
            "miss_tokens": _zero(row["prompt_cache_miss_tokens"]),
        }
        for row in conn.execute(
            f"""
            SELECT created_at, purpose, model, prompt_tokens, completion_tokens,
                   prompt_cache_hit_tokens, prompt_cache_miss_tokens
            FROM llm_calls WHERE {where}
            ORDER BY created_at DESC, id DESC LIMIT 10
            """
        ).fetchall()
    ]

    return {
        "range": period,
        "calls": _zero(totals["calls"]),
        "ok_calls": _zero(totals["ok_calls"]),
        "input_tokens": _zero(totals["input_tokens"]),
        "output_tokens": _zero(totals["output_tokens"]),
        "hit_tokens": _zero(totals["hit_tokens"]),
        "miss_tokens": _zero(totals["miss_tokens"]),
        "daily": series,
        "tasks": tasks,
        "recent": recent,
    }
