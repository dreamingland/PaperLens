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


def init_db() -> None:
    ensure_dirs()
    conn = connect()
    try:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate_venues(conn)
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
