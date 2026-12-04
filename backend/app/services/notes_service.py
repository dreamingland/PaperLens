"""阅读笔记：字数统计、图片校验、保存/快照、导入导出。

设计约定：
- 每篇论文一份当前笔记（notes.paper_id 主键），历史保存在 note_revisions。
- 保存使用 updated_at 做乐观锁；快照记录"被覆盖前的旧内容"。
- 自动快照做合并：最近 10 分钟内已有快照时不再新增，强制快照用于导入/恢复/冲突覆盖。
- 笔记 Markdown 是唯一真源，导出时把站内图片 URL 重写为相对路径并打包。
"""

from __future__ import annotations

import io
import re
import secrets
import sqlite3
import struct
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

from app.config import NOTE_ASSETS_DIR

MAX_NOTE_ASSET_BYTES = 20 * 1024 * 1024
MAX_NOTE_IMPORT_BYTES = 5 * 1024 * 1024
MAX_NOTE_CONTENT_CHARS = 2_000_000
MAX_REVISIONS = 20
REVISION_WINDOW = timedelta(minutes=10)

IMAGE_MIME = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
}

NOTE_IMAGE_RE = re.compile(
    r"/api/assets/notes/([a-zA-Z0-9_\-]{3,64})/([a-zA-Z0-9_\-]+\.(?:png|jpg|jpeg|gif|webp))",
    re.IGNORECASE,
)


class NoteConflictError(Exception):
    """乐观锁冲突：客户端持有的 updated_at 与当前不一致。"""

    def __init__(self, updated_at: str | None, word_count: int = 0) -> None:
        super().__init__("笔记已在其他窗口更新")
        self.updated_at = updated_at
        self.word_count = word_count


class InvalidNoteAssetError(Exception):
    """图片类型不在白名单内或内容损坏。"""


class NoteAssetTooLargeError(Exception):
    """图片超过大小限制。"""


class InvalidNoteImportError(Exception):
    """导入文件不是可解析的 Markdown 文本。"""


def _note_now() -> str:
    # 微秒精度，避免同一秒内的两次保存拿到相同的乐观锁 token。
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def count_note_words(markdown: str) -> int:
    """CJK 友好的字数：去掉空白后的字符数。"""
    return len(re.sub(r"\s+", "", markdown or ""))


def ensure_paper(conn: sqlite3.Connection, paper_id: str) -> None:
    row = conn.execute("SELECT 1 FROM papers WHERE id = ?", (paper_id,)).fetchone()
    if row is None:
        raise LookupError("文献不存在")


def get_note(conn: sqlite3.Connection, paper_id: str) -> dict:
    ensure_paper(conn, paper_id)
    row = conn.execute(
        "SELECT paper_id, content_md, word_count, updated_at FROM notes WHERE paper_id = ?",
        (paper_id,),
    ).fetchone()
    if row is None:
        return {
            "paper_id": paper_id,
            "content_md": "",
            "word_count": 0,
            "updated_at": None,
        }
    return dict(row)


def save_note(
    conn: sqlite3.Connection,
    paper_id: str,
    content_md: str,
    expected_updated_at: str | None,
    *,
    force_snapshot: bool = False,
) -> dict:
    ensure_paper(conn, paper_id)
    row = conn.execute(
        "SELECT content_md, word_count, updated_at FROM notes WHERE paper_id = ?",
        (paper_id,),
    ).fetchone()
    now = _note_now()

    if row is None:
        if expected_updated_at is not None:
            raise NoteConflictError(None)
        _upsert_note(conn, paper_id, content_md, now)
        return get_note(conn, paper_id)

    if expected_updated_at != row["updated_at"]:
        raise NoteConflictError(row["updated_at"], row["word_count"])

    previous = row["content_md"]
    changed = previous != content_md
    if previous.strip() and (force_snapshot or changed):
        if force_snapshot or not _recent_snapshot(conn, paper_id, now):
            _insert_revision(conn, paper_id, previous, now)
    _upsert_note(conn, paper_id, content_md, now)
    return get_note(conn, paper_id)


def list_revisions(conn: sqlite3.Connection, paper_id: str) -> dict:
    ensure_paper(conn, paper_id)
    rows = conn.execute(
        "SELECT id, content_md, created_at FROM note_revisions"
        " WHERE paper_id = ? ORDER BY created_at DESC, rowid DESC LIMIT ?",
        (paper_id, MAX_REVISIONS),
    ).fetchall()
    return {
        "items": [
            {
                "id": row["id"],
                "created_at": row["created_at"],
                "word_count": count_note_words(row["content_md"]),
            }
            for row in rows
        ]
    }


