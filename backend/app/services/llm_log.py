from __future__ import annotations

import sqlite3
import uuid

from app.llm.client import LLMResponse
from app.seed.common import now_iso


def log_llm_response(
    conn: sqlite3.Connection,
    response: LLMResponse,
    *,
    purpose: str,
    paper_id: str | None = None,
    job_id: str | None = None,
    status: str = "success",
    error: str | None = None,
) -> None:
    conn.execute(
        """
        INSERT INTO llm_calls(id, job_id, paper_id, provider, model, purpose,
            prompt_tokens, completion_tokens, prompt_cache_hit_tokens,
            prompt_cache_miss_tokens, cost_estimate, latency_ms, status,
            error, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "llm_" + uuid.uuid4().hex[:12],
            job_id,
            paper_id,
            response.provider,
            response.model,
            purpose,
            response.prompt_tokens,
            response.completion_tokens,
            response.prompt_cache_hit_tokens,
            response.prompt_cache_miss_tokens,
            None,
            response.latency_ms,
            status,
            error,
            now_iso(),
        ),
    )
