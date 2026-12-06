"""Typed access to the ``settings`` key/value table (design §6.3).

Values are JSON-encoded so callers round-trip scalars, lists and dicts with
the same two calls. Reads are best-effort — a missing row or a pre-migration
database yields ``None``, which callers treat as "unset"; writes go through
the caller's session (``db_session`` commits on exit).
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any


def get_setting(conn: sqlite3.Connection, key: str) -> Any:
    try:
        row = conn.execute(
            "SELECT value_json FROM settings WHERE key = ?", (key,)
        ).fetchone()
    except sqlite3.Error:
        return None
    if row is None:
        return None
    try:
        return json.loads(row["value_json"])
    except ValueError:
        return None


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO settings(key, value_json) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json",
        (key, json.dumps(value, ensure_ascii=False)),
    )