def get_revision(conn: sqlite3.Connection, paper_id: str, revision_id: str) -> dict:
    ensure_paper(conn, paper_id)
    row = conn.execute(
        "SELECT id, paper_id, content_md, created_at FROM note_revisions"
        " WHERE id = ? AND paper_id = ?",
        (revision_id, paper_id),
    ).fetchone()
    if row is None:
        raise LookupError("历史版本不存在")
    return {
        "id": row["id"],
        "paper_id": row["paper_id"],
        "content_md": row["content_md"],
        "word_count": count_note_words(row["content_md"]),
        "created_at": row["created_at"],
    }


def restore_revision(conn: sqlite3.Connection, paper_id: str, revision_id: str) -> dict:
    ensure_paper(conn, paper_id)
    revision = get_revision(conn, paper_id, revision_id)
    now = _note_now()
    current = conn.execute(
        "SELECT content_md FROM notes WHERE paper_id = ?", (paper_id,)
    ).fetchone()
    if current is not None and current["content_md"].strip():
        _insert_revision(conn, paper_id, current["content_md"], now)
    _upsert_note(conn, paper_id, revision["content_md"], now)
    return get_note(conn, paper_id)


def import_note_content(conn: sqlite3.Connection, paper_id: str, content_md: str) -> dict:
    ensure_paper(conn, paper_id)
    now = _note_now()
    current = conn.execute(
        "SELECT content_md FROM notes WHERE paper_id = ?", (paper_id,)
    ).fetchone()
    if current is not None and current["content_md"].strip():
        _insert_revision(conn, paper_id, current["content_md"], now)
    _upsert_note(conn, paper_id, content_md, now)
    return get_note(conn, paper_id)


def save_note_asset(conn: sqlite3.Connection, paper_id: str, data: bytes) -> dict:
    ensure_paper(conn, paper_id)
    if len(data) > MAX_NOTE_ASSET_BYTES:
        raise NoteAssetTooLargeError("图片超过 20MB 限制")
    info = sniff_image(data)
    if info is None:
        raise InvalidNoteAssetError("仅支持 PNG/JPEG/GIF/WebP 图片")
    ext, mime, width, height = info
    asset_id = "a_" + secrets.token_hex(6)
    directory = NOTE_ASSETS_DIR / paper_id
    directory.mkdir(parents=True, exist_ok=True)
    filename = f"{asset_id}.{ext}"
    (directory / filename).write_bytes(data)
    conn.execute(
        "INSERT INTO note_assets (id, paper_id, path, mime, width, height, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (
            asset_id,
            paper_id,
            f"note_assets/{paper_id}/{filename}",
            mime,
            width,
            height,
            _note_now(),
        ),
    )
    url = f"/api/assets/notes/{paper_id}/{filename}"
    return {
        "id": asset_id,
        "url": url,
        "markdown": f"![图片]({url})",
        "mime": mime,
        "width": width,
        "height": height,
        "filename": filename,
    }


def decode_markdown_upload(data: bytes) -> str:
    if b"\x00" in data:
        raise InvalidNoteImportError("仅支持文本 Markdown 文件")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        try:
            text = data.decode("gb18030")
        except UnicodeDecodeError as exc:
            raise InvalidNoteImportError("仅支持 UTF-8 编码的 Markdown 文件") from exc
    return text.replace("\r\n", "\n").replace("\r", "\n")


def sanitize_export_name(title: str | None) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', " ", title or "").strip()
    cleaned = re.sub(r"\s+", " ", cleaned)[:80]
    return cleaned or "note"


def build_note_export(
    conn: sqlite3.Connection, paper_id: str
) -> tuple[str, str, bytes]:
    """返回 (下载文件名, media_type, 内容)。含站内图片时打包 zip。"""
    note = get_note(conn, paper_id)
    content = note["content_md"]
    if not content.strip():
        raise LookupError("笔记为空")
    row = conn.execute("SELECT title FROM papers WHERE id = ?", (paper_id,)).fetchone()
    base = sanitize_export_name(row["title"] if row else None)

    bundled: dict[str, Path] = {}
    for pid, filename in NOTE_IMAGE_RE.findall(content):
        if pid != paper_id or filename in bundled:
            continue
        path = NOTE_ASSETS_DIR / paper_id / filename
        if path.is_file():
            bundled[filename] = path

    if not bundled:
        return f"{base}-笔记.md", "text/markdown; charset=utf-8", content.encode("utf-8")

    def _rewrite(match: re.Match[str]) -> str:
        pid, filename = match.group(1), match.group(2)
        if pid == paper_id and filename in bundled:
            return f"assets/{filename}"
        return match.group(0)

    rewritten = NOTE_IMAGE_RE.sub(_rewrite, content)
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("note.md", rewritten)
        for filename, path in bundled.items():
            archive.writestr(f"assets/{filename}", path.read_bytes())
    return f"{base}-笔记.zip", "application/zip", buffer.getvalue()


