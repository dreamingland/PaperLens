from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from .config import DB_PATH, SCHEMA_PATH, ensure_dirs


def connect() -> sqlite3.Connection:
    ensure_dirs()
    conn = sqlite3.connect(DB_PATH, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def _migrate_venues(conn: sqlite3.Connection) -> None:
    """Idempotently add venue classification columns to older databases."""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(venues)")}
    if "field" not in columns:
        conn.execute(
            "ALTER TABLE venues ADD COLUMN field TEXT NOT NULL DEFAULT 'other'"
        )
    if "ccf_rank" not in columns:
        conn.execute("ALTER TABLE venues ADD COLUMN ccf_rank TEXT")
    # Must run after the columns exist (old databases lack them when schema.sql
    # was first executed).
    conn.execute("CREATE INDEX IF NOT EXISTS idx_venues_field ON venues(field)")


def _migrate_jobs_source(conn: sqlite3.Connection) -> None:
    """Idempotently add a ``source`` marker so eval-generated jobs are distinguishable.

    ``eval`` marks jobs written by scripts/eval_discovery.py; ``legacy`` marks
    pre-session discovery jobs (written before discovery_messages existed — most
    came from the eval harness, see docs/DESIGN_DISCOVERY.md §15).
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(jobs)")}
    if "source" not in columns:
        conn.execute(
            "ALTER TABLE jobs ADD COLUMN source TEXT NOT NULL DEFAULT 'user'"
        )
    has_messages = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='discovery_messages'"
    ).fetchone()
    if has_messages:
        # NOT EXISTS (not NOT IN) — discovery_messages.job_id is NULL for user
        # messages, which would make NOT IN match nothing.
        conn.execute(
            "UPDATE jobs SET source = 'legacy' WHERE kind = 'discovery_search' "
            "AND source = 'user' AND NOT EXISTS ("
            "SELECT 1 FROM discovery_messages m WHERE m.job_id = jobs.id)"
        )


def _migrate_llm_calls_cache(conn: sqlite3.Connection) -> None:
    """Idempotently add cache-token columns for DeepSeek context-cache hits.

    Hit/miss input tokens come back in the provider usage object; logging them
    lets us verify the byte-stable-prefix cache design from our own data.
    """
    columns = {row[1] for row in conn.execute("PRAGMA table_info(llm_calls)")}
    if "prompt_cache_hit_tokens" not in columns:
        conn.execute("ALTER TABLE llm_calls ADD COLUMN prompt_cache_hit_tokens INTEGER")
    if "prompt_cache_miss_tokens" not in columns:
        conn.execute("ALTER TABLE llm_calls ADD COLUMN prompt_cache_miss_tokens INTEGER")


def init_db() -> None:
    ensure_dirs()
    conn = connect()
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate_venues(conn)
        _migrate_jobs_source(conn)
        _migrate_llm_calls_cache(conn)
        conn.commit()
    finally:
        conn.close()


def get_db() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def db_session() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()
