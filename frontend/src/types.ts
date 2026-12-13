export type Relevance = "core" | "boundary" | "demo";
export type ReadingStatus = "unread" | "reading" | "done";
export type PdfStatus = "local" | "external" | "none";
export type CcfRank = "A" | "B" | "C";

export interface Venue {
  id: string;
  name: string;
  year: number;
  display_name: string;
  display_order: number;
  color: string | null;
  field: string;
  field_label: string;
  field_full: string;
  field_order: number;
  ccf_rank: CcfRank | null;
  total: number;
  core: number;
  boundary: number;
  demo: number;
  recommended: number;
  local_pdf: number;
  guides: number;
  notes: number;
}

export interface VenueInfo {
  id: string;
  name: string;
  year: number;
  color: string | null;
  display_name: string;
  field: string;
  field_label: string;
  ccf_rank: CcfRank | null;
}

export interface PaperLink {
  label: string;
  url: string;
  kind: string;
}

export interface PdfFetchProvenance {
  resolver: string;
  source_label: string;
  version?: string;
  license?: string | null;
  pdf_url?: string;
  landing_url?: string | null;
  resolver_title?: string;
  fetched_at?: string;
  similarity?: number;
}

export interface Paper {
  id: string;
  title: string;
  authors: string[];
  authors_raw: string | null;
  venue: VenueInfo;
  relevance: Relevance;
  track: string | null;
  session: string | null;
  summary_short: string | null;
  core_content: string | null;
  abstract: string | null;
  tags: string[];
  is_recommended: boolean;
  priority: number;
  reading_status: ReadingStatus;
  needs_review: boolean;
  source: string | null;
  doi: string | null;
  arxiv_id: string | null;
  external_url: string | null;
  links: PaperLink[];
  pdf_status: PdfStatus;
  has_pdf: boolean;
  pdf_url: string | null;
  pdf_filename: string | null;
  pdf_provenance: PdfFetchProvenance | null;
  page_count: number | null;
  has_guide: boolean;
  has_note: boolean;
  note_match?: boolean;
  created_at: string | null;
  updated_at: string | null;
}

export interface PaperListResponse {
  items: Paper[];
  total: number;
  page: number;
  page_size: number;
}

export interface PdfInfo {
  title: string;
  authors_raw: string;
  page_count: number;
  first_page_snippet: string;
  doi: string | null;
  abstract: string;
}

export interface PdfCandidate {
  id: string;
  title: string;
  authors: string[];
  authors_raw: string | null;
  summary_short: string | null;
  relevance: Relevance;
  pdf_status: PdfStatus;
  venue_name: string;
  venue_year: number;
  similarity: number;
}

export interface PdfAnalyzeResponse {
  token: string;
  filename: string;
  extracted: PdfInfo;
  candidates: PdfCandidate[];
}

export interface PdfAttachResponse {
  paper_id: string;
  paper_title?: string;
  extracted_title?: string;
  similarity?: number;
  page_count: number;
  filename: string;
  sha256?: string;
}

export interface GuideFigure {
  id: string;
  label: string | null;
  page: number | null;
  caption: string | null;
  kind: string | null;
  description: string | null;
  importance: number;
  selected: number;
  image_path: string;
}

export interface Guide {
  id: string;
  paper_id: string;
  version: number;
  status: string;
  content_md: string;
  model: string | null;
  prompt_version: string | null;
  token_in: number | null;
  token_out: number | null;
  is_current: number;
  created_at: string;
  figures: GuideFigure[];
}

export interface GuideJob {
  job_id: string;
  existing: boolean;
}

export interface PdfFetchAttempt {
  resolver: string;
  status: "no_match" | "error" | "download_failed" | string;
  detail: string | null;
}

export interface PdfFetchResult {
  status: "attached" | "needs_confirm" | "not_found";
  resolver?: string;
  source_label?: string;
  version?: string;
  license?: string | null;
  pdf_url?: string;
  landing_url?: string | null;
  extracted_title?: string;
  similarity?: number;
  page_count?: number;
  token?: string;
  filename?: string;
  provenance?: PdfFetchProvenance;
  attempts?: PdfFetchAttempt[];
  manual_links?: PaperLink[];
}

export interface JobProgress {
  job_id?: string;
  status: string;
  stage: string;
  progress: number;
  message: string;
}

export interface DblpIndexStatus {
  status: "missing" | "ready" | "stale";
  path: string;
  max_age_days: number;
  built_at?: string | null;
  age_days?: number | null;
  record_count?: number;
  dump_records?: number;
  dump_date?: string | null;
  etag?: string | null;
  scope?: string | null;
}

export interface DblpRefreshState {
  auto_refresh_enabled: boolean;
  refresh_running: boolean;
  refresh_pid?: number | null;
  job_id?: string | null;
  max_age_days: number;
  index: DblpIndexStatus;
}

