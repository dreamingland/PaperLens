"""Deterministic importer for the six-conference LLM-agent survey.

The survey has two shapes:
* core/demo/boundary tables (6 or 7 columns)
* boundary bullet lists for NSDI / SIGCOMM / EuroSys / ICSE

LLM is deliberately not used here: seeding must be repeatable and auditable.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from .common import clean_markdown, normalize_title, shorten_text, split_authors
from .venues import VENUE_BY_NAME

VENUE_HEADING_RE = re.compile(r"^##\s+\d+\.\s+(.+?)\s+(\d{4})\s*$")
SECTION_RE = re.compile(r"^###\s+(.+?)\s*$")
LINK_RE = re.compile(r"\[([^\]]+)\]\((https?://[^)\s]+)\)")
DOI_RE = re.compile(r"(10\.\d{4,9}/[^\s)\]>]+)")
TABLE_SEPARATOR_RE = re.compile(r"^\s*\|[\s:|-]+\|\s*$")

RECOMMENDED_MARKERS = [
    "agentix",
    "murakkab",
    "cortex",
    "aims",
    "from imperative to declarative",
    "networked agent memory",
    "deepprep",
    "multi objective agentic rewrites",
    "elt bench",
    "agentspec",
]


def _venue_for(name: str, year: int) -> dict[str, Any]:
    venue = VENUE_BY_NAME.get(name.strip().lower())
    if venue:
        return venue
    return {
        "id": f"{re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')}-{year}",
        "name": name.strip(),
        "year": year,
        "display_order": 99,
        "color": "#64748b",
    }


def _classify_section(heading: str) -> tuple[str | None, str | None]:
    if "核心论文" in heading:
        track = None
        if "Research" in heading:
            track = "Research"
        elif "SEIP" in heading:
            track = "SEIP"
        return "core", track
    if "边界/相关" in heading:
        return "boundary", None
    if "Demo" in heading:
        return "demo", None
    return None, None


def _split_row(line: str) -> list[str]:
    text = line.strip()
    if text.startswith("|"):
        text = text[1:]
    if text.endswith("|"):
        text = text[:-1]
    return [cell.strip() for cell in text.split("|")]


def _find_col(headers: list[str], *names: str) -> int | None:
    for idx, header in enumerate(headers):
        for name in names:
            if header == name or name in header:
                return idx
    return None


def _cell(cells: list[str], idx: int | None) -> str:
    if idx is None or idx >= len(cells):
        return ""
    return cells[idx].strip()


def _extract_links(text: str) -> tuple[list[dict[str, str]], str | None, str | None]:
    links: list[dict[str, str]] = []
    doi = None
    for label, url in LINK_RE.findall(text):
        lowered = url.lower()
        if "doi.org/" in lowered:
            kind = "DOI"
        elif "usenix.org" in lowered:
            kind = "USENIX"
        elif "vldb.org" in lowered:
            kind = "PVLDB"
        elif "dl.acm.org" in lowered:
            kind = "ACM"
        else:
            kind = "link"
        links.append({"label": clean_markdown(label), "url": url, "kind": kind})
        if doi is None:
            match = DOI_RE.search(unquote(url))
            if match:
                doi = match.group(1).rstrip(".,;")
    if doi is None:
        match = DOI_RE.search(text)
        if match:
            doi = match.group(1).rstrip(".,;")
    external_url = links[0]["url"] if links else None
    return links, external_url, doi


def _derive_track(session: str, section_track: str | None) -> str | None:
    if section_track:
        return section_track
    for prefix in ("Research", "Industry"):
        if session.lower().startswith(prefix.lower()):
            return prefix
    return None


def _make_record(
    *,
    venue: dict[str, Any],
    title: str,
    authors_raw: str,
    summary: str,
    relevance: str,
    session: str = "",
    track: str | None = None,
    links_text: str = "",
    section: str = "",
    basis: str = "",
    needs_review: bool = False,
) -> dict[str, Any] | None:
    title = clean_markdown(title)
    summary = clean_markdown(summary)
    if not title or len(title) < 4:
        return None
    if title.lower() in {"论文", "demo", "paper"}:
        return None

    authors = split_authors(authors_raw)
    links, external_url, doi = _extract_links(links_text)
    venue_label = f"{venue['name']} {venue['year']}"
    source_key = f"survey:{venue['id']}:{normalize_title(title)}"
    tags = ["推荐"] if False else []

    record = {
        "source_key": source_key,
        "venue_id": venue["id"],
        "title": title,
        "title_norm": normalize_title(title),
        "authors": authors,
        "authors_raw": clean_markdown(authors_raw),
        "summary_short": shorten_text(summary, 120),
        "core_content": summary,
        "track": track or _derive_track(session, None),
        "session": clean_markdown(session) or None,
        "relevance": relevance,
        "tags": tags,
        "source": "survey",
        "doi": doi,
        "external_url": external_url,
        "links": links,
        "needs_review": needs_review or not authors or not external_url,
        "provenance": {
            "importer": "survey_md",
            "section": section,
            "basis": clean_markdown(basis) or None,
            "venue": venue_label,
        },
        "is_recommended": False,
        "priority": 3,
    }
    return record


def _parse_table(
    table_lines: list[str],
    venue: dict[str, Any],
    relevance: str,
    section: str,
    section_track: str | None,
) -> list[dict[str, Any]]:
    if len(table_lines) < 2:
        return []
    raw_headers = _split_row(table_lines[0])
    headers = [clean_markdown(header) for header in raw_headers]
    title_idx = _find_col(headers, "论文", "Demo")
    if title_idx is None:
        return []
    authors_idx = _find_col(headers, "作者")
    summary_idx = _find_col(
        headers, "核心 agent 内容", "与 agent 的关系", "关系", "一句话"
    )
    link_idx = _find_col(headers, "链接")
    session_idx = _find_col(headers, "轨道/会话", "轨道/期号", "会话")
    basis_idx = _find_col(headers, "依据")

    records: list[dict[str, Any]] = []
    for line in table_lines[2:]:
        cells = _split_row(line)
        if not cells:
            continue
        title_cell = _cell(cells, title_idx)
        if not title_cell or title_cell.startswith("---"):
            continue
        authors_raw = _cell(cells, authors_idx)
        summary = _cell(cells, summary_idx)
        session = _cell(cells, session_idx)
        links_text = _cell(cells, link_idx)
        # Some tables may embed the link in the title cell.
        links_text = f"{links_text} {title_cell}"
        basis = _cell(cells, basis_idx)
        record = _make_record(
            venue=venue,
            title=title_cell,
            authors_raw=authors_raw,
            summary=summary,
            relevance=relevance,
            session=session,
            track=_derive_track(session, section_track),
            links_text=links_text,
            section=section,
            basis=basis,
        )
        if record:
            # A table row with no summary is still useful for browsing.
            if not record["core_content"]:
                record["core_content"] = record["summary_short"] or record["title"]
            records.append(record)
    return records


def _parse_boundary_bullet(
    line: str,
    venue: dict[str, Any],
    section: str,
) -> list[dict[str, Any]]:
    text = line.strip()[2:].strip() if line.strip().startswith("- ") else line.strip()
    if not text or "**说明**" in text:
        return []
    text = re.sub(r"^另[：:]\s*", "", text)

    bold_spans = list(re.finditer(r"\*\*(.+?)\*\*", text))
    titles: list[str] = []
    summary = ""

    if bold_spans:
        last_end = bold_spans[-1].end()
        tail = text[last_end:]
        separator = re.search(r"[：:]", tail)
        if separator:
            summary = tail[separator.end() :].strip()
        else:
            summary = tail.strip(" ：:;；,，")

        headline = text[: last_end]
        for span in re.finditer(r"\*\*(.+?)\*\*", headline):
            for part in re.split(r"\s*[、/]\s*|、", span.group(1)):
                part = clean_markdown(part)
                if part and part not in titles:
                    titles.append(part)
    else:
        split = re.match(r"^(.*?)[：:]\s*(.*)$", text)
        if not split:
            return []
        titles = [clean_markdown(split.group(1))]
        summary = split.group(2).strip()

    if not titles:
        return []
    records = []
    for title in titles:
        record = _make_record(
            venue=venue,
            title=title,
            authors_raw="",
            summary=summary,
            relevance="boundary",
            section=section,
            needs_review=True,
        )
        if record:
            records.append(record)
    return records


def parse_survey(path: Path) -> list[dict[str, Any]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    records: list[dict[str, Any]] = []
    current_venue: dict[str, Any] | None = None
    current_section = ""
    current_relevance: str | None = None
    current_track: str | None = None

    i = 0
    while i < len(lines):
        line = lines[i]

        venue_match = VENUE_HEADING_RE.match(line)
        if venue_match:
            current_venue = _venue_for(venue_match.group(1), int(venue_match.group(2)))
            current_section = ""
            current_relevance = None
            current_track = None
            i += 1
            continue

        if line.startswith("## ") and not line.startswith("###"):
            current_venue = None
            current_section = ""
            current_relevance = None
            current_track = None
            i += 1
            continue

        section_match = SECTION_RE.match(line)
        if section_match:
            current_section = section_match.group(1).strip()
            current_relevance, current_track = _classify_section(current_section)
            i += 1
            continue

        if current_venue and current_relevance:
            stripped = line.strip()
            if (
                stripped.startswith("|")
                and i + 1 < len(lines)
                and TABLE_SEPARATOR_RE.match(lines[i + 1])
            ):
                table_lines = []
                j = i
                while j < len(lines) and lines[j].strip().startswith("|"):
                    table_lines.append(lines[j])
                    j += 1
                records.extend(
                    _parse_table(
                        table_lines,
                        current_venue,
                        current_relevance,
                        current_section,
                        current_track,
                    )
                )
                i = j
                continue

            if current_relevance == "boundary" and stripped.startswith("- "):
                records.extend(
                    _parse_boundary_bullet(stripped, current_venue, current_section)
                )
        i += 1

    # De-duplicate and mark the survey's recommended reading list.
    unique: dict[str, dict[str, Any]] = {}
    for record in records:
        key = record["source_key"]
        existing = unique.get(key)
        if existing is None:
            unique[key] = record
        elif existing["relevance"] != "core" and record["relevance"] == "core":
            unique[key] = record

    for record in unique.values():
        norm = f" {record['title_norm']} "
        if any(f" {marker} " in norm for marker in RECOMMENDED_MARKERS):
            record["is_recommended"] = True
            record["priority"] = 1
            if "推荐" not in record["tags"]:
                record["tags"].append("推荐")

    return sorted(
        unique.values(),
        key=lambda item: (item["venue_id"], item["relevance"], item["title"].lower()),
    )


def survey_stats(records: list[dict[str, Any]]) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "total": len(records),
        "by_venue": {},
        "by_relevance": {},
        "needs_review": 0,
        "recommended": 0,
    }
    for record in records:
        venue = record["venue_id"]
        stats["by_venue"][venue] = stats["by_venue"].get(venue, 0) + 1
        rel = record["relevance"]
        stats["by_relevance"][rel] = stats["by_relevance"].get(rel, 0) + 1
        stats["needs_review"] += int(bool(record.get("needs_review")))
        stats["recommended"] += int(bool(record.get("is_recommended")))
    return stats
