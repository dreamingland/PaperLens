#!/usr/bin/env python3
"""Recall@20/50 evaluation harness for the discovery pipeline (design §15).

Usage (from ``backend/``):
    .venv/bin/python scripts/eval_discovery.py [--pipeline both|v2|legacy]
        [--queries id1,id2] [--mode balanced] [--timeout 120] [--gen-gold]

Two modes:
  * ``--gen-gold`` derives the gold sets in ``scripts/eval_gold/gold/`` from
    the local DBLP index (venue×year is the authoritative skeleton, so
    venue-anchored golds need no human review; full-text bm25 golds are
    provisional approximations and carry ``needs_review: true``).
  * default: run real discovery jobs in-process (real network + configured
    LLM providers) and score the displayed candidates against the gold sets.
    Writes ``data/tmp/eval_report.json`` and prints a markdown summary.

Scoring is title+DOI based so USENIX-style candidates without DOIs still
count (the index's ``_ee_doi`` only accepts doi.org links, so most USENIX/
ACM rows carry no DOI — gold entries therefore always carry titles).

The scoring functions are importable without touching ``app.*`` (lazy
imports below) so ``tests/test_eval_discovery.py`` can test them in
isolation.
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import sqlite3
import sys
import time
from datetime import date
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

GOLD_DIR = Path(__file__).resolve().parent / "eval_gold"
QUERIES_PATH = GOLD_DIR / "queries.json"
REPORT_PATH = Path("data/tmp/eval_report.json")  # relative to backend cwd
TITLE_SIM_THRESHOLD = 0.85  # same bar as the no-DOI enrichment title match

# ---------------------------------------------------------------------------
# Pure scoring helpers (no app imports — unit-tested in isolation)
# ---------------------------------------------------------------------------

_DOI_PREFIX_RE = re.compile(r"^https?://(?:dx\.)?doi\.org/", re.IGNORECASE)


def normalize_doi(doi: str | None) -> str:
    return _DOI_PREFIX_RE.sub("", str(doi or "").strip()).casefold()


def normalize_title(title: str | None) -> str:
    return re.sub(r"[^0-9a-z一-鿿]+", " ", str(title or "").casefold()).strip()


def title_similarity(a: str | None, b: str | None) -> float:
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    return difflib.SequenceMatcher(None, na, nb).ratio()


def gold_matches(candidate: dict[str, Any], item: dict[str, Any]) -> bool:
    cand_doi = normalize_doi(candidate.get("doi"))
    gold_doi = normalize_doi(item.get("doi"))
    if cand_doi and gold_doi and cand_doi == gold_doi:
        return True
    return title_similarity(candidate.get("title"), item.get("title")) >= TITLE_SIM_THRESHOLD


def matched_gold_items(gold: list[dict[str, Any]], candidates: list[dict[str, Any]], k: int) -> set[int]:
    top = candidates[:k]
    matched: set[int] = set()
    for index, item in enumerate(gold):
        if any(gold_matches(candidate, item) for candidate in top):
            matched.add(index)
    return matched


def recall_at_k(gold: list[dict[str, Any]], candidates: list[dict[str, Any]], k: int) -> float | None:
    if not gold:
        return None
    return len(matched_gold_items(gold, candidates, k)) / len(gold)


def score_result(gold: list[dict[str, Any]], candidates: list[dict[str, Any]]) -> dict[str, Any]:
    matched = matched_gold_items(gold, candidates, len(candidates))
    missing = [item["title"] for i, item in enumerate(gold) if i not in matched]
    return {
        "gold_size": len(gold),
        "displayed": len(candidates),
        "recall_at_20": recall_at_k(gold, candidates, 20),
        "recall_at_50": recall_at_k(gold, candidates, 50),
        "matched": len(matched),
        "missing_sample": missing[:10],
    }


def load_queries() -> list[dict[str, Any]]:
    payload = json.loads(QUERIES_PATH.read_text(encoding="utf-8"))
    return payload.get("queries") or []


def load_gold(query_id: str) -> list[dict[str, Any]]:
    path = GOLD_DIR / "gold" / f"{query_id}.json"
    if not path.exists():
        return []
    payload = json.loads(path.read_text(encoding="utf-8"))
    return [item for item in payload.get("items") or [] if isinstance(item, dict)]

# ---------------------------------------------------------------------------
# Gold derivation (local DBLP index; runs only under --gen-gold)
# ---------------------------------------------------------------------------

_COMPANION_MARKS = ("Companion", "Workshop", "Poster", "Demo", "Tutorial", "Doctoral")

# Per query: venue keys (None = whole index), year range, title LIKE terms,
# FTS match (exclusive of LIKE terms), cap, provenance, needs_review.
GOLD_SPECS: dict[str, dict[str, Any]] = {
    "icse_anomaly_2025": {
        "keys": ["conf/icse"], "years": (2025, 2025), "exclude_companion": True,
        "like": ["%nomal%", "%fault%", "%failure%", "%defect%"],
        "cap": 50, "provenance": "dblp-derived",
    },
    "sigmod_vldb_queryopt_2024": {
        "keys": ["conf/sigmod", "conf/vldb"], "years": (2023, 2024), "exclude_companion": True,
        "like": ["%optim%", "%join%", "%cardinality%"],
        "cap": 50, "provenance": "dblp-derived",
    },
    "csur_agent_survey": {
        "keys": ["journals/csur"], "years": (2024, None), "exclude_companion": False,
        "like": ["%agent%", "%LLM%", "%language model%"],
        "cap": 50, "provenance": "dblp-derived",
    },
    "ton_congestion_since_2021": {
        "keys": ["journals/ton"], "years": (2021, 2024), "exclude_companion": False,
        "like": ["%ongestion%"],
        "cap": 50, "provenance": "dblp-derived",
    },
    "conext_measurement_2021": {
        "keys": ["conf/conext"], "years": (2021, 2023), "exclude_companion": True,
        "like": ["%measur%", "%traffic%"],
        "cap": 30, "provenance": "dblp-derived",
    },
    "rankfield_db_a_since_2024": {
        "keys": ["conf/sigmod", "conf/icde", "conf/vldb"], "years": (2024, None),
        "exclude_companion": True,
        "like": ["%optim%"],
        "cap": 50, "provenance": "dblp-derived",
    },
    "fl_privacy_since_2023": {
        "fts": "federated AND privacy", "years": (2023, None),
        "cap": 40, "provenance": "dblp-fts", "needs_review": True,
    },
    "gnn_before_2020": {
        "fts": "graph AND neural", "years": (2016, 2019),
        "cap": 36, "provenance": "dblp-fts", "needs_review": True,
    },
    "nsdi_2024_list": {
        "keys": ["conf/nsdi"], "years": (2024, 2024), "exclude_companion": True,
        "like": [], "order_by_title": True,
        "cap": 50, "provenance": "dblp-derived",
    },
    "infocom_2026_agent": {
        "keys": ["conf/infocom"], "years": (2026, 2026), "exclude_companion": True,
        "like": ["%agent%", "%LLM%", "%language model%"], "order_by_title": True,
        "cap": 30, "provenance": "dblp-derived",
    },
    "osdi_sosp_memory_2024": {
        "keys": ["conf/osdi", "conf/sosp"], "years": (2024, 2024), "exclude_companion": True,
        "like": ["%memory%"],
        "cap": 50, "provenance": "dblp-derived",
    },
    "sigmod_queryproc_2024": {
        "keys": ["conf/sigmod"], "years": (2024, 2024), "exclude_companion": True,
        "like": ["%query%", "%optim%", "%join%", "%execut%"],
        "cap": 50, "provenance": "dblp-derived",
    },
    "agent_db_since_2024": {
        "fts": "LLM AND database", "years": (2024, None),
        "cap": 30, "provenance": "dblp-fts", "needs_review": True,
    },
    "corr_inference_2025": {
        "keys": ["journals/corr"], "fts": "LLM AND inference", "years": (2025, 2025),
        "cap": 40, "provenance": "dblp-fts", "needs_review": True,
    },
    "sigcomm_ml_2022": {
        "keys": ["conf/sigcomm"], "years": (2022, 2023), "exclude_companion": True,
        "like": ["%learning%", "%neural%"],
        "cap": 50, "provenance": "dblp-derived",
    },
}

# Titles the author is confident about (no DOIs — titles score fine);
# appended after the derived rows and force needs_review.
MANUAL_GOLD: dict[str, list[dict[str, str]]] = {
    "gnn_before_2020": [
        {"doi": None, "title": "Semi-Supervised Classification with Graph Convolutional Networks"},
        {"doi": None, "title": "Inductive Representation Learning on Large Graphs"},
        {"doi": None, "title": "Graph Attention Networks"},
        {"doi": None, "title": "Representation Learning on Graphs with Jumping Knowledge Networks"},
    ],
}


def _ro_index() -> sqlite3.Connection | None:
    from app.services import venue_index

    path = venue_index.index_path()
    if not path.exists():
        return None
    return sqlite3.connect(f"file:{path}?mode=ro", uri=True)


def _derive_gold_rows(conn: sqlite3.Connection, spec: dict[str, Any]) -> list[dict[str, Any]]:
    where: list[str] = ["(p.doi IS NOT NULL OR p.title != '')"]
    params: list[Any] = []
    if spec.get("keys"):
        keys = spec["keys"]
        where.append(f"p.venue_key IN ({','.join('?' * len(keys))})")
        params.extend(keys)
    year_from, year_to = spec.get("years") or (None, None)
    if year_from is not None:
        where.append("p.year >= ?")
        params.append(year_from)
    if year_to is not None:
        where.append("p.year <= ?")
        params.append(year_to)
    if spec.get("exclude_companion"):
        where.append(
            "(" + " AND ".join(
                f"(p.booktitle IS NULL OR p.booktitle NOT LIKE '%{mark}%')"
                for mark in _COMPANION_MARKS
            ) + ")"
        )
    like_terms = spec.get("like") or []
    if like_terms:
        where.append("(" + " OR ".join("p.title LIKE ?" for _ in like_terms) + ")")
        params.extend(like_terms)
    fts = spec.get("fts")
    join = ""
    if fts:
        join = " JOIN pubs_fts f ON f.rowid = p.rowid"
        where.append("pubs_fts MATCH ?")
        params.append(fts)
    order = "ORDER BY p.title" if spec.get("order_by_title") else (
        "ORDER BY rank" if fts else "ORDER BY p.year DESC, p.title"
    )
    sql = (
        f"SELECT p.doi, p.title FROM pubs p{join} WHERE {' AND '.join(where)} "
        f"{order} LIMIT ?"
    )
    params.append(int(spec.get("cap") or 50))
    return [
        {"doi": row[0] or None, "title": row[1]}
        for row in conn.execute(sql, params).fetchall()
    ]


def gen_gold(only: str | None = None) -> None:
    conn = _ro_index()
    if conn is None:
        print("DBLP index not built — run scripts/build_venue_index.py first")
        sys.exit(2)
    out_dir = GOLD_DIR / "gold"
    out_dir.mkdir(parents=True, exist_ok=True)
    today = date.today().isoformat()
    for query in load_queries():
        query_id = query["id"]
        if only and query_id != only:
            continue
        spec = GOLD_SPECS.get(query_id)
        if spec is None:
            print(f"skip {query_id}: no gold spec")
            continue
        items = _derive_gold_rows(conn, spec)
        manual = MANUAL_GOLD.get(query_id) or []
        items.extend(dict(item) for item in manual)
        payload = {
            "query_id": query_id,
            "provenance": spec["provenance"],
            "needs_review": bool(spec.get("needs_review") or manual),
            "filter": query.get("gold_filter") or "",
            "derived_at": today,
            "size": len(items),
            "items": items,
        }
        out = out_dir / f"{query_id}.json"
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        flag = "  [needs_review]" if payload["needs_review"] else ""
        print(f"{query_id:28} {len(items):3} 条{flag}")


# ---------------------------------------------------------------------------
# Job runner (lazy app imports; real network + configured LLM providers)
# ---------------------------------------------------------------------------


def run_one(query_text: str, *, pipeline: str, mode: str, timeout: int | None) -> tuple[dict[str, Any] | None, float]:
    import app.config as config
    from app.db import db_session, init_db
    from app.services import discovery_service as ds
    from app.services.jobs import create_job, get_job

    init_db()
    config.DISCOVERY_PIPELINE = pipeline
    if timeout:
        config.DISCOVERY_DEADLINE_SECONDS = timeout
    with db_session() as conn:
        job_id = create_job(conn, None, "discovery_search", source="eval")
    started = time.monotonic()
    ds.run_discovery_job(job_id, query_text, [], mode)
    elapsed = time.monotonic() - started
    with db_session() as conn:
        job = get_job(conn, job_id)
    result = json.loads(job["result_json"]) if job and job["result_json"] else None
    return result, elapsed


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------


def _fmt_recall(value: float | None) -> str:
    return "—" if value is None else f"{value:.2f}"


def print_report(rows: list[dict[str, Any]]) -> str:
    lines = [
        "| 查询 | pipeline | gold | 展示 | R@20 | R@50 | 用时 | 预算跳过 |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for row in rows:
        lines.append(
            f"| {row['query_id']} | {row['pipeline']} | {row['gold_size']} "
            f"| {row['displayed']} | {_fmt_recall(row['recall_at_20'])} "
            f"| {_fmt_recall(row['recall_at_50'])} | {row['elapsed_s']:.0f}s "
            f"| {'、'.join(row['budget_exceeded']) or '—'} |"
        )
    for pipeline in sorted({row["pipeline"] for row in rows}):
        subset = [
            row for row in rows
            if row["pipeline"] == pipeline and row["recall_at_20"] is not None
        ]
        if subset:
            r20 = sum(row["recall_at_20"] for row in subset) / len(subset)
            r50 = sum(row["recall_at_50"] for row in subset) / len(subset)
            lines.append(f"\n均值 [{pipeline}]：R@20 {r20:.2f} · R@50 {r50:.2f}（{len(subset)} 条有效金标）")
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pipeline", choices=["both", "v2", "legacy"], default="both")
    parser.add_argument("--queries", default="", help="逗号分隔的查询 id；缺省跑全部")
    parser.add_argument("--mode", choices=["quick", "balanced", "deep"], default="balanced")
    parser.add_argument("--timeout", type=int, default=None, help="覆盖 DISCOVERY_DEADLINE_SECONDS（仅 v2）")
    parser.add_argument("--gen-gold", action="store_true", help="从本地 DBLP 索引生成金标集")
    parser.add_argument("--out", default=str(REPORT_PATH), help="报告 JSON 输出路径")
    args = parser.parse_args()

    os.environ.setdefault("PAPERLENS_DBLP_AUTO_REFRESH", "0")

    if args.gen_gold:
        gen_gold(args.queries.split(",")[0] if args.queries else None)
        return

    pipelines = ["v2", "legacy"] if args.pipeline == "both" else [args.pipeline]
    if "legacy" in pipelines:
        print("注意：legacy 流水线没有 deadline 机制，单条可能跑得较久")
    queries = load_queries()
    if args.queries:
        wanted = {item.strip() for item in args.queries.split(",") if item.strip()}
        queries = [query for query in queries if query["id"] in wanted]

    rows: list[dict[str, Any]] = []
    for query in queries:
        gold = load_gold(query["id"])
        if not gold:
            print(f"[skip] {query['id']}: 无金标（先 --gen-gold）")
            continue
        flag = "  [needs_review]" if json.loads(
            (GOLD_DIR / "gold" / f"{query['id']}.json").read_text(encoding="utf-8")
        ).get("needs_review") else ""
        print(f"\n=== {query['id']}{flag} gold={len(gold)}")
        for pipeline in pipelines:
            print(f"  [{pipeline}] running…", flush=True)
            result, elapsed = run_one(query["text"], pipeline=pipeline, mode=args.mode, timeout=args.timeout)
            if result is None:
                print("  任务失败：无结果")
                rows.append({
                    "query_id": query["id"], "pipeline": pipeline, "error": "no result",
                    "gold_size": len(gold), "displayed": 0, "recall_at_20": None,
                    "recall_at_50": None, "elapsed_s": elapsed, "warnings": [],
                    "budget_exceeded": [], "regime": None, "missing_sample": [],
                })
                continue
            scored = score_result(gold, result.get("candidates") or [])
            funnel = result.get("funnel") or {}
            row = {
                "query_id": query["id"],
                "pipeline": pipeline,
                "shape": query.get("shape"),
                **scored,
                "elapsed_s": round(elapsed, 1),
                "regime": (result.get("plan") or {}).get("regime"),
                "warnings": result.get("warnings") or [],
                "budget_exceeded": funnel.get("budget_exceeded") or [],
            }
            rows.append(row)
            print(
                f"  R@20 {_fmt_recall(scored['recall_at_20'])} · "
                f"R@50 {_fmt_recall(scored['recall_at_50'])} · "
                f"{scored['displayed']} 篇 · {elapsed:.0f}s · regime={row['regime']}"
            )
            for warning in row["warnings"][:3]:
                print(f"    ⚠ {warning}")

    out_path = Path(args.out)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({"generated_at": date.today().isoformat(), "rows": rows}, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + print_report(rows))
    print(f"\n报告已写入 {out_path}")


if __name__ == "__main__":
    main()
