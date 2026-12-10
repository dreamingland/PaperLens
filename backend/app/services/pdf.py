from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
import time
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

import fitz
from fastapi import UploadFile

from app.config import (
    DATA_DIR,
    FIGURES_DIR,
    MAX_PDF_BYTES,
    NOTE_ASSETS_DIR,
    PAPERS_DIR,
    PDF_TITLE_MATCH_THRESHOLD,
    TMP_DIR,
    ensure_dirs,
)
from app.seed.common import clean_markdown, now_iso, normalize_title

DOI_RE = re.compile(r"(10\.\d{4,9}/[^\s\"<>]+)")


class PdfImportError(Exception):
    """Base class for user-facing PDF import errors."""


class PdfTooLargeError(PdfImportError):
    pass


class InvalidPdfError(PdfImportError):
    pass


class TitleMismatchError(PdfImportError):
    def __init__(self, extracted_title: str, similarity: float):
        super().__init__("PDF 标题与文献标题不一致")
        self.extracted_title = extracted_title
        self.similarity = similarity


def _bad_metadata_title(title: str) -> bool:
    lowered = title.lower()
    return (
        not title
        or len(title.strip()) < 8
        or lowered.endswith(".pdf")
        or "untitled" in lowered
        or "microsoft word" in lowered
        or "powerpoint" in lowered
    )


# Running headers / stamps that are often larger than the actual title.
_TITLE_BOILERPLATE_RE = re.compile(
    r"^(?:arxiv:\d{4}\.\d{4,5}(?:v\d+)?\s*\["
    r"|published (?:as|in) (?:a conference paper|the proceedings)"
    r"|under review as a conference paper"
    r"|preprint\.?\s+under review"
    r"|proceedings of the \d"
    r"|copyright\s+©"
    r"|doi:)",
    re.IGNORECASE,
)


def _title_from_first_page(page: fitz.Page) -> str:
    """Best-effort title extraction from the largest text near the top."""
    try:
        data = page.get_text("dict")
    except Exception:
        return ""
    lines: list[tuple[float, float, str]] = []
    for block in data.get("blocks", []):
        if block.get("type") != 0:
            continue
        for line in block.get("lines", []):
            spans = line.get("spans", [])
            text = "".join(span.get("text", "") for span in spans).strip()
            if len(text) < 4:
                continue
            size = max((span.get("size", 0) for span in spans), default=0)
            y0 = line.get("bbox", (0, 0, 0, 0))[1]
            if y0 > page.rect.height * 0.55:
                continue
            if text.lower().startswith(("https://", "http://")):
                continue
            if _TITLE_BOILERPLATE_RE.match(text):
                continue
            lines.append((size, y0, text))
    if not lines:
        return ""
    lines.sort(key=lambda item: item[0], reverse=True)
    top_size = lines[0][0]
    picked = [item for item in lines if item[0] >= top_size - 0.5][:3]
    picked.sort(key=lambda item: item[1])
    return clean_markdown(" ".join(item[2] for item in picked))[:250]


def extract_pdf_info(path: Path) -> dict[str, Any]:
    try:
        doc = fitz.open(path)
    except Exception as exc:
        raise InvalidPdfError("无法打开 PDF，文件可能已损坏或不是 PDF") from exc

    try:
        if doc.needs_pass:
            raise InvalidPdfError("PDF 已加密，无法读取")
        if len(doc) == 0:
            raise InvalidPdfError("PDF 没有页面")
        metadata = doc.metadata or {}
        title = clean_markdown(metadata.get("title") or "")
        if _bad_metadata_title(title):
            title = _title_from_first_page(doc[0])
        authors = clean_markdown(metadata.get("author") or "")
        first_page = doc[0].get_text()
        doi_match = DOI_RE.search(first_page)
        doi = doi_match.group(1).rstrip(".,;") if doi_match else None
        abstract = _extract_abstract(first_page)
        return {
            "title": title,
            "authors_raw": authors,
            "page_count": len(doc),
            "first_page_snippet": re.sub(r"\s+", " ", first_page)[:800],
            "doi": doi,
            "abstract": abstract,
        }
    finally:
        doc.close()


def _extract_abstract(first_page: str) -> str:
    text = re.sub(r"-\n", "", first_page)
    text = re.sub(r"\n+", "\n", text)
    match = re.search(
        r"(?:Abstract|ABSTRACT)\s*[:—\-]?\s*(.{80,2500}?)(?:\n(?:CCS Concepts|Keywords|1\s+Introduction|Categories and Subject)|$)",
        text,
        flags=re.DOTALL,
    )
    if not match:
        return ""
    return clean_markdown(match.group(1))[:1800]


