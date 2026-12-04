from __future__ import annotations

import argparse
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

from app.config import SAMPLE_SURVEY_PATH, SIGMOD_DIR, SURVEY_PATH
from app.db import db_session, init_db
from app.services.ccf import refresh_venue_classification

from .common import upsert_paper, upsert_venue
from .sigmod import seed_sigmod
from .survey import parse_survey, survey_stats
from .venues import VENUES


def _counts(conn: sqlite3.Connection) -> dict[str, Any]:
    rows = conn.execute(
        """
        SELECT v.id, v.name, v.year, COUNT(p.id) AS count,
               SUM(CASE WHEN p.pdf_status = 'local' THEN 1 ELSE 0 END) AS local_pdf,
               SUM(CASE WHEN p.relevance = 'core' THEN 1 ELSE 0 END) AS core
        FROM venues v
        LEFT JOIN papers p ON p.venue_id = v.id
        GROUP BY v.id
        ORDER BY v.display_order
        """
    ).fetchall()
    return {
        "total": conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0],
        "venues": [dict(row) for row in rows],
    }


def run_seed(
    *,
    survey_path: Path = SURVEY_PATH,
    sigmod_dir: Path | None = None,
    skip_survey: bool = False,
    skip_sigmod: bool = False,
) -> dict[str, Any]:
    init_db()

    survey_records = []
    survey_report: dict[str, Any] = {}
    sigmod_report: dict[str, Any] = {}

    with db_session() as conn:
        for venue in VENUES:
            upsert_venue(conn, venue)

        if not skip_survey:
            effective_survey = survey_path
            if (
                not effective_survey.exists()
                and effective_survey == SURVEY_PATH
                and not os.environ.get("PAPERLENS_SURVEY")
                and SAMPLE_SURVEY_PATH.exists()
            ):
                print(
                    "未找到调研文档，改用示例数据："
                    f"{SAMPLE_SURVEY_PATH}\n"
                    "（使用自己的调研文档：python -m app.seed --survey <path>）"
                )
                effective_survey = SAMPLE_SURVEY_PATH
            if not effective_survey.exists():
                raise FileNotFoundError(f"调研文档不存在：{effective_survey}")
            survey_records = parse_survey(effective_survey)
            for record in survey_records:
                upsert_paper(conn, record)
            survey_report = survey_stats(survey_records)

        if not skip_sigmod:
            sigmod_report = seed_sigmod(conn, sigmod_dir or SIGMOD_DIR)

    with db_session() as conn:
        refresh_venue_classification(conn)

    with db_session() as conn:
        counts = _counts(conn)

    return {
        "survey": survey_report,
        "sigmod": sigmod_report,
        "counts": counts,
        "needs_review": sum(1 for record in survey_records if record["needs_review"]),
    }


def print_report(report: dict[str, Any]) -> None:
    survey = report.get("survey") or {}
    sigmod = report.get("sigmod") or {}
    counts = report.get("counts") or {}
    print("PaperLens 初始库导入完成")
    print(f"  调研文档：{survey.get('total', 0)} 条")
    if survey.get("by_relevance"):
        print(f"    相关度：{survey['by_relevance']}")
    print(f"  SIGMOD 2026：{sigmod.get('imported', 0)} 篇")
    if sigmod.get("warnings"):
        print("  警告：")
        for warning in sigmod["warnings"]:
            print(f"    - {warning}")
    print(f"  数据库总条目：{counts.get('total', 0)} 条")
    for venue in counts.get("venues", []):
        print(
            f"    {venue['name']} {venue['year']}: {venue['count']} 条"
            f"（核心 {venue['core'] or 0}，本地 PDF {venue['local_pdf'] or 0}）"
        )
    print(f"  待补全元信息：{report.get('needs_review', 0)} 条（缺作者/链接的边界条目）")


def main(argv: list[str] | None = None) -> None:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Seed PaperLens initial library")
    parser.add_argument("--survey", type=Path, default=SURVEY_PATH)
    parser.add_argument("--sigmod-dir", type=Path, default=SIGMOD_DIR)
    parser.add_argument("--skip-survey", action="store_true")
    parser.add_argument("--skip-sigmod", action="store_true")
    args = parser.parse_args(argv)

    report = run_seed(
        survey_path=args.survey,
        sigmod_dir=args.sigmod_dir,
        skip_survey=args.skip_survey,
        skip_sigmod=args.skip_sigmod,
    )
    print_report(report)
