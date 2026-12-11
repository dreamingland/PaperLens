"""会话内结果分析（docs/DESIGN_DISCOVERY.md §论文搜索-结果分析）。

追问轮不重新检索：把最近一次成功检索的召回池拼成「结果块」，主模型先理解
问题——涉及明确条件的筛选经 filter_papers 工具由代码在池内精确执行，语义
问题直接基于结果块回答；「重新检索」类触发词在 /turn 路由层处理，不进本
模块。

缓存关键（2026-12-09 实测）：工具定义与系统提示是常量，改一个词前缀缓存命
中率从 99% 掉到 0%；结果块在同一次检索内逐字节不变，因此编号、措辞都必须
是确定性的——同样的池、同样的问题，拼出的每个字节都一样。
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from app.db import db_session
from app.llm.client import LLMError, LLMResponse, stream_chat
from app.services import venues as venue_registry
from app.services.job_events import push_job_event
from app.services.jobs import update_job
from app.services.llm_log import log_llm_response
from app.services.openalex import to_int as _to_int

TOOL_NAME = "filter_papers"
MAX_TOOL_ROUNDS = 3  # 每条追问最多 3 次工具调用
ANALYSIS_MAX_TOKENS = 2000
ANALYSIS_TEMPERATURE = 0.2

# 结果块预算：约 16k tokens。英文摘要约 4 字符/token，中文约 1.5，混合取 40k
# 字符作上界；超出先缩短摘要（600→300 字符），再降级为索引行。
BLOCK_HEAD = "以下是本次检索得到的论文列表（资料）：\n\n"
BLOCK_CHAR_BUDGET = 40000
BLOCK_ABSTRACT_CHARS = 600
BLOCK_ABSTRACT_CHARS_SHORT = 300

# 对话历史：最近几轮全量保留，超出后把最早的几轮折叠成一行摘要（问句、筛选
# 条件、命中数量）。折叠会破坏前缀缓存，仅超预算时才发生。预算按缓存命中价
# 设定：回放历史几乎免费，多留历史能少折叠、缓存更稳，也拉长多轮记忆。
HISTORY_CHAR_BUDGET = 16000  # ≈8k tokens

POOL_ABSTRACT_CHARS = 600  # 工具结果里附带的摘要长度（最多 20 篇池外命中）

SYSTEM_PROMPT = (
    "你是文献分析助手。只依据给出的论文列表回答，引用论文时写 [编号]。\n"
    "凡是涉及明确条件（CCF 等级、年份、会议/期刊、作者、引用数、来源、是否有 PDF、标题/摘要关键词）"
    "的筛选或列举，必须调用 filter_papers 工具，由工具精确筛选，不要自己从列表里挑选；"
    "筛选后基于工具返回的结果作答。"
    "『有哪些相关论文』『涉及哪些技术』这类没有明确条件的语义分析，"
    "直接依据论文列表回答并引用编号，不要调用工具；其它问题也直接回答。\n"
    "筛选条件只对当轮生效、不会自动延续到下一轮：只有当用户在当前问题里明确提出条件时"
    "才调用工具，不要沿用上一轮的条件；用户说「其中」「这些」想在上一轮范围内继续时，"
    "用 scope=current 表示范围并只写本轮新增的条件。\n"
    "筛选后先概括命中数量和要点，再挑最有代表性的几篇逐一引用并各写一句说明，"
    "不必把命中的论文全部罗列。"
)

# 以下工具定义逐字节固定（含措辞）——探针实测 7/7 口语化条件都调用正确，
# 不要"顺手优化"文案。
FILTER_DESCRIPTION = (
    "按精确条件从检索结果中筛选论文。凡是用户提出 CCF 等级、年份、会议/期刊、作者、"
    "引用数、来源、是否有 PDF 等明确条件的筛选或列举请求，都必须调用本工具，"
    "不要自己从列表里挑选。"
)
FILTER_PARAMETERS: dict[str, Any] = {
    "type": "object",
    "properties": {
        "ccf": {"type": "array", "items": {"type": "string", "enum": ["A", "B", "C", "其它"]},
                "description": "CCF 等级"},
        "year_from": {"type": "integer", "description": "起始年份（含）"},
        "year_to": {"type": "integer", "description": "结束年份（含）"},
        "venue": {"type": "array", "items": {"type": "string"}, "description": "会议或期刊名称/简称"},
        "author": {"type": "string", "description": "作者姓名（部分匹配）"},
        "citations_min": {"type": "integer", "description": "最低引用数"},
        "sources": {"type": "array", "items": {"type": "string"}, "description": "来源，如 arxiv、dblp、openalex"},
        "has_pdf": {"type": "boolean", "description": "是否有 PDF"},
        "keywords": {"type": "array", "items": {"type": "string"},
                     "description": "标题或摘要关键词，任一命中即匹配；无摘要的条目仅按标题"},
        "scope": {"type": "string", "enum": ["current", "all"],
                  "description": "current=上一轮讨论的那批论文；all=本次检索得到的全部论文。"
                                 "用户说「其中」「这些」时用 current"},
        "sort": {"type": "string", "enum": ["relevance", "year", "citations"], "description": "排序方式"},
        "top": {"type": "integer", "description": "只取前 N 篇"},
    },
}
TOOLS: list[dict[str, Any]] = [{"type": "function", "function": {
    "name": TOOL_NAME, "description": FILTER_DESCRIPTION, "parameters": FILTER_PARAMETERS}}]

# 重新检索触发词与否定排除（方案 §3）：只有非否定的出现才路由到检索。
# 否定词按「紧挨在触发词前面」做 endswith 匹配，长短形式都要有——
# 「不需要重新检索」的否定短语是三字，只列「不需」会漏。
RESEARCH_KEYWORDS = ("重新检索", "重新搜索", "重新查找", "再搜一次")
RESEARCH_NEGATIONS = ("不需要", "不想要", "不要", "不用", "不需", "无需", "别", "毋")

_CITE_RE = re.compile(r"\[(\d{1,3})\]")


# ---------------------------------------------------------------------------
# 结果块与编号
# ---------------------------------------------------------------------------

def _venue_label(entry: dict[str, Any]) -> str:
    # 展示用会议全称（venue_name），缺失时退回短标签 venue。
    return str(entry.get("venue_name") or entry.get("venue") or "未知")


def _entry_line(entry: dict[str, Any], abstract_chars: int) -> str:
    abstract = (entry.get("abstract") or "").strip()
    abstract = abstract[:abstract_chars] if abstract else "（摘要不可用，仅根据标题判断）"
    citations = entry.get("citation_count")
    return (
        f"[{entry['n']}] 标题：{entry.get('title') or '（无标题）'}\n"
        f"会议/期刊：{_venue_label(entry)} | 年份：{entry.get('year') or '未知'} | "
        f"CCF：{entry.get('ccf_rank') or '其它'} | "
        f"引用：{'未知' if citations is None else citations}\n"
        f"摘要：{abstract}"
    )


def _index_line(entry: dict[str, Any]) -> str:
    return (
        f"[{entry['n']}] {entry.get('title') or '（无标题）'}"
        f"（{_venue_label(entry)}，{entry.get('year') or '未知'}，"
        f"CCF {entry.get('ccf_rank') or '其它'}）"
    )


def build_results_block(entries: list[dict[str, Any]], displayed_count: int) -> str:
    """展示集给全量条目（编号 = 界面行号），其余给一行索引；超出预算先缩短
    摘要再降级，同样确定性——同一次检索内结果块逐字节不变才能命中缓存。"""
    best = ""
    for abstract_chars in (BLOCK_ABSTRACT_CHARS, BLOCK_ABSTRACT_CHARS_SHORT):
        lines: list[str] = []
        used = 0
        truncated = False
        for entry in entries:
            is_displayed = entry["n"] <= displayed_count
            line = _entry_line(entry, abstract_chars) if is_displayed else _index_line(entry)
            if is_displayed and used + len(line) > BLOCK_CHAR_BUDGET:
                line = _index_line(entry)  # 预算内的最后一篇降级为索引
            if used + len(line) > BLOCK_CHAR_BUDGET:
                lines.append(f"（其余 {len(entries) - len(lines)} 篇超出篇幅未列出）")
                truncated = True
                break
            lines.append(line)
            used += len(line) + 2
        best = BLOCK_HEAD + "\n\n".join(lines)
        if not truncated:
            return best
    return best


# ---------------------------------------------------------------------------
# filter_papers 工具
# ---------------------------------------------------------------------------

def _norm_ccf(value: Any) -> str | None:
    text = str(value or "").strip().replace("其他", "其它").upper()
    if text in {"A", "B", "C"}:
        return text
    if text == "其它":
        return "其它"
    return None


def _entry_ccf(entry: dict[str, Any]) -> str:
    rank = _norm_ccf(entry.get("ccf_rank"))
    return rank or "其它"


def _entry_year(entry: dict[str, Any]) -> int | None:
    return _to_int(entry.get("year"))


def _entry_citations(entry: dict[str, Any]) -> int | None:
    return _to_int(entry.get("citation_count"))


def _desc_or_last(value: int | None) -> int:
    """降序键：数值越大越靠前，缺失（None）垫底。"""
    return -(value if value is not None else -1)


def _sort_entries(entries: list[dict[str, Any]], sort: str | None) -> list[dict[str, Any]]:
    if sort == "year":
        return sorted(entries, key=lambda e: _desc_or_last(_entry_year(e)))
    if sort == "citations":
        return sorted(entries, key=lambda e: _desc_or_last(_entry_citations(e)))
    if sort == "relevance":
        score = lambda e: e["score"] if isinstance(e.get("score"), (int, float)) else None  # noqa: E731
        return sorted(entries, key=lambda e: _desc_or_last(score(e)))
    return list(entries)


def _resolve_scope(
    args: dict[str, Any], entries: list[dict[str, Any]], current_ns: list[int]
) -> list[dict[str, Any]]:
    scope = args.get("scope")
    if scope == "current":
        wanted = set(current_ns)
        return [entry for entry in entries if entry["n"] in wanted]
    return list(entries)


def _match_venues(
    args: dict[str, Any], scope_entries: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], list[str]]:
    """venue 参数经会议注册表解析；解析不了再用子串兜底，两者都不中记为未知。"""
    wanted = args.get("venue") or []
    if isinstance(wanted, str):
        wanted = [wanted]
    unknown: list[str] = []
    hit_ns: set[int] = set()
    for raw in wanted:
        name = str(raw).strip()
        if not name:
            continue
        matched: set[int] = set()
        venue = venue_registry.lookup_alias(name)
        if venue is not None:
            for entry in scope_entries:
                if venue_registry.matches(venue, _venue_label(entry)) or venue_registry.matches(
                    venue, str(entry.get("venue") or "")
                ):
                    matched.add(entry["n"])
        if not matched:  # 注册表没认出或没命中 → 子串兜底
            needle = name.casefold()
            for entry in scope_entries:
                text = f"{entry.get('venue') or ''} {_venue_label(entry)}".casefold()
                if needle and needle in text:
                    matched.add(entry["n"])
        if matched:
            hit_ns |= matched
        else:
            unknown.append(name)
    filtered = [entry for entry in scope_entries if entry["n"] in hit_ns]
    return filtered, unknown


def _venues_present(entries: list[dict[str, Any]]) -> list[str]:
    labels: list[str] = []
    for entry in entries:
        label = _venue_label(entry)
        if label != "未知" and label not in labels:
            labels.append(label)
    return sorted(labels)[:40]


# 条件字段（scope/sort/top 之外）：整份都是空值时，说明模型只是照默认值把参数
# 填满，并没有要筛选——has_pdf 的 false 只有这时才不当作「没有 PDF」。
CONDITION_KEYS = ("ccf", "year_from", "year_to", "venue", "author",
                  "citations_min", "sources", "has_pdf", "keywords")

# 「不限制来源」的占位词：模型想说「不限来源」时可能写出 all/全部，它们不是真实来源值。
_SOURCE_ANY = {"all", "any", "*", "全部", "所有", "不限", "任意", "全部来源", "所有来源"}

# 空条件调用回给模型的提示（见 _is_noop）。
NO_FILTER_NOTE = (
    "本次调用没有形成有效筛选（要么没有给出真实筛选条件，要么条件没有筛掉任何论文），"
    "未做筛选，也不显示筛选卡片。请直接依据论文列表回答用户的问题，不要再调用工具；"
    "只有用户明确要求按年份或引用数排序列举时，才再次调用并设置 sort（year 或 citations）。"
)


def _clean_conditions(args: dict[str, Any]) -> dict[str, Any]:
    """回显给前端/摘要的条件：只保留已知键与非空值；0 一律视为未指定。"""
    conditions: dict[str, Any] = {}
    ccf = args.get("ccf")
    if isinstance(ccf, str):
        ccf = [ccf]
    ranks = [rank for rank in (_norm_ccf(item) for item in (ccf or [])) if rank]
    if ranks:
        conditions["ccf"] = ranks
    for key in ("year_from", "year_to", "citations_min", "top"):
        value = _to_int(args.get(key))
        if value:  # 年份 0、被引 ≥ 0、前 0 篇都不是真实条件
            conditions[key] = value
    for key in ("venue", "sources"):
        value = args.get(key)
        if isinstance(value, str):
            value = [value]
        cleaned = [str(item).strip() for item in (value or []) if str(item).strip()]
        if key == "sources":
            cleaned = [item for item in cleaned if item.casefold() not in _SOURCE_ANY]
        if cleaned:
            conditions[key] = cleaned
    keywords = args.get("keywords")
    if isinstance(keywords, str):
        keywords = [keywords]
    cleaned_keywords: list[str] = []
    seen_keywords: set[str] = set()
    for item in keywords or []:
        word = str(item).strip()
        folded = word.casefold()
        if word and folded not in seen_keywords:
            seen_keywords.add(folded)
            cleaned_keywords.append(word)
    if cleaned_keywords:
        conditions["keywords"] = cleaned_keywords
    author = str(args.get("author") or "").strip()
    if author:
        conditions["author"] = author
    filled_defaults = all(key in args and not args.get(key) for key in CONDITION_KEYS)
    has_pdf = args.get("has_pdf")
    if isinstance(has_pdf, bool) and not filled_defaults:
        conditions["has_pdf"] = has_pdf
    sort = args.get("sort")
    if sort in {"relevance", "year", "citations"}:
        conditions["sort"] = sort
    return conditions


def _is_noop(
    conditions: dict[str, Any],
    matched: list[dict[str, Any]],
    scope_entries: list[dict[str, Any]],
) -> bool:
    """这次调用改变不了列表 = 等于没筛选：要么没给出任何选择条件（只有 top /
    sort=relevance，只是想列举），要么没有筛掉任何论文；按年份/被引数的排序列举不算。"""
    if conditions.get("sort") in {"year", "citations"}:
        return False
    if not (set(conditions) - {"top", "sort"}):
        return True  # 只有 top / sort=relevance：没有任何选择条件，只是想列举
    return {entry["n"] for entry in matched} == {entry["n"] for entry in scope_entries}


def _apply_conditions(
    matched: list[dict[str, Any]], conditions: dict[str, Any]
) -> tuple[list[dict[str, Any]], list[str]]:
    """按条件链筛选（ccf/年份/会议/作者/引用/来源/PDF），再排序截断。"""
    unknown_venue: list[str] = []
    ranks = set(conditions.get("ccf") or [])
    if ranks:
        matched = [entry for entry in matched if _entry_ccf(entry) in ranks]
    if "year_from" in conditions:
        matched = [
            entry for entry in matched
            if _entry_year(entry) is not None and _entry_year(entry) >= conditions["year_from"]
        ]
    if "year_to" in conditions:
        matched = [
            entry for entry in matched
            if _entry_year(entry) is not None and _entry_year(entry) <= conditions["year_to"]
        ]
    if "venue" in conditions:
        matched, unknown_venue = _match_venues({"venue": conditions["venue"]}, matched)
    if "author" in conditions:
        needle = conditions["author"].casefold()
        matched = [
            entry for entry in matched
            if needle in " ".join(entry.get("authors") or []).casefold()
        ]
    if "keywords" in conditions:
        # 任一关键词命中标题或摘要即匹配（OR）；大小写不敏感子串，
        # 无摘要的条目自然只参与标题匹配。
        needles = [word.casefold() for word in conditions["keywords"]]
        matched = [
            entry for entry in matched
            if any(
                needle in f"{entry.get('title') or ''} {entry.get('abstract') or ''}".casefold()
                for needle in needles
            )
        ]
    if "citations_min" in conditions:
        matched = [
            entry for entry in matched
            if _entry_citations(entry) is not None
            and _entry_citations(entry) >= conditions["citations_min"]
        ]
    if "sources" in conditions:
        wanted = {item.casefold() for item in conditions["sources"]}
        matched = [
            entry for entry in matched
            if wanted & {str(item).casefold() for item in (entry.get("sources") or [])}
        ]
    if "has_pdf" in conditions:
        matched = [entry for entry in matched if bool(entry.get("pdf_url")) == conditions["has_pdf"]]
    matched = _sort_entries(matched, conditions.get("sort"))
    top = conditions.get("top")
    if top:
        matched = matched[:top]
    return matched, unknown_venue


def execute_filter(
    args: dict[str, Any],
    entries: list[dict[str, Any]],
    displayed_count: int,
    current_ns: list[int],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """本地精确筛选。返回 (给模型的工具结果, 按结果顺序的命中条目)。

    payload 另带互补范围（当前↔全部）的计数供模型在空结果时自我修正；
    互补范围的完整条目放在 `_other_candidates`（只给卡片，不给模型）。
    """
    conditions = _clean_conditions(args)
    scope_entries = _resolve_scope(args, entries, current_ns)
    matched, unknown_venue = _apply_conditions(list(scope_entries), conditions)

    executed_scope = "current" if args.get("scope") == "current" else "all"
    other_scope = "all" if executed_scope == "current" else "current"
    if other_scope == "all":
        other_entries = entries
    else:
        other_entries = _resolve_scope({"scope": "current"}, entries, current_ns)
    other_matched, _ = _apply_conditions(list(other_entries), conditions)

    payload: dict[str, Any] = {
        "count": len(matched),
        "matched": [entry["n"] for entry in matched],
        "papers": [
            {"n": entry["n"], "title": (entry.get("title") or "")[:80],
             "year": entry.get("year"), "ccf": _entry_ccf(entry)}
            for entry in matched[:60]
        ],
        "scope": "current" if args.get("scope") == "current" else "all",
        "conditions": conditions,
        # 模型只要数量与编号（空结果时改口用）；条目列表走 _other_candidates。
        "other": {
            "scope": other_scope,
            "count": len(other_matched),
            "matched": [entry["n"] for entry in other_matched],
        },
        "_other_candidates": [dict(entry) for entry in other_matched[:100]],
    }
    if _is_noop(conditions, matched, scope_entries):
        # 没筛掉任何论文：不出卡片（调用方看 note），只提示模型直接作答。
        payload["note"] = NO_FILTER_NOTE
    # 池外命中（不在结果块全量条目里）附带摘要，最多 20 篇。
    abstracts = {
        str(entry["n"]): (entry.get("abstract") or "")[:POOL_ABSTRACT_CHARS]
        for entry in matched
        if entry["n"] > displayed_count and (entry.get("abstract") or "").strip()
    }
    if abstracts:
        payload["abstracts"] = dict(list(abstracts.items())[:20])
    if unknown_venue:
        payload["unknown_venue"] = unknown_venue
        payload["venues_present"] = _venues_present(scope_entries)
    return payload, matched


def _strip_abstracts(payload: dict[str, Any]) -> dict[str, Any]:
    # 历史回放不带摘要（当前轮模型已读过并作答；留摘要会把历史预算撑爆）。
    return {key: value for key, value in payload.items() if key != "abstracts"}


# ---------------------------------------------------------------------------
# 引用解析
# ---------------------------------------------------------------------------

def parse_citations(answer: str, valid_ns: set[int]) -> list[int]:
    cited: list[int] = []
    for match in _CITE_RE.finditer(answer):
        number = int(match.group(1))
        if number in valid_ns and number not in cited:
            cited.append(number)
    return cited


# ---------------------------------------------------------------------------
# 逐篇说明
# 语义轮的回答里，模型写到每篇被引论文的那句话。卡片把它显示在论文行上（取不到
# 的行退回检索理由），所以只取确定属于这一篇的：纯标题、罗列里的篇名都不算。
# 纯本地解析，不花 token，也不动提示词（见文件头：措辞逐字节固定）。
# ---------------------------------------------------------------------------

NOTE_CHARS = 200  # 与检索理由的上限一致

_NOTE_ITEM = re.compile(r"^\s*(?:[-*•·]|\d+[.、)])\s+(.*\S)\s*$")
_NOTE_LEAD = re.compile(r"^\**\[(\d{1,3})\]\**\s*")
_NOTE_FOLD = str.maketrans(
    {
        "‐": "-", "‑": "-", "‒": "-", "–": "-", "—": "-", "−": "-",
        "‘": "'", "’": "'", "“": '"', "”": '"',
    }
)
_NOTE_META = re.compile(r"^[（(][^（）()\n]{1,80}[）)]\s*")
_NOTE_SEP = re.compile(r"^[\s\-—–:：,，、;；.。）)]+")
_NOTE_PAREN = re.compile(r"^[（(]([^（）()\n]+)[）)]\s*[。.．]?$")
# 模型常把标题改写或截短，和已知标题对不上：带年份的「（会议 年份）」之后才是说明。
# 说明有时用破折号或冒号引出，有时直接接在后面
_NOTE_TITLE_TAIL = re.compile(
    r"^[^，,。！？；;\[\n]{0,120}?[（(][^（）()\n]*?(?:19|20)\d{2}[^（）()\n]*[）)]\s*"
    r"(?:——|—|：|:|，|,)?\s*(?P<desc>[^\s，,。；;：:—].*)$"
)
# 标题没截断干净：剩下的还是标题，元信息在后面
_NOTE_TITLE_REST = re.compile(
    r"^[^，。！？；;\[\n]{0,150}?[（(][^（）()\n]*?(?:19|20)\d{2}[^（）()\n]*[）)]\s*[。.．]?\s*$"
)
# 「短名（元信息）：说明」。标签里不能有句读，否则说明里的冒号会被当成标签结尾
_NOTE_LABEL = re.compile(
    r"^(?P<label>[^，,。！？；;\[\n]{0,100}?)\s*"
    r"(?:[（(][^（）()\n]{2,60}[）)])?\s*"
    r"(?:——|—|：|:)\s*"
    r"(?P<desc>\S.*)$"
)
_NOTE_TITLE_ONLY = re.compile(r"^[^，。！？;；]*[（(][^（）()\n]{1,60}[）)]\s*[。.．]?\s*$")
# 引用后面紧跟括号里的一句评语（后面可能还接着半句）
_NOTE_REMARK = re.compile(r"^[（(]([^（）()\n]+)[）)](?P<sep>等?[、，,；;]?)\s*(?P<rest>\S.*)$")
_NOTE_LISTING_OPEN = re.compile(r"[（(]\s*(?:如|例如|比如|包括)\s*")
_NOTE_SHARED = re.compile(
    r"^[^，,：:——（()\n]{0,60}(?:（[^（）()\n]*[）)])?\s*等?(?:论文|工作)?[，,：:——]\s*(\S.*)$"
)
_NOTE_SENTENCE_END = re.compile(r"[。！？!?]")
# 共用说明的主语（「均将…」「它们通常…」）放到单篇那一行上时去掉
_NOTE_LEAD_ETC = re.compile(r"^等[，,、；;：:]\s*")
_NOTE_LEAD_GROUP = re.compile(
    r"^(?:它们|但它们|但这些|这些论文|这些工作|这些方法|两者|均(?=[将把以是为采用使利基面涉需聚通]))"
)
_NOTE_TAIL_NOISE = re.compile(
    r"(?:[）)\]\s，,、；;：:]+(?:此外|另外|以及|还有|和|及|与|例如|比如))?[\s，,、；;：:]+$"
)
# 罗列：相邻两个引用之间只有篇名和分隔符；数量词开头的只是在计数
_NOTE_EDGE = " \t、，,和及与以及或而"
_NOTE_GAP_PUNCT = re.compile(r"[，,。；;！？!?：:]")
_NOTE_COUNT = re.compile(r"^[一二两三四五六七八九十百\d]+篇")
# 共用说明里只是在统计或挑出其中几篇（「集中在 TSC、TOSEM 等顶刊顶会，…」「其中…」）
_NOTE_STATS = re.compile(r"^(?:集中|分布[在于上方面:：，,]|涵盖|覆盖|来自|出自|横跨|跨度|其中)")
_NOTE_CONJ = re.compile(r"^(?:和|与|及|以及|或|而|但|且)")
_NOTE_RELATION = re.compile(r"^(?:与|和)[^，,。]{1,30}?(?:无关|无直接关联|相关|有关|不相干)")
_NOTE_CATEGORY = re.compile(r"^(?:是|属于)[^，,。；;]{0,24}$")
# 多篇共处的列表项里，最后一篇后面是「篇名，说明」
_NOTE_LEAD_COMMA = re.compile(r"^[^，,。！？；;\[\n]{1,60}[，,]\s*(\S.*)$")
# 散文里不带括号的罗列：「如 [34][40]…[84] 等，说明」
_NOTE_RUN = re.compile(r"(?:如|例如|比如|包括|涵盖)[：:\s]*(?P<others>(?:\[\d{1,3}\]\s*)*)$")
_NOTE_RUN_MORE = re.compile(r"^\s*\[\d{1,3}\]")
_NOTE_RUN_TAIL = re.compile(r"^\s*(?:\[\d{1,3}\]\s*)*等?[，,：:—]\s*(\S.*)$")
# 篇名在引用前面的罗列：「如 Quisquis [20]、CoinShuffle [26]、下一篇的标题 [73] 等」
_NOTE_BEFORE_LABEL = re.compile(
    r"(?:[^，,。；;（）()\[\]]{1,80}\s\[\d{1,3}\]\s*[、，,]\s*)+[^，,。；;（）()\[\]]{0,80}\s*$"
)
# 引用后面是下一篇的篇名（「、Graph VAE [23]」；括号收掉以后接着罗列的也算：「）、多流编码器 [57]」）
_NOTE_AFTER_LABEL = re.compile(r"^[\s）)]*[、，,]\s*[^，,。；;（）()\[\]]{1,80}\s\[\d{1,3}\]")
# 引用后面到下一个引用（或句末）之间只有罗列的收尾：空白、括号、「等方法」
_NOTE_AFTER_EMPTY = re.compile(r"^[\s）)]*(?:等(?:方法|工作|论文|人|研究|技术|模型|工具)?)?[\s）)]*$")
# 小标题在前的列表项（「**类别**：如 Zerocash [25]、… [24] 等，说明」）：最后一篇后面没有篇名
_NOTE_SHARED_BARE = re.compile(r"^\s*等?(?:论文|工作)?[，,：:—]\s*(\S.*)$")
# 说明写在引用前面的列表项：「反事实推理 CRFD [3]」「**Trace 为主**：TraceHG 双视图 [2]」
# 「自编码器（TraceDAE [54]、深度贝叶斯 [48]）」——分组名在冒号或括号前面
# （「**极端学习机（ELM）**：说明」的括号属于分组名，所以先认冒号）
_NOTE_BEFORE_COLON = re.compile(r"^(?P<group>[^：:,，。；;\[\]]{2,40}?)\s*[：:]\s*(?P<label>\S.*)$")
_NOTE_BEFORE_PAREN = re.compile(r"^(?P<group>[^：:（）()\[\]]{2,40}?)\s*[（(]\s*(?P<label>[^（）()]*)$")
_NOTE_BEFORE_LEAD = re.compile(r"^(?:[\s、，,；;：:）)]+|(?:以及|还有|和|与|及|或|而|但)[、，,：:\s]+)+")
_NOTE_BEFORE_EXAMPLE = re.compile(r"^(?:如|例如|比如|包括|涵盖)[：:\s]")
# 只是年份、等级的标签不是说明
_NOTE_TAG = re.compile(r"^(?:19|20)\d{2}\s*年?(?:以来|之后|以前|以后)?$|^CCF[\s-]*[ABC]\s*类?(?:论文|会议|期刊)?$")
# 单独一行的加粗小标题（「**1. 多模态融合类**（结合 metrics、logs、traces）」）
_NOTE_HEADING = re.compile(r"^\*\*(?P<head>[^*\[\]\n]{2,40}?)\*\*\s*(?:[（(][^（）()\[\]\n]{0,80}[）)])?\s*$")
_NOTE_HEAD_NUM = re.compile(r"^(?:\d{1,2}[.、)]|[一二三四五六七八九十]+[、.）)])\s*")


def _note_clean(text: str | None) -> str | None:
    """说明收尾：去掉残余的 Markdown、共用主语和句末标点；太短的不要。"""
    if not text:
        return None
    text = re.sub(r"\s+", " ", text.replace("**", "").replace("`", "")).strip()
    text = _NOTE_LEAD_ETC.sub("", _NOTE_SEP.sub("", _NOTE_TAIL_NOISE.sub("", text)))
    text = _NOTE_LEAD_GROUP.sub("", text).strip("。．.；;，,、")
    text = re.sub(r"^[（(](.+)[）)]$", r"\1", text)  # 外层括号去掉
    # 三个汉字可以是一句说明（「图卷积」「无监督」）；更短的，或者三个字符的英文简称不要
    return text[:NOTE_CHARS] if len(text) >= 4 or (len(text) == 3 and not text.isascii()) else None


def _note_title_prefix(text: str, title: str | None, ratio: float) -> int:
    """text 开头与已知标题的公共前缀长度；占比不到 ratio（不像标题）返回 0。

    text 已是单空白文本：各式破折号和引号按字符归一，得到的长度可以直接回切原文。
    """
    if not title:
        return 0
    head = _NOTE_SENTENCE_END.split(text.translate(_NOTE_FOLD))[0]
    known = re.sub(r"\s+", " ", title.translate(_NOTE_FOLD)).strip()
    size = 0
    while (
        size < min(len(head), len(known))
        and head[size].casefold() == known[size].casefold()
    ):
        size += 1
    return size if size >= max(8, ratio * len(known)) else 0


def _ascii_word(ch: str) -> bool:
    return ch.isascii() and ch.isalnum()


def _title_subtitle(title: str | None) -> str | None:
    """已知标题「CMMD: Cross-Metric …」里冒号后面的部分；没有冒号返回 None。"""
    if not title or ":" not in title:
        return None
    return title.rsplit(":", 1)[-1].strip() or None


def _note_cut_title(rest: str, size: int) -> str:
    """标题和已知标题只对到一半（模型缩写了标题，如 …Through CFMM）：把没断开的那个词一并去掉。"""
    if 0 < size < len(rest) and _ascii_word(rest[size - 1]) and _ascii_word(rest[size]):
        while size < len(rest) and _ascii_word(rest[size]):
            size += 1
    return rest[size:]


def _note_after_title(rest: str) -> tuple[str | None, str]:
    rest = _NOTE_META.sub("", rest, count=1)
    rest = _NOTE_SEP.sub("", rest, count=1)
    if _NOTE_TITLE_REST.match(rest):
        return None, "title"
    return (rest or None), "title"


def _note_after_subtitle(desc: str, title: str | None) -> tuple[str | None, str]:
    """标签后面先展开了标题（「CMMD（SIGKDD 2022）：Cross-Metric …，直接针对…」）：说明在后面。"""
    size = _note_title_prefix(desc, _title_subtitle(title), 0.6)
    return _note_after_title(_note_cut_title(desc, size)) if size else (desc, "title")


def _strip_note_label(rest: str, title: str | None) -> tuple[str | None, str]:
    """去掉引用之后的标签，返回 (说明, 标签类型)；只有标题没有说明时说明为 None。

    类型 bare = 引用后面直接就是正文，没有标签（可能是说明，也可能是罗列里下一篇的篇名）；
    remark = 引用后面紧跟括号里的一句评语。
    """
    rest = re.sub(r"\s+", " ", rest.replace("**", "").replace("`", "")).strip()
    inner = _NOTE_PAREN.match(rest)
    if inner:  # 整个是一句括号评语
        return inner.group(1), "remark"
    size = _note_title_prefix(rest, title, 0.6)  # 完整标题
    if size:
        return _note_after_title(_note_cut_title(rest, size))
    titled = _NOTE_TITLE_TAIL.match(rest)
    if titled:
        return _note_after_subtitle(titled.group("desc"), title)
    named = _NOTE_LABEL.match(rest)
    if named:
        desc = named.group("desc")
        if _NOTE_TITLE_ONLY.match(desc):
            return None, "title"
        return _note_after_subtitle(desc, title)
    size = _note_title_prefix(rest, title, 0.35)  # 被截短的标题，后面没有分隔符
    if size:
        return _note_after_title(_note_cut_title(rest, size))
    short, _, subtitle = (title or "").partition(":")
    if subtitle and rest[: len(short) + 1].casefold() == (short + " ").casefold():
        rest = rest[len(short) + 1:].lstrip()  # 正文以简称开头（「CMMD 是最纯粹…」）
    remark = _NOTE_REMARK.match(rest)
    if remark:
        desc = remark.group(1)
        if remark.group("rest"):
            desc += remark.group("sep").replace("等", "") or "，"
            desc += remark.group("rest")
        return desc, "remark"
    return (None, "title") if _NOTE_TITLE_ONLY.match(rest) else (rest or None, "bare")


def _note_blocks(answer: str) -> list[tuple[bool, str]]:
    """(是否列表项, 内容)；空行和表格行不作来源。`#` 标题行留着，只用来隔开小标题的语境。"""
    out: list[tuple[bool, str]] = []
    for line in answer.splitlines():
        line = line.strip()
        if not line or line.startswith("|"):
            continue
        item = _NOTE_ITEM.match(line)
        out.append((bool(item), item.group(1) if item else line))
    return out


def _note_heading(block: str) -> str | None:
    """单独一行的加粗小标题去掉序号（「**1. 多模态融合类**」→ 多模态融合类）；不是小标题返回 None。"""
    named = _NOTE_HEADING.match(block)
    if not named:
        return None
    head = _NOTE_HEAD_NUM.sub("", named.group("head")).strip()
    return head if len(head) >= 2 else None


def _note_is_label(gap: str) -> bool:
    """相邻两个引用之间的文字只是篇名或分隔符，不是前一篇的说明。"""
    text = re.sub(r"[（(][^（）()]*[）)]", "", gap.replace("**", ""))
    text = text.strip(_NOTE_EDGE)
    return len(text) <= 40 and not _NOTE_GAP_PUNCT.search(text)


def _note_is_next_title(gap: str, next_title: str | None) -> bool:
    """引用后面的文字是下一个引用那篇的标题（「如 CoinShuffle [26]、下一篇标题 [73]」）。"""
    return bool(_note_title_prefix(gap.strip(_NOTE_EDGE), next_title, 0.35))


def _note_shared(tail: str) -> str | None:
    """罗列之后的共用说明。不像在说明这批论文的不要：接着罗列、含别的引用、只是归类或统计。"""
    if _CITE_RE.search(tail):
        return None
    text = _note_clean(tail)
    if not text or len(text) < 6:
        return None
    if _NOTE_CONJ.match(text) and not _NOTE_RELATION.match(text):
        return None  # 「）和 2025 年（如 …」是在接着罗列；「与 DeFi 无直接关联」才是说明
    if _NOTE_STATS.match(text):
        return None
    if _NOTE_CATEGORY.match(text) and re.search(r"类|占比|数量|最多|最少|年份|CCF", text):
        return None  # 只是按等级、年份归类（「属于「隐私 + 拍卖」的交叉点」要留）
    return text


def _note_group(sentence: str, needle: str) -> tuple[bool, str | None]:
    """引用所在的括号组：(是否在括号组里, 组后这批论文共用的说明)。

    括号里只有引用、篇名或年份（「（如 [3][4] 等）」「（[1][14][23][47]）」）时，括号后的
    说明属于整组；括号里另有文字（「（DeFiMix [1]、FC-GUARD [31]）」），或组后的说明
    不可用时，说明为 None。
    """
    at = sentence.index(needle)
    opened = max(sentence.rfind("（", 0, at), sentence.rfind("(", 0, at))
    if opened < 0 or "）" in sentence[opened:at] or ")" in sentence[opened:at]:
        return False, None  # 引用不在括号里
    closings = [i for i in (sentence.find("）", at), sentence.find(")", at)) if i >= 0]
    if not closings:
        return False, None
    closed = min(closings)
    content = _CITE_RE.sub("", sentence[opened + 1:closed])
    content = re.sub(r"[\s、，,；;]|等|如|例如|比如|包括", "", content)
    named = content and not _NOTE_LISTING_OPEN.match(sentence[opened:])
    return True, None if named or len(content) > 40 else _note_shared(sentence[closed + 1:])


def _note_name_only(label: str, title: str | None) -> bool:
    """引用前面的标签只是篇名或简称（「MAAD [38]」「Graph VAE [23]」），本身不是说明。"""
    size = _note_title_prefix(label, title, 0.35)
    if size:
        # 前面是篇名、后面还跟着别的字（「MixChain 采用图注意力」）就是说明，不是 name-only
        return not label[size:].strip(_NOTE_EDGE + "（）()，,、；;。．.：:")
    if not label.isascii():
        return False
    return len(label.split()) < 5  # 中文回答里的英文短语多半是篇名或方法名；整句英文才是说明


def _note_before_label(before: str, title: str | None, heading: str | None) -> str | None:
    """列表项里说明写在引用前面的那一篇（「反事实推理 CRFD [3]」「**Trace 为主**：TraceHG 双视图 [2]」）。

    标签只是篇名或简称时（「MAAD [38]」）本身不是说明：拿所在的小标题或分组名当说明
    （「分布式/去中心化类：MAAD」；分组名在冒号或括号前面：「**无监督**：DALAD [10]」
    「Transformer（TADL [44]」）。两样都没有、或者名字长到像整条标题的不要；
    「如 X [n]、Y [m] 等」这种举例的罗列也不要。
    """
    text = before.replace("**", "").strip()
    if not text or text[-1] in _NOTE_EDGE + "（）()":
        return None  # 引用前面是分隔符或括号：没有标签
    cites = list(_CITE_RE.finditer(text))
    tail = text[cites[-1].end():] if cites else text
    label = tail
    for mark in ("；", ";"):  # 前一篇的说明到分号为止
        label = label.rsplit(mark, 1)[-1]
    named = _NOTE_BEFORE_COLON.match(label) or _NOTE_BEFORE_PAREN.match(label)
    if named:
        group, label = named.group("group"), named.group("label")
    elif cites:
        # 不是条目的第一篇：条目开头的小标题或括号外的分组名
        # （「**无监督**：TraceHG [2]、DALAD [10]」「自编码器（TraceDAE [54]、深度贝叶斯 [48]）」）
        lead = _NOTE_BEFORE_COLON.match(text[: cites[0].start()]) or _NOTE_BEFORE_PAREN.match(
            text[: cites[0].start()]
        )
        if lead and label == tail and _NOTE_BEFORE_EXAMPLE.match(lead.group("label").strip()):
            return None  # 「**匿名与混币**：如 Quisquis [1]、CoinShuffle [2] 等」整条是举例的罗列
        group = lead.group("group") if lead else None
    else:
        group = None
    if _NOTE_BEFORE_EXAMPLE.match(label.strip()):
        return None
    label = re.sub(r"\s*等(?:人)?$", "", _NOTE_BEFORE_LEAD.sub("", label)).strip()
    if "、" in label:  # 「Flocky（…）、Intention-Conditioned … [79]」：前面那个名字没带引用
        head, _, tail = label.rpartition("、")
        if (head.rstrip().endswith(("）", ")")) or re.fullmatch(r"[A-Za-z0-9\s\-+.()]+", head.strip())
                or _note_title_prefix(tail.strip(), title, 0.35)):
            label = tail
    if len(label) < 3 or (len(label) < 4 and label.isascii()) or _NOTE_TAG.match(label):
        return None  # 三个汉字可以是一句说明（「图卷积」），英文简称至少四个字符
    if _note_name_only(label, title):
        context = _note_clean(group) or _note_clean(heading)
        if not context or len(label) > 24:
            return None
        return f"{context}：{label}"[:NOTE_CHARS]
    return _note_clean(label)


def _paper_note(answer: str, n: int, titles: dict[int, str | None]) -> str | None:
    """回答正文里写到第 n 篇的说明；没有单独说明（只有标题、只在罗列里出现）返回 None。

    titles 是全部被引论文的已知标题，用来认出「如 CoinShuffle [26]、下一篇的标题 [73]」
    这样篇名在引用前面的罗列。按优先级取第一个有结果的：
      1 以该引用开头的列表项（多处出现取最长的一条）
      2 多篇共处的列表项：各篇之间只有篇名或分隔符时，尾部的说明整组共用
      3 散文（含「（如 [3][4] 等）说明」的括号罗列）：取到下一个引用或句末；
        引用后面是分隔符、下一篇的篇名或数量词（「两篇，其余…」）的罗列不算
      4 列表项里说明在引用前面的（「反事实推理 CRFD [3]」）：散文里的篇名罗列不算
    """
    needle = f"[{n}]"
    title = titles.get(n)
    blocks = _note_blocks(answer)
    found: list[str] = []
    for is_item, block in blocks:
        lead = _NOTE_LEAD.match(block) if is_item else None
        if not lead or int(lead.group(1)) != n:
            continue
        rest = block[lead.end():]
        got, kind = _strip_note_label(rest, title)
        shared = _CITE_RE.search(rest) is not None  # 同一条里还有别的引用
        if got and shared:  # 本篇的说明到下一个引用为止
            got = _CITE_RE.split(got)[0]
        if kind == "bare" and shared:  # 裸篇名不是说明，交给规则 2
            continue
        text = _note_clean(got)
        if text:
            found.append(text)
    if found:
        return max(found, key=len)
    for is_item, block in blocks:
        if not is_item or needle not in block:
            continue
        cites = list(_CITE_RE.finditer(block))
        if len(cites) < 2:
            continue
        grouped = all(_note_is_label(block[a.end():b.start()]) for a, b in zip(cites, cites[1:]))
        # 以引用开头的条目，最后一篇的篇名在尾部（「[38] MAAD：说明」）；小标题在前的没有
        starts_cite = block.replace("**", "").startswith("[")
        tail = (_NOTE_SHARED if starts_cite else _NOTE_SHARED_BARE).match(
            block[cites[-1].end():].replace("**", "")
        )
        if grouped and tail:
            shared = _note_shared(tail.group(1))
            if shared:
                return shared
    # 最近的小标题行（「**1. 多模态融合类**」）：只是简称的条目拿它当说明；别的内容行把它隔断
    heading: str | None = None
    for is_item, block in blocks:
        if not is_item:
            heading = None if block.startswith("#") else _note_heading(block)
            if block.startswith("#"):
                continue
        if needle not in block:
            continue
        # 多篇共处的列表项里，不是开头那一篇的正文是「篇名，说明」
        in_group = is_item and len(_CITE_RE.findall(block)) >= 2 and not block.replace("**", "").startswith(needle)
        for sentence in _NOTE_SENTENCE_END.split(block.replace("**", "")):
            if needle not in sentence:
                continue
            uncut = sentence.split(needle, 1)[1]
            following = _CITE_RE.search(uncut)
            rest = uncut[:following.start()] if following else uncut
            got, kind = _strip_note_label(rest, title)
            if got and kind != "bare":
                return _note_clean(got)
            # 引用后面只是罗列的间隔：空的（括号、「等方法」），或者下一篇带着自己的说明
            # （「、Graph VAE [23]」「、Transformer（TADL [44]」）
            empty = bool(_NOTE_AFTER_EMPTY.match(rest))
            # 下一篇的说明在括号里（「、Transformer（TADL [44]」）：这一段里有没合上的括号
            paren_next = following is not None and rest.count("（") + rest.count("(") > rest.count("）") + rest.count(")")
            next_label = bool(_NOTE_AFTER_LABEL.match(uncut))
            grouped, shared = _note_group(sentence, needle)
            if grouped and (shared or not is_item or not (empty or paren_next or next_label)):
                return shared
            before = sentence[: sentence.index(needle)]
            run = _NOTE_RUN.search(before)
            if run and (run.group("others") or _NOTE_RUN_MORE.match(uncut)):
                tail = _NOTE_RUN_TAIL.match(uncut)  # 连续引用的尾巴整组共用
                return _note_shared(tail.group(1)) if tail else None
            if next_label or _NOTE_BEFORE_LABEL.search(before):  # 篇名在引用前面的罗列
                if next_label or re.fullmatch(r"\s*等?[。.．]?\s*", uncut):
                    if is_item:  # 列表项里说明也可能写在引用前面（「反事实推理 CRFD [3]」）
                        return _note_before_label(before, title, heading)
                    return None  # 后面是下一篇的篇名，或者罗列到「等。」就结束了
                tail = _NOTE_RUN_TAIL.match(uncut)
                if tail:
                    return _note_shared(tail.group(1))
            if following is not None and not paren_next and (
                _note_is_label(rest)
                or _note_is_next_title(rest, titles.get(int(following.group(1))))
            ):
                return None  # 罗列：引用后面是分隔符或下一篇的篇名
            if _NOTE_COUNT.match(rest.strip()):
                return None  # 「一篇，其余多为…」只是在计数
            split = _NOTE_LEAD_COMMA.match(rest.strip()) if in_group else None
            if split:
                return _note_shared(split.group(1))
            # 列表项里引用后面没有说明（括号收尾、「等方法」，或下一篇的说明在括号里）：
            # 说明可能在引用前面（「自编码器（TraceDAE [54]」「扩散模型 MSG-ImDiffusion [55]」）
            if is_item and (paren_next or (following is None and (not got or empty))):
                return _note_before_label(before, title, heading)
            return _note_clean(got)
    return None


def paper_note(answer: str, n: int, title: str | None) -> str | None:
    """回答正文里写到第 n 篇的说明；没有单独说明（只有标题、只在罗列里出现）返回 None。"""
    return _paper_note(answer, n, {n: title})


def paper_notes(answer: str, cited_papers: list[dict[str, Any]]) -> dict[int, str]:
    """每篇被引论文的说明（编号 → 说明）；正文里没有单独说明的不在返回里。"""
    titles = {int(entry["n"]): entry.get("title") for entry in cited_papers}
    notes: dict[int, str] = {}
    for n in titles:
        note = _paper_note(answer, n, titles)
        if note:
            notes[n] = note
    return notes


# ---------------------------------------------------------------------------
# 会话状态：召回池 / 「上一轮讨论的那批」/ 历史
# ---------------------------------------------------------------------------

def latest_search(conn: sqlite3.Connection, session_id: str) -> dict[str, Any] | None:
    row = conn.execute(
        """
        SELECT m.rowid AS rowid, j.id AS job_id, j.result_json
        FROM discovery_messages m
        JOIN jobs j ON j.id = m.job_id
        WHERE m.session_id = ? AND j.kind = 'discovery_search' AND j.status = 'succeeded'
        ORDER BY m.rowid DESC
        LIMIT 1
        """,
        (session_id,),
    ).fetchone()
    if row is None:
        return None
    return {
        "rowid": row["rowid"],
        "job_id": row["job_id"],
        "result": json.loads(row["result_json"]) if row["result_json"] else {},
    }


def load_pool(
    conn: sqlite3.Connection, base_job_id: str, base_result: dict[str, Any] | None
) -> dict[str, Any]:
    """召回池；旧会话没有池时退化为只在已展示论文里分析（全部按展示条目编
    号，超出预算的由结果块降级为索引行）。"""
    row = conn.execute(
        "SELECT displayed_count, pool_json FROM discovery_pools WHERE job_id = ?",
        (base_job_id,),
    ).fetchone()
    if row is not None:
        try:
            pool = json.loads(row["pool_json"])
            if isinstance(pool, dict) and isinstance(pool.get("entries"), list):
                return {"displayed_count": int(row["displayed_count"] or 0), "entries": pool["entries"]}
        except ValueError:
            pass
    candidates = (base_result or {}).get("candidates") or []
    entries = [{**candidate, "n": index} for index, candidate in enumerate(candidates, 1)]
    return {"displayed_count": len(entries), "entries": entries}


def _analysis_results_after(
    conn: sqlite3.Connection, session_id: str, base_rowid: int
) -> list[dict[str, Any]]:
    rows = conn.execute(
        """
        SELECT j.result_json
        FROM discovery_messages m
        JOIN jobs j ON j.id = m.job_id
        WHERE m.session_id = ? AND m.rowid > ? AND j.kind = 'discovery_analysis'
          AND j.status = 'succeeded'
        ORDER BY m.rowid
        """,
        (session_id, base_rowid),
    ).fetchall()
    results: list[dict[str, Any]] = []
    for row in rows:
        try:
            result = json.loads(row["result_json"] or "{}")
        except ValueError:
            continue
        if isinstance(result, dict):
            results.append(result)
    return results


def compute_current_ns(
    conn: sqlite3.Connection, session_id: str, base_rowid: int, displayed_count: int
) -> list[int]:
    """「上一轮讨论的那批」：本轮之前最近一次筛选的结果 → 最近一次回答引用
    的论文 → 最近一次检索的展示集；空结果不更新它。"""
    for result in reversed(_analysis_results_after(conn, session_id, base_rowid)):
        info = result.get("filter")
        if isinstance(info, dict) and info.get("count") and info.get("matched"):
            ns = [int(n) for n in info["matched"]]
            if ns:
                return ns
        cited = result.get("cited")
        if cited:
            ns = [int(n) for n in cited]
            if ns:
                return ns
    return list(range(1, displayed_count + 1))


def _round_summary(transcript: list[dict[str, Any]]) -> str:
    question = ""
    conditions: dict[str, Any] = {}
    count: int | None = None
    for message in transcript:
        if message.get("role") == "user" and not question:
            question = str(message.get("content") or "")
        if message.get("role") == "tool":
            try:
                payload = json.loads(str(message.get("content") or "{}"))
            except ValueError:
                continue
            if isinstance(payload, dict):
                if payload.get("note"):
                    continue  # 空条件调用等于没筛选，按语义轮折叠
                conditions = payload.get("conditions") or conditions
                count = _to_int(payload.get("count")) if payload.get("count") is not None else count
    question = question[:50] or "（无问句）"
    if count is not None:
        return (
            f"用户问「{question}」；筛选 {json.dumps(conditions, ensure_ascii=False)}，"
            f"命中 {count} 篇"
        )
    return f"用户问「{question}」（语义分析）"


def build_history(
    conn: sqlite3.Connection, session_id: str, base_rowid: int
) -> list[dict[str, Any]]:
    """重新检索之后上下文重新开始：只回放本次检索之后的分析轮（transcript
    逐字节来自 result_json，跨轮确定）。超出预算折叠最早的几轮。"""
    rounds: list[list[dict[str, Any]]] = []
    for result in _analysis_results_after(conn, session_id, base_rowid):
        transcript = result.get("transcript")
        if isinstance(transcript, list) and transcript:
            rounds.append([message for message in transcript if isinstance(message, dict)])

    def size(round_: list[dict[str, Any]]) -> int:
        return len(json.dumps(round_, ensure_ascii=False))

    kept = list(rounds)
    folded: list[str] = []
    total = sum(size(round_) for round_ in kept)
    while kept and total > HISTORY_CHAR_BUDGET:
        total -= size(kept[0])
        folded.append(_round_summary(kept.pop(0)))
    messages: list[dict[str, Any]] = []
    if folded:
        messages.append(
            {"role": "user",
             "content": "（更早的对话已折叠为摘要）\n" + "\n".join(f"- {item}" for item in folded)}
        )
    for round_ in kept:
        messages.extend(round_)
    return messages


# ---------------------------------------------------------------------------
# 重新检索触发词（/turn 路由用；与模型无关的纯文本规则）
# ---------------------------------------------------------------------------

def extract_research_query(text: str) -> str | None:
    """命中「重新检索」类词（且无否定）时返回新查询，可能为空串表示按上次
    查询重跑；未命中返回 None。"""
    for keyword in RESEARCH_KEYWORDS:
        index = text.find(keyword)
        if index < 0:
            continue
        prefix = text[max(0, index - 3) : index]
        if any(prefix.endswith(negation) for negation in RESEARCH_NEGATIONS):
            continue  # 「不需要重新检索」→ 不是触发，继续看其它词
        rest = text[index + len(keyword) :].strip(" \t\r\n：:，,。；;、")
        if rest:
            return rest
        without = (text[:index] + text[index + len(keyword) :]).strip(" \t\r\n：:，,。；;、")
        if without:
            return without
        return ""  # 整句只有触发词 → 按上一次的查询重跑
    return None


# ---------------------------------------------------------------------------
# 任务执行
# ---------------------------------------------------------------------------

def _update(job_id: str, **kwargs: Any) -> None:
    with db_session() as conn:
        update_job(conn, job_id, **kwargs)


def _log_usage(job_id: str, usage: dict[str, Any], content: str) -> None:
    with db_session() as conn:
        log_llm_response(
            conn,
            LLMResponse(
                content=content,
                provider=str(usage.get("provider") or ""),
                model=str(usage.get("model") or ""),
                prompt_tokens=int(usage.get("prompt_tokens") or 0),
                completion_tokens=int(usage.get("completion_tokens") or 0),
                latency_ms=int(usage.get("latency_ms") or 0),
                prompt_cache_hit_tokens=int(usage.get("prompt_cache_hit_tokens") or 0),
                prompt_cache_miss_tokens=int(usage.get("prompt_cache_miss_tokens") or 0),
            ),
            purpose="discovery_analysis",
            job_id=job_id,
        )
        conn.commit()


async def _stream_once(
    job_id: str, messages: list[dict[str, Any]], *, tool_choice: str
) -> tuple[str, list[dict[str, Any]], dict[str, Any]]:
    """流式一轮：文字增量实时推送；工具调用片段按 index 累积。"""
    text_parts: list[str] = []
    fragments: dict[int, dict[str, Any]] = {}
    usage: dict[str, Any] = {}
    async for event in stream_chat(
        messages, max_tokens=ANALYSIS_MAX_TOKENS, temperature=ANALYSIS_TEMPERATURE,
        tools=TOOLS, tool_choice=tool_choice,
    ):
        event_type = event.get("type")
        if event_type == "delta":
            text_parts.append(event["text"])
            push_job_event(job_id, "delta", {"text": event["text"]})
        elif event_type == "tool_delta":
            index = int(event.get("index") or 0)
            fragment = fragments.setdefault(index, {"id": None, "name": None, "arguments": ""})
            if event.get("id"):
                fragment["id"] = event["id"]
            if event.get("name"):
                fragment["name"] = event["name"]
            fragment["arguments"] += event.get("arguments") or ""
        elif event_type == "usage":
            usage = event
    calls = [
        {
            "id": fragment["id"] or f"call_{position}",
            "name": fragment["name"] or TOOL_NAME,
            "arguments": fragment["arguments"],
        }
        for position, fragment in sorted(fragments.items())
    ]
    return "".join(text_parts), calls, usage


def _assistant_tool_message(text: str, calls: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        "role": "assistant",
        "content": text,
        "tool_calls": [
            {
                "id": call["id"],
                "type": "function",
                "function": {"name": call["name"], "arguments": call["arguments"]},
            }
            for call in calls
        ],
    }


async def run_analysis_job(job_id: str, session_id: str, question: str) -> None:
    try:
        await _run_analysis(job_id, session_id, question)
    except LLMError as exc:
        _update(
            job_id, status="failed", progress=100, message=f"分析失败：{exc}",
            error=f"LLMError: {exc}", finished=True,
        )
    except Exception as exc:  # last-resort guard
        _update(
            job_id, status="failed", progress=100, message="分析失败",
            error=f"{type(exc).__name__}: {exc}", finished=True,
        )


async def _run_analysis(job_id: str, session_id: str, question: str) -> None:
    with db_session() as conn:
        base = latest_search(conn, session_id)
        if base is None:
            update_job(
                conn, job_id, status="failed", progress=100,
                message="该会话还没有成功的检索结果", finished=True,
            )
            conn.commit()
            return
        pool = load_pool(conn, base["job_id"], base.get("result"))
        current_ns = compute_current_ns(conn, session_id, base["rowid"], pool["displayed_count"])
        history = build_history(conn, session_id, base["rowid"])
        conn.commit()

    entries = pool["entries"]
    valid_ns = {entry["n"] for entry in entries if isinstance(entry.get("n"), int)}
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": build_results_block(entries, pool["displayed_count"])},
        *history,
        {"role": "user", "content": question},
    ]
    push_job_event(job_id, "status", {"message": "理解问题…"})
    _update(job_id, status="running", stage="analyzing", progress=10, message="理解问题…", started=True)

    transcript: list[dict[str, Any]] = [{"role": "user", "content": question}]
    tool_calls_log: list[dict[str, Any]] = []
    filter_info: dict[str, Any] | None = None
    answer = ""
    usage_total = {"prompt_tokens": 0, "completion_tokens": 0, "requests": 0}

    for round_index in range(MAX_TOOL_ROUNDS + 1):
        forced_final = round_index >= MAX_TOOL_ROUNDS
        text, calls, usage = await _stream_once(
            job_id, messages, tool_choice="none" if forced_final else "auto"
        )
        if usage:
            usage_total["prompt_tokens"] += int(usage.get("prompt_tokens") or 0)
            usage_total["completion_tokens"] += int(usage.get("completion_tokens") or 0)
            usage_total["requests"] += 1
            _log_usage(job_id, usage, text)

        if not calls or forced_final:
            # 没有工具调用，或工具轮已用尽（tool_choice=none 收尾）：正文即回答。
            answer = text.strip()
            transcript.append({"role": "assistant", "content": answer})
            break

        # 工具调用轮：本地毫秒级执行，先推卡片再回给模型继续。
        assistant_message = _assistant_tool_message(text, calls)
        transcript.append(assistant_message)
        tool_messages: list[dict[str, Any]] = []
        for call in calls:
            tool_calls_log.append({"name": call["name"], "arguments": call["arguments"]})
            if call["name"] != TOOL_NAME:
                payload = {"error": f"未知工具 {call['name']}"}
            else:
                try:
                    args = json.loads(call["arguments"] or "{}")
                except ValueError:
                    args = None
                if not isinstance(args, dict):
                    payload = {"error": "工具参数不是有效 JSON"}
                else:
                    payload, matched_entries = execute_filter(
                        args, entries, pool["displayed_count"], current_ns
                    )
                    if payload.get("note"):
                        # 等于没筛选：不出卡片；只给卡片用的条目也不进历史。
                        payload.pop("_other_candidates", None)
                    else:
                        filter_info = {
                            "conditions": payload.get("conditions") or {},
                            "scope": payload.get("scope") or "all",
                            "count": payload.get("count") or 0,
                            "matched": payload.get("matched") or [],
                            "candidates": [dict(entry) for entry in matched_entries],
                            "other": {
                                **(payload.get("other") or {}),
                                "candidates": payload.pop("_other_candidates", []),
                            },
                            "base_job_id": base["job_id"],
                        }
                        push_job_event(job_id, "tool", dict(filter_info))
                        _update(
                            job_id, status="running", stage="filtering", progress=60,
                            message=f"按条件筛选：命中 {filter_info['count']} 篇",
                        )
            tool_messages.append(
                {"role": "tool", "tool_call_id": call["id"],
                 "content": json.dumps(_strip_abstracts(payload), ensure_ascii=False)}
            )
        transcript.extend(tool_messages)
        messages.extend([assistant_message, *tool_messages])
        push_job_event(job_id, "status", {"message": "作答中…"})
        _update(job_id, status="running", stage="analyzing", progress=80, message="作答中…")

    cited = parse_citations(answer, valid_ns)
    cited_papers = [
        dict(entry) for entry in entries
        if entry.get("n") in cited
    ]
    # 「提到的论文」是每轮都显示的主列表，行上带本轮回答对该篇的说明（没有则
    # 界面退回检索理由）；筛选轮命中的其余论文没被点名，也退回检索理由。
    notes = paper_notes(answer, cited_papers)
    for entry in cited_papers:
        entry["note"] = notes.get(entry["n"])
    result = {
        "answer": answer,
        "cited": cited,
        "cited_papers": cited_papers,
        "filter": filter_info,
        "tool_calls": tool_calls_log,
        "usage": usage_total,
        "pool_job_id": base["job_id"],
        "transcript": transcript,
    }
    _update(
        job_id, status="succeeded", stage="done", progress=100, message="分析完成",
        result=result, finished=True,
    )
