from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.services.notes_service import MAX_NOTE_CONTENT_CHARS


class PaperPatch(BaseModel):
    reading_status: Literal["unread", "reading", "done"] | None = None
    priority: int | None = Field(default=None, ge=1, le=5)
    is_recommended: bool | None = None
    tags: list[str] | None = None


class NoteSaveRequest(BaseModel):
    content_md: str = Field(max_length=MAX_NOTE_CONTENT_CHARS)
    expected_updated_at: str | None = None
    snapshot: bool = False


class PdfAttachRequest(BaseModel):
    token: str = Field(pattern=r"^[a-f0-9]{32}$")
    paper_id: str = Field(min_length=3, max_length=64)
    filename: str | None = None
    force: bool = False


class PdfFetchConfirmRequest(BaseModel):
    token: str = Field(pattern=r"^[a-f0-9]{32}$")
    force: bool = True


class PdfFetchCancelRequest(BaseModel):
    token: str = Field(pattern=r"^[a-f0-9]{32}$")


class DiscoveryHistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=4000)


class DiscoverySearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=2000)
    history: list[DiscoveryHistoryMessage] = Field(default_factory=list, max_length=10)
    # 2c（§10）：快速/均衡/深入；仅影响 Regime B 的 agent 循环与时间预算。
    mode: Literal["quick", "balanced", "deep"] = "balanced"
    # 论文搜索工作台：携带会话 id 时本次检索落库为该会话的两条消息；
    # 省略时保持旧行为（只建任务，不进会话列表）。
    session_id: str | None = Field(default=None, max_length=64)


class DiscoveryTurnRequest(BaseModel):
    """会话内追问（docs/DESIGN_DISCOVERY.md §论文搜索-结果分析）。intent=search
    强制走检索；省略时服务端按「重新检索」触发词路由，其余为结果内分析。"""

    text: str = Field(min_length=1, max_length=4000)
    intent: Literal["search"] | None = None
    mode: Literal["quick", "balanced", "deep"] = "balanced"


class DiscoverySessionCreate(BaseModel):
    title: str = Field(default="新对话", min_length=1, max_length=60)


class DiscoverySessionRename(BaseModel):
    title: str = Field(min_length=1, max_length=60)


class DiscoveryImportItem(BaseModel):
    title: str = Field(min_length=1, max_length=600)
    authors: list[str] = Field(default_factory=list, max_length=50)
    abstract: str | None = Field(default=None, max_length=8000)
    venue: str | None = Field(default=None, max_length=300)
    venue_name: str | None = Field(default=None, max_length=120)
    year: int | None = Field(default=None, ge=1900, le=2100)
    doi: str | None = Field(default=None, max_length=200)
    arxiv_id: str | None = Field(default=None, max_length=64)
    url: str | None = Field(default=None, max_length=2000)
    pdf_url: str | None = Field(default=None, max_length=2000)
    citation_count: int | None = Field(default=None, ge=0)
    sources: list[str] = Field(default_factory=list, max_length=10)
    score: int | None = Field(default=None, ge=0, le=100)
    reason: str | None = Field(default=None, max_length=500)
    reference_of: str | None = Field(default=None, max_length=300)


class DiscoveryImportRequest(BaseModel):
    items: list[DiscoveryImportItem] = Field(min_length=1, max_length=50)
    relevance: Literal["core", "boundary", "demo"] = "core"
    query: str | None = Field(default=None, max_length=2000)
    job_id: str | None = Field(default=None, max_length=64)


class DiscoveryFeedbackItem(BaseModel):
    # §6.5：候选条目上的人工反馈。title 用于 few-shot 展示与 title 归一兜底键。
    title: str = Field(min_length=1, max_length=600)
    action: Literal["relevant", "not_relevant", "ignored"]
    doi: str | None = Field(default=None, max_length=200)
    arxiv_id: str | None = Field(default=None, max_length=64)


class DiscoveryFeedbackRequest(BaseModel):
    job_id: str | None = Field(default=None, max_length=64)
    items: list[DiscoveryFeedbackItem] = Field(min_length=1, max_length=50)
