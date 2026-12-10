"""会话内结果分析（docs/DESIGN_DISCOVERY.md §论文搜索-结果分析）。

覆盖：结果块构建与预算降级、filter_papers 精确筛选、「上一轮讨论的那批」
判定顺序、历史回放与折叠、重新检索触发词、/turn 路由、分析任务执行（假流
式）、召回池落库与回退、语义轮回答里的逐篇说明。
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db import db_session, init_db
from app.main import app
from app.seed.common import now_iso
from app.services import discovery_analysis as da
from app.services import discovery_service as ds
from app.services import discovery_sessions as sessions_store
from app.services import job_events
from app.services.jobs import create_job, get_job, update_job


@pytest.fixture(scope="module", autouse=True)
def _setup_db():
    init_db()


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def no_jobs(monkeypatch):
    """/turn 不真正启动任务，只验证路由与落库。"""
    for name in ("start_discovery_job", "start_analysis_job"):
        monkeypatch.setattr("app.api.discovery." + name, lambda *a, **k: None)


def _entry(n: int, title: str, **overrides: Any) -> dict[str, Any]:
    base = {
        "n": n,
        "title": title,
        "authors": ["Wei Wang"],
        "abstract": f"{title} 的摘要内容。",
        "venue": "ICSE",
        "venue_name": "ICSE",
        "year": 2024,
        "ccf_rank": "A",
        "citation_count": 10,
        "sources": ["openalex"],
        "pdf_url": None,
        "score": 80,
    }
    base.update(overrides)
    return base


def _entries() -> list[dict[str, Any]]:
    return [
        _entry(1, "Alpha Agent Paper", year=2025, score=90),
        _entry(2, "Beta Fuzzing Study", ccf_rank="B", year=2023, citation_count=3),
        _entry(3, "Gamma Agent Survey", ccf_rank="其它", year=2025, pdf_url="https://arxiv.org/pdf/1"),
        _entry(4, "Delta Monitoring Paper", ccf_rank="C", year=2021, citation_count=50),
    ]


def _ensure_session(session_id: str) -> None:
    with db_session() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO discovery_sessions(id, title, created_at, updated_at)"
            " VALUES (?, '测试会话', ?, ?)",
            (session_id, now_iso(), now_iso()),
        )
        conn.commit()


def _seed_search(
    session_id: str,
    query: str = "异常检测综述",
    candidates: list[dict[str, Any]] | None = None,
    *,
    pool: bool = True,
    status: str = "succeeded",
) -> str:
    candidates = candidates if candidates is not None else _entries()
    _ensure_session(session_id)
    with db_session() as conn:
        job_id = create_job(conn, None, "discovery_search")
        update_job(
            conn, job_id, status=status, stage="done", progress=100,
            message=f"找到 {len(candidates)} 篇候选文献",
            result={"query": query, "candidates": candidates, "mode": "balanced"},
            finished=True,
        )
        sessions_store.append_message(conn, session_id, "user", query)
        sessions_store.append_message(conn, session_id, "assistant", query, job_id=job_id)
        if pool:
            entries = [{**item, "n": index} for index, item in enumerate(candidates, 1)]
            conn.execute(
                "INSERT INTO discovery_pools(job_id, session_id, displayed_count, pool_json, created_at)"
                " VALUES (?, ?, ?, ?, ?)",
                (
                    job_id, session_id, len(entries),
                    json.dumps({"displayed_count": len(entries), "entries": entries}, ensure_ascii=False),
                    now_iso(),
                ),
            )
        conn.commit()
    return job_id


def _seed_analysis(session_id: str, question: str, result: dict[str, Any]) -> str:
    """落一条已完成的分析任务与消息（会话须已存在）。"""
    with db_session() as conn:
        job_id = create_job(conn, None, "discovery_analysis")
        update_job(conn, job_id, status="succeeded", stage="done", progress=100,
                   message="分析完成", result=result, finished=True)
        sessions_store.append_message(conn, session_id, "user", question)
        sessions_store.append_message(conn, session_id, "assistant", question, job_id=job_id)
        conn.commit()
    return job_id


def _transcript(question: str, *, conditions: dict | None = None, count: int | None = None,
                answer: str = "命中若干篇，见 [1]。") -> list[dict]:
    transcript: list[dict[str, Any]] = [{"role": "user", "content": question}]
    if conditions is not None:
        transcript.append({
            "role": "assistant", "content": "",
            "tool_calls": [{"id": "c1", "type": "function",
                            "function": {"name": "filter_papers", "arguments": "{}"}}],
        })
        transcript.append({
            "role": "tool", "tool_call_id": "c1",
            "content": json.dumps({"count": count, "conditions": conditions}, ensure_ascii=False),
        })
    transcript.append({"role": "assistant", "content": answer})
    return transcript


# ---------------------------------------------------------------------------
# 结果块
# ---------------------------------------------------------------------------


class TestResultsBlock:
    def test_displayed_full_and_rest_indexed(self):
        block = da.build_results_block(_entries(), displayed_count=2)
        assert block.startswith(da.BLOCK_HEAD)
        assert "[1] 标题：Alpha Agent Paper" in block
        assert "摘要：Alpha Agent Paper 的摘要内容。" in block
        assert "[3] Gamma Agent Survey（ICSE，2025，CCF 其它）" in block
        assert block.index("[3]") > block.index("[1]")  # 编号顺序保持池序

    def test_budget_downgrades_displayed_to_index(self, monkeypatch):
        entries = [_entry(n, f"Paper {n}", abstract="很长的摘要" * 200) for n in range(1, 41)]
        monkeypatch.setattr(da, "BLOCK_CHAR_BUDGET", 6000)
        block = da.build_results_block(entries, displayed_count=10)
        # 前面的展示条目保住全量（有摘要），预算内的后面降级为索引行。
        assert "摘要：很长的摘要" in block
        assert "超出篇幅未列出" not in block
        assert "[11] Paper 11（ICSE，2024，CCF A）" in block  # 展示集之外是索引行

    def test_budget_truncates_with_note(self, monkeypatch):
        entries = [_entry(n, f"Paper {n}", abstract="很长的摘要" * 400) for n in range(1, 21)]
        monkeypatch.setattr(da, "BLOCK_CHAR_BUDGET", 2000)
        block = da.build_results_block(entries, displayed_count=20)
        assert "超出篇幅未列出" in block

    def test_deterministic_bytes(self):
        assert da.build_results_block(_entries(), 3) == da.build_results_block(_entries(), 3)


# ---------------------------------------------------------------------------
# filter_papers
# ---------------------------------------------------------------------------


class TestFilterTool:
    def test_ccf_year_and_scope(self):
        payload, matched = da.execute_filter(
            {"ccf": ["A"], "year_from": 2024, "scope": "all"}, _entries(), 4, []
        )
        assert [entry["n"] for entry in matched] == [1]  # 3 号是其它，不在 A 里
        assert payload["count"] == 1
        assert payload["conditions"]["ccf"] == ["A"]
        assert payload["conditions"]["year_from"] == 2024
        assert payload["scope"] == "all"

    def test_ccf_and_scope_current(self):
        payload, matched = da.execute_filter(
            {"ccf": ["A", "B"], "scope": "current"}, _entries(), 4, [2, 4]
        )
        assert [entry["n"] for entry in matched] == [2]  # current 只含 2、4，B 命中 2

    def test_scope_current_limits(self):
        payload, matched = da.execute_filter(
            {"ccf": ["A"], "scope": "current"}, _entries(), 4, [2]
        )
        assert matched == [] and payload["count"] == 0  # current 里的 2 号是 B

    def test_other_scope_counts(self):
        """空结果时带互补范围的计数与条目（卡片「查看」本地切换用）。"""
        payload, matched = da.execute_filter(
            {"ccf": ["A"], "scope": "current"}, _entries(), 4, [2]
        )
        assert payload["other"]["scope"] == "all"
        assert payload["other"]["count"] == 1
        assert payload["other"]["matched"] == [1]
        assert [c["n"] for c in payload["_other_candidates"]] == [1]

    def test_other_scope_from_all(self):
        payload, _ = da.execute_filter({"ccf": ["A"]}, _entries(), 4, [1, 2])
        assert payload["scope"] == "all"
        assert payload["other"]["scope"] == "current"
        assert payload["other"]["count"] == 1  # current 只含 1、2，A 命中 1

    def test_ccf_other_variant_normalized(self):
        payload, matched = da.execute_filter({"ccf": ["其他"]}, _entries(), 4, [])
        assert payload["conditions"]["ccf"] == ["其它"]
        assert [entry["n"] for entry in matched] == [3]

    def test_year_to_inclusive(self):
        _, matched = da.execute_filter({"year_to": 2023}, _entries(), 4, [])
        assert [entry["n"] for entry in matched] == [2, 4]

    def test_venue_alias_and_unknown(self):
        _, matched = da.execute_filter({"venue": ["ICSE"]}, _entries(), 4, [])
        assert len(matched) == 4  # 全部条目都是 ICSE
        payload, matched = da.execute_filter({"venue": ["不存在的会议xyz"]}, _entries(), 4, [])
        assert matched == []
        assert payload["unknown_venue"] == ["不存在的会议xyz"]
        assert "ICSE" in payload["venues_present"]

    def test_author_substring(self):
        _, matched = da.execute_filter({"author": "wei wang"}, _entries(), 4, [])
        assert len(matched) == 4
        _, matched = da.execute_filter({"author": "张三"}, _entries(), 4, [])
        assert matched == []

    def test_citations_min_excludes_unknown(self):
        entries = _entries()
        entries[2]["citation_count"] = None  # 3 号引用缺失 → 一并排除
        _, matched = da.execute_filter({"citations_min": 10}, entries, 4, [])
        assert [entry["n"] for entry in matched] == [1, 4]

    def test_has_pdf_and_sources(self):
        _, matched = da.execute_filter({"has_pdf": True}, _entries(), 4, [])
        assert [entry["n"] for entry in matched] == [3]
        _, matched = da.execute_filter({"sources": ["DBLP"]}, _entries(), 4, [])
        assert matched == []  # 条目都是 openalex

    def test_keywords_or_semantics(self):
        """任一关键词命中标题或摘要即匹配（OR），大小写不敏感子串。"""
        entries = [
            _entry(1, "Threshold Encryption for Consortium Chains"),
            _entry(2, "Committee Reconfiguration", abstract="uses threshold signatures for access"),
            _entry(3, "Unrelated Blockchain Paper"),
        ]
        payload, matched = da.execute_filter(
            {"keywords": ["Threshold Encryption", "committee"]}, entries, 3, []
        )
        # 1 号标题命中 threshold encryption，2 号摘要命中 threshold（非全词也按子串）
        assert [entry["n"] for entry in matched] == [1, 2]
        assert payload["conditions"]["keywords"] == ["Threshold Encryption", "committee"]
        assert "note" not in payload
        # 大小写变体去重：保留首次出现的写法
        payload, matched = da.execute_filter(
            {"keywords": ["THRESHOLD", "threshold"]}, entries, 3, []
        )
        assert payload["conditions"]["keywords"] == ["THRESHOLD"]
        assert [entry["n"] for entry in matched] == [1, 2]

    def test_keywords_compose_with_structured_conditions(self):
        entries = [
            _entry(1, "Alpha Agent Paper", year=2025, score=90),
            _entry(2, "Agent Fuzzing Study", ccf_rank="B", year=2023),
        ]
        # 关键词 AND ccf AND 年份：一条调用组合
        _, matched = da.execute_filter(
            {"keywords": ["agent"], "ccf": ["A"], "year_from": 2024}, entries, 2, []
        )
        assert [entry["n"] for entry in matched] == [1]

    def test_keywords_matching_all_is_noop(self):
        entries = [_entry(1, "Agent Paper One"), _entry(2, "Agent Paper Two")]
        payload, matched = da.execute_filter({"keywords": ["paper"]}, entries, 2, [])
        assert [entry["n"] for entry in matched] == [1, 2]
        assert payload["note"] == da.NO_FILTER_NOTE

    def test_keywords_without_abstract_and_string_form(self):
        entries = [
            _entry(1, "Threshold Signing Revisited", abstract=None),
            _entry(2, "Other Work", abstract="mentions threshold signing too"),
            _entry(3, "Nothing Here", abstract=None),
        ]
        # 字符串形式归一成单元素列表；无摘要的条目仅按标题
        payload, matched = da.execute_filter(
            {"keywords": "threshold signing"}, entries, 3, []
        )
        assert payload["conditions"]["keywords"] == ["threshold signing"]
        assert [entry["n"] for entry in matched] == [1, 2]
        # 空白关键词不算真实条件：不出卡片
        payload, matched = da.execute_filter({"keywords": ["", "  "]}, entries, 3, [])
        assert "keywords" not in payload["conditions"]
        assert payload["note"] == da.NO_FILTER_NOTE
        assert [entry["n"] for entry in matched] == [1, 2, 3]

    def test_sort_year_top(self):
        _, matched = da.execute_filter({"sort": "year", "top": 2}, _entries(), 4, [])
        assert [entry["n"] for entry in matched] == [1, 3]  # 2025 两条，稳定序
        _, matched = da.execute_filter({"sort": "citations"}, _entries(), 4, [])
        assert [entry["n"] for entry in matched] == [4, 1, 3, 2]  # 1、3 同为 10，稳定序

    def test_sort_relevance_missing_last(self):
        entries = [_entry(1, "A", score=70), _entry(2, "B"), _entry(3, "C", score=None)]
        _, matched = da.execute_filter({"sort": "relevance"}, entries, 3, [])
        assert [entry["n"] for entry in matched] == [2, 1, 3]  # 80 > 70 > 缺失垫底

    def test_zero_values_are_unspecified(self):
        """年份 0、被引 ≥ 0、前 0 篇都不是真实条件：一条也不筛掉，也不进 chips。"""
        payload, matched = da.execute_filter(
            {"year_from": 0, "year_to": 0, "citations_min": 0, "top": 0}, _entries(), 4, []
        )
        assert payload["conditions"] == {}
        assert [entry["n"] for entry in matched] == [1, 2, 3, 4]

    def test_all_default_arguments_mean_no_conditions(self):
        """模型照默认值把整份参数填满 = 没给条件（真实会话里的调用形态）。"""
        args = {"sources": [], "ccf": [], "venue": [], "author": "", "year_from": 0,
                "year_to": 0, "citations_min": 0, "has_pdf": False, "keywords": [],
                "scope": "all", "sort": "relevance", "top": 0}
        payload, matched = da.execute_filter(args, _entries(), 4, [])
        assert payload["conditions"] == {"sort": "relevance"}
        assert payload["note"] == da.NO_FILTER_NOTE
        assert [entry["n"] for entry in matched] == [1, 2, 3, 4]
        # 只传 has_pdf=false 是真要「没有 PDF 的」；按年份/被引排序照常算一次筛选
        payload, matched = da.execute_filter({"has_pdf": False}, _entries(), 4, [])
        assert payload["conditions"] == {"has_pdf": False}
        assert [entry["n"] for entry in matched] == [1, 2, 4]
        assert "note" not in payload
        payload, _ = da.execute_filter({"sort": "year"}, _entries(), 4, [])
        assert payload["conditions"] == {"sort": "year"}
        assert "note" not in payload
        # 只取前 N 篇、没有任何选择条件 = 只是想列举 = 没筛选
        payload, _ = da.execute_filter({"top": 3}, _entries(), 4, [])
        assert payload["conditions"] == {"top": 3}
        assert payload["note"] == da.NO_FILTER_NOTE

    def test_listing_only_is_noop(self):
        """只取前 N 篇、只按相关度排序，或来源是「不限制」占位词 = 没筛选、不出卡片。"""
        payload, _ = da.execute_filter({"top": 3}, _entries(), 4, [])
        assert payload["note"] == da.NO_FILTER_NOTE
        payload, _ = da.execute_filter({"sort": "relevance", "top": 2}, _entries(), 4, [])
        assert payload["note"] == da.NO_FILTER_NOTE
        # 「all」不是真实来源（真实值如 arxiv/dblp/openalex）：当作「不限来源」去掉，不留 chips
        payload, _ = da.execute_filter({"sources": ["all"], "top": 50}, _entries(), 4, [])
        assert payload["note"] == da.NO_FILTER_NOTE
        assert "sources" not in payload["conditions"]
        # 真实来源照旧是选择条件：一篇没筛掉才 no-op，取前 N 篇还是真筛选
        payload, _ = da.execute_filter({"sources": ["openalex"], "top": 2}, _entries(), 4, [])
        assert "note" not in payload and payload["count"] == 2

    def test_filter_that_keeps_everything_is_noop(self):
        """条件一篇没筛掉（如「来源 = 全部」）等于没筛选；真筛掉、排序、取前 N 篇照常。"""
        for sources in (["openalex"], ["openalex", "dblp"]):  # 测试条目都是 openalex 来源
            payload, matched = da.execute_filter({"sources": sources}, _entries(), 4, [])
            assert payload["note"] == da.NO_FILTER_NOTE
            assert [entry["n"] for entry in matched] == [1, 2, 3, 4]
        args = {"sources": ["openalex"]}
        payload, _ = da.execute_filter({**args, "sort": "year"}, _entries(), 4, [])
        assert "note" not in payload  # 按年份排序列举
        payload, _ = da.execute_filter({**args, "top": 2}, _entries(), 4, [])
        assert "note" not in payload and payload["count"] == 2
        payload, _ = da.execute_filter({"sources": ["DBLP"]}, _entries(), 4, [])
        assert "note" not in payload and payload["count"] == 0  # 真筛选，只是没命中

    def test_abstracts_only_for_pool_entries(self):
        payload, _ = da.execute_filter({"ccf": ["A", "其它"]}, _entries(), 2, [])
        # 1 号在结果块全量条目里（n<=2），3 号在池外 → 只有 3 号带摘要。
        assert set(payload["abstracts"]) == {"3"}

    def test_unknown_fields_ignored(self):
        # keywords 已是真实支持的字段；未知字段的例子换用 injected_field
        payload, matched = da.execute_filter(
            {"ccf": ["A", "其它"], "injected_field": ["注入的字段"], "score_min": 1}, _entries(), 4, []
        )
        assert [entry["n"] for entry in matched] == [1, 3]
        assert "injected_field" not in payload["conditions"]


# ---------------------------------------------------------------------------
# 引用解析
# ---------------------------------------------------------------------------


class TestCitations:
    def test_parse_unique_in_order(self):
        assert da.parse_citations("见 [3]、[1] 与 [3]，另 [99] 不存在", {1, 3}) == [3, 1]

    def test_rejects_out_of_range(self):
        assert da.parse_citations("[4] [0] [300]", {1, 2, 3}) == []


# ---------------------------------------------------------------------------
# 逐篇说明
# ---------------------------------------------------------------------------


class TestPaperNotes:
    """从语义轮的回答正文里取每篇被引论文的说明（格式取自已存的真实回答）。"""

    EADRO = "Eadro: towards end-to-end anomaly detection"
    MADMM = "MADMM: microservice system anomaly detection via multi-modal data"
    TRI = "TriAnomalyNet: A Microservice Anomaly Detection Model Based on Multi-Stream Encoders"
    CMMD = "CMMD: Cross-Metric Multi-Dimensional Root Cause Analysis"
    TITLES = {1: EADRO, 2: "Beta Fuzzing Study", 3: MADMM, 4: TRI, 5: "MixChain: 高性能区块链系统", 6: CMMD}

    def _note(self, answer: str, n: int) -> str | None:
        return da.paper_note(answer, n, self.TITLES.get(n))

    def test_label_then_description(self):
        answer = (
            f"- **[1] {self.EADRO}**（ICSE 2023，A）——融合 traces、logs、KPIs 做端到端根因分析。\n"
            "- [2] Beta Fuzzing Study（FSE 2023，B）：用模糊测试找缺陷。\n"
        )
        assert self._note(answer, 1) == "融合 traces、logs、KPIs 做端到端根因分析"
        assert self._note(answer, 2) == "用模糊测试找缺陷"

    def test_rewritten_title_with_year_meta(self):
        """模型把标题改短了，和已知标题对不上：带年份的元信息之后才是说明。"""
        answer = f"- **[4] TriAnomalyNet: Multi-Stream Encoders**（IJCNN 2025，C）——多流编码器融合多模态。\n"
        assert self._note(answer, 4) == "多流编码器融合多模态"

    def test_title_only_bullet_yields_nothing(self):
        answer = (
            "- **[3] MADMM: anomaly detection via multi-modal data and multi-feature extraction**"
            "（NCA 2024，C）。\n"
        )
        assert self._note(answer, 3) is None

    def test_colon_inside_description(self):
        answer = f'此外，**[5]** 摘要不可用，仅从标题"MixChain: 高性能区块链系统"无法判断是否涉及边缘计算。\n'
        assert self._note(answer, 5) == '摘要不可用，仅从标题"MixChain: 高性能区块链系统"无法判断是否涉及边缘计算'

    def test_prose_with_title(self):
        answer = "此外，**[2] Beta Fuzzing Study**（FSE 2023，CCF B）也涉及模糊测试，用于微服务的缺陷挖掘。\n"
        assert self._note(answer, 2) == "也涉及模糊测试，用于微服务的缺陷挖掘"

    def test_shared_description_in_one_bullet(self):
        answer = (
            "- [1] Grassmann 图融合、[2] 多模态对齐、[3] MADMM 等，均将 KPI 指标流作为核心模态之一进行融合检测。\n"
            f"- **[4] TriAnomalyNet**、**[6] CMMD**：分布式异常检测架构，面向大规模实时指标流。\n"
        )
        for n in (1, 2, 3):
            assert self._note(answer, n) == "将 KPI 指标流作为核心模态之一进行融合检测"
        for n in (4, 6):
            assert self._note(answer, n) == "分布式异常检测架构，面向大规模实时指标流"

    def test_heading_led_item_shares_tail(self):
        answer = (
            "1. **加密货币混币与匿名支付**：如 Zerocash [1]、Zerocoin [2]、CoinLayering [3] 等，"
            "是数量最多的一类，聚焦于打破交易输入输出关联。\n"
        )
        for n in (1, 2, 3):
            assert self._note(answer, n) == "是数量最多的一类，聚焦于打破交易输入输出关联"

    def test_parenthetical_remarks(self):
        answer = "5. **元启发式**：如 [1]（支付通道调度）、[6]（贝叶斯优化采集函数），属于较新的探索方向。\n"
        assert self._note(answer, 1) == "支付通道调度"
        assert self._note(answer, 6) == "贝叶斯优化采集函数，属于较新的探索方向"

    def test_listing_tail_is_shared(self):
        answer = (
            "图嵌入类方法（如 [1] DGERCL、[2] TCRCA、[3] MULAN 等），"
            "它们通常需要完整的历史数据来构建依赖图或因果结构，难以做到实时。\n"
        )
        for n in (1, 2, 3):
            assert self._note(answer, n) == "通常需要完整的历史数据来构建依赖图或因果结构，难以做到实时"

    def test_abbreviation_then_expanded_title(self):
        answer = (
            f"- **[6] CMMD**（SIGKDD 2022）：Cross-Metric Multi-Dimensional Root Cause Analysis，"
            "直接针对 KPI 异常做跨指标根因定位。\n"
        )
        assert self._note(answer, 6) == "直接针对 KPI 异常做跨指标根因定位"

    def test_prose_starting_with_short_name(self):
        answer = f"这些方法中，**[6] CMMD** 是最纯粹以 KPI 为核心的方法。\n"
        assert self._note(answer, 6) == "是最纯粹以 KPI 为核心的方法"

    def test_enumerations_yield_nothing(self):
        """只在罗列、统计里出现的引用没有单篇说明。"""
        assert self._note("另有少量早期工作（如 [1] 2020 年、[2] 2021 年、[3] 2013 年）。", 2) is None
        assert self._note("**CCF 等级分布**上，A 类有 [1]、[2] 两篇，B 类有 [3] 一篇，其余多为 C 类。", 2) is None
        assert self._note("**CCF 等级分布**上，A 类有 [1]、[2] 两篇，B 类有 [3] 一篇，其余多为 C 类。", 3) is None
        assert self._note("总之，**多模态融合**（[1][2][3] 等）和**实时检测**（[4][5][6] 等）是两条主线。", 1) is None
        assert self._note("- **因果推理与图学习兴起**：因果发现（[1][2]）和图神经网络/图嵌入（[3][4]）被广泛用于建模依赖。", 1) is None
        assert self._note("- **根因定位**：如 [1][2][3] 等，是 B 类论文中占比最高的一类。", 1) is None
        labelled = "1. **匿名与混币**：如 Quisquis [1]、CoinShuffle [2]、Lattice-Based ZK Proofs [3] 等。"
        assert [self._note(labelled, n) for n in (1, 2, 3)] == [None, None, None]

    def test_citation_run_in_prose_shares_tail(self):
        answer = "此外，列表里还有大量**通用求解器**论文，如 [1][2][3] 等，但它们与微服务异常检测无直接关联，只是字面命中。\n"
        for n in (1, 2, 3):
            assert self._note(answer, n) == "与微服务异常检测无直接关联，只是字面命中"

    def test_description_before_citation(self):
        """归类式回答把说明写在引用前面；只是篇名或简称的条目拿条目开头的小标题、上一级小标题或分组名当说明。"""
        answer = (
            "## 一、按数据模态划分\n"
            "\n"
            "**1. 多模态融合类**（结合 metrics、logs、traces）\n"
            "- Grassmann 图融合 [1]、Beta Fuzzing [2]、多模态多特征提取 [3]、MixChain [5] 等。\n"
            "\n"
            "**2. 单模态/双模态类**\n"
            "- **Trace 为主**：多流编码器融合 [4]、贝叶斯网络 [2]。\n"
            "- **Metrics 为主**：CMMD [6]。\n"
        )
        assert self._note(answer, 1) == "Grassmann 图融合"
        assert self._note(answer, 2) == "多模态融合类：Beta Fuzzing"  # 第一次出现的那一条
        assert self._note(answer, 3) == "多模态多特征提取"
        assert self._note(answer, 4) == "多流编码器融合"
        assert self._note(answer, 5) == "多模态融合类：MixChain"
        assert self._note(answer, 6) == "Metrics 为主：CMMD"
        # 不是条目的第一篇时，简称拿条目开头的小标题当说明；三个汉字也算一句说明
        lead = "- **无监督**：Grassmann 图融合 [1]、CMMD [6]、MixChain [5]、图卷积 [3]。"
        assert self._note(lead, 6) == "无监督：CMMD"
        assert self._note(lead, 5) == "无监督：MixChain"
        assert self._note(lead, 3) == "图卷积"

    def test_paren_group_before_citation(self):
        # 括号里的分组：「自编码器（TraceDAE [54]、深度贝叶斯 [48]）、扩散模型 MSG-ImDiffusion [55]、
        # Transformer（TADL [44]、自适应小波卷积+Transformer [87]）」
        line = (
            "- 自编码器（CMMD [6]、Beta Fuzzing [2]）、扩散模型 MixChain [5]、"
            "Transformer（多流编码器融合 [4]、Grassmann 图融合 [1]）。"
        )
        assert self._note(line, 6) == "自编码器：CMMD"
        assert self._note(line, 2) == "自编码器：Beta Fuzzing"
        assert self._note(line, 5) == "扩散模型 MixChain"
        assert self._note(line, 4) == "多流编码器融合"
        assert self._note(line, 1) == "Grassmann 图融合"
        nested = "- **Trace 为主**：多流编码器融合 [4]、Transformer（CMMD [6]）。"
        assert self._note(nested, 6) == "Transformer：CMMD"
        # 「等方法」收尾的括号组同理
        etc = "- 微服务异常检测（TraceAnomaly [1] 等方法）。"
        assert self._note(etc, 1) == "微服务异常检测：TraceAnomaly"

    def test_description_before_citation_guards(self):
        # 括号属于分组名时说明在冒号后面；前面那个名字没带引用时只取最后一项
        assert self._note("- **极端学习机（ELM）**：用于服务功能链异常检测 [4]。", 4) == "用于服务功能链异常检测"
        assert self._note(
            "- **意图方向**：Zerocash（去中心化意图编排，A）、Beta Fuzzing [2]。", 2
        ) == "意图方向：Beta Fuzzing"
        # 整条标题不是说明；举例的罗列（「如 X [n]」）也不算
        assert self._note(f"- **因果推断**：{self.CMMD} [6]、Beta Fuzzing [2] 等。", 6) is None
        assert self._note("- **匿名与混币**：如 Zerocash [1]、CoinLayering [2]。", 1) is None
        assert self._note("- 微服务异常检测（如 TraceAnomaly [1]、DeepTraLog [5] 等）是当前热点。", 1) is None
        # 隔着分号是另一条，不受前面那条举例的影响
        semi = "- **图卷积网络（GCN）**：如 Grassmann 图融合 [1]；MixChain 采用图注意力 [5]。"
        assert self._note(semi, 5) == "MixChain 采用图注意力"
        named = "- **图卷积网络（GCN）**：如 Grassmann 图融合 [1]；MixChain [5]。"
        assert self._note(named, 5) == "图卷积网络（GCN）：MixChain"
        # 括号后面还有正文：括号里只是在举例，不拿括号前的字当说明
        assert self._note("- 微服务异常检测（TraceAnomaly [1] 等方法）是当前热点。", 1) is None
        # 只有篇名，上面没有小标题、也没有分组名：没有说明
        assert self._note("- MAAD [1]、CoinShuffle [2]。", 1) is None
        # 小标题被正文段落隔开以后不再沿用
        stray = f"**1. 多模态融合类**\n下面按技术路线归纳。\n- MAAD [1]。"
        assert self._note(stray, 1) is None

    def test_notes_mapping_and_cap(self):
        long_desc = "面向大规模微服务系统的细粒度指标级根因定位，" * 20  # 远超 200 字
        answer = (
            f"- **[6] CMMD**（SIGKDD 2022）——{long_desc}\n"
            f"- **[3] {self.MADMM}**（NCA 2024，C）。\n"
        )
        papers = [_entry(6, self.CMMD), _entry(3, self.MADMM)]
        notes = da.paper_notes(answer, papers)
        assert set(notes) == {6}
        assert len(notes[6]) == da.NOTE_CHARS == 200
        assert notes[6] == long_desc.rstrip("，")[:200]


# ---------------------------------------------------------------------------
# 会话状态
# ---------------------------------------------------------------------------


class TestSessionState:
    def test_current_ns_prefers_last_filter(self):
        session_id = "sess_cur_filter"
        _seed_search(session_id)
        _seed_analysis(session_id, "只要2023年的", {
            "answer": "x", "cited": [1], "transcript": _transcript("只要2023年的"),
            "filter": {"count": 0, "matched": []},
        })
        _seed_analysis(session_id, "只要A类的", {
            "answer": "y", "cited": [4], "transcript": _transcript("只要A类的"),
            "filter": {"count": 2, "matched": [2, 3]},
        })
        with db_session() as conn:
            base = da.latest_search(conn, session_id)
            current = da.compute_current_ns(conn, session_id, base["rowid"], 4)
        assert current == [2, 3]  # 最近一次筛选（空结果不更新）

    def test_current_ns_falls_back_to_cited(self):
        session_id = "sess_cur_cited"
        _seed_search(session_id)
        _seed_analysis(session_id, "讲讲方法", {
            "answer": "见 [2]", "cited": [2], "transcript": _transcript("讲讲方法"),
        })
        with db_session() as conn:
            base = da.latest_search(conn, session_id)
            assert da.compute_current_ns(conn, session_id, base["rowid"], 4) == [2]

    def test_current_ns_defaults_to_displayed(self):
        session_id = "sess_cur_default"
        _seed_search(session_id)
        with db_session() as conn:
            base = da.latest_search(conn, session_id)
            assert da.compute_current_ns(conn, session_id, base["rowid"], 4) == [1, 2, 3, 4]

    def test_build_history_replays_transcripts(self):
        session_id = "sess_history"
        _seed_search(session_id)
        _seed_analysis(session_id, "第一问", {"answer": "a", "cited": [1],
                                              "transcript": _transcript("第一问", conditions={"ccf": ["A"]}, count=1)})
        _seed_analysis(session_id, "第二问", {"answer": "b", "cited": [2],
                                              "transcript": _transcript("第二问", conditions={"year_from": 2020}, count=2)})
        with db_session() as conn:
            base = da.latest_search(conn, session_id)
            history = da.build_history(conn, session_id, base["rowid"])
        roles = [m["role"] for m in history]
        assert roles == ["user", "assistant", "tool", "assistant",
                         "user", "assistant", "tool", "assistant"]
        assert history[0]["content"] == "第一问"

    def test_build_history_folds_over_budget(self, monkeypatch):
        session_id = "sess_fold"
        _seed_search(session_id)
        big_answer = "很长的回答" * 200
        for index in range(3):
            _seed_analysis(session_id, f"第{index}问", {
                "answer": big_answer, "cited": [1],
                "transcript": _transcript(f"第{index}问", answer=big_answer),
            })
        monkeypatch.setattr(da, "HISTORY_CHAR_BUDGET", 1200)
        with db_session() as conn:
            base = da.latest_search(conn, session_id)
            history = da.build_history(conn, session_id, base["rowid"])
        assert "（更早的对话已折叠为摘要）" in history[0]["content"]
        assert "命中" in history[0]["content"] or "语义分析" in history[0]["content"]

    def test_research_resets_analysis_context(self):
        """重新检索后 base 移到新检索：旧检索之后的分析轮不再进入历史。"""
        session_id = "sess_reset"
        first = _seed_search(session_id, query="旧检索")
        _seed_analysis(session_id, "旧检索后的追问", {
            "answer": "旧", "cited": [1],
            "transcript": [{"role": "user", "content": "旧检索后的追问"},
                           {"role": "assistant", "content": "旧"}],
        })
        _seed_search(session_id, query="新检索")  # 重新检索 → base 变成它
        with db_session() as conn:
            base = da.latest_search(conn, session_id)
            assert base["job_id"] != first
            history = da.build_history(conn, session_id, base["rowid"])
            current = da.compute_current_ns(conn, session_id, base["rowid"], 4)
        assert history == []  # 新检索之后没有分析轮
        assert current == [1, 2, 3, 4]  # 旧轮次的 cited 不再影响

    def test_latest_search_requires_succeeded(self):
        session_id = "sess_latest"
        _seed_search(session_id, status="running")
        with db_session() as conn:
            assert da.latest_search(conn, session_id) is None


# ---------------------------------------------------------------------------
# 重新检索触发词
# ---------------------------------------------------------------------------


class TestResearchKeywords:
    @pytest.mark.parametrize(
        "text,expected",
        [
            ("重新检索 微服务异常检测", "微服务异常检测"),
            ("帮我重新查找一下图神经网络的鲁棒性", "一下图神经网络的鲁棒性"),
            ("再搜一次", ""),  # 整句只有触发词 → 按上次查询重跑
            ("不需要重新检索", None),
            ("不用重新搜索了", None),
            ("只想看CCF A的", None),
            ("先别重新检索，等结果出来", None),
            ("不要A类，重新检索 异常检测", "异常检测"),
        ],
    )
    def test_extraction(self, text, expected):
        assert da.extract_research_query(text) == expected


# ---------------------------------------------------------------------------
# /turn 路由
# ---------------------------------------------------------------------------


class TestTurnApi:
    def _create(self, client) -> str:
        return client.post("/api/discovery/sessions", json={}).json()["id"]

    def test_analysis_without_search_400(self, client, no_jobs):
        session_id = self._create(client)
        response = client.post(f"/api/discovery/sessions/{session_id}/turn", json={"text": "只看A类"})
        assert response.status_code == 400

    def test_routes_analysis(self, client, no_jobs):
        session_id = self._create(client)
        _seed_search(session_id)
        response = client.post(
            f"/api/discovery/sessions/{session_id}/turn", json={"text": "只看CCF A的"}
        )
        assert response.status_code == 200
        assert response.json()["route"] == "analysis"
        detail = client.get(f"/api/discovery/sessions/{session_id}").json()
        messages = detail["messages"]
        assert messages[-2]["role"] == "user" and messages[-2]["content"] == "只看CCF A的"
        assert messages[-1]["job_kind"] == "discovery_analysis"

    def test_keyword_routes_search(self, client, no_jobs, monkeypatch):
        captured: dict = {}

        def fake_start(job_id, query, history, mode="balanced", session_id=None):
            captured.update(job_id=job_id, query=query, session_id=session_id, mode=mode)

        monkeypatch.setattr("app.api.discovery.start_discovery_job", fake_start)
        session_id = self._create(client)
        _seed_search(session_id, query="旧查询")
        response = client.post(
            f"/api/discovery/sessions/{session_id}/turn",
            json={"text": "重新检索 微服务异常检测", "mode": "deep"},
        )
        assert response.status_code == 200
        assert response.json()["route"] == "search"
        assert captured["query"] == "微服务异常检测"
        assert captured["session_id"] == session_id
        assert captured["mode"] == "deep"
        detail = client.get(f"/api/discovery/sessions/{session_id}").json()
        assert detail["messages"][-2]["content"] == "重新检索 微服务异常检测"
        assert detail["messages"][-1]["content"] == "微服务异常检测"
        assert detail["messages"][-1]["job_kind"] == "discovery_search"

    def test_negated_keyword_stays_analysis(self, client, no_jobs):
        session_id = self._create(client)
        _seed_search(session_id)
        response = client.post(
            f"/api/discovery/sessions/{session_id}/turn", json={"text": "不需要重新检索，只看A类"}
        )
        assert response.json()["route"] == "analysis"

    def test_rerun_last_query_when_bare_keyword(self, client, no_jobs, monkeypatch):
        captured: dict = {}
        monkeypatch.setattr(
            "app.api.discovery.start_discovery_job",
            lambda job_id, query, history, mode="balanced", session_id=None: captured.update(query=query),
        )
        session_id = self._create(client)
        _seed_search(session_id, query="上次的查询")
        response = client.post(
            f"/api/discovery/sessions/{session_id}/turn", json={"text": "再搜一次"}
        )
        assert response.status_code == 200
        assert captured["query"] == "上次的查询"

    def test_intent_search_uses_full_text(self, client, no_jobs, monkeypatch):
        captured: dict = {}
        monkeypatch.setattr(
            "app.api.discovery.start_discovery_job",
            lambda job_id, query, history, mode="balanced", session_id=None: captured.update(query=query),
        )
        session_id = self._create(client)
        _seed_search(session_id, query="旧查询")
        response = client.post(
            f"/api/discovery/sessions/{session_id}/turn",
            json={"text": "2023年以来的图神经网络异常检测", "intent": "search"},
        )
        assert response.status_code == 200
        assert captured["query"] == "2023年以来的图神经网络异常检测"

    def test_turn_runs_analysis_end_to_end(self, client, monkeypatch):
        """走 HTTP + 真实任务调度：/turn → 后台分析任务 → 结果落库、事件清空。"""
        import time

        monkeypatch.setattr(
            da,
            "stream_chat",
            _fake_stream(
                [
                    [
                        {"type": "delta", "text": "共同点是 [1]。"},
                        {"type": "finish", "reason": "stop"},
                        _usage(500),
                    ]
                ]
            ),
        )
        session_id = self._create(client)
        _seed_search(session_id)
        response = client.post(
            f"/api/discovery/sessions/{session_id}/turn",
            json={"text": "共同点是什么"},
        )
        assert response.status_code == 200
        body = response.json()
        assert body["route"] == "analysis"
        job_id = body["job_id"]
        deadline = time.time() + 5
        status = None
        while time.time() < deadline:
            with db_session() as conn:
                status = get_job(conn, job_id)["status"]
            if status in ("succeeded", "failed"):
                break
            time.sleep(0.05)
        assert status == "succeeded"
        with db_session() as conn:
            result = json.loads(get_job(conn, job_id)["result_json"])
        assert result["answer"] == "共同点是 [1]。"
        # 任务终止后缓冲保留：断线/刷新的消费者仍可从 seq 0 全量重放
        #（按 buffer 个数上限淘汰，不会泄漏）。
        replay = job_events.drain_job_events(job_id, 0)
        assert [event["type"] for event in replay] == ["status", "delta"]

    def test_sse_delivers_status_tool_delta_frames(self, client, monkeypatch):
        """消费 /jobs/{id}/events 本身：缓冲的 status/tool/delta 在 done 前按序补发。"""
        import asyncio as _asyncio

        async def slow_fake(messages, **kwargs):
            state = getattr(slow_fake, "round", 0)
            slow_fake.round = state + 1
            await _asyncio.sleep(0.2)  # 留出 SSE 连接窗口
            if state == 0:
                yield {"type": "tool_delta", "index": 0, "id": "call_sse1",
                       "name": "filter_papers", "arguments": '{"ccf":["A"]}'}
                yield {"type": "finish", "reason": "tool_calls"}
            else:
                yield {"type": "delta", "text": "共 1 篇：[1]。"}
                yield {"type": "delta", "text": "再看 [3]。"}
                yield {"type": "finish", "reason": "stop"}
                yield _usage(300)

        monkeypatch.setattr(da, "stream_chat", slow_fake)
        session_id = self._create(client)
        _seed_search(session_id)
        body = client.post(
            f"/api/discovery/sessions/{session_id}/turn", json={"text": "只看A类"}
        ).json()
        job_id = body["job_id"]
        kinds: list[str] = []
        with client.stream("GET", f"/api/jobs/{job_id}/events") as response:
            assert response.status_code == 200
            etype = None
            for line in response.iter_lines():
                line = line.rstrip("\r\n")
                if line.startswith("event:"):
                    etype = line[6:].strip()
                elif line.startswith("data:") and etype:
                    kinds.append(etype)
                    if etype in ("done", "error"):
                        break
                etype = None if line == "" else etype
        assert kinds[-1] == "done"
        assert kinds.count("delta") == 2
        assert kinds.count("status") == 2  # 理解问题… + 作答中…
        assert kinds.index("tool") < kinds.index("delta") < kinds.index("done")

    def test_running_job_409(self, client, no_jobs):
        session_id = self._create(client)
        _seed_search(session_id, status="running")
        response = client.post(
            f"/api/discovery/sessions/{session_id}/turn", json={"text": "只看A类"}
        )
        assert response.status_code == 409

    def test_unknown_session_404(self, client, no_jobs):
        response = client.post("/api/discovery/sessions/sess_missing/turn", json={"text": "x"})
        assert response.status_code == 404

    def test_blank_text_400(self, client, no_jobs):
        session_id = self._create(client)
        response = client.post(f"/api/discovery/sessions/{session_id}/turn", json={"text": "  "})
        assert response.status_code == 400


# ---------------------------------------------------------------------------
# 召回池
# ---------------------------------------------------------------------------


class TestRecallPool:
    def test_save_and_load_roundtrip(self):
        session_id = "sess_pool"
        _ensure_session(session_id)
        candidates = [
            {"title": "Agent Systems at ICSE", "authors": ["A"], "abstract": "abs " * 100,
             "venue": "ICSE", "venue_name": None, "year": 2025, "doi": None,
             "arxiv_id": None, "url": None, "pdf_url": None, "citation_count": 5,
             "sources": ["dblp"], "score": 85, "reason": "r", "cid": "c1"},
            {"title": "Second Judged Cut", "authors": [], "abstract": "abs2",
             "venue": "FSE", "venue_name": None, "year": 2024, "doi": None,
             "arxiv_id": None, "url": None, "pdf_url": None, "citation_count": None,
             "sources": ["dblp"], "score": 60, "reason": "r2"},
            {"title": "Unjudged Remainder", "authors": [], "abstract": "abs3",
             "venue": "Mystery", "venue_name": None, "year": 2020, "doi": None,
             "arxiv_id": None, "url": None, "pdf_url": None, "citation_count": None,
             "sources": ["openalex"], "score": None, "reason": None},
        ]
        with db_session() as conn:
            job_id = create_job(conn, None, "discovery_search")
            conn.commit()
        assert ds._save_recall_pool(
            job_id, session_id, candidates[:1], candidates[1:2], [], candidates[2:], []
        )
        with db_session() as conn:
            pool = da.load_pool(conn, job_id, None)
        assert pool["displayed_count"] == 1
        entries = pool["entries"]
        assert [entry["n"] for entry in entries] == [1, 2, 3]
        assert entries[0]["cid"] == "c1"
        assert entries[0]["ccf_rank"] == "A"  # ICSE 由注册表补注
        assert entries[1].get("cid") is None

    def test_pool_capped_at_max_entries(self):
        session_id = "sess_pool_cap"
        _ensure_session(session_id)
        candidates = [
            {"title": f"Paper {index}", "authors": [], "abstract": None, "venue": None,
             "venue_name": None, "year": 2020 + index % 5, "doi": None, "arxiv_id": None,
             "url": None, "pdf_url": None, "citation_count": None,
             "sources": ["openalex"], "score": None, "reason": None}
            for index in range(400)
        ]
        with db_session() as conn:
            job_id = create_job(conn, None, "discovery_search")
            conn.commit()
        assert ds._save_recall_pool(job_id, session_id, candidates[:5], [], [], candidates[5:], [])
        with db_session() as conn:
            pool = da.load_pool(conn, job_id, None)
        assert len(pool["entries"]) == ds.POOL_MAX_ENTRIES
        assert pool["displayed_count"] == 5

    def test_load_pool_falls_back_to_result(self):
        session_id = "sess_pool_fallback"
        _seed_search(session_id, pool=False)
        with db_session() as conn:
            base = da.latest_search(conn, session_id)
            pool = da.load_pool(conn, base["job_id"], base["result"])
        assert pool["displayed_count"] == 4
        assert [entry["n"] for entry in pool["entries"]] == [1, 2, 3, 4]


# ---------------------------------------------------------------------------
# 事件缓冲
# ---------------------------------------------------------------------------


class TestJobEvents:
    def test_push_drain_clear(self):
        job_id = "job_events_test"
        try:
            assert job_events.push_job_event(job_id, "status", {"message": "a"}) == 1
            assert job_events.push_job_event(job_id, "delta", {"text": "b"}) == 2
            events = job_events.drain_job_events(job_id, 0)
            assert [e["seq"] for e in events] == [1, 2]
            assert [e["type"] for e in events] == ["status", "delta"]
            assert job_events.drain_job_events(job_id, 1) == [events[1]]
        finally:
            job_events.clear_job_events(job_id)
        assert job_events.drain_job_events(job_id, 0) == []

    def test_buffer_capped_oldest_dropped(self, monkeypatch):
        monkeypatch.setattr(job_events, "_MAX_EVENTS", 3)
        job_id = "job_events_cap"
        try:
            for index in range(5):
                job_events.push_job_event(job_id, "delta", {"text": str(index)})
            events = job_events.drain_job_events(job_id, 0)
            assert [e["data"]["text"] for e in events] == ["2", "3", "4"]
            assert events[-1]["seq"] == 5  # seq 保持单调
        finally:
            job_events.clear_job_events(job_id)


# ---------------------------------------------------------------------------
# 分析任务执行（假流式）
# ---------------------------------------------------------------------------


def _fake_stream(rounds: list[list[dict[str, Any]]]):
    """每轮 stream_chat 按顺序取一份剧本；超出剧本轮次时重复最后一份。"""
    state = {"round": 0}

    async def fake_stream_chat(messages, **kwargs):
        index = min(state["round"], len(rounds) - 1)
        state["round"] += 1
        for chunk in rounds[index]:
            yield chunk

    return fake_stream_chat


def _usage(tokens: int = 100) -> dict[str, Any]:
    return {"type": "usage", "provider": "main", "model": "deepseek-test",
            "prompt_tokens": tokens, "completion_tokens": 10, "latency_ms": 50}


class TestRunAnalysisJob:
    def _run(self, session_id: str, question: str, chunks: list[dict[str, Any]], monkeypatch) -> str:
        monkeypatch.setattr(da, "stream_chat", _fake_stream(chunks))
        _ensure_session(session_id)
        with db_session() as conn:
            job_id = create_job(conn, None, "discovery_analysis")
            sessions_store.append_message(conn, session_id, "user", question)
            sessions_store.append_message(conn, session_id, "assistant", question, job_id=job_id)
            conn.commit()
        asyncio.run(da.run_analysis_job(job_id, session_id, question))
        return job_id

    def test_tool_round_then_answer(self, monkeypatch):
        session_id = "sess_run_tool"
        _seed_search(session_id)
        chunks = [
            [  # 第一轮：模型发起工具调用（分片到达）
                {"type": "tool_delta", "index": 0, "id": "call_1", "name": "filter_papers",
                 "arguments": '{"ccf": ["A"], '},
                {"type": "tool_delta", "index": 0, "id": None, "name": None,
                 "arguments": '"scope": "all"}'},
                {"type": "finish", "reason": "tool_calls"},
                _usage(1000),
            ],
            [  # 第二轮：基于工具结果作答
                {"type": "delta", "text": "符合条件的有 1 篇："},
                {"type": "delta", "text": "[1]，另外 [3] 也可参考。"},
                {"type": "finish", "reason": "stop"},
                _usage(1100),
            ],
        ]
        job_id = self._run(session_id, "只看CCF A的", chunks, monkeypatch)
        with db_session() as conn:
            job = get_job(conn, job_id)
        assert job["status"] == "succeeded"
        result = json.loads(job["result_json"])
        assert result["answer"] == "符合条件的有 1 篇：[1]，另外 [3] 也可参考。"
        assert result["cited"] == [1, 3]
        # 筛选轮同样提取逐篇说明（主列表仍是提到的论文）；这句回答给 [3] 取到「也可参考」
        assert [(entry["n"], entry.get("note")) for entry in result["cited_papers"]] == [
            (1, None),
            (3, "也可参考"),
        ]
        assert result["filter"]["conditions"]["ccf"] == ["A"]
        assert result["filter"]["count"] == 1
        assert [c["n"] for c in result["filter"]["candidates"]] == [1]
        assert result["usage"]["requests"] == 2
        # transcript：user → assistant(tool_calls) → tool → assistant
        roles = [m["role"] for m in result["transcript"]]
        assert roles == ["user", "assistant", "tool", "assistant"]
        tool_payload = json.loads(result["transcript"][2]["content"])
        assert "abstracts" not in tool_payload  # 历史回放不带摘要
        assert tool_payload["count"] == 1
        # 事件：delta 只在作答轮推送（2 段），tool 事件带完整卡片数据
        events = job_events.drain_job_events(job_id, 0)
        assert len([e for e in events if e["type"] == "delta"]) == 2
        tool_events = [e for e in events if e["type"] == "tool"]
        assert len(tool_events) == 1 and tool_events[0]["data"]["count"] == 1
        assert [e["type"] for e in events if e["type"] == "status"] == ["status", "status"]

    def test_no_condition_tool_call_shows_no_card(self, monkeypatch):
        """空条件调用等于没筛选：不生成筛选卡片，模型收到 note 后照常作答。"""
        session_id = "sess_run_noop"
        _seed_search(session_id)
        chunks = [
            [
                {"type": "tool_delta", "index": 0, "id": "call_1", "name": "filter_papers",
                 "arguments": "{}"},
                {"type": "finish", "reason": "tool_calls"},
                _usage(1000),
            ],
            [
                {"type": "delta", "text": "与资源效率相关的是 [1]。"},
                {"type": "finish", "reason": "stop"},
                _usage(1100),
            ],
        ]
        job_id = self._run(session_id, "哪些讲资源效率", chunks, monkeypatch)
        with db_session() as conn:
            result = json.loads(get_job(conn, job_id)["result_json"])
        assert result["filter"] is None
        assert result["answer"] == "与资源效率相关的是 [1]。"
        assert result["cited"] == [1]
        assert result["tool_calls"] == [{"name": "filter_papers", "arguments": "{}"}]
        # 模型拿到 note，拿不到只给卡片用的完整条目；历史折叠也按语义轮处理
        tool_payload = json.loads(result["transcript"][2]["content"])
        assert tool_payload["note"] == da.NO_FILTER_NOTE
        assert "_other_candidates" not in tool_payload
        assert da._round_summary(result["transcript"]).endswith("（语义分析）")
        events = job_events.drain_job_events(job_id, 0)
        assert [e for e in events if e["type"] == "tool"] == []
        job_events.clear_job_events(job_id)

    def test_pure_semantic_no_filter(self, monkeypatch):
        session_id = "sess_run_semantic"
        _seed_search(session_id)
        chunks = [[
            {"type": "delta", "text": "这些论文大多围绕 [2]。"},
            {"type": "finish", "reason": "stop"},
            _usage(500),
        ]]
        job_id = self._run(session_id, "共同点是什么", chunks, monkeypatch)
        with db_session() as conn:
            result = json.loads(get_job(conn, job_id)["result_json"])
        assert result["filter"] is None
        assert result["tool_calls"] == []
        assert result["cited"] == [2]
        assert [m["role"] for m in result["transcript"]] == ["user", "assistant"]
        assert result["cited_papers"][0]["note"] is None  # 「围绕 [2]。」没有写到这一篇的说明

    def test_semantic_turn_stores_per_paper_notes(self, monkeypatch):
        """「提到的论文」每篇带上本轮回答对它的说明；只有标题的条目没有。"""
        session_id = "sess_run_notes"
        _seed_search(session_id)
        answer = (
            "- **[2] Beta Fuzzing Study**（FSE 2023，B）：用模糊测试找缺陷。\n"
            "- **[1] Alpha Agent Paper**（ICSE 2025，A）。\n"
            "- **[3] Gamma Agent Survey**（arXiv 2025）用智能体做文献综述。\n"
        )
        chunks = [[
            {"type": "delta", "text": answer},
            {"type": "finish", "reason": "stop"},
            _usage(500),
        ]]
        job_id = self._run(session_id, "每篇讲了什么", chunks, monkeypatch)
        with db_session() as conn:
            result = json.loads(get_job(conn, job_id)["result_json"])
        assert result["filter"] is None
        assert result["cited"] == [2, 1, 3]
        # 列表按池内编号排列（与检索结果一致），不是按回答里的引用顺序
        assert [(entry["n"], entry["note"]) for entry in result["cited_papers"]] == [
            (1, None),
            (2, "用模糊测试找缺陷"),
            (3, "用智能体做文献综述"),
        ]

    def test_filter_turn_stores_per_paper_notes(self, monkeypatch):
        """筛选轮的主列表也是「提到的论文」，命中的论文同样带回答里的说明。"""
        session_id = "sess_run_filter_notes"
        _seed_search(session_id)
        chunks = [
            [
                {"type": "tool_delta", "index": 0, "id": "call_1", "name": "filter_papers",
                 "arguments": '{"ccf": ["A"], "scope": "all"}'},
                {"type": "finish", "reason": "tool_calls"},
                _usage(1000),
            ],
            [
                {"type": "delta", "text": "- **[1] Alpha Agent Paper**（ICSE 2025，A）：用智能体做根因定位。"},
                {"type": "finish", "reason": "stop"},
                _usage(1100),
            ],
        ]
        job_id = self._run(session_id, "只看CCF A的", chunks, monkeypatch)
        with db_session() as conn:
            result = json.loads(get_job(conn, job_id)["result_json"])
        assert result["filter"] is not None
        assert result["filter"]["count"] == 1
        assert [(entry["n"], entry["note"]) for entry in result["cited_papers"]] == [
            (1, "用智能体做根因定位"),
        ]

    def test_invalid_tool_arguments_reported(self, monkeypatch):
        session_id = "sess_run_badjson"
        _seed_search(session_id)
        chunks = [
            [
                {"type": "tool_delta", "index": 0, "id": "call_1", "name": "filter_papers",
                 "arguments": '{"ccf": '},
                {"type": "finish", "reason": "tool_calls"},
                _usage(10),
            ],
            [
                {"type": "delta", "text": "参数有误，请重新描述。"},
                {"type": "finish", "reason": "stop"},
                _usage(20),
            ],
        ]
        job_id = self._run(session_id, "只看A类", chunks, monkeypatch)
        with db_session() as conn:
            result = json.loads(get_job(conn, job_id)["result_json"])
        tool_payload = json.loads(result["transcript"][2]["content"])
        assert "参数不是有效 JSON" in tool_payload["error"]
        assert result["answer"] == "参数有误，请重新描述。"

    def test_unknown_tool_name_reported(self, monkeypatch):
        session_id = "sess_run_unknowntool"
        _seed_search(session_id)
        chunks = [
            [
                {"type": "tool_delta", "index": 0, "id": "call_1", "name": "search_web",
                 "arguments": "{}"},
                {"type": "finish", "reason": "tool_calls"},
                _usage(10),
            ],
            [
                {"type": "delta", "text": "没有这个工具。"},
                {"type": "finish", "reason": "stop"},
                _usage(20),
            ],
        ]
        job_id = self._run(session_id, "帮我联网搜", chunks, monkeypatch)
        with db_session() as conn:
            result = json.loads(get_job(conn, job_id)["result_json"])
        tool_payload = json.loads(result["transcript"][2]["content"])
        assert "未知工具" in tool_payload["error"]

    def test_llm_error_fails_job(self, monkeypatch):
        session_id = "sess_run_error"
        _seed_search(session_id)

        async def boom(messages, **kwargs):
            raise da.LLMError("流式调用失败：TimeoutError")
            yield  # pragma: no cover

        monkeypatch.setattr(da, "stream_chat", boom)
        _ensure_session(session_id)
        with db_session() as conn:
            job_id = create_job(conn, None, "discovery_analysis")
            sessions_store.append_message(conn, session_id, "user", "问题")
            sessions_store.append_message(conn, session_id, "assistant", "问题", job_id=job_id)
            conn.commit()
        asyncio.run(da.run_analysis_job(job_id, session_id, "问题"))
        with db_session() as conn:
            job = get_job(conn, job_id)
        assert job["status"] == "failed"
        assert "分析失败" in job["message"]

    def test_no_search_fails_gracefully(self):
        with db_session() as conn:
            session_id = sessions_store.create_session(conn)["id"]
            job_id = create_job(conn, None, "discovery_analysis")
            conn.commit()
        asyncio.run(da.run_analysis_job(job_id, session_id, "问题"))
        with db_session() as conn:
            job = get_job(conn, job_id)
        assert job["status"] == "failed"
        assert "没有成功的检索" in job["message"]
