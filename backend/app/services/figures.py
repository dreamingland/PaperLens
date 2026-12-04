from __future__ import annotations

import json
import re
import secrets
import sqlite3
from pathlib import Path
from typing import Any, Callable

import fitz

from app.config import FIGURES_DIR, ensure_dirs
from app.llm.client import LLMError, LLMResponse, vision_json
from app.seed.common import now_iso
from app.services.paper_content import get_paper_content
from app.services.pdf import resolve_pdf_path

CAPTION_RE = re.compile(r"^(Figure|Fig\.?|Table)\s*([0-9]+[A-Za-z]?)\s*[.:]", re.IGNORECASE)
Progress = Callable[[str, int, str], None]


def _caption_label(kind: str, number: str) -> str:
    return f"{'Table' if kind.lower().startswith('table') else 'Fig.'} {number}"


def _caption_blocks(page: fitz.Page) -> list[dict[str, Any]]:
    result = []
    for block in page.get_text("dict").get("blocks", []):
        if block.get("type") != 0:
            continue
        text = " ".join(
            "".join(span.get("text", "") for span in line.get("spans", []))
            for line in block.get("lines", [])
        )
        normalized = re.sub(r"\s+", " ", text).strip()
        match = CAPTION_RE.match(normalized)
        if not match or len(normalized) < 12:
            continue
        kind = "table" if match.group(1).lower().startswith("table") else "figure"
        result.append(
            {
                "label": _caption_label(kind, match.group(2)),
                "kind": kind,
                "caption": normalized[:700],
                "page": page.number + 1,
                "bbox": fitz.Rect(block["bbox"]),
            }
        )
    return result


def _graphic_rects(page: fitz.Page) -> list[fitz.Rect]:
    rects: list[fitz.Rect] = []
    for drawing in page.get_drawings():
        rect = fitz.Rect(drawing["rect"])
        if rect.width >= 8 and rect.height >= 8:
            rects.append(rect)
    for image in page.get_image_info():
        bbox = image.get("bbox")
        if bbox:
            rect = fitz.Rect(bbox)
            if rect.width >= 12 and rect.height >= 12:
                rects.append(rect)
    return rects


def _horizontal_match(caption: fitz.Rect, rect: fitz.Rect, page_width: float) -> bool:
    overlap = min(caption.x1, rect.x1) - max(caption.x0, rect.x0)
    if overlap > 4:
        return True
    if caption.width > page_width * 0.65:
        return True
    if rect.width > page_width * 0.55:
        return True
    return False


def _merge_cluster(rects: list[fitz.Rect], *, above: bool) -> fitz.Rect | None:
    if not rects:
        return None
    # The list is ordered by proximity to the caption. Grow a cluster while
    # the next rectangle is close to the current union.
    union = fitz.Rect(rects[0])
    pending = list(rects[1:])
    changed = True
    while changed:
        changed = False
        for rect in list(pending):
            gap = (
                union.y0 - rect.y1 if above else rect.y0 - union.y1
            )
            if gap <= 60:
                union |= rect
                pending.remove(rect)
                changed = True
    return union


def _crop_for_caption(page: fitz.Page, caption: dict[str, Any]) -> fitz.Rect | None:
    page_rect = page.rect
    cap_rect: fitz.Rect = caption["bbox"]
    graphics = [
        rect
        for rect in _graphic_rects(page)
        if _horizontal_match(cap_rect, rect, page_rect.width)
    ]
    is_table = caption["kind"] == "table"

    if is_table:
        candidates = [rect for rect in graphics if rect.y0 >= cap_rect.y1 - 2]
        candidates.sort(key=lambda rect: rect.y0)
        union = _merge_cluster(candidates, above=False)
        if union is not None and union.height >= 35:
            clip = fitz.Rect(
                max(24, min(union.x0, cap_rect.x0) - 6),
                cap_rect.y1 + 4,
                min(page_rect.width - 24, max(union.x1, cap_rect.x1) + 6),
                min(page_rect.height - 24, union.y1 + 8),
            )
        else:
            clip = fitz.Rect(
                max(24, cap_rect.x0 - 8),
                min(page_rect.height - 30, cap_rect.y1 + 6),
                min(page_rect.width - 24, cap_rect.x1 + 8),
                min(page_rect.height - 24, cap_rect.y1 + page_rect.height * 0.4),
            )
    else:
        candidates = [rect for rect in graphics if rect.y1 <= cap_rect.y0 + 2]
        candidates.sort(key=lambda rect: cap_rect.y0 - rect.y1)
        union = _merge_cluster(candidates, above=True)
        if union is not None and union.height >= 35:
            clip = fitz.Rect(
                max(24, min(union.x0, cap_rect.x0) - 6),
                max(24, union.y0 - 6),
                min(page_rect.width - 24, max(union.x1, cap_rect.x1) + 6),
                max(40, cap_rect.y0 - 4),
            )
        else:
            clip = fitz.Rect(
                max(24, cap_rect.x0 - 8),
                max(24, cap_rect.y0 - page_rect.height * 0.45),
                min(page_rect.width - 24, cap_rect.x1 + 8),
                max(40, cap_rect.y0 - 4),
            )

    clip = clip & page_rect
    if clip.width < 60 or clip.height < 35:
        return None
    return clip


