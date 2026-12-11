"""文献主题标签：导入后异步打标 + 导读内嵌标签的共用规范。

两级标签（docs/DESIGN_DISCOVERY.md §标签）：
- 导入后：只用标题+摘要，轻量槽位（subquery）单篇调用；同一检索 job 导入的
  论文共享固定前缀（规则 + 会话上下文），命中 DeepSeek 前缀缓存。
- 导读完成：导读提示词要求模型在正文最后输出 <标签>…</标签>，生成后覆盖
  本模块写入的初始标签（精度升级）。

标签规范：2–5 个、每个 2–6 个字；解析失败回落到会议领域标签（venue.field）。
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
from typing import Any

from app.db import db_session
from app.llm.client import LLMError, sync_chat
from app.seed.common import now_iso
from app.services.ccf import OTHER_FIELD, field_meta
from app.services.jobs import create_job, update_job
from app.services.llm_log import log_llm_response

TAG_PROVIDER = "subquery"
TAG_JOB_KIND = "paper_tagging"
TAG_PURPOSE = "paper_tagging"

TAG_MIN = 2
TAG_MAX = 5
TAG_CHARS_MIN = 2
TAG_CHARS_MAX = 6
TAG_ABSTRACT_CHARS = 600
TAG_CONTEXT_KEYWORDS = 6

# 固定前缀：**字节冻结**——同一检索 job 导入的多篇论文共享这段前缀，才能
# 命中 DeepSeek 前缀缓存（与 discovery 的 TOOLS 同理，不要"顺手优化"措辞）。
TAG_SYSTEM_PROMPT = (
    "你是文献打标助手。阅读论文标题与摘要（以及可选的检索上下文），给出 2–5 个中文主题标签。\n"
    "要求：\n"
    "1. 每个标签 2–6 个字（汉字或字母数字），是研究主题、任务或应用场景，"
    "例如「异常检测」「云监控」「RAN 性能预测」；\n"
    "2. 不要输出会议/期刊名、年份、作者、方法全称或整句；不要臆造论文未涉及的主题；\n"
    "3. 标签之间用 | 分隔，只输出一行：<标签>标签1|标签2|标签3</标签>。\n"
    "示例：\n"
    "<标签>异常检测|云监控|自适应阈值</标签>\n"
    "<标签>区块链|支付通道|隐私保护</标签>\n"
)

TAG_BLOCK_RE = re.compile(r"<标签>\s*(.*?)\s*</标签>", re.DOTALL)
_SPLIT_RE = re.compile(r"[|｜、,，;；/]+")
_STRIP_CHARS = " \t\r\n\"'“”‘’《》〈〉<>[]()（）:："


def clean_tag(raw: str) -> str | None:
    """单个标签归一化：去包裹符号、校验长度、过滤年份片段。"""
    text = raw.strip(_STRIP_CHARS)
    if not (TAG_CHARS_MIN <= len(text) <= TAG_CHARS_MAX):
        return None
    if re.search(r"\d{4}", text):  # 混入年份的不当标签
        return None
    return text


def parse_tags(text: str | None) -> list[str]:
    """从模型输出解析标签：优先 <标签>…</标签> 块，否则取最后一行。

    容错分隔符（|、，/ …），去重、保持顺序、最多 TAG_MAX 个。回退行必须
    含分隔符才当作标签列表——否则模型的一句散文（「抱歉，我无法生成标签」）
    会被误猜成标签。
    """
    raw = text or ""
    match = TAG_BLOCK_RE.search(raw)
    if match is not None:
        payload = match.group(1)
    else:
        lines = [line for line in raw.splitlines() if line.strip()]
        payload = lines[-1] if lines else ""
        if payload and not _SPLIT_RE.search(payload):
            payload = ""
    tags: list[str] = []
    for part in _SPLIT_RE.split(payload):
        tag = clean_tag(part)
        if tag and tag not in tags:
            tags.append(tag)
        if len(tags) >= TAG_MAX:
            break
    return tags


def valid_tags(tags: list[str]) -> bool:
    """是否符合 2–5 个的规范（少于 2 个视为解析失败，走兜底）。"""
    return TAG_MIN <= len(tags) <= TAG_MAX


def build_session_context(
    query: str | None, plan_keywords: list[str] | None
) -> str | None:
    """同一次检索 job 内逐字节稳定的上下文块（缓存前缀的一部分）。

    只放稳定内容（查询意图 + 计划关键词），绝不掺时间戳/进度等易变字段。
    """
    parts: list[str] = []
    cleaned_query = (query or "").strip()[:200]
    if cleaned_query:
        parts.append(f"用户检索意图：{cleaned_query}")
    keywords = [
        str(keyword).strip()
        for keyword in (plan_keywords or [])
        if str(keyword).strip()
    ][:TAG_CONTEXT_KEYWORDS]
    if keywords:
        parts.append("主题关键词：" + "、".join(keywords))
    return "\n".join(parts) or None


def plan_keywords_from_job(conn: sqlite3.Connection, job_id: str | None) -> list[str]:
    """从检索 job 的 result_json 里取 plan.keywords（老任务缺字段时返回空）。"""
    if not job_id:
        return []
    row = conn.execute(
        "SELECT result_json FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()
    if row is None or not row["result_json"]:
        return []
    try:
        result = json.loads(row["result_json"])
    except (TypeError, ValueError):
        return []
    plan = result.get("plan") if isinstance(result, dict) else None
    if not isinstance(plan, dict):
        return []
    raw = plan.get("keywords")
    if not isinstance(raw, list):
        return []
    return [str(item).strip() for item in raw if str(item).strip()][
        :TAG_CONTEXT_KEYWORDS
    ]


def build_tag_messages(
    context: str | None, title: str, abstract: str | None
) -> list[dict[str, str]]:
    abstract_text = (
        (abstract or "").strip()[:TAG_ABSTRACT_CHARS]
        or "（摘要不可用，仅根据标题判断）"
    )
    paper_block = f"标题：{title}\n摘要：{abstract_text}"
    user = f"{context}\n\n{paper_block}" if context else paper_block
    return [
        {"role": "system", "content": TAG_SYSTEM_PROMPT},
        {"role": "user", "content": user + "\n\n请输出标签。"},
    ]


def _venue_field_tag(conn: sqlite3.Connection, paper_id: str) -> list[str]:
    """解析失败兜底：会议注册表的领域标签（如「人工智能」），其它不兜。"""
    row = conn.execute(
        "SELECT v.field FROM papers p JOIN venues v ON v.id = p.venue_id "
        "WHERE p.id = ?",
        (paper_id,),
    ).fetchone()
    field = str((row["field"] if row else "") or "")
    if not field or field == OTHER_FIELD:
        return []
    return [field_meta(field).label]


def _existing_tags(conn: sqlite3.Connection, paper_id: str) -> list[str]:
    row = conn.execute(
        "SELECT tags_json FROM papers WHERE id = ?", (paper_id,)
    ).fetchone()
    if row is None:
        return []
    try:
        value = json.loads(row["tags_json"] or "[]")
    except (TypeError, ValueError):
        return []
    return [str(tag) for tag in value if str(tag).strip()] if isinstance(value, list) else []


def tag_one(
    conn: sqlite3.Connection,
    paper_id: str,
    context: str | None,
    *,
    job_id: str | None = None,
) -> tuple[list[str], bool]:
    """给一篇论文打标；返回 (tags, 是否写入)。已有标签的论文跳过（幂等）。"""
    if _existing_tags(conn, paper_id):
        return _existing_tags(conn, paper_id), False

    row = conn.execute(
        "SELECT title, abstract FROM papers WHERE id = ?", (paper_id,)
    ).fetchone()
    if row is None:
        return [], False

    tags: list[str] = []
    try:
        response = sync_chat(
            build_tag_messages(context, row["title"], row["abstract"]),
            provider=TAG_PROVIDER,
            max_tokens=120,
            temperature=0.2,
        )
        log_llm_response(
            conn, response, purpose=TAG_PURPOSE, paper_id=paper_id, job_id=job_id
        )
        conn.commit()
        tags = parse_tags(response.content)
    except LLMError:
        tags = []
    if not valid_tags(tags):
        tags = _venue_field_tag(conn, paper_id)
    if not tags:
        return [], False

    conn.execute(
        "UPDATE papers SET tags_json = ?, updated_at = ? WHERE id = ?",
        (json.dumps(tags, ensure_ascii=False), now_iso(), paper_id),
    )
    conn.commit()
    return tags, True


def run_tag_job(
    job_id: str, paper_ids: list[str], context: str | None
) -> None:
    """后台任务：逐篇打标（串行，避免触发平台限流）。"""
    total = len(paper_ids)
    tagged = 0
    skipped = 0
    try:
        with db_session() as conn:
            update_job(
                conn,
                job_id,
                status="running",
                stage="tagging",
                progress=1,
                message="正在生成标签…",
                started=True,
            )
        for index, paper_id in enumerate(paper_ids, start=1):
            wrote = False
            with db_session() as conn:
                try:
                    _tags, wrote = tag_one(conn, paper_id, context, job_id=job_id)
                except Exception:
                    # 单篇失败不影响其它论文；失败计入 skipped
                    wrote = False
                if wrote:
                    tagged += 1
                else:
                    skipped += 1
                update_job(
                    conn,
                    job_id,
                    progress=int(index / max(total, 1) * 100),
                    message=f"已处理 {index}/{total} 篇",
                )
        with db_session() as conn:
            update_job(
                conn,
                job_id,
                status="succeeded",
                stage="done",
                progress=100,
                message=f"已生成标签 {tagged} 篇",
                result={"tagged": tagged, "skipped": skipped},
                finished=True,
            )
    except Exception as exc:  # 兜底：任务本身失败
        with db_session() as conn:
            update_job(
                conn,
                job_id,
                status="failed",
                progress=100,
                message="标签生成失败",
                error=f"{type(exc).__name__}: {exc}",
                finished=True,
            )


def schedule_tagging(
    paper_ids: list[str],
    *,
    query: str | None = None,
    search_job_id: str | None = None,
) -> str | None:
    """导入成功后调用：建 job 并起后台线程（不阻塞导入响应）。"""
    ids = [paper_id for paper_id in paper_ids if paper_id]
    if not ids:
        return None
    with db_session() as conn:
        job_id = create_job(conn, None, TAG_JOB_KIND)
        context = build_session_context(
            query, plan_keywords_from_job(conn, search_job_id)
        )
    threading.Thread(
        target=run_tag_job,
        args=(job_id, ids, context),
        name=f"tagging-{job_id}",
        daemon=True,
    ).start()
    return job_id