def search_note_paper_ids(conn: sqlite3.Connection, needle: str) -> set[str]:
    rows = conn.execute(
        "SELECT paper_id FROM notes WHERE instr(lower(content_md), lower(?)) > 0",
        (needle,),
    ).fetchall()
    return {row["paper_id"] for row in rows}


# ---------- 图片头解析（无 Pillow） ----------


def sniff_image(data: bytes) -> tuple[str, str, int | None, int | None] | None:
    """按 magic bytes 识别图片格式并尽量解析宽高；不支持时返回 None。"""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        if len(data) >= 24 and data[12:16] == b"IHDR":
            width, height = struct.unpack(">II", data[16:24])
            return "png", IMAGE_MIME["png"], width, height
        return "png", IMAGE_MIME["png"], None, None
    if data.startswith(b"\xff\xd8\xff"):
        size = _jpeg_size(data)
        if size is None:
            return "jpg", IMAGE_MIME["jpg"], None, None
        return "jpg", IMAGE_MIME["jpg"], size[0], size[1]
    if data[:6] in (b"GIF87a", b"GIF89a"):
        if len(data) >= 10:
            width, height = struct.unpack("<HH", data[6:10])
            return "gif", IMAGE_MIME["gif"], width, height
        return "gif", IMAGE_MIME["gif"], None, None
    if len(data) >= 16 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        size = _webp_size(data)
        if size is None:
            return "webp", IMAGE_MIME["webp"], None, None
        return "webp", IMAGE_MIME["webp"], size[0], size[1]
    return None


def _jpeg_size(data: bytes) -> tuple[int, int] | None:
    index = 2
    length = len(data)
    while index + 4 <= length:
        if data[index] != 0xFF:
            index += 1
            continue
        marker = data[index + 1]
        if marker == 0xFF:
            index += 1
            continue
        if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
            index += 2
            continue
        if marker == 0xDA:  # 进入压缩数据，后面不会再有 SOF
            break
        segment_length = struct.unpack(">H", data[index + 2 : index + 4])[0]
        if (
            0xC0 <= marker <= 0xCF
            and marker not in (0xC4, 0xC8, 0xCC)
            and index + 9 <= length
        ):
            height, width = struct.unpack(">HH", data[index + 5 : index + 9])
            return width, height
        index += 2 + segment_length
    return None


def _webp_size(data: bytes) -> tuple[int, int] | None:
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        width = int.from_bytes(data[24:27], "little") + 1
        height = int.from_bytes(data[27:30], "little") + 1
        return width, height
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        width = int.from_bytes(data[26:28], "little") & 0x3FFF
        height = int.from_bytes(data[28:30], "little") & 0x3FFF
        return width, height
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        bits = int.from_bytes(data[21:25], "little")
        width = (bits & 0x3FFF) + 1
        height = ((bits >> 14) & 0x3FFF) + 1
        return width, height
    return None


# ---------- 内部工具 ----------


def _upsert_note(
    conn: sqlite3.Connection, paper_id: str, content_md: str, updated_at: str
) -> None:
    word_count = count_note_words(content_md)
    conn.execute(
        "INSERT INTO notes (paper_id, content_md, word_count, updated_at)"
        " VALUES (?, ?, ?, ?)"
        " ON CONFLICT(paper_id) DO UPDATE SET"
        " content_md = excluded.content_md,"
        " word_count = excluded.word_count,"
        " updated_at = excluded.updated_at",
        (paper_id, content_md, word_count, updated_at),
    )


def _insert_revision(
    conn: sqlite3.Connection, paper_id: str, content_md: str, created_at: str
) -> None:
    if not content_md.strip():
        return
    conn.execute(
        "INSERT INTO note_revisions (id, paper_id, content_md, created_at)"
        " VALUES (?, ?, ?, ?)",
        ("r_" + secrets.token_hex(6), paper_id, content_md, created_at),
    )
    _trim_revisions(conn, paper_id)


def _recent_snapshot(conn: sqlite3.Connection, paper_id: str, now_token: str) -> bool:
    row = conn.execute(
        "SELECT created_at FROM note_revisions WHERE paper_id = ?"
        " ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (paper_id,),
    ).fetchone()
    if row is None:
        return False
    try:
        latest = datetime.fromisoformat(row["created_at"])
        now = datetime.fromisoformat(now_token)
    except ValueError:
        return False
    return now - latest < REVISION_WINDOW


def _trim_revisions(
    conn: sqlite3.Connection, paper_id: str, keep: int = MAX_REVISIONS
) -> None:
    stale = conn.execute(
        "SELECT id FROM note_revisions WHERE paper_id = ?"
        " ORDER BY created_at DESC, rowid DESC LIMIT -1 OFFSET ?",
        (paper_id, keep),
    ).fetchall()
    if stale:
        conn.executemany(
            "DELETE FROM note_revisions WHERE id = ?", [(row["id"],) for row in stale]
        )