def _extract_candidates(pdf_path: Path, content: dict[str, Any]) -> list[dict[str, Any]]:
    ensure_dirs()
    content_end = content.get("content_end_page") or content.get("page_count") or 0
    doc = fitz.open(pdf_path)
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    try:
        for index in range(min(content_end, len(doc))):
            page = doc[index]
            for caption in _caption_blocks(page):
                key = (caption["label"], caption["page"])
                if key in seen:
                    continue
                seen.add(key)
                clip = _crop_for_caption(page, caption)
                if clip is None:
                    continue
                pix = page.get_pixmap(matrix=fitz.Matrix(2, 2), clip=clip, alpha=False)
                candidates.append(
                    {
                        "label": caption["label"],
                        "kind": caption["kind"],
                        "caption": caption["caption"],
                        "page": caption["page"],
                        "bbox": [round(value, 2) for value in clip],
                        "png_bytes": pix.tobytes("png"),
                        "importance": 3,
                        "description": caption["caption"],
                        "title": caption["label"],
                    }
                )
    finally:
        doc.close()
    return candidates


def _score_candidate(candidate: dict[str, Any]) -> float:
    label = candidate["label"]
    number_match = re.search(r"\d+", label)
    number = int(number_match.group()) if number_match else 99
    score = 0.0
    if candidate["kind"] == "figure":
        score += 4
    if number <= 2:
        score += 3
    elif number <= 4:
        score += 1
    score += min(len(candidate["caption"]), 400) / 400
    return score


def _vision_analyze(
    candidates: list[dict[str, Any]], limit: int = 8
) -> tuple[list[dict[str, Any]], list[LLMResponse]]:
    responses: list[LLMResponse] = []
    candidates = sorted(candidates, key=_score_candidate, reverse=True)[:limit]
    analyzed = []
    for candidate in candidates:
        image_path = candidate.get("_image_path")
        if not image_path:
            continue
        try:
            result, response = vision_json(
                Path(image_path),
                caption=candidate["caption"],
                page=candidate["page"],
            )
            responses.append(response)
        except LLMError:
            result = {}
        if result.get("is_figure") is False:
            continue
        if float(result.get("caption_match", 1) or 1) < 0.35:
            continue
        candidate["kind"] = result.get("kind") or candidate["kind"]
        candidate["title"] = result.get("title") or candidate["title"]
        candidate["description"] = result.get("description") or candidate["description"]
        try:
            candidate["importance"] = max(1, min(5, int(result.get("importance", 3))))
        except (TypeError, ValueError):
            candidate["importance"] = 3
        analyzed.append(candidate)
    return analyzed, responses


def _store_candidates(
    conn: sqlite3.Connection, paper_id: str, candidates: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    ensure_dirs()
    target_dir = FIGURES_DIR / paper_id
    target_dir.mkdir(parents=True, exist_ok=True)
    conn.execute("DELETE FROM figures WHERE paper_id = ?", (paper_id,))
    for candidate in candidates:
        figure_id = "f_" + secrets.token_hex(6)
        image_path = target_dir / f"{figure_id}.png"
        image_path.write_bytes(candidate["png_bytes"])
        relative = f"figures/{paper_id}/{figure_id}.png"
        conn.execute(
            """
            INSERT INTO figures(id, paper_id, label, page, bbox_json, image_path, thumb_path,
                caption, kind, description, importance, selected, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                figure_id,
                paper_id,
                candidate["label"],
                candidate["page"],
                json.dumps(candidate.get("bbox")),
                relative,
                None,
                candidate["caption"],
                candidate["kind"],
                candidate["description"],
                candidate["importance"],
                1,
                now_iso(),
            ),
        )
    conn.commit()
    return list_figures(conn, paper_id)


def list_figures(conn: sqlite3.Connection, paper_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM figures WHERE paper_id = ? ORDER BY selected DESC, importance DESC, page",
        (paper_id,),
    ).fetchall()
    return [dict(row) for row in rows]


def ensure_figures(
    conn: sqlite3.Connection,
    paper_id: str,
    *,
    force: bool = False,
    progress: Progress | None = None,
    on_llm: Callable[[LLMResponse, str], None] | None = None,
) -> list[dict[str, Any]]:
    existing = list_figures(conn, paper_id)
    if existing and not force:
        return existing

    resolved = resolve_pdf_path(conn, paper_id)
    if resolved is None:
        raise FileNotFoundError("该文献尚未挂载 PDF")
    pdf_path, _ = resolved
    if progress:
        progress("parse", 12, "解析 PDF 以定位图表…")
    content = get_paper_content(conn, paper_id)
    candidates = _extract_candidates(pdf_path, content)
    if not candidates:
        return []

    if progress:
        progress("figures", 25, f"找到 {len(candidates)} 个图表候选，裁剪并经千问校验…")

    # Write provisional files so the vision model can inspect them.
    target_dir = FIGURES_DIR / paper_id
    target_dir.mkdir(parents=True, exist_ok=True)
    for index, candidate in enumerate(candidates):
        tmp_path = target_dir / f"_cand_{index}.png"
        tmp_path.write_bytes(candidate["png_bytes"])
        candidate["_image_path"] = str(tmp_path)

    analyzed, responses = _vision_analyze(candidates)
    if on_llm:
        for response in responses:
            on_llm(response, "figure_vision")

    # Keep the most important figures; ensure at least a few if vision failed.
    analyzed.sort(key=lambda item: (item["importance"], -item["page"]), reverse=True)
    selected = analyzed[:6]
    selected.sort(key=lambda item: item["page"])

    # Remove provisional images; final images get stable IDs.
    for candidate in candidates:
        path = Path(candidate.get("_image_path", ""))
        if path.exists():
            path.unlink(missing_ok=True)

    if progress:
        progress("figures", 45, f"保留 {len(selected)} 张关键图表")
    return _store_candidates(conn, paper_id, selected)