export interface DblpRefreshStart {
  status: "started" | "already_running";
  job_id?: string;
}

export interface Note {
  paper_id: string;
  content_md: string;
  word_count: number;
  updated_at: string | null;
}

export interface NoteRevision {
  id: string;
  created_at: string;
  word_count: number;
}

export interface NoteRevisionDetail extends NoteRevision {
  paper_id: string;
  content_md: string;
}

export interface NoteAsset {
  id: string;
  url: string;
  markdown: string;
  mime: string;
  width: number | null;
  height: number | null;
  filename: string;
}

export interface ChatMessage {
  id: string;
  thread_id: string;
  role: "user" | "assistant";
  content_md: string;
  citations: string[];
  status: string;
  model: string | null;
  token_in?: number | null;
  token_out?: number | null;
  created_at: string;
}

export interface ChatThread {
  thread_id: string | null;
  messages: ChatMessage[];
}

export interface HealthResponse {
  status: string;
  papers: number;
  local_pdfs: number;
  recommended: number;
  models: {
    configured: boolean;
    providers: Record<
      string,
      {
        display_name: string;
        model: string;
        vision: boolean;
        configured: boolean;
      }
    >;
    /** 任务 → 槽位路由（只读展示；slot/model 为 null 表示槽位未配置、功能关闭）。 */
    tasks?: {
      task: string;
      purpose: string;
      slot: string | null;
      model: string | null;
      enabled: boolean;
    }[];
  };
}

export interface UsageDailyPoint {
  date: string;
  hit: number;
  miss: number;
}

export interface UsageTaskRow {
  purpose: string;
  model: string;
  calls: number;
  input_tokens: number;
  output_tokens: number;
  hit_tokens: number;
  miss_tokens: number;
}

export interface UsageRecentCall {
  created_at: string;
  purpose: string;
  model: string;
  prompt_tokens: number;
  completion_tokens: number;
  hit_tokens: number;
  miss_tokens: number;
}

/** GET /api/usage/summary：本地 llm_calls 账本的只读聚合（缓存字段上线后的调用）。 */
export interface UsageSummary {
  range: "week" | "all";
  calls: number;
  ok_calls: number;
  input_tokens: number;
  output_tokens: number;
  hit_tokens: number;
  miss_tokens: number;
  daily: UsageDailyPoint[];
  tasks: UsageTaskRow[];
  recent: UsageRecentCall[];
}

export type DiscoveryMode = "search" | "references";

export interface ReferencePaper {
  id: string;
  title: string;
  doi: string | null;
  arxiv_id: string | null;
  has_pdf: boolean;
}

export interface DiscoveryPlan {
  keywords: string[];
  /** 两桶关键词（2026-12-13）：must 内 AND、any 内 OR，组合为 (must…) AND (any…)。 */
  keywords_must?: string[];
  keywords_any?: string[];
  /** 解析成功的会议缩写（兼容：仅保留一个版本，新代码读 venues）。 */
  venue_name: string | null;
  /** 兼容字段：单年查询的年份，区间查询为 null。 */
  venue_year: number | null;
  venue_homepage: string | null;
  topic: string | null;
  notes: string | null;
  mode?: DiscoveryMode;
  local_paper_title?: string | null;
  reference_paper?: ReferencePaper | null;
  venue_resolved?: boolean;
  venues?: string[];
  venue_keys?: string[];
  year_from?: number | null;
  year_to?: number | null;
  regime?: "A" | "B" | "mixed" | "references" | string;
  constraints?: string[];
  include_companion?: boolean;
  /** B′（§8.3）：只给 CCF 等级/领域、无具体会议时非空。 */
  venue_rank?: string | null;
  venue_field?: string | null;
}

export interface DiscoveryFunnel {
  enumerated?: number;
  enriched?: number;
  enrich_cache_hits?: number;
  title_matched?: number;
  selector_skipped?: number;
  selector_input?: number;
  displayed?: number;
  dedup_removed?: number;
  budget_exceeded?: string[];
  fetched?: number;
  merged?: number;
  rank_filtered?: number;
  bucket_irrelevant?: number;
  bucket_ambiguous?: number;
  bucket_fallback?: boolean;
  followup_added?: number;
  expand_added?: number;
}

/** 2c 执行轨迹步骤（§14.7-D trace）。 */
export interface DiscoveryTraceStep {
  step: number;
  action: string;
  detail: string;
  source?: string | null;
  added?: number | null;
  ms?: number | null;
}

/** 检索模式（§10）：quick 单查询 / balanced 拆子查询 / deep 加引用扩展。 */
export type DiscoveryRunMode = "quick" | "balanced" | "deep";

