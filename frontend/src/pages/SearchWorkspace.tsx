import {
  ArrowDownOutlined,
  BookOutlined,
  CheckOutlined,
  CloseOutlined,
  CompassOutlined,
  CopyOutlined,
  DatabaseOutlined,
  DeleteOutlined,
  DislikeOutlined,
  DownOutlined,
  EditOutlined,
  InfoCircleOutlined,
  LikeOutlined,
  LinkOutlined,
  MenuOutlined,
  MenuUnfoldOutlined,
  MoreOutlined,
  PlusOutlined,
  QuestionOutlined,
  SearchOutlined,
  SendOutlined,
} from "@ant-design/icons";
import {
  Fragment,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { authorsText } from "../lib/format";
import {
  ATTEMPT_LABELS,
  DBLP_STAGE_LABELS,
  JOB_STATUS_LABELS,
  MODE_OPTIONS,
  PREFILL_SUGGESTIONS,
  STAGE_LABELS,
  SOURCE_LABELS,
  TRACE_ACTION_LABELS,
  candidateYearOptions,
  chipQuery,
  dblpAgeText,
  dblpStatusText,
  funnelSteps,
  groupSessions,
  normalizeDiscoveryResult,
  planRankField,
  planVenueList,
  planYearText,
  sortCandidates,
  type ResultSort,
} from "../lib/discoveryView";
import { WorkspaceSwitch } from "../components/search/WorkspaceSwitch";
import { AnalysisCard } from "../components/search/AnalysisCard";
import { MarkdownArticle } from "../components/MarkdownArticle";
import { SideHead } from "../components/SideHead";
import type {
  DiscoveryAnalysisResult,
  DiscoveryCandidate,
  DiscoveryFeedbackAction,
  DiscoveryPoolEntry,
  DiscoveryResult,
  DiscoveryRunMode,
  DiscoverySession,
  DiscoverySessionDetail,
  DiscoverySessionMessage,
  DblpRefreshState,
  JobProgress,
  Relevance,
} from "../types";

const LS_ACTIVE = "pl.search.activeId";
const LS_COLLAPSED = "pl.search.collapsed";
const LS_MODE = "pl.search.mode";

const MODE_LABELS: Record<DiscoveryRunMode, string> = {
  quick: "快速",
  balanced: "均衡",
  deep: "深入",
};

interface RowFilters {
  year: string;
  ccf: string;
  onlyNew: boolean;
}

const DEFAULT_FILTERS: RowFilters = { year: "", ccf: "", onlyNew: false };
const PAGE_SIZE = 20;

function loadLocal(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function saveLocal(key: string, value: string | null) {
  try {
    if (value === null) window.localStorage.removeItem(key);
    else window.localStorage.setItem(key, value);
  } catch {
    /* storage 不可用时静默降级 */
  }
}

function liveStatus(job: JobProgress | undefined, stored: string | null): string {
  return job?.status || stored || "unknown";
}

function isRunningStatus(status: string): boolean {
  return status === "queued" || status === "running";
}

function modeHint(m: DiscoveryRunMode): string {
  if (m === "quick") return "约 10–30 秒 · 精判 40 篇 · 展示 25 篇";
  if (m === "balanced") return "约 30–90 秒 · 精判 100 篇 · 展示 50 篇";
  return "召回优先 · 约 1–3 分钟 · 精判 200 篇并做引用扩展";
}

/** 后端阶段 → 前端 4 步模型：enriching 归入「合并去重」，selecting 归入「智能排序」，
    避免中间阶段让当前步回退到「理解需求」。 */
const STAGE_TO_PHASE: Record<string, string> = {
  parsing: "parsing",
  reading_references: "reading_references",
  searching: "searching",
  merging: "merging",
  enriching: "merging",
  selecting: "ranking",
  ranking: "ranking",
};

/** 运行中的阶段步骤：参考文献检索在 parsing 后插入一步。 */
function runningSteps(
  stage: string | undefined,
): { key: string; label: string; state: "done" | "active" | "pending" }[] {
  const phase = stage ? STAGE_TO_PHASE[stage] ?? stage : "";
  const keys =
    phase === "reading_references"
      ? ["parsing", "reading_references", "searching", "merging", "ranking"]
      : ["parsing", "searching", "merging", "ranking"];
  const idx = keys.indexOf(phase);
  return keys.map((key, i) => ({
    key,
    label: STAGE_LABELS[key] || key,
    state:
      idx === -1
        ? i === 0
          ? "active"
          : "pending"
        : i < idx
          ? "done"
          : i === idx
            ? "active"
            : "pending",
  }));
}

interface ToastItem {
  id: number;
  text: string;
  action?: { label: string; onClick: () => void };
}

function IndeterminateCheckbox({
  checked,
  indeterminate,
  disabled,
  onChange,
  label,
}: {
  checked: boolean;
  indeterminate: boolean;
  disabled?: boolean;
  onChange: (checked: boolean) => void;
  label: string;
}) {
  const ref = useRef<HTMLInputElement | null>(null);
  useEffect(() => {
    if (ref.current) ref.current.indeterminate = indeterminate;
  }, [indeterminate]);
  return (
    <label>
      <input
        ref={ref}
        type="checkbox"
        className="chk"
        checked={checked}
        disabled={disabled}
        onChange={(event) => onChange(event.target.checked)}
      />
      {label}
    </label>
  );
}

export function SearchWorkspace() {
  const navigate = useNavigate();
  const location = useLocation();

  const [sessions, setSessions] = useState<DiscoverySession[]>([]);
  const [sessionsError, setSessionsError] = useState<string | null>(null);
  const [activeId, setActiveId] = useState<string | null>(() =>
    loadLocal(LS_ACTIVE),
  );
  const [detail, setDetail] = useState<DiscoverySessionDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);

  // 检索任务状态（按 job_id 键）
  const [results, setResults] = useState<Record<string, DiscoveryResult>>({});
  const [analysis, setAnalysis] = useState<Record<string, DiscoveryAnalysisResult>>({});
  const [liveJobs, setLiveJobs] = useState<Record<string, JobProgress>>({});
  const [jobErrors, setJobErrors] = useState<Record<string, string>>({});
  const [procOpen, setProcOpen] = useState<Record<string, boolean>>({});
  // 搜索轮结果大列表的折叠态（默认展开；追问轮的 AnalysisCard 列表在组件内自管）
  const [resultsListOpen, setResultsListOpen] = useState<
    Record<string, boolean>
  >({});

  // 分析任务的流式状态（按 job_id 键）：文字增量、筛选卡片、阶段文案
  const [streamText, setStreamText] = useState<Record<string, string>>({});
  const [analysisStage, setAnalysisStage] = useState<Record<string, string>>({});
  // 一次性开关：「追问」（默认，走 /turn 智能路由）｜「检索」（强制检索）
  const [turnIntent, setTurnIntent] = useState<"analysis" | "search">("analysis");

  // 分析条目导入状态（job_id = 检索任务 → 已导入编号）
  const [poolImporting, setPoolImporting] = useState(false);
  const [poolImported, setPoolImported] = useState<Record<string, number[]>>({});

  // 结果行的交互状态（按 job_id 键）；检索结果默认不选中，由用户自己勾选
  const [selected, setSelected] = useState<Record<string, string[]>>({});
  const [importedCids, setImportedCids] = useState<Record<string, string[]>>({});
  const [relevanceByJob, setRelevanceByJob] = useState<Record<string, Relevance>>(
    {},
  );
  const [skippedByJob, setSkippedByJob] = useState<
    Record<string, { title: string; reason: string }[]>
  >({});
  const [feedbackByJob, setFeedbackByJob] = useState<
    Record<string, Record<string, DiscoveryFeedbackAction>>
  >({});
  const [shown, setShown] = useState<Record<string, number>>({});
  const [sorts, setSorts] = useState<Record<string, ResultSort>>({});
  const [filters, setFilters] = useState<Record<string, RowFilters>>({});
  const [importingJob, setImportingJob] = useState<string | null>(null);
  const [drawerCid, setDrawerCid] = useState<{
    jobId: string;
    cid: string;
  } | null>(null);
  const [drawerEntry, setDrawerEntry] = useState<{
    entry: DiscoveryPoolEntry;
    jobId: string;
  } | null>(null);

  // 侧栏与输入
  const [collapsed, setCollapsed] = useState(
    () => loadLocal(LS_COLLAPSED) === "1",
  );
  const [sideOpen, setSideOpen] = useState(false);
  const [sideQuery, setSideQuery] = useState("");
  const [confirmId, setConfirmId] = useState<string | null>(null);
  const [menuId, setMenuId] = useState<string | null>(null);
  const [renameId, setRenameId] = useState<string | null>(null);
  const [renameText, setRenameText] = useState("");
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [mode, setMode] = useState<DiscoveryRunMode>(
    () => (loadLocal(LS_MODE) as DiscoveryRunMode) || "balanced",
  );

  // DBLP 索引状态
  const [dblp, setDblp] = useState<DblpRefreshState | null>(null);
  const [dblpJob, setDblpJob] = useState<JobProgress | null>(null);

  // 提示与指引
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const [guideOpen, setGuideOpen] = useState(false);

  const threadRef = useRef<HTMLDivElement | null>(null);
  const taRef = useRef<HTMLTextAreaElement | null>(null);
  const [showDown, setShowDown] = useState(false);
  const sseRef = useRef<Map<string, EventSource>>(new Map());
  const jobSessionRef = useRef<Map<string, string>>(new Map());
  const dblpSourceRef = useRef<EventSource | null>(null);
  const activeIdRef = useRef<string | null>(activeId);
  const detailRef = useRef<DiscoverySessionDetail | null>(null);
  detailRef.current = detail;
  const resultsRef = useRef(results);
  resultsRef.current = results;
  const analysisRef = useRef(analysis);
  analysisRef.current = analysis;
  const toastSeqRef = useRef(0);

  useEffect(() => {
    activeIdRef.current = activeId;
  }, [activeId]);

  function dismissToast(id: number) {
    setToasts((previous) => previous.filter((t) => t.id !== id));
  }

  function pushToast(
    text: string,
    action?: ToastItem["action"],
    duration = 3800,
  ) {
    const id = ++toastSeqRef.current;
    setToasts((previous) => [...previous, { id, text, action }]);
    window.setTimeout(() => dismissToast(id), duration);
  }

  async function copyText(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      pushToast("已复制到剪贴板");
    } catch {
      pushToast("复制失败");
    }
  }

  function editQuery(text: string) {
    setInput(text);
    requestAnimationFrame(() => taRef.current?.focus());
  }

  function autosizeTa(node: HTMLTextAreaElement | null) {
    if (!node) return;
    node.style.height = "auto";
    node.style.height = `${Math.min(node.scrollHeight, 160)}px`;
  }

  const refreshSessions = useCallback(async () => {
    try {
      const data = await api.listDiscoverySessions();
      setSessions(data.sessions);
      setSessionsError(null);
    } catch (err) {
      setSessionsError(errorMessage(err));
    }
  }, []);

  function closeJobSource(jobId: string) {
    const source = sseRef.current.get(jobId);
    if (source) {
      source.close();
      sseRef.current.delete(jobId);
    }
  }

  /** 任务到达终态（成功/失败）后，就地更新 detail 里的 job_status，
      否则消息仍按“运行中”渲染（跑马灯卡在理解需求 + 结果挤成一堆），
      且 anyRunning 会一直为 true 导致输入框被禁用，刷新页面才恢复。 */
  function patchMessageStatus(jobId: string, jobStatus: "succeeded" | "failed") {
    setDetail((previous) => {
      if (!previous) return previous;
      const messages = previous.messages.map((msg) =>
        msg.role === "assistant" && msg.job_id === jobId
          ? { ...msg, job_status: jobStatus }
          : msg,
      );
      return { ...previous, messages };
    });
  }

  function closeDblpSource() {
    const source = dblpSourceRef.current;
    if (source) {
      source.close();
      dblpSourceRef.current = null;
    }
  }

  function refreshDblpState() {
    api
      .dblpIndex()
      .then(setDblp)
      .catch(() => setDblp(null));
  }

  function attachDblpJob(jobId: string) {
    closeDblpSource();
    const source = new EventSource(`/api/jobs/${jobId}/events`);
    dblpSourceRef.current = source;

    source.addEventListener("progress", (event) => {
      try {
        setDblpJob(JSON.parse((event as MessageEvent).data) as JobProgress);
      } catch {
        /* ignore malformed frame */
      }
    });

    const finish = () => {
      closeDblpSource();
      setDblpJob(null);
      refreshDblpState();
    };

    source.addEventListener("done", () => {
      finish();
      pushToast("DBLP 本地索引已就绪");
    });

    source.addEventListener("error", (event) => {
      const raw = (event as MessageEvent).data;
      if (!raw) return;
      finish();
      try {
        const data = JSON.parse(raw) as { message?: string; error?: string };
        pushToast(data.error || data.message || "DBLP 索引更新失败");
      } catch {
        pushToast("DBLP 索引更新失败");
      }
    });
  }

  async function startDblpRefresh() {
    try {
      const started = await api.startDblpRefresh();
      if (started.status === "started" && started.job_id) {
        pushToast("DBLP 索引更新已在后台开始，可继续检索");
        attachDblpJob(started.job_id);
      } else {
        pushToast("DBLP 索引更新已在进行中");
      }
      refreshDblpState();
    } catch (error) {
      pushToast(errorMessage(error));
    }
  }

  function clearStreamState(jobId: string) {
    setStreamText((previous) => {
      const next = { ...previous };
      delete next[jobId];
      return next;
    });
    setAnalysisStage((previous) => {
      const next = { ...previous };
      delete next[jobId];
      return next;
    });
  }

  function connectJob(jobId: string, kind: "search" | "analysis" = "search") {
    if (sseRef.current.has(jobId)) return;
    const source = new EventSource(`/api/jobs/${jobId}/events`);
    sseRef.current.set(jobId, source);

    source.addEventListener("progress", (event) => {
      try {
        const data = JSON.parse((event as MessageEvent).data) as JobProgress;
        setLiveJobs((previous) => ({ ...previous, [jobId]: data }));
      } catch {
        /* ignore malformed frame */
      }
    });

    // 分析任务专属事件：阶段文案 / 文字增量
    source.addEventListener("status", (event) => {
      try {
        const data = JSON.parse((event as MessageEvent).data) as {
          message?: string;
        };
        if (data.message) {
          setAnalysisStage((previous) => ({
            ...previous,
            [jobId]: data.message!,
          }));
        }
      } catch {
        /* ignore malformed frame */
      }
    });

    source.addEventListener("delta", (event) => {
      try {
        const data = JSON.parse((event as MessageEvent).data) as { text?: string };
        if (data.text) {
          setStreamText((previous) => ({
            ...previous,
            [jobId]: (previous[jobId] || "") + data.text,
          }));
        }
      } catch {
        /* ignore malformed frame */
      }
    });

    source.addEventListener("done", (event) => {
      closeJobSource(jobId);
      clearStreamState(jobId);
      setLiveJobs((previous) => {
        const next = { ...previous };
        delete next[jobId];
        return next;
      });
      if (kind === "analysis") {
        try {
          const data = JSON.parse((event as MessageEvent).data) as {
            result?: DiscoveryAnalysisResult;
          };
          if (data.result) {
            setAnalysis((previous) => ({ ...previous, [jobId]: data.result! }));
          }
          patchMessageStatus(jobId, "succeeded");
          void refreshSessions();
        } catch {
          patchMessageStatus(jobId, "failed");
          setJobErrors((previous) => ({
            ...previous,
            [jobId]: "分析结果无法解析",
          }));
        }
        return;
      }
      try {
        const data = JSON.parse((event as MessageEvent).data) as {
          result?: DiscoveryResult;
        };
        if (data.result) {
          setResults((previous) => ({
            ...previous,
            [jobId]: normalizeDiscoveryResult(data.result!),
          }));
        }
        patchMessageStatus(jobId, "succeeded");
        void refreshSessions();
      } catch {
        patchMessageStatus(jobId, "failed");
        setJobErrors((previous) => ({
          ...previous,
          [jobId]: "任务结果无法解析",
        }));
      }
    });

    source.addEventListener("error", (event) => {
      const raw = (event as MessageEvent).data;
      if (!raw) return; // 瞬时网络事件；EventSource 会自动重连
      closeJobSource(jobId);
      clearStreamState(jobId);
      setLiveJobs((previous) => {
        const next = { ...previous };
        delete next[jobId];
        return next;
      });
      patchMessageStatus(jobId, "failed");
      try {
        const data = JSON.parse(raw) as { message?: string; error?: string };
        setJobErrors((previous) => ({
          ...previous,
          [jobId]: data.error || data.message || "任务失败",
        }));
      } catch {
        setJobErrors((previous) => ({ ...previous, [jobId]: "任务失败" }));
      }
      void refreshSessions();
    });
  }

  /** 已完成/失败的任务拉快照补齐结果与错误；运行中的挂 SSE。按任务类型分别恢复。 */
  const hydrateJobs = useCallback(
    (messages: DiscoverySessionMessage[]) => {
      for (const msg of messages) {
        if (msg.role !== "assistant" || !msg.job_id) continue;
        const jobId = msg.job_id;
        const kind: "search" | "analysis" =
          msg.job_kind === "discovery_analysis" ? "analysis" : "search";
        jobSessionRef.current.set(jobId, msg.id);
        if (isRunningStatus(msg.job_status || "")) {
          connectJob(jobId, kind);
          continue;
        }
        if (resultsRef.current[jobId] || analysisRef.current[jobId]) continue;
        api
          .jobSnapshot(jobId)
          .then((snapshot) => {
            if (snapshot.status === "succeeded" && snapshot.result_json) {
              try {
                if (kind === "analysis") {
                  const result = JSON.parse(
                    snapshot.result_json,
                  ) as DiscoveryAnalysisResult;
                  setAnalysis((previous) => ({ ...previous, [jobId]: result }));
                  return;
                }
                const result = normalizeDiscoveryResult(
                  JSON.parse(snapshot.result_json),
                );
                setResults((previous) => ({ ...previous, [jobId]: result }));
              } catch {
                setJobErrors((previous) => ({
                  ...previous,
                  [jobId]: "任务结果无法解析",
                }));
              }
            } else if (
              snapshot.status === "failed" ||
              snapshot.status === "interrupted"
            ) {
              setJobErrors((previous) => ({
                ...previous,
                [jobId]:
                  snapshot.error ||
                  snapshot.message ||
                  JOB_STATUS_LABELS[snapshot.status] ||
                  "任务失败",
              }));
            }
          })
          .catch(() => {
            setJobErrors((previous) => ({
              ...previous,
              [jobId]: "任务状态获取失败",
            }));
          });
      }
    },
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [],
  );

  const openSession = useCallback(
    async (id: string, opts?: { force?: boolean }) => {
      if (!opts?.force && activeIdRef.current === id && detailRef.current) return;
      setActiveId(id);
      saveLocal(LS_ACTIVE, id);
      setDetailLoading(true);
      setDetailError(null);
      setDrawerCid(null);
      try {
        const data = await api.getDiscoverySession(id);
        setDetail(data);
        hydrateJobs(data.messages);
      } catch (err) {
        setDetailError(errorMessage(err));
        setDetail(null);
      } finally {
        setDetailLoading(false);
      }
    },
    [hydrateJobs],
  );

  useEffect(() => {
    void refreshSessions();
    let alive = true;
    api
      .dblpIndex()
      .then((state) => {
        if (!alive) return;
        setDblp(state);
        if (state.refresh_running && state.job_id) attachDblpJob(state.job_id);
      })
      .catch(() => setDblp(null));
    return () => {
      alive = false;
      closeDblpSource();
      sseRef.current.forEach((source) => source.close());
      sseRef.current.clear();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 首次进入：恢复上次会话；带预填（论文详情「查找相关文献」）时改为开新对话
  useEffect(() => {
    const state = location.state as { prefill?: string } | null;
    if (state?.prefill) return;
    const initial = activeIdRef.current;
    if (initial) void openSession(initial, { force: true });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 从论文详情页「查找相关文献」带来的预填：落在一个新对话里。
  // ref 守卫：StrictMode 开发模式会双跑挂载 effect，不挡会创建两个会话。
  const prefillAppliedRef = useRef(false);
  useEffect(() => {
    const state = location.state as { prefill?: string } | null;
    if (!state?.prefill || prefillAppliedRef.current) return;
    prefillAppliedRef.current = true;
    const text = state.prefill;
    navigate(location.pathname, { replace: true, state: null });
    void newChat(text);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const statusSignature = useMemo(() => {
    if (!detail) return "";
    return detail.messages
      .map((msg) =>
        msg.role === "assistant" && msg.job_id
          ? `${msg.job_id}:${liveStatus(liveJobs[msg.job_id], msg.job_status)}`
          : msg.id,
      )
      .join("|");
  }, [detail, liveJobs]);

  // 新消息或状态变化时滚动到底部（贴近底部时才跟随）
  useEffect(() => {
    const node = threadRef.current;
    if (!node) return;
    const nearBottom =
      node.scrollHeight - node.scrollTop - node.clientHeight < 220;
    if (nearBottom) node.scrollTop = node.scrollHeight;
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [statusSignature, detail?.messages.length, detail?.session.id]);

  // 预填 / 编辑 / 换行时自适应输入框高度
  useEffect(() => {
    autosizeTa(taRef.current);
  }, [input, detail?.session.id]);

  function onThreadScroll() {
    const node = threadRef.current;
    if (!node) return;
    setShowDown(node.scrollHeight - node.scrollTop - node.clientHeight > 320);
  }

  function scrollBottom() {
    const node = threadRef.current;
    if (node) node.scrollTo({ top: node.scrollHeight, behavior: "smooth" });
  }

  const anyRunning = useMemo(() => {
    if (!detail) return false;
    return detail.messages.some((msg) => {
      if (msg.role !== "assistant" || !msg.job_id) return false;
      return isRunningStatus(liveStatus(liveJobs[msg.job_id], msg.job_status));
    });
  }, [detail, liveJobs]);

  async function send(raw?: string, opts?: { intent?: "search" }) {
    const text = (raw ?? input).trim();
    if (!text || anyRunning || sending) return;
    setSending(true);
    setInput("");
    try {
      let sid = activeId;
      if (!sid) {
        const created = await api.createDiscoverySession();
        sid = created.id;
        setActiveId(sid);
        saveLocal(LS_ACTIVE, sid);
      }
      // 首轮固定检索；之后按开关：追问走服务端路由，检索强制 intent
      const firstTurn = (detail?.messages.length ?? 0) === 0;
      const intent =
        opts?.intent === "search" || firstTurn
          ? ("search" as const)
          : turnIntent === "search"
            ? ("search" as const)
            : undefined;
      const started = await api.turnDiscoverySession(sid, {
        text,
        intent,
        mode,
      });
      setTurnIntent("analysis"); // 开关一次性：发送后回到追问
      jobSessionRef.current.set(started.job_id, sid);
      await refreshSessions();
      await openSession(sid, { force: true });
      connectJob(started.job_id, started.route);
    } catch (err) {
      pushToast(errorMessage(err));
      setInput(text);
    } finally {
      setSending(false);
    }
  }

  async function newChat(initialInput = "") {
    try {
      const created = await api.createDiscoverySession();
      await refreshSessions();
      setActiveId(created.id);
      saveLocal(LS_ACTIVE, created.id);
      setDetail({ session: created, messages: [] });
      setDetailError(null);
      setInput(initialInput);
      setSideOpen(false);
    } catch (err) {
      pushToast(errorMessage(err));
      setInput(initialInput);
    }
  }

  async function doRename(id: string) {
    const title = renameText.trim();
    setRenameId(null);
    if (!title) return;
    try {
      await api.renameDiscoverySession(id, title);
      await refreshSessions();
      setDetail((previous) =>
        previous && previous.session.id === id
          ? { ...previous, session: { ...previous.session, title } }
          : previous,
      );
    } catch (err) {
      pushToast(errorMessage(err));
    }
  }

  async function doDelete(id: string) {
    setConfirmId(null);
    try {
      await api.deleteDiscoverySession(id);
      await refreshSessions();
      if (activeIdRef.current === id) {
        setActiveId(null);
        saveLocal(LS_ACTIVE, null);
        setDetail(null);
      }
    } catch (err) {
      pushToast(errorMessage(err));
    }
  }

  function findCandidate(
    jobId: string,
    cid: string,
  ):
    | { job: string; candidate: DiscoveryCandidate; query: string }
    | null {
    if (!detail) return null;
    const result = results[jobId];
    const hit = result?.candidates.find((candidate) => candidate.cid === cid);
    if (!hit) return null;
    const msg = detail.messages.find(
      (item) => item.role === "assistant" && item.job_id === jobId,
    );
    return { job: jobId, candidate: hit, query: msg?.content || "" };
  }

  function filterCount(jobId: string): number {
    const result = results[jobId];
    if (!result) return 0;
    const filter = filters[jobId] ?? DEFAULT_FILTERS;
    return result.candidates.filter(
      (candidate) =>
        (!filter.year || String(candidate.year ?? "") === filter.year) &&
        (!filter.ccf ||
          (candidate.ccf_rank || "").toUpperCase() === filter.ccf ||
          (filter.ccf === "other" && !candidate.ccf_rank)) &&
        (!filter.onlyNew || !candidate.in_library),
    ).length;
  }

  function visibleCandidates(jobId: string): DiscoveryCandidate[] {
    const result = results[jobId];
    if (!result) return [];
    const filter = filters[jobId] ?? DEFAULT_FILTERS;
    const filtered = result.candidates.filter(
      (candidate) =>
        (!filter.year || String(candidate.year ?? "") === filter.year) &&
        (!filter.ccf ||
          (candidate.ccf_rank || "").toUpperCase() === filter.ccf ||
          (filter.ccf === "other" && !candidate.ccf_rank)) &&
        (!filter.onlyNew || !candidate.in_library),
    );
    const list = sortCandidates(filtered, sorts[jobId] ?? "composite");
    return list.slice(0, shown[jobId] ?? PAGE_SIZE);
  }

  function rateCandidate(
    jobId: string,
    candidate: DiscoveryCandidate,
    action: DiscoveryFeedbackAction,
  ) {
    setFeedbackByJob((previous) => ({
      ...previous,
      [jobId]: { ...(previous[jobId] || {}), [candidate.cid]: action },
    }));
    pushToast(action === "relevant" ? "已标记为有用" : "已标记为不相关");
    api
      .recordDiscoveryFeedback({
        job_id: jobId,
        items: [
          {
            title: candidate.title,
            action,
            doi: candidate.doi,
            arxiv_id: candidate.arxiv_id,
          },
        ],
      })
      .catch(() => {
        setFeedbackByJob((previous) => {
          const next = { ...(previous[jobId] || {}) };
          delete next[candidate.cid];
          return { ...previous, [jobId]: next };
        });
        pushToast("反馈未记录，请重试");
      });
  }

  /** 候选 → /import 条目；列表批量导入与抽屉单篇导入共用。 */
  function discoveryItem(candidate: DiscoveryCandidate) {
    return {
      title: candidate.title,
      authors: candidate.authors,
      abstract: candidate.abstract,
      venue: candidate.venue,
      venue_name: candidate.venue_name,
      year: candidate.year,
      doi: candidate.doi,
      arxiv_id: candidate.arxiv_id,
      url: candidate.url,
      pdf_url: candidate.pdf_url,
      citation_count: candidate.citation_count,
      sources: candidate.sources,
      score: candidate.score,
      reason: candidate.reason,
      reference_of: candidate.reference_of || undefined,
    };
  }

  async function importSelected(jobId: string, query: string) {
    const result = results[jobId];
    if (!result) return;
    const done = importedCids[jobId] || [];
    const chosen = new Set(selected[jobId] || []);
    const items = result.candidates.filter(
      (candidate) =>
        chosen.has(candidate.cid) &&
        !candidate.in_library &&
        !done.includes(candidate.cid),
    );
    if (items.length === 0) return;
    setImportingJob(jobId);
    try {
      const response = await api.importDiscoveredPapers({
        items: items.map(discoveryItem),
        relevance: relevanceByJob[jobId] || "core",
        query,
        job_id: jobId,
      });
      setImportedCids((previous) => ({
        ...previous,
        [jobId]: [
          ...(previous[jobId] || []),
          ...items.map((candidate) => candidate.cid),
        ],
      }));
      setSkippedByJob((previous) => ({ ...previous, [jobId]: response.skipped }));
      if (response.imported > 0) {
        const text = response.skipped.length
          ? `已把 ${response.imported} 篇文献加入文献库（跳过 ${response.skipped.length} 篇已在库中或写入失败）`
          : `已把 ${response.imported} 篇文献加入文献库`;
        pushToast(
          text,
          { label: "在文献阅读台中查看", onClick: () => navigate("/") },
          8000,
        );
      } else if (response.skipped.length > 0) {
        pushToast("没有导入新文献：所选条目均已在库中或写入失败");
      }
    } catch (error) {
      pushToast(errorMessage(error));
    } finally {
      setImportingJob(null);
    }
  }

  /** 检索结果抽屉：导入当前预览的这一篇（与列表勾选无关，不再静默空转）。 */
  async function importDrawerCandidate(
    jobId: string,
    query: string,
    candidate: DiscoveryCandidate,
  ) {
    setImportingJob(jobId);
    try {
      const response = await api.importDiscoveredPapers({
        items: [discoveryItem(candidate)],
        relevance: relevanceByJob[jobId] || "core",
        query,
        job_id: jobId,
      });
      setImportedCids((previous) => ({
        ...previous,
        [jobId]: [...(previous[jobId] || []), candidate.cid],
      }));
      if (response.imported > 0) {
        pushToast(
          "已把 1 篇文献加入文献库",
          { label: "在文献阅读台中查看", onClick: () => navigate("/") },
          8000,
        );
      } else if (response.skipped.length > 0) {
        pushToast("没有导入新文献：所选条目均已在库中或写入失败");
      }
    } catch (error) {
      pushToast(errorMessage(error));
    } finally {
      setImportingJob(null);
    }
  }

  /** 分析结果里的召回池条目导入：完整候选数据走现有 /import，
      job_id 记为对应的检索任务（来源溯源），重复条目由后端跳过。 */
  async function importPoolEntries(
    jobId: string,
    entries: DiscoveryPoolEntry[],
    relevance: Relevance = "core",
  ) {
    if (entries.length === 0) return;
    const done = poolImported[jobId] || [];
    const items = entries.filter((entry) => !done.includes(entry.n));
    if (items.length === 0) return;
    setPoolImporting(true);
    try {
      const response = await api.importDiscoveredPapers({
        items: items.map((entry) => ({
          title: entry.title,
          authors: entry.authors,
          abstract: entry.abstract,
          venue: entry.venue,
          venue_name: entry.venue_name,
          year: entry.year,
          doi: entry.doi,
          arxiv_id: entry.arxiv_id,
          url: entry.url,
          pdf_url: entry.pdf_url,
          citation_count: entry.citation_count,
          sources: entry.sources,
          score: entry.score,
          reason: entry.reason,
        })),
        relevance,
        job_id: jobId,
      });
      setPoolImported((previous) => ({
        ...previous,
        [jobId]: [...(previous[jobId] || []), ...items.map((entry) => entry.n)],
      }));
      if (response.imported > 0) {
        const text = response.skipped.length
          ? `已把 ${response.imported} 篇文献加入文献库（跳过 ${response.skipped.length} 篇已在库中或写入失败）`
          : `已把 ${response.imported} 篇文献加入文献库`;
        pushToast(
          text,
          { label: "在文献阅读台中查看", onClick: () => navigate("/") },
          8000,
        );
      } else if (response.skipped.length > 0) {
        pushToast("没有导入新文献：所选条目均已在库中或写入失败");
      }
    } catch (error) {
      pushToast(errorMessage(error));
    } finally {
      setPoolImporting(false);
    }
  }

  const drawerHit = drawerCid
    ? findCandidate(drawerCid.jobId, drawerCid.cid)
    : null;

  const grouped = useMemo(() => {
    const q = sideQuery.trim().toLowerCase();
    const list = q
      ? sessions.filter((session) => session.title.toLowerCase().includes(q))
      : sessions;
    return groupSessions(list);
  }, [sessions, sideQuery]);

  function renderResult(
    msg: DiscoverySessionMessage,
    jobId: string,
    result: DiscoveryResult,
  ): ReactNode {
    const selectedCids = selected[jobId] || [];
    const done = importedCids[jobId] || [];
    const importable = result.candidates.filter(
      (candidate) => !candidate.in_library && !done.includes(candidate.cid),
    );
    const importableCids = importable.map((candidate) => candidate.cid);
    const selectedImportable = selectedCids.filter((cid) =>
      importableCids.includes(cid),
    );
    const skipped = skippedByJob[jobId] || [];
    const filter = filters[jobId] ?? DEFAULT_FILTERS;
    const sort = sorts[jobId] ?? "composite";
    const shownCount = shown[jobId] ?? PAGE_SIZE;
    const total = filterCount(jobId);
    const visible = visibleCandidates(jobId);
    const years = candidateYearOptions(result.candidates);
    // 编号 = 池序（与结果块/分析引用 [n] 一致），排序只影响显示顺序不影响编号
    const nByCid = new Map(
      result.candidates.map((candidate, index) => [candidate.cid, index + 1]),
    );

    if (result.candidates.length === 0) {
      const refMode =
        result.plan.mode === "references" && result.plan.reference_paper;
      return (
        <div className="narrow">
          <div className="notice">
            <h3>
              {refMode
                ? `没有在《${result.plan.reference_paper!.title}》的参考文献中找到与主题相关的条目`
                : "没有找到匹配的候选文献"}
            </h3>
            <p>
              {refMode
                ? "可以换个主题表述；OpenAlex 未收录时会自动解析本地 PDF 的参考文献。"
                : "可以换个表述、放宽会议/年份限制，或稍后重试。"}
            </p>
          </div>
        </div>
      );
    }

    const listOpen = resultsListOpen[jobId] ?? true;

    return (
      <div className={`results${listOpen ? " open" : ""}`}>
        <button
          type="button"
          className="proc-head"
          onClick={() =>
            setResultsListOpen((previous) => ({
              ...previous,
              [jobId]: !listOpen,
            }))
          }
        >
          <span className="sum">检索结果 · {total} 篇</span>
          <DownOutlined className="chev" />
        </button>
        {listOpen && (
        <>
        <div className="rbar">
          <label>
            <select
              className="sel"
              value={filter.year}
              onChange={(event) =>
                setFilters((previous) => ({
                  ...previous,
                  [jobId]: { ...filter, year: event.target.value },
                }))
              }
            >
              <option value="">全部年份</option>
              {years.map((year) => (
                <option key={year} value={String(year)}>
                  {year} 年
                </option>
              ))}
            </select>
          </label>
          <label>
            <select
              className="sel"
              value={filter.ccf}
              onChange={(event) =>
                setFilters((previous) => ({
                  ...previous,
                  [jobId]: { ...filter, ccf: event.target.value },
                }))
              }
            >
              <option value="">全部等级</option>
              <option value="A">CCF-A</option>
              <option value="B">CCF-B</option>
              <option value="C">CCF-C</option>
              <option value="other">其它</option>
            </select>
          </label>
          <label>
            <input
              type="checkbox"
              className="chk"
              checked={filter.onlyNew}
              onChange={(event) =>
                setFilters((previous) => ({
                  ...previous,
                  [jobId]: { ...filter, onlyNew: event.target.checked },
                }))
              }
            />
            仅未入库
          </label>
          <label>
            <select
              className="sel"
              value={sort}
              onChange={(event) =>
                setSorts((previous) => ({
                  ...previous,
                  [jobId]: event.target.value as ResultSort,
                }))
              }
            >
              <option value="composite">综合排序</option>
              <option value="score">按相关度</option>
              <option value="year">按年份</option>
            </select>
          </label>
          <span className="rcount">
            {visible.length === total
              ? `${total} 篇`
              : `显示 ${visible.length} / ${total} 篇`}
          </span>
        </div>

        {visible.map((candidate) => {
          const isImported = done.includes(candidate.cid);
          const disabled = candidate.in_library || isImported;
          const isSelected = !disabled && selectedCids.includes(candidate.cid);
          const feedback = (feedbackByJob[jobId] || {})[candidate.cid];
          const ccf = (candidate.ccf_rank || "").toUpperCase();
          return (
            <div
              key={candidate.cid}
              className={`row${isSelected ? " sel" : ""}`}
            >
              <input
                type="checkbox"
                className="chk"
                checked={isSelected}
                disabled={disabled}
                onChange={(event) =>
                  setSelected((previous) => {
                    const current = new Set(previous[jobId] || []);
                    if (event.target.checked) current.add(candidate.cid);
                    else current.delete(candidate.cid);
                    return { ...previous, [jobId]: [...current] };
                  })
                }
              />
              <div className="rbody">
                <div className="rtitle-wrap">
                  <span className="rno">{nByCid.get(candidate.cid)}</span>
                  <button
                    type="button"
                    className="rtitle"
                    onClick={() =>
                      setDrawerCid({ jobId, cid: candidate.cid })
                    }
                    title="查看摘要与详情"
                  >
                    {candidate.title}
                  </button>
                </div>
                <div className="rmeta">
                  <span>{candidate.venue_name || candidate.venue || "未分类"}</span>
                  {candidate.year != null && <span>{candidate.year}</span>}
                  <span className={`ccf ${ccf ? ccf.toLowerCase() : "none"}`}>
                    {candidate.ccf_rank ? `CCF-${candidate.ccf_rank}` : "其它"}
                  </span>
                  {candidate.citation_count != null && (
                    <span>被引 {candidate.citation_count}</span>
                  )}
                  {candidate.score != null && (
                    <span className="rscore">相关度 {candidate.score}</span>
                  )}
                  {candidate.sources.length > 0 && (
                    <span>
                      {candidate.sources
                        .map((source) => SOURCE_LABELS[source] || source)
                        .join(" · ")}
                    </span>
                  )}
                  {candidate.in_library && candidate.library_paper_id && (
                    <Link
                      to={`/papers/${candidate.library_paper_id}`}
                      className="lib-chip in"
                    >
                      <BookOutlined /> 已在库 · 打开
                    </Link>
                  )}
                  {isImported && <span className="lib-chip in">已导入</span>}
                </div>
                {candidate.reason && (
                  <div className="rreason">{candidate.reason}</div>
                )}
              </div>
              <div className="ract">
                <button
                  type="button"
                  className={`icon-btn${feedback === "relevant" ? " on" : ""}`}
                  aria-label="有用"
                  title="有用"
                  onClick={() => rateCandidate(jobId, candidate, "relevant")}
                >
                  <LikeOutlined />
                </button>
                <button
                  type="button"
                  className={`icon-btn neg${
                    feedback === "not_relevant" ? " on" : ""
                  }`}
                  aria-label="不相关"
                  title="不相关"
                  onClick={() =>
                    rateCandidate(jobId, candidate, "not_relevant")
                  }
                >
                  <DislikeOutlined />
                </button>
              </div>
            </div>
          );
        })}

        {visible.length < total && (
          <div className="more-row">
            <button
              className="load-more"
              onClick={() =>
                setShown((previous) => ({
                  ...previous,
                  [jobId]: shownCount + PAGE_SIZE,
                }))
              }
            >
              加载更多（还有 {total - visible.length} 篇）
            </button>
          </div>
        )}

        <div className="mact">
          <IndeterminateCheckbox
            label="全选"
            checked={
              importableCids.length > 0 &&
              selectedImportable.length === importableCids.length
            }
            indeterminate={
              selectedImportable.length > 0 &&
              selectedImportable.length < importableCids.length
            }
            disabled={importableCids.length === 0}
            onChange={(checked) =>
              setSelected((previous) => ({
                ...previous,
                [jobId]: checked ? importableCids : [],
              }))
            }
          />
          <span className="rcount">
            已选 {selectedImportable.length} / 可导入 {importable.length}
          </span>
          <select
            className="sel"
            value={relevanceByJob[jobId] || "core"}
            onChange={(event) =>
              setRelevanceByJob((previous) => ({
                ...previous,
                [jobId]: event.target.value as Relevance,
              }))
            }
          >
            <option value="core">导入为核心</option>
            <option value="boundary">导入为边界</option>
            <option value="demo">导入为 Demo</option>
          </select>
          <button
            className="btn pri"
            disabled={selectedImportable.length === 0 || importingJob === jobId}
            onClick={() => void importSelected(jobId, msg.content)}
          >
            <CheckOutlined /> 加入文献库（{selectedImportable.length}）
          </button>
        </div>

        {skipped.length > 0 && (
          <div className="notice">
            <h3>{skipped.length} 篇未导入</h3>
            <p>
              {skipped.map((item) => `${item.title} — ${item.reason}`).join("；")}
            </p>
          </div>
        )}
        </>
        )}
      </div>
    );
  }

  function openPoolEntry(entry: DiscoveryPoolEntry, jobId: string) {
    setDrawerCid(null);
    setDrawerEntry({ entry, jobId });
  }

  /** 分析任务的助手卡片：运行中（状态 → 流式回答 → 筛选卡片）/ 失败 / 完成。 */
  function renderAnalysisAssistant(msg: DiscoverySessionMessage): ReactNode {
    const jobId = msg.job_id!;
    const live = liveJobs[jobId];
    const status = liveStatus(live, msg.job_status);
    const running = isRunningStatus(status);
    const error = jobErrors[jobId];
    const result = analysis[jobId];

    if (running) {
      const stage = analysisStage[jobId] || live?.message || "理解问题…";
      const text = streamText[jobId] || "";
      return (
        <div key={msg.id} className="acard running">
          <div className="astatus">
            <span className="spinner" />
            <span>{stage}</span>
          </div>
          {text && (
            <div className="aanswer streaming">
              <MarkdownArticle markdown={text} />
            </div>
          )}
        </div>
      );
    }
    if (error) {
      return (
        <div key={msg.id} className="proc done fail open">
          <div className="proc-head">
            <CloseOutlined />
            <span className="sum">{JOB_STATUS_LABELS.failed || "分析失败"}</span>
          </div>
          <div className="proc-body">
            <div className="notice err">
              <h3>分析失败</h3>
              <p>{error}</p>
            </div>
          </div>
        </div>
      );
    }
    if (!result) return null;
    return (
      <AnalysisCard
        key={msg.id}
        result={result}
        importing={poolImporting}
        importedNs={poolImported[result.pool_job_id] || []}
        defaultListOpen={false} // 追问轮的论文列表默认收起，点击标题展开
        onImport={(entries, relevance) =>
          void importPoolEntries(result.pool_job_id, entries, relevance)
        }
        onOpenPaper={(entry) => openPoolEntry(entry, result.pool_job_id)}
      />
    );
  }

  function renderAssistant(msg: DiscoverySessionMessage): ReactNode {
    if (!msg.job_id) return null;
    if (msg.job_kind === "discovery_analysis") {
      return renderAnalysisAssistant(msg);
    }
    const jobId = msg.job_id;
    const live = liveJobs[jobId];
    const status = liveStatus(live, msg.job_status);
    const result = results[jobId];
    const error = jobErrors[jobId];
    const running = isRunningStatus(status);
    const open = !!procOpen[jobId];

    const procSummary = error
      ? JOB_STATUS_LABELS[status] || "失败"
      : running
        ? `${STAGE_LABELS[live?.stage || ""] || live?.stage || "准备"} · ${
            live?.message || "正在检索…"
          }`
        : result
          ? `已完成 · 候选 ${result.stats.reranked ?? result.candidates.length} · 展示 ${
              result.candidates.length
            } · ${MODE_LABELS[result.mode || "deep"]}模式`
          : JOB_STATUS_LABELS.succeeded;

    const rankField = result ? planRankField(result.plan) : null;

    return (
      <div key={msg.id}>
        {running ? (
          <div className="narrow">
            <div className="proc">
              <div className="proc-body running">
                <div className="pbar">
                  <i style={{ width: `${live?.progress ?? 4}%` }} />
                </div>
                <div className="steps">
                {runningSteps(live?.stage).map((step, i, arr) => (
                  <div
                    key={step.key}
                    className={`step ${step.state}${
                      i === arr.length - 1 ? " last" : ""
                    }`}
                  >
                    <span className="dot">
                      {step.state === "done" ? (
                        <CheckOutlined />
                      ) : step.state === "pending" ? (
                        i + 1
                      ) : (
                        ""
                      )}
                    </span>
                    <div>
                      <div className="lbl">{step.label}</div>
                      {step.state === "active" && live?.message && (
                        <div className="sub">{live.message}</div>
                      )}
                    </div>
                  </div>
                ))}
              </div>
              <p className="note-line">后台运行中，切换到文献阅读台不会中断任务</p>
            </div>
          </div>
          </div>
        ) : (
          <div className={`proc done${open ? " open" : ""}${error ? " fail" : ""}`}>
            <button
              type="button"
              className="proc-head"
              onClick={() =>
                setProcOpen((previous) => ({ ...previous, [jobId]: !open }))
              }
            >
              {error ? <CloseOutlined /> : <CheckOutlined />}
              <span className="sum">{procSummary}</span>
              <DownOutlined className="chev" />
            </button>

            {open && (
              <div className="proc-body">
                {error ? (
                  <div className="notice err">
                    <h3>任务失败</h3>
                    <p>{error}</p>
                  </div>
                ) : result ? (
                  <>
                    <div>
                      <p className="plabel">检索计划</p>
                      <div className="chips">
                        {result.plan.mode === "references" &&
                        result.plan.reference_paper ? (
                          <>
                            <span className="chip acc">参考文献</span>
                            <Link
                              className="chip acc"
                              to={`/papers/${result.plan.reference_paper.id}`}
                            >
                              《{result.plan.reference_paper.title}》
                            </Link>
                          </>
                        ) : (
                          <>
                            {planVenueList(result.plan).map((abbr) => (
                              <button
                                key={abbr}
                                type="button"
                                className="chip acc"
                                title="点击按该会议重跑"
                                onClick={() =>
                                  send(chipQuery(result.plan, "venue", abbr))
                                }
                              >
                                {abbr}
                              </button>
                            ))}
                            {!planVenueList(result.plan).length && !rankField && (
                              <span className="chip acc">不限会议</span>
                            )}
                            {!planVenueList(result.plan).length &&
                              rankField?.rank && (
                                <button
                                  type="button"
                                  className="chip acc"
                                  title="点击按该等级重跑"
                                  onClick={() =>
                                    send(chipQuery(result.plan, "rankField"))
                                  }
                                >
                                  {rankField.rank}
                                </button>
                              )}
                            {!planVenueList(result.plan).length &&
                              rankField?.field && (
                                <button
                                  type="button"
                                  className="chip acc"
                                  title="点击按该领域重跑"
                                  onClick={() =>
                                    send(chipQuery(result.plan, "rankField"))
                                  }
                                >
                                  {rankField.field}
                                </button>
                              )}
                            {planYearText(result.plan) && (
                              <button
                                type="button"
                                className="chip acc"
                                title="点击按该年份区间重跑"
                                onClick={() =>
                                  send(chipQuery(result.plan, "years"))
                                }
                              >
                                {planYearText(result.plan)}
                              </button>
                            )}
                            {(result.plan.constraints ?? []).map((constraint) => (
                              <button
                                key={constraint}
                                type="button"
                                className="chip acc"
                                title="点击带上该约束重跑"
                                onClick={() =>
                                  send(
                                    chipQuery(
                                      result.plan,
                                      "constraint",
                                      constraint,
                                    ),
                                  )
                                }
                              >
                                {constraint}
                              </button>
                            ))}
                          </>
                        )}
                        {result.plan.keywords.map((keyword) => (
                          <span key={keyword} className="chip kw">
                            {keyword}
                          </span>
                        ))}
                      </div>
                      {result.plan.topic && (
                        <p className="topic">{result.plan.topic}</p>
                      )}
                    </div>

                    {result.attempts.length > 0 && (
                      <div>
                        <p className="plabel">数据来源</p>
                        <div className="chips">
                          {result.attempts.map((attempt, index) => (
                            <span
                              key={`${attempt.source}-${index}`}
                              className={`att att-${attempt.status}`}
                              title={attempt.detail || undefined}
                            >
                              <i />
                              {attempt.label} ·{" "}
                              {ATTEMPT_LABELS[attempt.status] || attempt.status}
                              {attempt.count ? ` ${attempt.count} 篇` : ""}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}

                    {result.funnel && funnelSteps(result.funnel).length > 0 && (
                      <div>
                        <p className="plabel">漏斗</p>
                        <div className="funnel">
                          {funnelSteps(result.funnel).map((step, index) => {
                            const sp = step.indexOf(" ");
                            const label = sp === -1 ? step : step.slice(0, sp);
                            const rest = sp === -1 ? null : step.slice(sp + 1);
                            return (
                              <span key={step}>
                                {index > 0 && <i> → </i>}
                                <span>{label}</span>
                                {rest != null && <b> {rest}</b>}
                              </span>
                            );
                          })}
                          {(result.funnel.budget_exceeded?.length ?? 0) > 0 && (
                            <span
                              style={{ color: "var(--amber)" }}
                              title={`超时跳过阶段：${result.funnel?.budget_exceeded?.join("、")}`}
                            >
                              <i> → </i>超时跳过：
                              {result.funnel?.budget_exceeded?.join("、")}
                            </span>
                          )}
                        </div>
                      </div>
                    )}

                    {result.trace && result.trace.length > 0 && (
                      <div>
                        <p className="plabel">执行轨迹</p>
                        <div className="trace">
                          {result.trace.map((step) => (
                            <Fragment key={step.step}>
                              <span className="no">{step.step}</span>
                              <span
                                className={`act${
                                  step.action === "budget_exceeded"
                                    ? " is-budget"
                                    : ""
                                }`}
                              >
                                {TRACE_ACTION_LABELS[step.action] || step.action}
                              </span>
                              <span className="dt" title={step.detail}>
                                {step.detail}
                              </span>
                              <span className="ms">
                                {[
                                  step.added != null ? `+${step.added}` : null,
                                  step.ms != null ? `${step.ms}ms` : null,
                                ]
                                  .filter(Boolean)
                                  .join(" · ")}
                              </span>
                            </Fragment>
                          ))}
                        </div>
                      </div>
                    )}

                    {result.warnings && result.warnings.length > 0 && (
                      <div className="warn">
                        <InfoCircleOutlined />
                        <span>{result.warnings.join("；")}</span>
                      </div>
                    )}
                  </>
                ) : (
                  <span className="muted">没有可展示的执行细节</span>
                )}
              </div>
            )}
          </div>
        )}

        {result && renderResult(msg, jobId, result)}
      </div>
    );
  }

  const messages = detail?.messages ?? [];
  const hasThread = messages.length > 0;
  // 输入意图：首轮固定检索；之后跟随一次性开关
  const searchIntent =
    messages.length === 0 || turnIntent === "search";

  const composerNode = (
    <div className="composer">
      <textarea
        ref={taRef}
        rows={1}
        value={input}
        onChange={(event) => {
          setInput(event.target.value);
          autosizeTa(event.currentTarget);
        }}
        onKeyDown={(event) => {
          if (event.key !== "Enter") return;
          // 中文输入法选词确认的 Enter 不算发送
          if (event.nativeEvent.isComposing || event.keyCode === 229) return;
          if (event.ctrlKey || event.metaKey) {
            // Ctrl/Cmd+Enter 也换行：浏览器默认不插换行符，手动补一个
            event.preventDefault();
            const ta = event.currentTarget;
            const start = ta.selectionStart ?? input.length;
            const end = ta.selectionEnd ?? start;
            setInput(`${input.slice(0, start)}\n${input.slice(end)}`);
            requestAnimationFrame(() => {
              if (taRef.current) {
                taRef.current.selectionStart = start + 1;
                taRef.current.selectionEnd = start + 1;
                autosizeTa(taRef.current);
              }
            });
            return;
          }
          if (!event.shiftKey) {
            // Enter 提交；Shift+Enter 换行走 textarea 原生行为
            event.preventDefault();
            void send();
          }
        }}
        placeholder={
          searchIntent
            ? "描述检索需求，如：从 ICSE 2025 找异常检测相关论文（Enter 发送，Shift/Ctrl+Enter 换行）"
            : "针对本次结果追问，如：只看 2024 年的、哪些用了大模型（Enter 发送，Shift/Ctrl+Enter 换行）"
        }
        disabled={anyRunning || sending}
      />
      <div className="composer-bar">
        {messages.length > 0 && (
          <select
            className="sel"
            aria-label="发送意图"
            value={turnIntent}
            disabled={sending}
            onChange={(event) =>
              setTurnIntent(event.target.value as "analysis" | "search")
            }
          >
            <option value="analysis">追问</option>
            <option value="search">检索</option>
          </select>
        )}
        <select
          className="sel"
          aria-label="检索深度"
          value={mode}
          disabled={sending || !searchIntent}
          title={searchIntent ? undefined : "检索深度只对检索生效"}
          onChange={(event) => {
            const value = event.target.value as DiscoveryRunMode;
            setMode(value);
            saveLocal(LS_MODE, value);
          }}
        >
          {MODE_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
        <span className="chint">
          {searchIntent
            ? modeHint(mode)
            : "精确条件自动筛选 · 语义问题直接回答"}
        </span>
        <button
          className="send"
          disabled={anyRunning || sending || !input.trim()}
          onClick={() => void send()}
          aria-label="发送"
        >
          <SendOutlined />
        </button>
      </div>
    </div>
  );

  function renderEmptyState(): ReactNode {
    return (
      <div className="empty">
        <span className="empty-icon">
          <CompassOutlined />
        </span>
        <h1>想找什么文献？</h1>
        <p>
          描述你想找的文献：关键词、会议、年份，或一句具体要求。系统会解析意图，
          检索 DBLP、OpenAlex、会议官网、Semantic Scholar 与 arXiv，再由大模型筛选排序，
          结果可一键加入文献阅读台。
        </p>
        {composerNode}
        <div className="sugs">
          {PREFILL_SUGGESTIONS.map((sug) => (
            <button
              key={sug.title}
              type="button"
              className="sug"
              onClick={() => void send(sug.query)}
            >
              <b>{sug.title}</b>
              <span>{sug.query}</span>
            </button>
          ))}
        </div>
        <div className="cfoot">
          Enter 发送 · Shift/Ctrl+Enter 换行 · 检索在后台运行，切换工作台不会中断
        </div>
      </div>
    );
  }

  const sidebarNode = (
    <aside
      className={`search-side${collapsed ? " rail" : ""}${sideOpen ? " open" : ""}`}
    >
      <div className="side-in">
        {collapsed ? (
          <>
            <Link
              to="/"
              className="brand"
              aria-label="PaperLens 文献阅读台"
              onClick={() => setSideOpen(false)}
            >
              <span className="brand-mark">P</span>
            </Link>
            <button
              type="button"
              className="icon-btn"
              aria-label="展开会话列表"
              title="展开会话列表"
              onClick={() => {
                setCollapsed(false);
                saveLocal(LS_COLLAPSED, "0");
              }}
            >
              <MenuUnfoldOutlined />
            </button>
            <WorkspaceSwitch vert />
            <button
              type="button"
              className="icon-btn"
              aria-label="新对话"
              title="新对话"
              onClick={() => void newChat()}
            >
              <PlusOutlined />
            </button>
          </>
        ) : (
          <>
            <SideHead
              subtitle="论文搜索"
              brandTitle="返回首页"
              collapseTitle="收起会话列表"
              onBrandClick={() => setSideOpen(false)}
              onCollapse={() => {
                setCollapsed(true);
                saveLocal(LS_COLLAPSED, "1");
              }}
            />

            <WorkspaceSwitch />

            <button
              type="button"
              className="new-chat"
              onClick={() => void newChat()}
            >
              <PlusOutlined /> 新对话
            </button>

            <div className="side-search">
              <SearchOutlined />
              <input
                value={sideQuery}
                onChange={(event) => setSideQuery(event.target.value)}
                placeholder="搜索会话"
              />
            </div>

            <nav className="slist" aria-label="会话列表">
              {sessionsError && (
                <div className="notice err">
                  <h3>会话列表加载失败</h3>
                  <p>{sessionsError}</p>
                </div>
              )}
              {!sessionsError && sessions.length === 0 && (
                <p className="side-note">还没有会话。发起一次检索，或点「新对话」。</p>
              )}
              {grouped.map((group) => (
                <div key={group.key} className="sgroup">
                  <h4>{group.label}</h4>
                  {group.sessions.map((session) => {
                    if (renameId === session.id) {
                      return (
                        <div className="sitem-wrap" key={session.id}>
                          <input
                            className="rename"
                            autoFocus
                            value={renameText}
                            onChange={(event) => setRenameText(event.target.value)}
                            onKeyDown={(event) => {
                              if (event.key === "Enter") void doRename(session.id);
                              else if (event.key === "Escape") setRenameId(null);
                            }}
                          />
                        </div>
                      );
                    }
                    if (confirmId === session.id) {
                      return (
                        <div className="confirm" key={session.id}>
                          <div>删除「{session.title}」？消息一并删除。</div>
                          <div className="row">
                            <button
                              className="btn sm danger"
                              onClick={() => void doDelete(session.id)}
                            >
                              删除
                            </button>
                            <button
                              className="btn sm"
                              onClick={() => setConfirmId(null)}
                            >
                              取消
                            </button>
                          </div>
                        </div>
                      );
                    }
                    return (
                      <div className="sitem-wrap" key={session.id}>
                        <div
                          role="button"
                          tabIndex={0}
                          className={`sitem${activeId === session.id ? " on" : ""}`}
                          onClick={() => {
                            void openSession(session.id);
                            setSideOpen(false);
                          }}
                          onKeyDown={(event) => {
                            if (event.key === "Enter" || event.key === " ") {
                              event.preventDefault();
                              void openSession(session.id);
                              setSideOpen(false);
                            }
                          }}
                          title={session.title}
                        >
                          {session.running && <span className="spinner" />}
                          <span className="t">{session.title}</span>
                          <button
                            type="button"
                            className="icon-btn"
                            title="更多"
                            aria-label="更多操作"
                            aria-expanded={menuId === session.id}
                            onClick={(event) => {
                              event.stopPropagation();
                              setMenuId(menuId === session.id ? null : session.id);
                            }}
                          >
                            <MoreOutlined />
                          </button>
                        </div>
                        {menuId === session.id && (
                          <div className="sacts">
                            <button
                              type="button"
                              className="ghost-mini"
                              onClick={() => {
                                setMenuId(null);
                                setRenameId(session.id);
                                setRenameText(session.title);
                              }}
                            >
                              <EditOutlined /> 重命名
                            </button>
                            <button
                              type="button"
                              className="ghost-mini danger"
                              disabled={session.running}
                              title={session.running ? "运行中的会话不可删除" : undefined}
                              onClick={() => {
                                setMenuId(null);
                                setConfirmId(session.id);
                              }}
                            >
                              <DeleteOutlined /> 删除
                            </button>
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              ))}
            </nav>

            {dblp && (
              <div className="side-foot dblp">
                {dblpJob ? (
                  <>
                    <span className="t">
                      <DatabaseOutlined />
                      <span>
                        DBLP 索引 · {DBLP_STAGE_LABELS[dblpJob.stage] || dblpJob.stage}
                      </span>
                    </span>
                    <div className="pbar">
                      <i style={{ width: `${dblpJob.progress ?? 0}%` }} />
                    </div>
                  </>
                ) : (
                  <>
                    <span className="t">
                      <DatabaseOutlined />
                      <span>{dblpStatusText(dblp)}</span>
                    </span>
                    <button
                      className="btn"
                      onClick={() => void startDblpRefresh()}
                      disabled={dblp.refresh_running}
                    >
                      {dblp.index.status === "missing" ? "立即下载构建" : "更新"}
                    </button>
                    <span className="dblp-age">
                      {dblpAgeText(dblp.index)
                        ? `上次更新 ${dblpAgeText(dblp.index)}`
                        : ""}
                    </span>
                  </>
                )}
              </div>
            )}
          </>
        )}
      </div>
    </aside>
  );

  return (
    <div className={`search-shell${collapsed ? " collapsed" : ""}`}>
      {sidebarNode}

      <main className="search-main">
        <div className="main-in">
          <header className="topbar">
            <button
              type="button"
              className="icon-btn menu-btn"
              aria-label="打开会话列表"
              onClick={() => setSideOpen(true)}
            >
              <MenuOutlined />
            </button>
            <span className="ttl">{detail?.session.title || "论文搜索"}</span>
            {anyRunning && <span className="pulse" />}
          </header>

          {detailLoading && !detail ? (
            <div className="empty">
              <div className="spinner" />
            </div>
          ) : detailError ? (
            <div className="empty">
              <div className="notice err">
                <h3>会话加载失败</h3>
                <p>{detailError}</p>
              </div>
              <button
                className="btn"
                onClick={() =>
                  activeId && void openSession(activeId, { force: true })
                }
              >
                重试
              </button>
            </div>
          ) : !hasThread ? (
            renderEmptyState()
          ) : (
            <>
              <div className="thread-wrap">
                <div
                  className="thread"
                  ref={threadRef}
                  onScroll={onThreadScroll}
                >
                  <div className="thread-in">
                    {messages.map((msg) =>
                      msg.role === "user" ? (
                        <div className="msg-user" key={msg.id}>
                          <div className="bubble">{msg.content}</div>
                          <div className="uact">
                            <button
                              type="button"
                              className="ghost-mini"
                              onClick={() => void copyText(msg.content)}
                            >
                              <CopyOutlined /> 复制
                            </button>
                            <button
                              type="button"
                              className="ghost-mini"
                              onClick={() => editQuery(msg.content)}
                            >
                              <EditOutlined /> 编辑
                            </button>
                          </div>
                        </div>
                      ) : (
                        renderAssistant(msg)
                      ),
                    )}
                  </div>
                </div>
                {showDown && (
                  <button
                    type="button"
                    className="to-bottom"
                    onClick={scrollBottom}
                    aria-label="回到底部"
                  >
                    <ArrowDownOutlined />
                  </button>
                )}
              </div>
              <div className="composer-wrap">{composerNode}</div>
            </>
          )}
        </div>
      </main>

      {drawerHit && (
        <>
          <button
            className="mask"
            onClick={() => setDrawerCid(null)}
            aria-label="关闭预览"
          />
          <aside className="drawer">
            <div className="drawer-top">
              <span>论文预览</span>
              <button
                type="button"
                className="icon-btn"
                aria-label="关闭"
                onClick={() => setDrawerCid(null)}
              >
                <CloseOutlined />
              </button>
            </div>
            <div className="drawer-in">
              <div className="rmeta">
                <span>
                  {drawerHit.candidate.venue_name ||
                    drawerHit.candidate.venue ||
                    "未分类"}
                </span>
                {drawerHit.candidate.year != null && (
                  <span>{drawerHit.candidate.year}</span>
                )}
                <span
                  className={`ccf ${
                    (drawerHit.candidate.ccf_rank || "none").toLowerCase()
                  }`}
                >
                  {drawerHit.candidate.ccf_rank
                    ? `CCF-${drawerHit.candidate.ccf_rank}`
                    : "其它"}
                </span>
                {drawerHit.candidate.citation_count != null && (
                  <span>被引 {drawerHit.candidate.citation_count}</span>
                )}
                {drawerHit.candidate.score != null && (
                  <span className="rscore">
                    相关度 {drawerHit.candidate.score}
                  </span>
                )}
              </div>
              <h2>{drawerHit.candidate.title}</h2>
              {drawerHit.candidate.authors.length > 0 && (
                <div className="authors">
                  {authorsText(drawerHit.candidate.authors, 6)}
                </div>
              )}
              <div>
                <h3>摘要</h3>
                <p>{drawerHit.candidate.abstract || "（未获取到摘要）"}</p>
              </div>
              {drawerHit.candidate.reason && (
                <div>
                  <h3>入选理由</h3>
                  <p className="muted">{drawerHit.candidate.reason}</p>
                </div>
              )}
              {drawerHit.candidate.sources.length > 0 && (
                <div>
                  <h3>来源</h3>
                  <p className="muted">
                    {drawerHit.candidate.sources
                      .map((source) => SOURCE_LABELS[source] || source)
                      .join(" · ")}
                  </p>
                </div>
              )}
            </div>
            <div className="drawer-foot">
              {drawerHit.candidate.in_library &&
              drawerHit.candidate.library_paper_id ? (
                <button
                  className="btn pri"
                  onClick={() =>
                    navigate(`/papers/${drawerHit.candidate!.library_paper_id}`)
                  }
                >
                  <BookOutlined /> 在文献阅读台中打开
                </button>
              ) : (
                <button
                  className="btn pri"
                  disabled={
                    importingJob === drawerHit.job ||
                    (importedCids[drawerHit.job] || []).includes(
                      drawerHit.candidate.cid,
                    )
                  }
                  onClick={async () => {
                    await importDrawerCandidate(
                      drawerHit.job,
                      drawerHit.query,
                      drawerHit.candidate,
                    );
                    setDrawerCid(null);
                  }}
                >
                  <CheckOutlined /> 加入文献库
                </button>
              )}
              {drawerHit.candidate.url && (
                <a
                  className="btn"
                  href={drawerHit.candidate.url}
                  target="_blank"
                  rel="noreferrer"
                >
                  <LinkOutlined /> 原文链接
                </a>
              )}
            </div>
          </aside>
        </>
      )}

      {!drawerHit && drawerEntry && (
        <>
          <button
            className="mask"
            onClick={() => setDrawerEntry(null)}
            aria-label="关闭预览"
          />
          <aside className="drawer">
            <div className="drawer-top">
              <span>论文预览</span>
              <button
                type="button"
                className="icon-btn"
                aria-label="关闭"
                onClick={() => setDrawerEntry(null)}
              >
                <CloseOutlined />
              </button>
            </div>
            <div className="drawer-in">
              <div className="rmeta">
                <span>
                  {drawerEntry.entry.venue_name ||
                    drawerEntry.entry.venue ||
                    "未分类"}
                </span>
                {drawerEntry.entry.year != null && (
                  <span>{drawerEntry.entry.year}</span>
                )}
                <span
                  className={`ccf ${
                    (drawerEntry.entry.ccf_rank || "none").toLowerCase()
                  }`}
                >
                  {drawerEntry.entry.ccf_rank
                    ? `CCF-${drawerEntry.entry.ccf_rank}`
                    : "其它"}
                </span>
                {drawerEntry.entry.citation_count != null && (
                  <span>被引 {drawerEntry.entry.citation_count}</span>
                )}
                {drawerEntry.entry.score != null && (
                  <span className="rscore">
                    相关度 {drawerEntry.entry.score}
                  </span>
                )}
              </div>
              <h2>{drawerEntry.entry.title}</h2>
              {drawerEntry.entry.authors.length > 0 && (
                <div className="authors">
                  {authorsText(drawerEntry.entry.authors, 6)}
                </div>
              )}
              <div>
                <h3>摘要</h3>
                <p>{drawerEntry.entry.abstract || "（未获取到摘要）"}</p>
              </div>
              {drawerEntry.entry.reason && (
                <div>
                  <h3>入选理由</h3>
                  <p className="muted">{drawerEntry.entry.reason}</p>
                </div>
              )}
              {drawerEntry.entry.sources.length > 0 && (
                <div>
                  <h3>来源</h3>
                  <p className="muted">
                    {drawerEntry.entry.sources
                      .map((source) => SOURCE_LABELS[source] || source)
                      .join(" · ")}
                  </p>
                </div>
              )}
            </div>
            <div className="drawer-foot">
              {(poolImported[drawerEntry.jobId] || []).includes(
                drawerEntry.entry.n,
              ) ? (
                <span className="lib-chip in">已导入</span>
              ) : (
                <button
                  className="btn pri"
                  disabled={poolImporting}
                  onClick={async () => {
                    await importPoolEntries(drawerEntry.jobId, [
                      drawerEntry.entry,
                    ]);
                    setDrawerEntry(null);
                  }}
                >
                  <CheckOutlined /> 加入文献库
                </button>
              )}
              {drawerEntry.entry.url && (
                <a
                  className="btn"
                  href={drawerEntry.entry.url}
                  target="_blank"
                  rel="noreferrer"
                >
                  <LinkOutlined /> 原文链接
                </a>
              )}
            </div>
          </aside>
        </>
      )}

      {toasts.length > 0 && (
        <div className="toasts">
          {toasts.map((t) => (
            <div className="toast" key={t.id}>
              <span>{t.text}</span>
              {t.action && (
                <button
                  onClick={() => {
                    t.action!.onClick();
                    dismissToast(t.id);
                  }}
                >
                  {t.action.label}
                </button>
              )}
            </div>
          ))}
        </div>
      )}

      <div className="guide">
        {guideOpen && (
          <div className="guide-card">
            <h3>
              <QuestionOutlined /> 使用说明
            </h3>
            <ol>
              <li>用一句话描述想找的文献（关键词 / 会议 / 年份均可）。</li>
              <li>选择检索深度：快速 / 均衡 / 深入（深入会做引用扩展）。</li>
              <li>在结果里按有用 / 不相关反馈，勾选后一键加入文献库。</li>
              <li>检索在后台运行，切换工作台不会中断。</li>
            </ol>
            <p>数据来自 DBLP、OpenAlex、会议官网、Semantic Scholar 与 arXiv。</p>
          </div>
        )}
        <button
          type="button"
          className="guide-btn"
          aria-label="使用说明"
          onClick={() => setGuideOpen((previous) => !previous)}
        >
          {guideOpen ? <CloseOutlined /> : <QuestionOutlined />}
        </button>
      </div>
    </div>
  );
}
