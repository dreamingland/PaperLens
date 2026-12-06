"""阶段 2c：Regime B agent 循环（设计 §8.4/§9/§11.3）。

Crawler 把用户需求拆成互斥子查询并发多路召回；首轮结果过少时 Follow-Up
补缺口；deep 模式对 Top 结果做引用扩展。所有函数只降级不报错——LLM/网络
失败返回 None/[]，调用方回退单查询流程（行为与未开启时一致）。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

import httpx

from app.config import CRAWLER_PROVIDER
from app.llm.client import LLMError, parse_json_loose, sync_chat
from app.db import db_session
from app.services import citations
from app.services.llm_log import log_llm_response
from app.services.openalex import budget_exhausted, http_reason, openalex_request

_MAX_SUBQUERIES = 5
_MAX_QUERY_CHARS = 80
_URL_RE = re.compile(r"https?://", re.IGNORECASE)
_KEYWORD_SAFE_RE = re.compile(r"[^A-Za-z0-9一-鿿 +&/'-]+")
_EXPAND_TOP = 5  # §9: 引用扩展 Top-5
_BUDGET_BREAK_AFTER = 3  # OpenAlex 当日预算 429 连续次数，达到即熔断本任务扩展


@dataclass
class SubQuery:
    """一条互斥子查询：text 进检索词、keywords 进 SearchContext.keywords。"""

    text: str
    keywords: list[str]
    research_goal: str = ""
    prefer_survey: bool = False


def _log_llm(response: Any, purpose: str, job_id: str | None) -> None:
    with db_session() as conn:
        log_llm_response(conn, response, purpose=purpose, job_id=job_id)
        conn.commit()


def _clean_keywords(raw: Any) -> list[str]:
    keywords: list[str] = []
    for value in raw or []:
        text = _KEYWORD_SAFE_RE.sub(" ", str(value or "")).strip()
        text = re.sub(r"\s+", " ", text)
        if text and len(text) <= 60 and text.casefold() not in {
            item.casefold() for item in keywords
        }:
            keywords.append(text)
    return keywords[:6]


def _parse_subqueries(payload: Any) -> list[SubQuery]:
    """校验（§11.3）：≤5 条、禁 URL、去重；不合法条目直接丢弃。"""
    queries = payload.get("queries") if isinstance(payload, dict) else None
    if not isinstance(queries, list):
        return []
    subs: list[SubQuery] = []
    seen: set[str] = set()
    for item in queries:  # 校验后再封顶：非法条目不占 5 个名额
        if len(subs) >= _MAX_SUBQUERIES:
            break
        if not isinstance(item, dict):
            continue
        text = re.sub(r"\s+", " ", str(item.get("text") or "")).strip()
        if not text or len(text) > _MAX_QUERY_CHARS or _URL_RE.search(text):
            continue
        key = text.casefold()
        if key in seen:
            continue
        seen.add(key)
        goal = str(item.get("research_goal") or "").strip()[:60]
        keywords = _clean_keywords(item.get("keywords")) or [text]
        prefer_survey = bool(
            re.search(r"survey|综述|review", goal, re.IGNORECASE)
        )
        if prefer_survey and not any(
            "survey" in keyword.casefold() for keyword in keywords
        ):
            keywords.append("survey")
        subs.append(
            SubQuery(
                text=text,
                keywords=keywords,
                research_goal=goal,
                prefer_survey=prefer_survey,
            )
        )
    return subs


def _agent_chat(prompt: str, *, max_tokens: int, purpose: str, job_id: str | None) -> Any:
    response = sync_chat(
        [{"role": "user", "content": prompt}],
        temperature=0.2,
        max_tokens=max_tokens,
        provider=CRAWLER_PROVIDER,
    )
    _log_llm(response, purpose=purpose, job_id=job_id)
    return parse_json_loose(response.content)


def crawler_subqueries(
    query: str, plan: dict[str, Any], *, job_id: str | None = None
) -> list[SubQuery] | None:
    """把需求拆成互斥子查询（§11.3：3-5 条、每条附 research_goal、宽主题优先
    survey；不合法则丢弃并重生成一次）。失败/全部不合法 → None（回退单查询）。"""

    def _prompt() -> str:
        keywords = "、".join(plan.get("keywords") or []) or "（无）"
        constraints = "；".join(plan.get("constraints") or []) or "（无）"
        topic = plan.get("topic") or "（无）"
        return f"""你是学术文献检索规划助手。用户的检索需求：{query}
