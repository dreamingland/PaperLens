from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import fitz

from app.config import CACHE_DIR, ensure_dirs
from app.services.pdf import extract_pdf_info, resolve_pdf_path

CONTENT_CACHE_DIR = CACHE_DIR / "paper_content"
CHUNK_PAGES = 5
MAX_CONTEXT_CHARS = 45000

STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
    "have", "has", "into", "their", "they", "what", "which", "when", "where",
    "how", "why", "does", "the", "its", "can", "could", "would", "should",
    "paper", "about", "using", "use", "used", "than", "then", "also", "more",
}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _reference_start_page(doc: fitz.Document) -> int | None:
    for index in range(len(doc) - 1, len(doc) // 2, -1):
        text = doc[index].get_text("text")
        if re.search(r"^\s*(References|REFERENCES|Bibliography)\s*$", text, re.MULTILINE):
            return index + 1  # 1-based page number
    return None


def _query_terms(question: str) -> list[str]:
    lower = question.lower()
    terms = [token for token in re.findall(r"[a-z][a-z0-9_\-]{2,}", lower) if token not in STOPWORDS]
    # Chinese bigrams catch terms like 数据准备 / 成本 / 规划 without a tokenizer.
    cjk = re.findall(r"[一-鿿]+", question)
    for sequence in cjk:
        if len(sequence) == 1:
            terms.append(sequence)
        else:
            terms.extend(sequence[i : i + 2] for i in range(len(sequence) - 1))
    return list(dict.fromkeys(terms))


def extract_paper_content(pdf_path: Path, sha256: str) -> dict[str, Any]:
    doc = fitz.open(pdf_path)
    try:
        page_count = len(doc)
        info = extract_pdf_info(pdf_path)
        ref_page = _reference_start_page(doc)
        content_end = (ref_page - 1) if ref_page else page_count
        content_end = max(1, min(content_end, page_count))

        pages: list[dict[str, Any]] = []
        for index in range(content_end):
            text = doc[index].get_text("text")
            pages.append({"page": index + 1, "text": text})

        chunks = []
        for index in range(0, len(pages), CHUNK_PAGES):
            group = pages[index : index + CHUNK_PAGES]
            if not group:
                continue
            start = group[0]["page"]
            end = group[-1]["page"]
            chunks.append(
                {
                    "index": len(chunks),
                    "page_start": start,
                    "page_end": end,
                    "text": "\n\n".join(
                        f"[p. {item['page']}]\n{item['text']}" for item in group
                    ),
                }
            )

        content = {
            "sha256": sha256,
            "title": info["title"],
            "authors_raw": info["authors_raw"],
            "doi": info["doi"],
            "abstract": info["abstract"],
            "page_count": page_count,
            "reference_start_page": ref_page,
            "content_end_page": content_end,
            "pages": pages,
            "chunks": chunks,
            "extracted_at": _now(),
        }
    finally:
        doc.close()

    ensure_dirs()
    CONTENT_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = CONTENT_CACHE_DIR / f"{sha256}.json"
    tmp_path = cache_path.with_suffix(".tmp")
    tmp_path.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
    tmp_path.replace(cache_path)
    return content


def get_paper_content(
    conn: sqlite3.Connection, paper_id: str, *, refresh: bool = False
) -> dict[str, Any]:
    resolved = resolve_pdf_path(conn, paper_id)
    if resolved is None:
        raise FileNotFoundError("该文献尚未挂载 PDF")
    path, _ = resolved
    row = conn.execute("SELECT pdf_sha256 FROM papers WHERE id = ?", (paper_id,)).fetchone()
    sha = row["pdf_sha256"] if row else None
    if not sha:
        import hashlib

        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        sha = digest
        conn.execute(
            "UPDATE papers SET pdf_sha256 = ? WHERE id = ?", (digest, paper_id)
        )
        conn.commit()

    cache_path = CONTENT_CACHE_DIR / f"{sha}.json"
    if cache_path.exists() and not refresh:
        try:
            return json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    return extract_paper_content(path, sha)


def build_guide_text(content: dict[str, Any], max_chars: int = 90000) -> str:
    """Return all content pages with page markers, trimmed to a budget."""
    pieces: list[str] = []
    for page in content.get("pages", []):
        pieces.append(f"[p. {page['page']}]\n{page['text']}")
    text = "\n\n".join(pieces)
    if len(text) > max_chars:
        # Keep the beginning and end; the middle is represented by chunk digests.
        half = max_chars // 2
        text = text[:half] + "\n\n[... middle omitted ...]\n\n" + text[-half:]
    return text


def select_question_context(
    content: dict[str, Any], question: str, max_chars: int = MAX_CONTEXT_CHARS
) -> str:
    terms = _query_terms(question)
    chunks = content.get("chunks") or []
    if not chunks:
        return ""

    total_chars = sum(len(chunk["text"]) for chunk in chunks)
    if total_chars <= max_chars:
        selected = chunks
    else:
        scored: list[tuple[float, int]] = []
        for chunk in chunks:
            text = chunk["text"].lower()
            score = 0.0
            for term in terms:
                count = text.count(term)
                if count:
                    score += min(count, 8) * (1.0 + min(len(term), 8) / 8)
            scored.append((score, chunk["index"]))
        scored.sort(reverse=True)

        chosen: list[int] = []
        used = 0
        # Relevance first: avoid a huge intro chunk crowding out the answer.
        for _, index in scored:
            if index in chosen:
                continue
            size = len(chunks[index]["text"])
            if used + size <= max_chars:
                chosen.append(index)
                used += size
            elif not chosen:
                chosen.append(index)
                used = max_chars
                break
        # Add the intro and conclusion only if there is room left.
        for index in [0, len(chunks) - 1]:
            if index in chosen:
                continue
            size = len(chunks[index]["text"])
            if used + size <= max_chars:
                chosen.append(index)
                used += size
        selected = [chunks[idx] for idx in sorted(chosen)]

    header = (
        f"标题：{content.get('title')}\n"
        f"作者：{content.get('authors_raw')}\n"
        f"摘要：{content.get('abstract')}\n\n"
    )
    body = "\n\n".join(
        f"[p. {chunk['page_start']}-{chunk['page_end']}]\n{chunk['text']}"
        for chunk in selected
    )
    return (header + body)[: max_chars + len(header)]
