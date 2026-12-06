"""settings 键值表读写（§6.3）：JSON 往返、覆盖、缺行/坏 JSON/缺表都按未设置处理。"""

from __future__ import annotations

import pytest

from app.db import db_session, init_db
from app.services import settings as settings_store


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()


def test_set_and_get_round_trip():
    with db_session() as conn:
        settings_store.set_setting(conn, "discovery.ignore_dois", ["10.1/a", "10.1/b"])
        settings_store.set_setting(conn, "discovery.index_notice_dismissed_at", "2026-12-06T00:00:00+00:00")
    with db_session() as conn:
        assert settings_store.get_setting(conn, "discovery.ignore_dois") == ["10.1/a", "10.1/b"]
        assert settings_store.get_setting(
            conn, "discovery.index_notice_dismissed_at"
        ) == "2026-12-06T00:00:00+00:00"


def test_set_overwrites_previous_value():
    with db_session() as conn:
        settings_store.set_setting(conn, "discovery.roundtrip", {"v": 1})
        settings_store.set_setting(conn, "discovery.roundtrip", {"v": 2, "extra": True})
    with db_session() as conn:
        assert settings_store.get_setting(conn, "discovery.roundtrip") == {"v": 2, "extra": True}


def test_missing_row_bad_json_and_missing_table_return_none():
    with db_session() as conn:
        assert settings_store.get_setting(conn, "no.such.key") is None
        conn.execute(
            "INSERT INTO settings(key, value_json) VALUES ('broken.json', '{not json')"
        )
        assert settings_store.get_setting(conn, "broken.json") is None

    # A database without the table must not raise on read.
    import sqlite3

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        assert settings_store.get_setting(conn, "any.key") is None
    finally:
        conn.close()
