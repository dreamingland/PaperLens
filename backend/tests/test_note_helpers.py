from __future__ import annotations

import sqlite3
import struct

import pytest

from app.services.notes_service import (
    InvalidNoteImportError,
    MAX_REVISIONS,
    NoteConflictError,
    count_note_words,
    decode_markdown_upload,
    sanitize_export_name,
    save_note,
    sniff_image,
)

SCHEMA = """
CREATE TABLE papers (id TEXT PRIMARY KEY, title TEXT);
CREATE TABLE notes (
    paper_id TEXT PRIMARY KEY,
    content_md TEXT NOT NULL DEFAULT '',
    word_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);
CREATE TABLE note_assets (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    path TEXT NOT NULL,
    mime TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE note_revisions (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL,
    content_md TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


def make_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO papers (id, title) VALUES ('p1', 'Test Paper')")
    return conn


def png_header(width: int = 3, height: int = 2) -> bytes:
    return (
        b"\x89PNG\r\n\x1a\n"
        + struct.pack(">I", 13)
        + b"IHDR"
        + struct.pack(">II", width, height)
        + b"\x08\x06\x00\x00\x00"
        + b"\x00" * 4
    )


def test_count_note_words():
    assert count_note_words("") == 0
    assert count_note_words("你好 world\n") == 7
    assert count_note_words("a b\tc\n\nd") == 4


def test_sniff_image_png():
    info = sniff_image(png_header(3, 2))
    assert info == ("png", "image/png", 3, 2)


def test_sniff_image_gif():
    data = b"GIF89a" + struct.pack("<HH", 5, 7) + b"\x00\x00\x00"
    assert sniff_image(data) == ("gif", "image/gif", 5, 7)


def test_sniff_image_rejects_unknown():
    assert sniff_image(b"not an image") is None
    assert sniff_image(b"<svg xmlns='http://www.w3.org/2000/svg'/>") is None


def test_decode_markdown_upload_normalizes():
    data = b"\xef\xbb\xbf# Title\r\n\r\nline\rline"
    assert decode_markdown_upload(data) == "# Title\n\nline\nline"


def test_decode_markdown_upload_gb18030_fallback():
    data = "中文笔记".encode("gb18030")
    assert decode_markdown_upload(data) == "中文笔记"


def test_decode_markdown_upload_rejects_binary():
    with pytest.raises(InvalidNoteImportError):
        decode_markdown_upload(b"PK\x03\x04\x00\x00")


def test_sanitize_export_name():
    assert sanitize_export_name('A/B:C*?"<>|\nD') == "A B C D"
    assert sanitize_export_name("") == "note"
    assert len(sanitize_export_name("x" * 200)) == 80


def test_save_note_conflict_and_coalescing():
    conn = make_conn()
    note = save_note(conn, "p1", "v1 content", None)
    assert note["updated_at"]

    with pytest.raises(NoteConflictError):
        save_note(conn, "p1", "stale", "bogus-token")

    note2 = save_note(conn, "p1", "v2 content", note["updated_at"])
    revisions = conn.execute(
        "SELECT content_md FROM note_revisions WHERE paper_id = 'p1'"
    ).fetchall()
    assert [row["content_md"] for row in revisions] == ["v1 content"]

    # 10 分钟窗口内的第二次改动不再新增快照
    save_note(conn, "p1", "v3 content", note2["updated_at"])
    count = conn.execute(
        "SELECT COUNT(*) FROM note_revisions WHERE paper_id = 'p1'"
    ).fetchone()[0]
    assert count == 1
    conn.close()


def test_trim_revisions_keeps_latest():
    conn = make_conn()
    note = save_note(conn, "p1", "v0", None)
    for index in range(1, MAX_REVISIONS + 3):
        note = save_note(
            conn, "p1", f"v{index}", note["updated_at"], force_snapshot=True
        )
    count = conn.execute(
        "SELECT COUNT(*) FROM note_revisions WHERE paper_id = 'p1'"
    ).fetchone()[0]
    assert count == MAX_REVISIONS
    newest = conn.execute(
        "SELECT content_md FROM note_revisions WHERE paper_id = 'p1'"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1"
    ).fetchone()["content_md"]
    assert newest == f"v{MAX_REVISIONS + 1}"
    conn.close()
