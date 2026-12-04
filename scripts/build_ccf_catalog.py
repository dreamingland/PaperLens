"""Build the CCF 2026 venue catalog JSON from the official PDF.

Only factual fields are kept (abbreviation, full name, field, rank, kind).
The source PDF is not redistributed with the repository.

Usage:
    python scripts/build_ccf_catalog.py [--pdf PATH] [--out PATH]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

import fitz

PROJECT_DIR = Path(__file__).resolve().parents[1]
DEFAULT_PDF = (
    PROJECT_DIR
    / "第七版中国计算机学会推荐国际学术会议和期刊目录（正式版） (1).pdf"
)
DEFAULT_OUT = PROJECT_DIR / "backend" / "seed" / "ccf2026.json"

FIELDS = [
    {
        "slug": "architecture",
        "label": "体系结构",
        "name": "计算机体系结构/并行与分布计算/存储系统",
        "order": 1,
    },
    {"slug": "network", "label": "网络", "name": "计算机网络", "order": 2},
    {"slug": "security", "label": "信息安全", "name": "网络与信息安全", "order": 3},
    {
        "slug": "software",
        "label": "软件工程",
        "name": "软件工程/系统软件/程序设计语言",
        "order": 4,
    },
    {
        "slug": "database",
        "label": "数据库",
        "name": "数据库/数据挖掘/内容检索",
        "order": 5,
    },
    {"slug": "theory", "label": "理论", "name": "计算机科学理论", "order": 6},
    {
        "slug": "graphics",
        "label": "图形学/多媒体",
        "name": "计算机图形学与多媒体",
        "order": 7,
    },
    {"slug": "ai", "label": "人工智能", "name": "人工智能", "order": 8},
    {"slug": "hci", "label": "人机交互", "name": "人机交互与普适计算", "order": 9},
    {
        "slug": "interdisciplinary",
        "label": "交叉/新兴",
        "name": "交叉/综合/新兴",
        "order": 10,
    },
    {"slug": "other", "label": "其他", "name": "其他（未收录于 CCF 目录）", "order": 99},
]

FIELD_BY_NAME = {item["name"]: item["slug"] for item in FIELDS if item["slug"] != "other"}
RANK_RE = re.compile(r"[一二三]、\s*([ABC])\s*类")
ROW_INDEX_RE = re.compile(r"^\d+$")

EXPECTED_TOTAL = 681
EXPECTED_JOURNALS = 295
EXPECTED_CONFERENCES = 386


def _clean_cell(value: str | None) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _page_state(text: str, state: dict[str, str | None]) -> None:
    flat = re.sub(r"\s+", "", text)
    for name, slug in FIELD_BY_NAME.items():
        if name in flat:
            state["field"] = slug
            break
    if "推荐国际学术期刊" in flat:
        state["kind"] = "journal"
    elif "推荐国际学术会议" in flat:
        state["kind"] = "conference"
    match = RANK_RE.search(text)
    if match:
        state["rank"] = match.group(1)


def _extract_rows(page: fitz.Page) -> list[tuple[int, str, str]]:
    rows: list[tuple[int, str, str]] = []
    for table in page.find_tables().tables:
        data = table.extract()
        if not data:
            continue
        start = 1 if any("简称" in (cell or "") or "全称" in (cell or "") for cell in data[0]) else 0
        for row in data[start:]:
            if len(row) < 3:
                continue
            seq = _clean_cell(row[0])
            if not ROW_INDEX_RE.match(seq):
                continue
            abbr = _clean_cell(row[1])
            full = _clean_cell(row[2])
            if not full:
                continue
            rows.append((int(seq), abbr, full))
    return rows


def build(pdf_path: Path) -> dict:
    if not pdf_path.exists():
        raise FileNotFoundError(f"CCF 目录 PDF 不存在：{pdf_path}")

    doc = fitz.open(pdf_path)
    entries: list[dict] = []
    state: dict[str, str | None] = {"field": None, "kind": None, "rank": None}
    groups: dict[tuple[str, str, str], list[int]] = {}
    try:
        for page_index in range(1, len(doc)):
            page = doc[page_index]
            _page_state(page.get_text("text"), state)
            if not (state["field"] and state["kind"] and state["rank"]):
                continue
            for seq, abbr, full in _extract_rows(page):
                key = (state["field"], state["kind"], state["rank"])
                groups.setdefault(key, []).append(seq)
                entries.append(
                    {
                        "abbr": abbr,
                        "full": full,
                        "rank": state["rank"],
                        "field": state["field"],
                        "kind": state["kind"],
                    }
                )
    finally:
        doc.close()

    journals = sum(1 for entry in entries if entry["kind"] == "journal")
    conferences = sum(1 for entry in entries if entry["kind"] == "conference")
    if len(entries) != EXPECTED_TOTAL:
        raise ValueError(f"条目总数 {len(entries)}，预期 {EXPECTED_TOTAL}")
    if journals != EXPECTED_JOURNALS or conferences != EXPECTED_CONFERENCES:
        raise ValueError(f"期刊/会议数 {journals}/{conferences}，预期 {EXPECTED_JOURNALS}/{EXPECTED_CONFERENCES}")
    present_fields = {entry["field"] for entry in entries}
    if present_fields != set(FIELD_BY_NAME.values()):
        raise ValueError(f"领域缺失或多余：{sorted(present_fields)}")
    for (field, kind, rank), seqs in groups.items():
        expected = list(range(1, len(seqs) + 1))
        if sorted(seqs) != expected:
            raise ValueError(f"{field}/{kind}/{rank} 序号不连续：{sorted(seqs)[:10]}…")

    field_order = {item["slug"]: item["order"] for item in FIELDS}
    kind_order = {"journal": 0, "conference": 1}
    rank_order = {"A": 0, "B": 1, "C": 2}
    entries.sort(
        key=lambda entry: (
            field_order[entry["field"]],
            kind_order[entry["kind"]],
            rank_order[entry["rank"]],
            entry["full"].casefold(),
        )
    )

    digest = hashlib.sha256(pdf_path.read_bytes()).hexdigest()
    return {
        "edition": "2026",
        "title": "中国计算机学会推荐国际学术会议和期刊目录（2026年，第七版）",
        "source_url": "https://www.ccf.org.cn/Academic_Evaluation/By_category/",
        "source_sha256": digest,
        "fields": FIELDS,
        "entries": entries,
    }


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Build CCF catalog JSON")
    parser.add_argument("--pdf", type=Path, default=DEFAULT_PDF)
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    args = parser.parse_args(argv)

    payload = build(args.pdf)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        f"写入 {args.out}：{len(payload['entries'])} 条"
        f"（期刊 {sum(1 for e in payload['entries'] if e['kind'] == 'journal')}，"
        f"会议 {sum(1 for e in payload['entries'] if e['kind'] == 'conference')}）"
    )


if __name__ == "__main__":
    sys.exit(main())
