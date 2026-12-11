PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS venues (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    year INTEGER NOT NULL,
    display_order INTEGER NOT NULL DEFAULT 0,
    color TEXT,
    field TEXT NOT NULL DEFAULT 'other',
    ccf_rank TEXT,
    UNIQUE(name, year)
);

CREATE TABLE IF NOT EXISTS papers (
    id TEXT PRIMARY KEY,
    source_key TEXT UNIQUE,
    venue_id TEXT NOT NULL REFERENCES venues(id),
    title TEXT NOT NULL,
    title_norm TEXT NOT NULL,
    authors_json TEXT NOT NULL DEFAULT '[]',
    authors_raw TEXT,
    abstract TEXT,
    summary_short TEXT,
    core_content TEXT,
    track TEXT,
    session TEXT,
    relevance TEXT NOT NULL DEFAULT 'core',
    reading_status TEXT NOT NULL DEFAULT 'unread',
    priority INTEGER NOT NULL DEFAULT 3,
    is_recommended INTEGER NOT NULL DEFAULT 0,
    tags_json TEXT NOT NULL DEFAULT '[]',
    source TEXT NOT NULL DEFAULT 'manual',
    doi TEXT,
    arxiv_id TEXT,
    external_url TEXT,
    links_json TEXT NOT NULL DEFAULT '[]',
    pdf_status TEXT NOT NULL DEFAULT 'none',
    pdf_path TEXT,
    pdf_filename TEXT,
    pdf_sha256 TEXT,
    page_count INTEGER,
    needs_review INTEGER NOT NULL DEFAULT 0,
    provenance_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_papers_venue ON papers(venue_id);
CREATE INDEX IF NOT EXISTS idx_papers_relevance ON papers(relevance);
CREATE INDEX IF NOT EXISTS idx_papers_pdf ON papers(pdf_status);
CREATE INDEX IF NOT EXISTS idx_papers_priority ON papers(priority);
CREATE UNIQUE INDEX IF NOT EXISTS idx_papers_doi ON papers(doi) WHERE doi IS NOT NULL;

CREATE TABLE IF NOT EXISTS guides (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'generating',
    content_md TEXT,
    model TEXT,
    prompt_version TEXT,
    input_hash TEXT,
    token_in INTEGER,
    token_out INTEGER,
    cost_estimate REAL,
    is_current INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_guides_paper ON guides(paper_id);

CREATE TABLE IF NOT EXISTS figures (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    label TEXT,
    page INTEGER,
    bbox_json TEXT,
    image_path TEXT NOT NULL,
    thumb_path TEXT,
    caption TEXT,
    kind TEXT,
    description TEXT,
    importance INTEGER DEFAULT 3,
    selected INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_figures_paper ON figures(paper_id);

CREATE TABLE IF NOT EXISTS notes (
    paper_id TEXT PRIMARY KEY REFERENCES papers(id) ON DELETE CASCADE,
    content_md TEXT NOT NULL DEFAULT '',
    word_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS note_assets (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    path TEXT NOT NULL,
    mime TEXT NOT NULL,
    width INTEGER,
    height INTEGER,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS note_revisions (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL REFERENCES papers(id) ON DELETE CASCADE,
    content_md TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_note_assets_paper ON note_assets(paper_id);
CREATE INDEX IF NOT EXISTS idx_note_revisions_paper ON note_revisions(paper_id, created_at);

CREATE TABLE IF NOT EXISTS chat_threads (
    id TEXT PRIMARY KEY,
    paper_id TEXT NOT NULL UNIQUE REFERENCES papers(id) ON DELETE CASCADE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_messages (
    id TEXT PRIMARY KEY,
    thread_id TEXT NOT NULL REFERENCES chat_threads(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content_md TEXT NOT NULL,
    citations_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'complete',
    model TEXT,
    token_in INTEGER,
    token_out INTEGER,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_chat_messages_thread ON chat_messages(thread_id, created_at);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    paper_id TEXT REFERENCES papers(id) ON DELETE CASCADE,
    kind TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user',
    status TEXT NOT NULL DEFAULT 'queued',
    stage TEXT,
    progress INTEGER NOT NULL DEFAULT 0,
    message TEXT,
    result_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id TEXT PRIMARY KEY,
    job_id TEXT REFERENCES jobs(id),
    paper_id TEXT REFERENCES papers(id),
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    purpose TEXT NOT NULL,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    prompt_cache_hit_tokens INTEGER,
    prompt_cache_miss_tokens INTEGER,
    cost_estimate REAL,
    latency_ms INTEGER,
    status TEXT NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS search_cache (
    query_hash TEXT PRIMARY KEY,
    payload_json TEXT,
    expires_at TEXT
);

-- Auto-resolved venue mappings (docs/DESIGN_DISCOVERY.md §6.6): results from
-- the DOI-majority resolution for names the registry aliases missed. TTL 90
-- days; re-resolve when OpenAlex source ids change.
CREATE TABLE IF NOT EXISTS venue_resolve_cache (
    name_norm TEXT PRIMARY KEY,
    venue_key TEXT,
    source_id TEXT,
    confidence REAL,
    resolved_at TEXT NOT NULL
);

-- 外部元数据富集缓存（设计 §6.4）：搜索/追问/引用扩展/导入共用，
-- 同一候选只打一次外部 API。键优先级 DOI → arXiv → 规范化标题+年份。
CREATE TABLE IF NOT EXISTS paper_enrich_cache(
  key TEXT PRIMARY KEY,
  payload TEXT NOT NULL,
  source TEXT NOT NULL,
  fetched_at TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS papers_fts USING fts5(
    paper_id UNINDEXED,
    title,
    authors_raw,
    summary_short,
    core_content,
    tags_json,
    tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS papers_ai AFTER INSERT ON papers BEGIN
    INSERT INTO papers_fts(paper_id, title, authors_raw, summary_short, core_content, tags_json)
    VALUES (new.id, new.title, new.authors_raw, new.summary_short, new.core_content, new.tags_json);
END;

CREATE TRIGGER IF NOT EXISTS papers_ad AFTER DELETE ON papers BEGIN
    DELETE FROM papers_fts WHERE paper_id = old.id;
END;

CREATE TRIGGER IF NOT EXISTS papers_au AFTER UPDATE ON papers BEGIN
    DELETE FROM papers_fts WHERE paper_id = old.id;
    INSERT INTO papers_fts(paper_id, title, authors_raw, summary_short, core_content, tags_json)
    VALUES (new.id, new.title, new.authors_raw, new.summary_short, new.core_content, new.tags_json);
END;

CREATE TABLE IF NOT EXISTS discovery_feedback(
  id INTEGER PRIMARY KEY,
  job_id TEXT,
  paper_key TEXT NOT NULL,
  action TEXT NOT NULL,
  title TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_feedback_created ON discovery_feedback(created_at);

-- 论文搜索工作台（设计 §论文搜索 UI）：会话 = 左侧列表项，消息 = 对话流一行。
-- 检索结果本体存 jobs.result_json，assistant 消息只挂 job_id，前端经
-- /api/jobs/{id}/events 重放进度与完成事件，因此切换工作区不丢进度。
CREATE TABLE IF NOT EXISTS discovery_sessions(
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS discovery_messages(
  id TEXT PRIMARY KEY,
  session_id TEXT NOT NULL REFERENCES discovery_sessions(id) ON DELETE CASCADE,
  role TEXT NOT NULL,
  content TEXT NOT NULL,
  -- 仅 assistant 消息携带；对齐 discovery_feedback 不设外键，以免妨碍任务清理。
  job_id TEXT,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_discovery_messages_session ON discovery_messages(session_id);

-- 会话内结果分析（docs/DESIGN_DISCOVERY.md §论文搜索-结果分析）：检索任务结束
-- 时落一份召回池，供后续追问轮的 filter_papers 工具在池内精确筛选。entries 前
-- displayed_count 条为展示集（编号 n 与界面行号一致），其后是已评分被截掉与
-- 未评分的候选；仅会话内检索写入，随任务级联删除。
CREATE TABLE IF NOT EXISTS discovery_pools(
  job_id TEXT PRIMARY KEY REFERENCES jobs(id) ON DELETE CASCADE,
  session_id TEXT,
  displayed_count INTEGER NOT NULL DEFAULT 0,
  pool_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_discovery_pools_session ON discovery_pools(session_id);
