from __future__ import annotations

from pathlib import Path

import pytest

from app.services.pdf import extract_pdf_info, title_similarity

ROOT = Path(__file__).resolve().parents[3]
DRAMA_PDF = (
    ROOT
    / "SIGMOD2026"
    / "DRAMA Unifying Data Retrieval and Analysis for Open-Domain Analytic Queries.pdf"
)


def test_title_similarity():
    assert (
        title_similarity(
            "Drama: Unifying Data Retrieval and Analysis for Open-Domain Analytic Queries",
            "DRAMA: Unifying Data Retrieval and Analysis for Open-Domain Analytic Queries",
        )
        > 0.98
    )
    assert (
        title_similarity(
            "DRAMA: Unifying Data Retrieval and Analysis",
            "BAT: Target-Instance-Free Data Preparation Synthesis",
        )
        < 0.5
    )


@pytest.mark.skipif(not DRAMA_PDF.exists(), reason="SIGMOD PDF not available")
def test_extract_drama_info():
    info = extract_pdf_info(DRAMA_PDF)
    assert "Drama" in info["title"]
    assert info["page_count"] == 28
    assert info["doi"]
    assert len(info["first_page_snippet"]) > 100
