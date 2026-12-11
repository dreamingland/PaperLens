import type {
  ChatThread,
  DiscoveryCandidate,
  DiscoveryFeedbackItem,
  DiscoveryFeedbackResponse,
  DiscoveryImportResponse,
  DiscoveryRunMode,
  DiscoverySession,
  DiscoverySessionDetail,
  DiscoveryTurnResponse,
  JobSnapshot,
  DblpRefreshStart,
  DblpRefreshState,
  Guide,
  GuideJob,
  HealthResponse,
  Note,
  NoteAsset,
  NoteRevision,
  NoteRevisionDetail,
  Paper,
  PaperListResponse,
  PdfAnalyzeResponse,
  PdfAttachResponse,
  Relevance,
  UsageSummary,
  Venue,
} from "../types";

export class ApiError extends Error {
  status: number;
  payload: unknown;

  constructor(status: number, payload: unknown) {
    super(`HTTP ${status}`);
    this.status = status;
    this.payload = payload;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  const contentType = response.headers.get("content-type") || "";
  const data = contentType.includes("application/json")
    ? await response.json()
    : await response.text();
  if (!response.ok) {
    throw new ApiError(response.status, data);
  }
  return data as T;
}

export function errorDetail(error: unknown): Record<string, unknown> | null {
  if (!(error instanceof ApiError)) return null;
  const payload = error.payload;
  if (
    payload &&
    typeof payload === "object" &&
    "detail" in payload &&
    (payload as { detail?: unknown }).detail &&
    typeof (payload as { detail?: unknown }).detail === "object"
  ) {
    return (payload as { detail: Record<string, unknown> }).detail;
  }
  return null;
}

export function errorMessage(error: unknown): string {
  const detail = errorDetail(error);
  if (detail && typeof detail.message === "string") return detail.message;
  if (error instanceof ApiError) {
    if (typeof error.payload === "object" && error.payload && "detail" in error.payload) {
      const value = (error.payload as { detail: unknown }).detail;
      if (typeof value === "string") return value;
    }
  }
  if (error instanceof Error) return error.message;
  return "请求失败，请稍后重试";
}

export interface PaperQuery {
  venue_id?: string;
  field?: string;
  ccf_rank?: string;
  year_from?: number;
  year_to?: number;
  relevance?: string;
  q?: string;
  pdf?: string;
  recommended?: boolean;
  reading_status?: string;
  sort?: string;
  page?: number;
  page_size?: number;
}

function queryString(params: PaperQuery): string {
  const search = new URLSearchParams();
  Object.entries(params).forEach(([key, value]) => {
    if (value !== undefined && value !== null && value !== "") {
      search.set(key, String(value));
    }
  });
  const text = search.toString();
  return text ? `?${text}` : "";
}

export const api = {
  health: () => request<HealthResponse>("/api/health"),
  usageSummary: (range: "week" | "all") =>
    request<UsageSummary>(`/api/usage/summary?range=${range}`),
  venues: () => request<Venue[]>("/api/venues"),
  papers: (params: PaperQuery = {}) =>
    request<PaperListResponse>(`/api/papers${queryString(params)}`),
  paper: (id: string) => request<Paper>(`/api/papers/${encodeURIComponent(id)}`),
  patchPaper: (
    id: string,
    payload: Partial<{
      reading_status: string;
      priority: number;
      is_recommended: boolean;
      tags: string[];
    }>,
  ) =>
    request<Paper>(`/api/papers/${encodeURIComponent(id)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  uploadPdf: (paperId: string, file: File, force = false) => {
    const form = new FormData();
    form.append("file", file);
    form.append("force", force ? "true" : "false");
    return request<PdfAttachResponse>(
      `/api/papers/${encodeURIComponent(paperId)}/pdf`,
      { method: "POST", body: form },
    );
  },
  deletePdf: (paperId: string) =>
    request<{ paper_id: string; pdf_status: string }>(
      `/api/papers/${encodeURIComponent(paperId)}/pdf`,
      { method: "DELETE" },
    ),
  deletePaper: (paperId: string) =>
    request<{ paper_id: string; title: string; removed_dirs: string[] }>(
      `/api/papers/${encodeURIComponent(paperId)}`,
      { method: "DELETE" },
    ),
  startPdfFetch: (paperId: string) =>
    request<GuideJob>(
      `/api/papers/${encodeURIComponent(paperId)}/pdf/fetch`,
      { method: "POST" },
    ),
  confirmFetchedPdf: (paperId: string, token: string) =>
    request<PdfAttachResponse>(
      `/api/papers/${encodeURIComponent(paperId)}/pdf/fetch/confirm`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token, force: true }),
      },
    ),
  cancelFetchedPdf: (paperId: string, token: string) =>
    request<{ ok: boolean }>(
      `/api/papers/${encodeURIComponent(paperId)}/pdf/fetch/cancel`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      },
    ),
  analyzePdf: (file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<PdfAnalyzeResponse>("/api/pdf-import/analyze", {
      method: "POST",
      body: form,
    });
  },
  attachImportedPdf: (payload: {
    token: string;
    paper_id: string;
    filename?: string;
    force?: boolean;
  }) =>
    request<PdfAttachResponse>("/api/pdf-import/attach", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  generateGuide: (paperId: string) =>
    request<GuideJob>(`/api/papers/${encodeURIComponent(paperId)}/guide`, {
      method: "POST",
    }),
  getGuide: async (paperId: string): Promise<Guide | null> => {
    try {
      return await request<Guide>(
        `/api/papers/${encodeURIComponent(paperId)}/guide`,
      );
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) return null;
      throw error;
    }
  },
  getNote: (paperId: string) =>
    request<Note>(`/api/papers/${encodeURIComponent(paperId)}/note`),
  saveNote: (
    paperId: string,
    payload: {
      content_md: string;
      expected_updated_at: string | null;
      snapshot?: boolean;
    },
  ) =>
    request<Note>(`/api/papers/${encodeURIComponent(paperId)}/note`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  listNoteRevisions: (paperId: string) =>
    request<{ items: NoteRevision[] }>(
      `/api/papers/${encodeURIComponent(paperId)}/note/revisions`,
    ),
  getNoteRevision: (paperId: string, revisionId: string) =>
    request<NoteRevisionDetail>(
      `/api/papers/${encodeURIComponent(paperId)}/note/revisions/${encodeURIComponent(revisionId)}`,
    ),
  restoreNoteRevision: (paperId: string, revisionId: string) =>
    request<Note>(
      `/api/papers/${encodeURIComponent(paperId)}/note/revisions/${encodeURIComponent(revisionId)}/restore`,
      { method: "POST" },
    ),
  uploadNoteAsset: (paperId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<NoteAsset>(
      `/api/papers/${encodeURIComponent(paperId)}/note/assets`,
      { method: "POST", body: form },
    );
  },
  importNote: (paperId: string, file: File) => {
    const form = new FormData();
    form.append("file", file);
    return request<Note>(
      `/api/papers/${encodeURIComponent(paperId)}/note/import`,
      { method: "POST", body: form },
    );
  },
  noteExportUrl: (paperId: string) =>
    `/api/papers/${encodeURIComponent(paperId)}/note/export`,
  getChat: (paperId: string) =>
    request<ChatThread>(`/api/papers/${encodeURIComponent(paperId)}/chat`),
  clearChat: (paperId: string) =>
    request<{ ok: boolean }>(
      `/api/papers/${encodeURIComponent(paperId)}/chat`,
      { method: "DELETE" },
    ),
  startDiscovery: (payload: {
    query: string;
    history: { role: "user" | "assistant"; content: string }[];
    mode?: DiscoveryRunMode;
    session_id?: string;
  }) =>
    request<GuideJob>("/api/discovery/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  listDiscoverySessions: (limit = 100) =>
    request<{ sessions: DiscoverySession[] }>(
      `/api/discovery/sessions?limit=${limit}`,
    ),
  createDiscoverySession: (title?: string) =>
    request<DiscoverySession>("/api/discovery/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(title ? { title } : {}),
    }),
  getDiscoverySession: (sessionId: string) =>
    request<DiscoverySessionDetail>(
      `/api/discovery/sessions/${encodeURIComponent(sessionId)}`,
    ),
  renameDiscoverySession: (sessionId: string, title: string) =>
    request<DiscoverySession>(`/api/discovery/sessions/${encodeURIComponent(sessionId)}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title }),
    }),
  deleteDiscoverySession: (sessionId: string) =>
    request<{ deleted: boolean }>(
      `/api/discovery/sessions/${encodeURIComponent(sessionId)}`,
      { method: "DELETE" },
    ),
  turnDiscoverySession: (
    sessionId: string,
    payload: { text: string; intent?: "search"; mode?: DiscoveryRunMode },
  ) =>
    request<DiscoveryTurnResponse>(
      `/api/discovery/sessions/${encodeURIComponent(sessionId)}/turn`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      },
    ),
  jobSnapshot: (jobId: string) =>
    request<JobSnapshot>(`/api/jobs/${encodeURIComponent(jobId)}`),
  importDiscoveredPapers: (payload: {
    items: Omit<DiscoveryCandidate, "cid" | "in_library" | "library_paper_id">[];
    relevance: Relevance;
    query?: string;
    job_id?: string;
  }) =>
    request<DiscoveryImportResponse>("/api/discovery/import", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  recordDiscoveryFeedback: (payload: {
    job_id?: string;
    items: DiscoveryFeedbackItem[];
  }) =>
    request<DiscoveryFeedbackResponse>("/api/discovery/feedback", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    }),
  dblpIndex: () => request<DblpRefreshState>("/api/dblp/index"),
  startDblpRefresh: () =>
    request<DblpRefreshStart>("/api/dblp/index/refresh", {
      method: "POST",
    }),
};
