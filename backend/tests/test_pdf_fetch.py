from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import PAPERS_DIR, TMP_DIR
from app.db import connect, init_db
from app.main import app
from app.seed.common import upsert_paper

ROOT = Path(__file__).resolve().parents[3]
DRAMA_PDF = (
    ROOT
    / "SIGMOD2026"
    / "DRAMA Unifying Data Retrieval and Analysis for Open-Domain Analytic Queries.pdf"
)
DRAMA_TITLE = "DRAMA: Unifying Data Retrieval and Analysis for Open-Domain Analytic Queries"

from app.services import pdf_fetch as pf  # noqa: E402  (after env is set by conftest)


@pytest.fixture(scope="module")
def client():
    init_db()
    with TestClient(app) as test_client:
        yield test_client


def _insert_paper(paper_id: str, title: str) -> None:
    conn = connect()
    conn.execute(
        "INSERT OR IGNORE INTO venues (id, name, year, display_order, color)"
        " VALUES ('v_fetch', 'FetchConf', 2026, 0, '#123456')"
    )
    conn.execute(
        "INSERT INTO papers (id, venue_id, title, title_norm, created_at, updated_at)"
        " VALUES (?, 'v_fetch', ?, ?, ?, ?)",
        (paper_id, title, title.lower(), "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00"),
    )
    conn.commit()
    conn.close()


def _cleanup(paper_id: str) -> None:
    conn = connect()
    conn.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
    conn.commit()
    conn.close()
    shutil.rmtree(PAPERS_DIR / paper_id, ignore_errors=True)


def _wait_job(client: TestClient, job_id: str, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] in {"succeeded", "failed", "interrupted"}:
            return job
        time.sleep(0.1)
    raise AssertionError("fetch job did not finish in time")


def _fake_resolver(candidate_title: str):
    def resolver(_client, _paper):
        return [
            pf.Candidate(
                resolver="test",
                source_label="测试开放版",
                version="open_access",
                pdf_url="https://example.org/paper.pdf",
                landing_url="https://example.org/paper",
                resolved_title=candidate_title,
            )
        ]

    return resolver


def _fake_download(_client, _url, dest: Path) -> None:
    shutil.copy2(DRAMA_PDF, dest)


def test_candidate_parsing_and_doi_normalization():
    xml = """
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <id>https://arxiv.org/abs/2501.12345</id>
        <title>DRAMA: Unifying Data Retrieval and Analysis for Open-Domain Analytic Queries</title>
        <link title="pdf" href="https://arxiv.org/pdf/2501.12345"/>
      </entry>
      <entry>
        <id>https://arxiv.org/abs/2501.99999</id>
        <title>A Completely Different Paper About Cats</title>
        <link title="pdf" href="https://arxiv.org/pdf/2501.99999"/>
      </entry>
    </feed>
    """
    candidates = pf._candidates_from_arxiv_feed(xml, DRAMA_TITLE)
    assert [candidate.pdf_url for candidate in candidates] == [
        "https://arxiv.org/pdf/2501.12345"
    ]
    assert pf._normalize_doi("https://doi.org/10.1145/3769840.") == "10.1145/3769840"


def test_openalex_prefers_arxiv_and_drops_unrelated_titles():
    payload = {
        "results": [
            {
                "title": "DRAMA: Unifying Data Retrieval and Analysis for Open-Domain Analytic Queries",
                "doi": "https://doi.org/10.1145/3769840",
                "best_oa_location": {
                    "pdf_url": "https://dl.acm.org/doi/pdf/10.1145/3769840",
                    "version": "publishedVersion",
                },
                "locations": [
                    {"pdf_url": "https://arxiv.org/pdf/2501.12345", "version": "submittedVersion"},
                ],
            },
            {
                "title": "A Completely Different Paper About Cats",
                "best_oa_location": {"pdf_url": "https://example.org/cats.pdf"},
            },
        ]
    }
    candidates = pf._candidates_from_openalex(
        payload, {"title": DRAMA_TITLE, "doi": None}
    )
    urls = [candidate.pdf_url for candidate in candidates]
    assert urls[0] == "https://arxiv.org/pdf/2501.12345"
    assert "https://example.org/cats.pdf" not in urls


def test_doi_conflict_only_blocks_weak_title_matches():
    paper = {"title": DRAMA_TITLE, "doi": "10.1145/3769840"}
    strong = {
        "title": DRAMA_TITLE,
        "doi": "10.48550/arXiv.2501.12345",
        "first_page_snippet": "",
    }
    weak = {
        "title": "A Completely Different Paper About Cats",
        "doi": "10.48550/arXiv.2501.99999",
        "first_page_snippet": "",
    }
    assert pf._effective_similarity(strong, paper) >= 0.85
    assert pf._effective_similarity(weak, paper) < 0.5