解析结果：主题：{topic}；关键词：{keywords}；硬性条件：{constraints}

请把这个需求拆成 3-5 条互斥的英文检索查询，覆盖需求的不同侧面：
- text：检索词组（≤80 字符，不含 URL）
- research_goal：这条查询要覆盖什么侧面（≤60 字）
- keywords：3-6 个检索词
- 宽泛主题优先考虑 survey/综述；查询之间不重叠、不互相包含

只输出一个 JSON 对象：
{{"queries": [{{"text": "...", "research_goal": "...", "keywords": ["..."]}}]}}"""

    for attempt in range(2):  # 不合法丢弃并重生成一次
        try:
            payload = _agent_chat(
                _prompt(), max_tokens=900, purpose="discovery_crawler", job_id=job_id
            )
        except LLMError:
            return None
        subs = _parse_subqueries(payload)
        if subs:
            return subs
    return None


def followup_subquery(
    query: str,
    plan: dict[str, Any],
    found_titles: list[str],
    *,
    job_id: str | None = None,
) -> SubQuery | None:
    """追问（§9：仅首轮过少时 1 次）——只补缺口，不给已覆盖的侧面。"""
    titles = [str(title or "").strip() for title in found_titles][:25]
    if not titles:
        return None
    topic = plan.get("topic") or "（无）"
    bullet = "\n".join(f"- {shorten(title, 100)}" for title in titles)
    prompt = f"""用户的文献需求：{query}
主题：{topic}
已找到的文献标题：
{bullet}

这些文献已覆盖上述侧面。请再给 1 条新的英文检索查询，只补尚未覆盖的缺口
（不同方法、不同应用场景、相邻领域），不与已有标题的主题重复。
- text：检索词组（≤80 字符，不含 URL）
- research_goal：这条查询补什么缺口（≤60 字）
- keywords：3-6 个检索词

只输出一个 JSON 对象：
{{"queries": [{{"text": "...", "research_goal": "...", "keywords": ["..."]}}]}}"""
    try:
        payload = _agent_chat(
            prompt, max_tokens=400, purpose="discovery_followup", job_id=job_id
        )
    except LLMError:
        return None
    subs = _parse_subqueries(payload)
    return subs[0] if subs else None


def shorten(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def expand_references(
    client: httpx.Client,
    top_candidates: list[dict[str, Any]],
    warnings: list[str],
    *,
    limit: int = _EXPAND_TOP,
) -> list[dict[str, Any]]:
    """引用扩展（§9，仅 deep）：对 Top 候选（有 DOI）各取一次 OpenAlex
    referenced_works，复用 ``citations.fetch_openalex_references`` 拉参考文献。
    无 DOI 的候选跳过；失败只写 warning（带 HTTP 状态与简短原因），不抛出。
    OpenAlex 当日预算耗尽（429 Insufficient budget）连续 ``_BUDGET_BREAK_AFTER``
    次即熔断：剩余候选整体跳过，只补一条预算警告。"""
    out: list[dict[str, Any]] = []
    seen_titles: set[str] = set()
    consecutive_budget = 0
    for candidate in top_candidates:
        if len(out) >= limit * 4:  # 单篇引用数差异大，够用即停
            break
        doi = str(candidate.get("doi") or "").strip()
        if not doi:
            continue
        try:
            payload = openalex_request(
                client,
                "/works",
                {"filter": f"doi:{doi}", "select": "id,referenced_works,title"},
            )
            results = payload.get("results") or []
            if not results:
                continue
            referenced = results[0].get("referenced_works") or []
            refs = citations.fetch_openalex_references(
                client,
                referenced,
                {"title": candidate.get("title") or "", "doi": doi},
                warnings,
            )
        except (httpx.HTTPError, ValueError) as exc:
            if budget_exhausted(exc):
                consecutive_budget += 1
                if consecutive_budget >= _BUDGET_BREAK_AFTER:
                    warnings.append(
                        "OpenAlex 当日预算耗尽（HTTP 429），跳过其余候选的引用扩展"
                    )
                    break
            else:
                consecutive_budget = 0
            warnings.append(
                f"引用扩展失败（{http_reason(exc)}），已跳过该篇的参考文献"
            )
            continue
        for ref in refs:
            title_key = re.sub(r"\s+", " ", str(ref.get("title") or "")).casefold()
            if not title_key or title_key in seen_titles:
                continue
            seen_titles.add(title_key)
            ref["source"] = "expanded"
            ref["sources"] = ["expanded"]
            out.append(ref)
    return out
