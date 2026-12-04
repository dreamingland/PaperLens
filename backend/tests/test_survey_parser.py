from __future__ import annotations

from collections import Counter

from app.config import SAMPLE_SURVEY_PATH
from app.seed.survey import parse_survey, survey_stats


def _sample_records():
    return parse_survey(SAMPLE_SURVEY_PATH)


def test_sample_survey_counts():
    stats = survey_stats(_sample_records())
    assert stats["total"] == 10
    assert stats["by_relevance"] == {"core": 5, "boundary": 5}
    assert stats["recommended"] == 5
    assert stats["needs_review"] == 5


def test_sample_venue_counts():
    counts = Counter(record["venue_id"] for record in _sample_records())
    assert counts == {"osdi-2026": 2, "nsdi-2026": 4, "eurosys-2026": 4}


def test_core_record_fields():
    agentix = next(
        record
        for record in _sample_records()
        if record["title"].startswith("Agentix")
    )
    assert agentix["relevance"] == "core"
    assert agentix["venue_id"] == "nsdi-2026"
    assert len(agentix["authors"]) == 4
    assert agentix["external_url"].startswith("https://www.usenix.org/")
    assert agentix["links"][0]["kind"] == "USENIX"
    assert "一等调度对象" in agentix["core_content"]
    assert agentix["is_recommended"] is True
    assert agentix["needs_review"] is False


def test_boundary_bullet_group_split():
    records = _sample_records()
    droid = next(record for record in records if record["title"] == "DroidSpeak")
    assert droid["relevance"] == "boundary"
    assert droid["needs_review"] is True
    assert droid["summary_short"].startswith("核心是 KV cache")

    titles = {record["title"] for record in records}
    assert "SYMPHONY" in titles


def test_doi_parsing():
    aims = next(
        record for record in _sample_records() if record["title"].startswith("AIMS")
    )
    assert aims["doi"] == "10.1145/3767295.3803622"
    assert aims["links"][0]["kind"] == "ACM"


def test_demo_and_pvldb_links(tmp_path):
    survey = tmp_path / "survey.md"
    survey.write_text(
        "\n".join(
            [
                "## 7. VLDB 2026",
                "",
                "### 7.3 Demo（1 篇）",
                "",
                "| 论文 | 作者 | 一句话 | 链接 |",
                "| --- | --- | --- | --- |",
                "| DA-Studio: Demo Paper | A, B | 演示系统 | "
                "[PVLDB](https://www.vldb.org/pvldb/vol19/demo.pdf) |",
                "",
            ]
        ),
        encoding="utf-8",
    )
    records = parse_survey(survey)
    assert len(records) == 1
    demo = records[0]
    assert demo["relevance"] == "demo"
    assert demo["external_url"].endswith(".pdf")
    assert demo["links"][0]["kind"] == "PVLDB"