def title_similarity(left: str, right: str) -> float:
    a = normalize_title(left)
    b = normalize_title(right)
    if not a or not b:
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    shorter, longer = (a, b) if len(a) <= len(b) else (b, a)
    if len(shorter) >= 12 and shorter in longer:
        ratio = max(ratio, 0.86 + 0.12 * (len(shorter) / len(longer)))
    return round(min(ratio, 1.0), 4)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _validate_magic(path: Path) -> None:
    with path.open("rb") as handle:
        if handle.read(5) != b"%PDF-":
            raise InvalidPdfError("文件不是有效的 PDF（缺少 %PDF- 标识）")


async def save_upload_to_temp(upload: UploadFile, token: str) -> tuple[Path, str]:
    ensure_dirs()
    filename = Path(upload.filename or "paper.pdf").name
    filename = re.sub(r"[\x00-\x1f]", "", filename)[:200] or "paper.pdf"
    dest = TMP_DIR / f"{token}.pdf"
    size = 0
    try:
        with dest.open("wb") as out:
            while True:
                chunk = await upload.read(1024 * 1024)
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_PDF_BYTES:
                    raise PdfTooLargeError("PDF 超过 100MB 限制")
                out.write(chunk)
        if size == 0:
            raise InvalidPdfError("上传文件为空")
        _validate_magic(dest)
        return dest, filename
    except Exception:
        dest.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()


def cleanup_tmp(max_age_hours: int = 24) -> int:
    ensure_dirs()
    cutoff = time.time() - max_age_hours * 3600
    removed = 0
    for pattern in ("*.pdf", "*.json"):
        for path in TMP_DIR.glob(pattern):
            try:
                if path.stat().st_mtime < cutoff:
                    path.unlink(missing_ok=True)
                    removed += 1
            except OSError:
                continue
    return removed


