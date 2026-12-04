from __future__ import annotations

import sqlite3

from app.db import _migrate_venues


def test_migrate_venues_adds_classification_columns():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE venues (
            id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            year INTEGER NOT NULL,
            display_order INTEGER NOT NULL DEFAULT 0,
            color TEXT,
            UNIQUE(name, year)
        )
        """
    )
    conn.execute(
        "INSERT INTO venues(id, name, year, display_order, color) "
        "VALUES ('v_old', 'SIGMOD', 2026, 0, NULL)"
    )

    _migrate_venues(conn)
    _migrate_venues(conn)  # idempotent

    columns = {row[1] for row in conn.execute("PRAGMA table_info(venues)")}
    assert "field" in columns
    assert "ccf_rank" in columns
    row = conn.execute(
        "SELECT field, ccf_rank FROM venues WHERE id = 'v_old'"
    ).fetchone()
    assert row["field"] == "other"
    assert row["ccf_rank"] is None
    indexes = {
        row[1] for row in conn.execute("PRAGMA index_list(venues)")
    }
    assert "idx_venues_field" in indexes
    conn.close()