def test_ssrf_guard_blocks_private_targets(monkeypatch):
    monkeypatch.setattr(
        pf.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(None, None, None, None, ("127.0.0.1", 80))],
    )
    with pytest.raises(pf.FetchSecurityError):
        pf._assert_public_url("http://localhost:8765/api/health")
    with pytest.raises(pf.FetchSecurityError):
        pf._assert_public_url("file:///etc/passwd")


def test_seed_preserves_pdf_fetch_provenance(client: TestClient):  # noqa: ARG001
    conn = connect()
    conn.execute(
        "INSERT OR IGNORE INTO venues (id, name, year, display_order, color)"
        " VALUES ('v_fetchseed', 'SeedConf', 2026, 0, '#123456')"
    )
    data = {
        "source_key": "test:fetch-provenance",
        "venue_id": "v_fetchseed",
        "title": "Provenance Preservation Test Paper",
        "provenance": {"section": "survey"},
    }
    paper_id = upsert_paper(conn, data)
    conn.execute(
        "UPDATE papers SET provenance_json = ? WHERE id = ?",
        (
            json.dumps(
                {
                    "section": "survey",
                    "pdf_fetch": {"source_label": "arXiv 预印本", "resolver": "arxiv"},
                },
                ensure_ascii=False,
            ),
            paper_id,
        ),
    )
    conn.commit()

    data["provenance"] = {"section": "survey-v2"}
    upsert_paper(conn, data)
    row = conn.execute(
        "SELECT provenance_json FROM papers WHERE id = ?", (paper_id,)
    ).fetchone()
    conn.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
    conn.commit()
    conn.close()

    provenance = json.loads(row["provenance_json"])
    assert provenance["section"] == "survey-v2"
    assert provenance["pdf_fetch"]["source_label"] == "arXiv 预印本"


@pytest.mark.skipif(not DRAMA_PDF.exists(), reason="DRAMA PDF not available")
def test_fetch_job_auto_attaches_matching_pdf(client: TestClient, monkeypatch):
    paper_id = "p_testfetch"
    _cleanup(paper_id)
    _insert_paper(paper_id, DRAMA_TITLE)
    monkeypatch.setattr(pf, "RESOLVERS", [("Test", _fake_resolver(DRAMA_TITLE))])
    monkeypatch.setattr(pf, "_download_pdf", _fake_download)
    try:
        response = client.post(f"/api/papers/{paper_id}/pdf/fetch")
        assert response.status_code == 200
        job = _wait_job(client, response.json()["job_id"])
        assert job["status"] == "succeeded"
        result = json.loads(job["result_json"])
        assert result["status"] == "attached"
        paper = client.get(f"/api/papers/{paper_id}").json()
        assert paper["has_pdf"] is True
        assert paper["pdf_provenance"]["source_label"] == "测试开放版"
        assert (PAPERS_DIR / paper_id / "source.pdf").exists()
    finally:
        _cleanup(paper_id)


@pytest.mark.skipif(not DRAMA_PDF.exists(), reason="DRAMA PDF not available")
def test_fetch_job_requires_confirmation_on_title_mismatch(
    client: TestClient, monkeypatch
):
    paper_id = "p_testfetchconfirm"
    _cleanup(paper_id)
    _insert_paper(paper_id, "An Unrelated Survey of Database Systems")
    monkeypatch.setattr(pf, "RESOLVERS", [("Test", _fake_resolver(DRAMA_TITLE))])
    monkeypatch.setattr(pf, "_download_pdf", _fake_download)
    try:
        response = client.post(f"/api/papers/{paper_id}/pdf/fetch")
        assert response.status_code == 200
        job = _wait_job(client, response.json()["job_id"])
        result = json.loads(job["result_json"])
        assert result["status"] == "needs_confirm"
        token = result["token"]
        assert (TMP_DIR / f"{token}.pdf").exists()
        assert (TMP_DIR / f"{token}.json").exists()

        confirm = client.post(
            f"/api/papers/{paper_id}/pdf/fetch/confirm",
            json={"token": token, "force": True},
        )
        assert confirm.status_code == 200, confirm.text
        assert not (TMP_DIR / f"{token}.pdf").exists()
        assert not (TMP_DIR / f"{token}.json").exists()
        paper = client.get(f"/api/papers/{paper_id}").json()
        assert paper["has_pdf"] is True
        assert paper["pdf_provenance"]["resolver"] == "test"
    finally:
        _cleanup(paper_id)
