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
  };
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
  venue_name: string | null;
  venue_year: number | null;
  venue_homepage: string | null;
  topic: string | null;
  notes: string | null;
  mode?: DiscoveryMode;
  local_paper_title?: string | null;
  reference_paper?: ReferencePaper | null;
  venue_resolved?: boolean;
}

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
  reference_of?: string | null;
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
  ranking_fallback?: boolean;
  warnings?: string[];
}

export interface DiscoveryImportResponse {
  imported: number;
  skipped: { title: string; reason: string }[];
  papers: { id: string; title: string; venue: string }[];
}
