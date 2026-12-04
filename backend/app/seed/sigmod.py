from __future__ import annotations

import hashlib
import json
import shutil
import sqlite3
from pathlib import Path
from typing import Any

import fitz

from app.config import SEED_SIGMOD_PATH, SIGMOD_DIR, PAPERS_DIR

from .common import make_paper_id, upsert_paper


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _page_count(path: Path) -> int | None:
    try:
        with fitz.open(path) as doc:
            return len(doc)
    except Exception:
        return None


def seed_sigmod(
    conn: sqlite3.Connection, sigmod_dir: Path = SIGMOD_DIR
) -> dict[str, Any]:
    items = json.loads(SEED_SIGMOD_PATH.read_text(encoding="utf-8"))
    imported = 0
    warnings: list[str] = []

    for item in items:
        source = sigmod_dir / item["filename"]
        source_key = f"sigmod2026:{item['filename']}"
        paper_id = make_paper_id(source_key)
        dest = PAPERS_DIR / paper_id / "source.pdf"

        pdf_meta: dict[str, Any] = {}
        if source.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            if not dest.exists():
                shutil.copy2(source, dest)
            pdf_meta = {
                "pdf_path": f"papers/{paper_id}/source.pdf",
                "pdf_filename": item["filename"],
                "pdf_sha256": _sha256(dest),
                "page_count": _page_count(dest),
            }
        else:
            warnings.append(f"缺少 PDF：{source}")

        data = {
            "id": paper_id,
            "source_key": source_key,
            "venue_id": "sigmod-2026",
            "title": item["title"],
            "authors": item.get("authors", []),
            "authors_raw": ", ".join(item.get("authors", [])),
            "summary_short": item["summary"],
            "core_content": item["summary"],
            "track": None,
            "session": None,
            "relevance": "core",
            "tags": item.get("tags", []),
            "source": "sigmod_local",
            "needs_review": False,
            "provenance": {
                "importer": "sigmod_pdf",
                "filename": item["filename"],
                "aliases": item.get("aliases", []),
            },
            "is_recommended": False,
            "priority": 3,
            **pdf_meta,
        }
        upsert_paper(conn, data)
        imported += 1

    return {"imported": imported, "warnings": warnings}
