from __future__ import annotations

import base64
import io
import shutil
import zipfile

import pytest
from fastapi.testclient import TestClient

from app.config import NOTE_ASSETS_DIR
from app.db import connect, init_db
from app.main import app

PAPER_ID = "p_testnote"
# 1x1 透明 PNG
PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8"
    "z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture(scope="module")
def client():
    init_db()
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def paper(client: TestClient) -> str:  # noqa: ARG001 - ensure app initialized
    shutil.rmtree(NOTE_ASSETS_DIR / PAPER_ID, ignore_errors=True)
    conn = connect()
    conn.execute("DELETE FROM papers WHERE id = ?", (PAPER_ID,))
    conn.execute(
        "INSERT OR IGNORE INTO venues (id, name, year, display_order, color)"
        " VALUES ('v_test', 'TestConf', 2026, 0, '#123456')"
    )
    conn.execute(
        "INSERT INTO papers (id, venue_id, title, title_norm, created_at, updated_at)"
        " VALUES (?, 'v_test', 'Notes Test Paper', 'notes test paper', ?, ?)",
        (PAPER_ID, "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()
    yield PAPER_ID
    shutil.rmtree(NOTE_ASSETS_DIR / PAPER_ID, ignore_errors=True)


def note_url(paper_id: str) -> str:
    return f"/api/papers/{paper_id}/note"


def test_note_roundtrip_and_conflict(client: TestClient, paper: str):
    response = client.get(note_url(paper))
    assert response.status_code == 200
    assert response.json() == {
        "paper_id": paper,
        "content_md": "",
        "word_count": 0,
        "updated_at": None,
    }

    created = client.put(
        note_url(paper), json={"content_md": "第一版笔记", "expected_updated_at": None}
    )
    assert created.status_code == 200
    first = created.json()
    assert first["word_count"] == 5
    assert first["updated_at"]

    updated = client.put(
        note_url(paper),
        json={"content_md": "第二版笔记", "expected_updated_at": first["updated_at"]},
    )
    assert updated.status_code == 200
    second = updated.json()

    stale = client.put(
        note_url(paper),
        json={"content_md": "过期覆盖", "expected_updated_at": first["updated_at"]},
    )
    assert stale.status_code == 409
    detail = stale.json()["detail"]
    assert detail["code"] == "conflict"
    assert detail["updated_at"] == second["updated_at"]


def test_revisions_and_restore(client: TestClient, paper: str):
    first = client.put(
        note_url(paper), json={"content_md": "版本 A", "expected_updated_at": None}
    ).json()
    client.put(
        note_url(paper),
        json={"content_md": "版本 B", "expected_updated_at": first["updated_at"]},
    )

    revisions = client.get(f"{note_url(paper)}/revisions").json()["items"]
    assert len(revisions) == 1
    revision_id = revisions[0]["id"]

    detail = client.get(f"{note_url(paper)}/revisions/{revision_id}")
    assert detail.status_code == 200
    assert detail.json()["content_md"] == "版本 A"

    restored = client.post(f"{note_url(paper)}/revisions/{revision_id}/restore")
    assert restored.status_code == 200
    assert restored.json()["content_md"] == "版本 A"

    revisions_after = client.get(f"{note_url(paper)}/revisions").json()["items"]
    assert len(revisions_after) == 2
    newest = client.get(
        f"{note_url(paper)}/revisions/{revisions_after[0]['id']}"
    ).json()
    assert newest["content_md"] == "版本 B"


def test_import_normalizes_and_snapshots(client: TestClient, paper: str):
    client.put(note_url(paper), json={"content_md": "旧笔记", "expected_updated_at": None})

    response = client.post(
        f"{note_url(paper)}/import",
        files={
            "file": (
                "note.md",
                b"\xef\xbb\xbf# \xe6\xa0\x87\xe9\xa2\x98\r\n\r\n\xe5\x86\x85\xe5\xae\xb9",
                "text/markdown",
            )
        },
    )
    assert response.status_code == 200
    assert response.json()["content_md"] == "# 标题\n\n内容"

    revisions = client.get(f"{note_url(paper)}/revisions").json()["items"]
    assert revisions, "导入前的旧内容应进入历史"
    detail = client.get(f"{note_url(paper)}/revisions/{revisions[0]['id']}").json()
    assert detail["content_md"] == "旧笔记"


def test_import_rejects_binary_and_wrong_extension(client: TestClient, paper: str):
    binary = client.post(
        f"{note_url(paper)}/import",
        files={"file": ("note.md", b"abc\x00def", "text/markdown")},
    )
    assert binary.status_code == 400

    wrong = client.post(
        f"{note_url(paper)}/import",
        files={"file": ("note.txt", b"hello", "text/plain")},
    )
    assert wrong.status_code == 400


def test_asset_upload_serving_and_zip_export(client: TestClient, paper: str):
    uploaded = client.post(
        f"{note_url(paper)}/assets",
        files={"file": ("shot.png", PNG_1PX, "image/png")},
    )
    assert uploaded.status_code == 200
    asset = uploaded.json()
    assert asset["width"] == 1
    assert asset["height"] == 1
    assert asset["mime"] == "image/png"

    served = client.get(asset["url"])
    assert served.status_code == 200
    assert served.content == PNG_1PX
    assert served.headers["content-type"] == "image/png"

    content = f"# 图笔记\n\n![]({asset['url']})\n"
    client.put(note_url(paper), json={"content_md": content, "expected_updated_at": None})

    exported = client.get(f"{note_url(paper)}/export")
    assert exported.status_code == 200
    assert exported.headers["content-type"] == "application/zip"
    assert "filename*=UTF-8''" in exported.headers["content-disposition"]

    archive = zipfile.ZipFile(io.BytesIO(exported.content))
    note_md = archive.read("note.md").decode("utf-8")
    filename = asset["filename"]
    assert f"assets/{filename}" in note_md
    assert archive.read(f"assets/{filename}") == PNG_1PX


def test_export_markdown_without_images(client: TestClient, paper: str):
    client.put(
        note_url(paper), json={"content_md": "# 纯文字\n", "expected_updated_at": None}
    )
    exported = client.get(f"{note_url(paper)}/export")
    assert exported.status_code == 200
    assert exported.headers["content-type"].startswith("text/markdown")
    assert exported.content.decode("utf-8") == "# 纯文字\n"

    latest = client.get(note_url(paper)).json()["updated_at"]
    client.put(
        note_url(paper),
        json={"content_md": "   ", "expected_updated_at": latest},
    )
    empty = client.get(f"{note_url(paper)}/export")
    assert empty.status_code == 404


def test_search_matches_note_content(client: TestClient, paper: str):
    client.put(
        note_url(paper),
        json={"content_md": "笔记里提到超导量子干涉仪", "expected_updated_at": None},
    )

    by_note = client.get("/api/papers", params={"q": "超导量子干涉仪"})
    assert by_note.status_code == 200
    items = [item for item in by_note.json()["items"] if item["id"] == paper]
    assert items and items[0]["note_match"] is True

    by_title = client.get("/api/papers", params={"q": "Notes Test Paper"})
    items = [item for item in by_title.json()["items"] if item["id"] == paper]
    assert items and items[0]["note_match"] is False


def test_unknown_paper_404(client: TestClient):
    assert client.get(note_url("p_missing")).status_code == 404
    assert client.get(f"{note_url('p_missing')}/export").status_code == 404
    assert client.put(
        note_url("p_missing"), json={"content_md": "x", "expected_updated_at": None}
    ).status_code == 404
