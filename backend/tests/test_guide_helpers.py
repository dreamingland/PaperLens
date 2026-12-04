from __future__ import annotations

from pathlib import Path

import pytest

from app.services.guide_service import _replace_figures, _strip_unwanted_sections
from app.services.paper_content import (
    extract_paper_content,
    select_question_context,
)
from app.services.figures import _extract_candidates

ROOT = Path(__file__).resolve().parents[3]
DRAMA_PDF = (
    ROOT
    / "SIGMOD2026"
    / "DRAMA Unifying Data Retrieval and Analysis for Open-Domain Analytic Queries.pdf"
)


def test_strip_research_sections():
    markdown = (
        "# T\n\n## 1. 问题\n内容\n\n"
        "## 与我的研究主线\n这一节应删除\n\n"
        "## 5. 优点与局限\n保留\n"
    )
    result = _strip_unwanted_sections(markdown)
    assert "研究主线" not in result
    assert "这一节应删除" not in result
    assert "## 5. 优点与局限" in result


def test_replace_figures():
    figures = [
        {
            "id": "f_abc",
            "label": "Fig. 2",
            "page": 6,
            "caption": "Overview",
            "description": "架构图",
        },
        {
            "id": "f_def",
            "label": "Table 3",
            "page": 17,
            "caption": "Results",
            "description": "结果表",
        },
    ]
    markdown = "# T\n\n[[FIG:F1]]\n\n[[FIG:F9]]\n"
    result = _replace_figures(markdown, figures, "p_test")
    assert "/api/assets/figures/p_test/f_abc.png" in result
    assert "[[FIG" not in result
    assert "## 关键图表（补充）" in result
    assert "f_def.png" in result


def test_select_context_prefers_relevant_chunk():
    filler = "背景说明。" * 900
    content = {
        "title": "Synthetic Paper",
        "authors_raw": "A. Author",
        "abstract": "Test abstract",
        "chunks": [
            {"index": 0, "page_start": 1, "page_end": 5, "text": filler},
            {
                "index": 1,
                "page_start": 6,
                "page_end": 10,
                "text": "DramaBot uses a multi-agent architecture for data analysis." * 10,
            },
            {"index": 2, "page_start": 11, "page_end": 15, "text": filler},
        ],
    }
    context = select_question_context(content, "DramaBot 的架构是什么？", max_chars=5000)
    assert "DramaBot uses a multi-agent architecture" in context
    assert "Synthetic Paper" in context
    assert len(context) < 6000


@pytest.mark.skipif(not DRAMA_PDF.exists(), reason="SIGMOD PDF not available")
def test_extract_figure_candidates():
    content = extract_paper_content(DRAMA_PDF, "test-sha-drama")
    candidates = _extract_candidates(DRAMA_PDF, content)
    labels = {candidate["label"] for candidate in candidates}
    assert "Fig. 1" in labels
    assert "Fig. 2" in labels
    assert any(label.startswith("Table") for label in labels)
    assert len(candidates) >= 5
    assert candidates[0]["png_bytes"][:4] == b"\x89PNG"