def _merge_provenance(existing: str | None, provenance: dict[str, Any] | None) -> str:
    try:
        data = json.loads(existing or "{}")
    except (TypeError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    if provenance:
        data["pdf_fetch"] = provenance
    else:
        data.pop("pdf_fetch", None)
    return json.dumps(data, ensure_ascii=False)


def _paper_row(conn: sqlite3.Connection, paper_id: str) -> sqlite3.Row | None:
    return conn.execute(
        """
        SELECT p.*, v.name AS venue_name, v.year AS venue_year
        FROM papers p JOIN venues v ON v.id = p.venue_id
        WHERE p.id = ?
        """,
        (paper_id,),
    ).fetchone()


def attach_pdf(
    conn: sqlite3.Connection,
    paper_id: str,
    source_path: Path,
    original_filename: str,
    *,
    force: bool = False,
    provenance: dict[str, Any] | None = None,
) -> dict[str, Any]:
    paper = _paper_row(conn, paper_id)
    if paper is None:
        raise LookupError("文献不存在")

    info = extract_pdf_info(source_path)
    similarity = title_similarity(info["title"], paper["title"])
    if similarity < PDF_TITLE_MATCH_THRESHOLD and not force:
        raise TitleMismatchError(info["title"], similarity)

    dest_dir = PAPERS_DIR / paper_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / "source.pdf"
    if dest.exists():
        shutil.copy2(dest, dest_dir / "source.prev.pdf")
    shutil.copy2(source_path, dest)
    source_path.unlink(missing_ok=True)

    sha = _sha256(dest)
    page_count = info["page_count"]
    original_filename = re.sub(r"[\x00-\x1f]", "", original_filename)[:200] or "paper.pdf"
    now = now_iso()
    merged_provenance = _merge_provenance(paper["provenance_json"], provenance)
    conn.execute(
        """
        UPDATE papers
        SET pdf_status = 'local', pdf_path = ?, pdf_filename = ?, pdf_sha256 = ?,
            page_count = ?, provenance_json = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            f"papers/{paper_id}/source.pdf",
            original_filename,
            sha,
            page_count,
            merged_provenance,
            now,
            paper_id,
        ),
    )
    conn.commit()
    return {
        "paper_id": paper_id,
        "paper_title": paper["title"],
        "extracted_title": info["title"],
        "similarity": similarity,
        "page_count": page_count,
        "filename": original_filename,
        "sha256": sha,
    }


def unbind_pdf(conn: sqlite3.Connection, paper_id: str) -> None:
    paper = _paper_row(conn, paper_id)
    if paper is None:
        raise LookupError("文献不存在")
    if paper["pdf_status"] == "local":
        dest = PAPERS_DIR / paper_id / "source.pdf"
        if dest.exists():
            dest.replace(PAPERS_DIR / paper_id / "source.prev.pdf")
    conn.execute(
        """
        UPDATE papers
        SET pdf_status = 'none', pdf_path = NULL, pdf_filename = NULL,
            pdf_sha256 = NULL, page_count = NULL, updated_at = ?
        WHERE id = ?
        """,
        (now_iso(), paper_id),
    )
    conn.commit()


def delete_paper(conn: sqlite3.Connection, paper_id: str) -> dict[str, Any]:
    """删除文献本体及全部本地衍生数据（PDF/导读/笔记/图表/问答/任务）。

    DB 侧靠外键级联（guides/figures/notes/note_assets/note_revisions/
    chat_threads→chat_messages/jobs；papers_fts 由 AFTER DELETE 触发器清理）；
    磁盘侧移除按 paper_id 分目录的 papers/figures/note_assets 三份内容。
    """
    paper = _paper_row(conn, paper_id)
    if paper is None:
        raise LookupError("文献不存在")
    # llm_calls 对 papers/jobs 都是无级联外键（NO ACTION）：先把本篇文献及其
    # 论文级任务（导读/PDF 获取）产生的调用记录解链，保留花费日志、只断关联，
    # 否则 DELETE papers 连带 jobs 级联时会被 llm_calls 拦下。
    conn.execute(
        """
        UPDATE llm_calls SET paper_id = NULL, job_id = NULL
        WHERE paper_id = ?
           OR job_id IN (SELECT id FROM jobs WHERE paper_id = ?)
        """,
        (paper_id, paper_id),
    )
    conn.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
    conn.commit()
    removed: list[str] = []
    data_root = DATA_DIR.resolve()
    for root in (PAPERS_DIR, FIGURES_DIR, NOTE_ASSETS_DIR):
        target = root / paper_id
        resolved = target.resolve()
        # paper_id 来自库内主键，这里仍按 resolve_pdf_path 的口径防越界
        if not resolved.is_relative_to(root.resolve()) or not resolved.exists():
            continue
        shutil.rmtree(resolved, ignore_errors=True)
        removed.append(str(resolved.relative_to(data_root)))
    return {"paper_id": paper_id, "title": paper["title"], "removed_dirs": removed}


def resolve_pdf_path(conn: sqlite3.Connection, paper_id: str) -> tuple[Path, str] | None:
    row = conn.execute(
        "SELECT pdf_path, pdf_filename FROM papers WHERE id = ?", (paper_id,)
    ).fetchone()
    if not row or not row["pdf_path"]:
        return None
    path = (DATA_DIR / row["pdf_path"]).resolve()
    expected_root = PAPERS_DIR.resolve()
    if not path.is_relative_to(expected_root):
        return None
    if not path.exists():
        return None
    return path, row["pdf_filename"] or path.name


def find_candidates(
    conn: sqlite3.Connection,
    extracted_title: str,
    extracted_doi: str | None = None,
    limit: int = 5,
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT p.id, p.title, p.doi, p.authors_json, p.authors_raw, p.summary_short,
               p.relevance, p.pdf_status, v.name AS venue_name, v.year AS venue_year
        FROM papers p JOIN venues v ON v.id = p.venue_id
        """
    ).fetchall()
    scored = []
    for row in rows:
        similarity = title_similarity(extracted_title, row["title"])
        if extracted_doi and row["doi"] and row["doi"].lower() == extracted_doi.lower():
            similarity = 1.0
        if similarity < 0.5:
            continue
        scored.append(
            {
                "id": row["id"],
                "title": row["title"],
                "authors": json.loads(row["authors_json"] or "[]"),
                "authors_raw": row["authors_raw"],
                "summary_short": row["summary_short"],
                "relevance": row["relevance"],
                "pdf_status": row["pdf_status"],
                "venue_name": row["venue_name"],
                "venue_year": row["venue_year"],
                "similarity": similarity,
            }
        )
    scored.sort(key=lambda item: item["similarity"], reverse=True)
    return scored[:limit]
