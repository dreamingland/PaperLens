"""eval_discovery.py 纯函数测试（评分逻辑；不触网络/LLM）。"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import eval_discovery as ev  # noqa: E402


def test_normalize_doi_strips_prefix_and_case():
    assert ev.normalize_doi("https://doi.org/10.1145/ABC.123") == "10.1145/abc.123"
    assert ev.normalize_doi("http://dx.doi.org/10.1/X") == "10.1/x"
    assert ev.normalize_doi(" 10.1/y ") == "10.1/y"
    assert ev.normalize_doi(None) == ""
    assert ev.normalize_doi("") == ""


def test_title_similarity_normalizes_and_bounds():
    assert ev.title_similarity("Same  Title!", "same title") == 1.0
    assert ev.title_similarity(None, "x") == 0.0
    score = ev.title_similarity(
        "Weakly-Supervised Log-Based Anomaly Detection",
        "weakly supervised log based anomaly detection",
    )
    assert score == 1.0  # 仅标点/空白差异 → 归一后相同
    assert ev.title_similarity("Anomaly Detection in Logs", "Totally Unrelated Paper") < 0.85


def test_gold_matches_prefers_doi_and_falls_back_to_title():
    gold = {"doi": "10.1145/x", "title": "A Paper About Agents"}
    assert ev.gold_matches({"doi": "https://doi.org/10.1145/X", "title": "完全不同的标题"}, gold)
    # gold 无 DOI（USENIX 系常见）→ 标题匹配兜底
    gold_no_doi = {"doi": None, "title": "A Paper About Agents"}
    assert ev.gold_matches({"doi": None, "title": "a paper  about agents."}, gold_no_doi)
    assert not ev.gold_matches({"doi": None, "title": "Something Else Entirely"}, gold_no_doi)


def test_recall_at_k_truncates_to_top_k():
    titles = ["Federated Learning with Differential Privacy",
              "Graph Attention Networks for Traffic Prediction",
              "Memory-Safe Systems Programming",
              "Speculative Decoding for Faster Inference"]
    gold = [{"doi": f"10.1/{i}", "title": title} for i, title in enumerate(titles)]
    candidates = [
        {"doi": "10.1/0", "title": titles[0]},
        {"doi": None, "title": "An Unrelated Study of Cloud Cooling"},
        {"doi": None, "title": "Another Unrelated Benchmark Report"},
        {"doi": "10.1/3", "title": titles[3]},  # 排在第 4 位，R@2 不计
    ]
    assert ev.recall_at_k(gold, candidates, 2) == 0.25
    assert ev.recall_at_k(gold, candidates, 4) == 0.5
    assert ev.recall_at_k([], candidates, 20) is None


def test_score_result_reports_missing_sample():
    gold = [
        {"doi": "10.1/1", "title": "Found Paper"},
        {"doi": None, "title": "Missing Paper Alpha"},
        {"doi": None, "title": "Missing Paper Beta"},
    ]
    candidates = [{"doi": "10.1/1", "title": "Found Paper"}]
    scored = ev.score_result(gold, candidates)
    assert scored["gold_size"] == 3
    assert scored["matched"] == 1
    assert scored["recall_at_20"] == 1 / 3
    assert scored["missing_sample"][0] == "Missing Paper Alpha"
    assert len(scored["missing_sample"]) == 2