export interface DiscoveryCandidate {
  cid: string;
  title: string;
  authors: string[];
  abstract: string | null;
  venue: string | null;
  venue_name: string | null;
  year: number | null;
  doi: string | null;
  arxiv_id: string | null;
  url: string | null;
  pdf_url: string | null;
  citation_count: number | null;
  sources: string[];
  score: number | null;
  reason: string | null;
  /** CCF rank from the venue registry ("A"/"B"/"C"); null → 其它 */
  ccf_rank?: string | null;
  reference_of?: string | null;
  dblp_key?: string | null;
  preprint_of_venue?: string | null;
  in_library: boolean;
  library_paper_id: string | null;
}

export interface DiscoveryAttempt {
  source: string;
  label: string;
  status: "ok" | "empty" | "error" | "rate_limited" | "skipped" | string;
  count: number;
  detail: string | null;
}

export interface DiscoveryResult {
  query: string;
  plan: DiscoveryPlan;
  candidates: DiscoveryCandidate[];
  attempts: DiscoveryAttempt[];
  stats: {
    fetched: number;
    merged: number;
    reranked: number;
    displayed: number;
  };
  funnel?: DiscoveryFunnel;
  ranking_fallback?: boolean;
  warnings?: string[];
  mode?: DiscoveryRunMode;
  trace?: DiscoveryTraceStep[];
}

export interface DiscoveryImportResponse {
  imported: number;
  skipped: { title: string; reason: string }[];
  papers: { id: string; title: string; venue: string }[];
}

/** §6.5 人工反馈动作；ignored 仅入表，UI 只提供 relevant/not_relevant。 */
export type DiscoveryFeedbackAction = "relevant" | "not_relevant" | "ignored";

export interface DiscoveryFeedbackItem {
  title: string;
  action: DiscoveryFeedbackAction;
  doi?: string | null;
  arxiv_id?: string | null;
}

export interface DiscoveryFeedbackResponse {
  recorded: number;
}

/* ---------- 论文搜索工作台：会话（Phase A 后端） ---------- */

export interface DiscoverySession {
  id: string;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  running: boolean;
}

export interface DiscoverySessionMessage {
  id: string;
  role: "user" | "assistant";
  content: string;
  job_id: string | null;
  created_at: string;
  job_status: string | null;
  /** 任务类型：discovery_search（检索）/ discovery_analysis（追问）。 */
  job_kind?: string | null;
}

export interface DiscoverySessionDetail {
  session: Pick<DiscoverySession, "id" | "title" | "created_at" | "updated_at">;
  messages: DiscoverySessionMessage[];
}

/* ---------- 会话内结果分析（§19） ---------- */

/** 召回池条目：n = 编号（与回答里 [n] 对应，已展示条目与界面行号一致）。 */
export interface DiscoveryPoolEntry {
  n: number;
  title: string;
  authors: string[];
  abstract: string | null;
  venue: string | null;
  venue_name: string | null;
  year: number | null;
  doi: string | null;
  arxiv_id: string | null;
  url: string | null;
  pdf_url: string | null;
  citation_count: number | null;
  sources: string[];
  score: number | null;
  reason: string | null;
  /** 追问回答里写到这一篇的说明；只有「提到的论文」才有，没有则界面退回 reason。 */
  note?: string | null;
  ccf_rank?: string | null;
  /** 已展示条目才有 cid（与检索结果行的勾选共享状态）。 */
  cid?: string | null;
}

export interface DiscoveryFilterConditions {
  ccf?: string[];
  year_from?: number;
  year_to?: number;
  venue?: string[];
  author?: string;
  citations_min?: number;
  sources?: string[];
  has_pdf?: boolean;
  keywords?: string[];
  sort?: string;
  top?: number;
}

/** 互补范围（当前↔全部）的计数与条目：空结果提示和卡片本地切换用。 */
export interface DiscoveryFilterOther {
  scope: "current" | "all";
  count: number;
  matched: number[];
  candidates?: DiscoveryPoolEntry[];
}

export interface DiscoveryFilterCard {
  conditions: DiscoveryFilterConditions;
  scope: "current" | "all";
  count: number;
  matched: number[];
  candidates: DiscoveryPoolEntry[];
  base_job_id: string;
  other?: DiscoveryFilterOther;
}

export interface DiscoveryAnalysisResult {
  answer: string;
  cited: number[];
  cited_papers: DiscoveryPoolEntry[];
  filter: DiscoveryFilterCard | null;
  tool_calls: { name: string; arguments: string }[];
  usage: { prompt_tokens: number; completion_tokens: number; requests: number };
  pool_job_id: string;
}

export type DiscoveryTurnRoute = "search" | "analysis";

export interface DiscoveryTurnResponse {
  job_id: string;
  session_id: string;
  route: DiscoveryTurnRoute;
}

export interface JobSnapshot {
  id: string;
  kind: string;
  status: string;
  stage: string | null;
  progress: number;
  message: string | null;
  result_json: string | null;
  error: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
}
