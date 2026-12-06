import {
  CheckOutlined,
  CompassOutlined,
  DislikeOutlined,
  LikeOutlined,
  LinkOutlined,
  LoadingOutlined,
  SendOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Checkbox,
  Input,
  Modal,
  Progress,
  Segmented,
  Select,
  Tag,
} from "antd";
import { useEffect, useRef, useState, type ReactElement } from "react";
import { Link } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { authorsText } from "../lib/format";
import type {
  DiscoveryCandidate,
  DiscoveryFeedbackAction,
  DiscoveryFunnel,
  DiscoveryPlan,
  DiscoveryResult,
  DiscoveryRunMode,
  DiscoveryTraceStep,
  DblpRefreshState,
  JobProgress,
  Relevance,
} from "../types";

const STAGE_LABELS: Record<string, string> = {
  queued: "排队",
  parsing: "理解需求",
  reading_references: "读取参考文献",
  searching: "检索来源",
  merging: "合并去重",
  ranking: "智能排序",
  done: "完成",
};

const DBLP_STAGE_LABELS: Record<string, string> = {
  queued: "排队",
  download: "下载 dump",
  parse: "解析建库",
  done: "完成",
};

const DBLP_STATUS_LABELS: Record<DblpRefreshState["index"]["status"], string> = {
  missing: "未构建",
  stale: "已过期",
  ready: "已就绪",
};

const SOURCE_LABELS: Record<string, string> = {
  openalex: "OpenAlex",
  conference: "会议官网",
  semantic_scholar: "S2",
  arxiv: "arXiv",
  references: "引文",
};

const ATTEMPT_LABELS: Record<string, string> = {
  ok: "成功",
  empty: "无结果",
  error: "失败",
  rate_limited: "限流",
  skipped: "跳过",
};

const MODE_OPTIONS: { value: DiscoveryRunMode; label: string }[] = [
  { value: "quick", label: "快速" },
  { value: "balanced", label: "均衡" },
  { value: "deep", label: "深入" },
];

const TRACE_ACTION_LABELS: Record<string, string> = {
  plan: "解析需求",
  crawler: "拆分子查询",
  crawler_fallback: "单查询回退",
  subquery_recall: "子查询召回",
  followup: "追问补缺口",
  followup_fallback: "追问不可用",
  expand: "引用扩展",
  enrich: "字段富集",
  select: "模型筛选",
  budget_exceeded: "预算跳过",
};

const SUGGESTIONS = [
  "从 INFOCOM 2026 中找到核心内容采用了智能体（agent）的工作",
  "2025 年以来 LLM agent 与数据系统结合的代表性论文",
  "帮我找几篇 agentic RAG / agentic memory 方向的综述",
];

interface UserEntry {
  id: string;
  kind: "user";
  text: string;
}

interface AssistantEntry {
  id: string;
  kind: "assistant";
  query: string;
  status: "running" | "done" | "error";
  job: JobProgress | null;
  jobId: string | null;
  result: DiscoveryResult | null;
  error: string | null;
}

type Entry = UserEntry | AssistantEntry;

interface Props {
  open: boolean;
  onClose: () => void;
  onImported: () => void;
}

function assistantSummary(entry: AssistantEntry): string {
  if (!entry.result) return "";
  const plan = entry.result.plan;
  const venue = plan.venue_name
    ? `（${plan.venue_name}${plan.venue_year ? ` ${plan.venue_year}` : ""}）`
    : "";
  const titles = entry.result.candidates
    .slice(0, 6)
    .map((candidate) => candidate.title)
    .join("；");
  if (plan.mode === "references" && plan.reference_paper) {
    return `筛选《${plan.reference_paper.title}》的参考文献：「${entry.query}」，${plan.topic || "无主题约束"}；候选 ${entry.result.candidates.length} 篇${titles ? `：${titles}` : ""}`;
  }
  return `检索「${entry.query}」：${plan.topic || ""}${venue}；候选 ${entry.result.candidates.length} 篇${titles ? `：${titles}` : ""}`;
}

/** 计划里的会议缩写；旧结果只有 venue_name，作兜底。 */
function planVenueList(plan: DiscoveryPlan): string[] {
  if (plan.venues?.length) return plan.venues;
  return plan.venue_name ? [plan.venue_name] : [];
}

function planYearText(plan: DiscoveryPlan): string {
  const from = plan.year_from ?? null;
  const to = plan.year_to ?? null;
  if (from && to && from !== to) return `${from}到${to}年`;
  if (from) return `${from}年`;
  return "";
}

/** B′ 计划（§8.3）的等级/领域；无具体会议时以「CCF-A · database」样式展示。 */
function planRankField(plan: DiscoveryPlan): { rank: string; field: string } | null {
  const rank = (plan.venue_rank ?? "").trim();
  const field = (plan.venue_field ?? "").trim();
  if (!rank && !field) return null;
  return { rank: rank ? `CCF-${rank.toUpperCase()}` : "", field };
}

/** chip 修正文本：以计划为底、按点击槽位替换，回填查询框重跑（不做原地编辑）。 */
function chipQuery(
  plan: DiscoveryPlan,
  kind: "venue" | "years" | "constraint" | "rankField",
  value?: string,
): string {
  const parts: string[] = [];
  const rankField = planRankField(plan);
  if (kind === "venue") {
    if (value) parts.push(value);
  } else {
    parts.push(...planVenueList(plan));
    if (rankField) {
      if (rankField.rank) parts.push(rankField.rank);
      if (rankField.field) parts.push(rankField.field);
    }
  }
  const years = planYearText(plan);
  if (years) parts.push(years);
  const keywords = plan.keywords ?? [];
  parts.push(...keywords);
  if (plan.topic && !keywords.includes(plan.topic)) parts.push(plan.topic);
  if (kind === "constraint" && value) parts.push(value);
  return parts.filter(Boolean).join(" ").trim();
}

/** 漏斗数字条；旧结果没有 funnel 时返回空。 */
function funnelSteps(funnel: DiscoveryFunnel): string[] {
  const steps: string[] = [];
  if (funnel.enumerated != null) steps.push(`枚举 ${funnel.enumerated}`);
  if (funnel.merged != null) steps.push(`合并 ${funnel.merged}`);
  if (funnel.enriched != null) {
    const cache = funnel.enrich_cache_hits
      ? `（缓存 ${funnel.enrich_cache_hits}）`
      : "";
    steps.push(`富集 ${funnel.enriched}${cache}`);
  }
  if (funnel.title_matched) steps.push(`标题补配 ${funnel.title_matched}`);
  if (funnel.rank_filtered) steps.push(`等级过滤 -${funnel.rank_filtered}`);
  if (funnel.bucket_irrelevant) steps.push(`无关桶 ${funnel.bucket_irrelevant}`);
  if (funnel.bucket_ambiguous) steps.push(`模糊桶 ${funnel.bucket_ambiguous}`);
  if (funnel.bucket_fallback) steps.push("分桶回退");
  if (funnel.selector_input != null) steps.push(`送审 ${funnel.selector_input}`);
  if (funnel.selector_skipped) steps.push(`启发式 ${funnel.selector_skipped}`);
  if (funnel.followup_added) steps.push(`追问 +${funnel.followup_added}`);
  if (funnel.expand_added) steps.push(`引用扩展 +${funnel.expand_added}`);
  if (funnel.dedup_removed) steps.push(`去重 -${funnel.dedup_removed}`);
  if (funnel.displayed != null) steps.push(`展示 ${funnel.displayed}`);
  return steps;
}

/** 执行轨迹面板（§14.7-D）；budget_exceeded 步骤高亮。旧结果无 trace 时不渲染。 */
function tracePanel(trace: DiscoveryTraceStep[]): ReactElement | null {
  if (!trace.length) return null;
  return (
    <details className="discovery-trace">
      <summary>执行轨迹（{trace.length} 步）</summary>
      <div className="discovery-trace-list">
        {trace.map((step) => (
          <div
            key={step.step}
            className={`discovery-trace-step${
              step.action === "budget_exceeded" ? " is-budget" : ""
            }`}
          >
            <span className="discovery-trace-no">{step.step}</span>
            <span className="discovery-trace-action">
              {TRACE_ACTION_LABELS[step.action] || step.action}
            </span>
            <span className="discovery-trace-detail">{step.detail}</span>
            <span className="discovery-trace-meta">
              {[
                step.added != null ? `+${step.added}` : null,
                step.ms != null ? `${step.ms}ms` : null,
              ]
                .filter(Boolean)
                .join(" · ")}
            </span>
          </div>
        ))}
      </div>
    </details>
  );
}

function dblpStatusText(state: DblpRefreshState): string {
  const index = state.index;
  if (index.status === "ready") {
    const age =
      index.age_days != null ? `，${Math.round(index.age_days)} 天前构建` : "";
    return `已就绪（${(index.record_count ?? 0).toLocaleString()} 条${age}）`;
  }
  if (index.status === "stale") {
    const built = index.built_at ? `，构建于 ${index.built_at.slice(0, 10)}` : "";
    return `已过期（>${index.max_age_days} 天${built}）`;
  }
  return "未构建（首次启动会在后台自动下载，期间检索不受影响）";
}

export function DiscoveryModal({ open, onClose, onImported }: Props) {
  const { message } = App.useApp();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [input, setInput] = useState("");
  const [mode, setMode] = useState<DiscoveryRunMode>("balanced");
  const [selected, setSelected] = useState<Record<string, string[]>>({});
  const [imported, setImported] = useState<Record<string, string[]>>({});
  const [relevanceByEntry, setRelevanceByEntry] = useState<
    Record<string, Relevance>
  >({});
  const [skippedByEntry, setSkippedByEntry] = useState<
    Record<string, { title: string; reason: string }[]>
  >({});
  // §17-10 反馈重排：cid → 已记录动作（仅设置/改判，无取消）。
  const [feedbackByEntry, setFeedbackByEntry] = useState<
    Record<string, Record<string, DiscoveryFeedbackAction>>
  >({});
  const [importing, setImporting] = useState<string | null>(null);
  const [dblp, setDblp] = useState<DblpRefreshState | null>(null);
  const [dblpJob, setDblpJob] = useState<JobProgress | null>(null);
  const sourceRef = useRef<EventSource | null>(null);
  const dblpSourceRef = useRef<EventSource | null>(null);
  const scrollRef = useRef<HTMLDivElement | null>(null);

  const running = entries.some(
    (entry) => entry.kind === "assistant" && entry.status === "running",
  );

  const scrollSignal = entries
    .map((entry) =>
      entry.kind === "assistant" ? `${entry.id}:${entry.status}` : entry.id,
    )
    .join("|");

  useEffect(() => {
    const node = scrollRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [scrollSignal]);

  useEffect(() => {
    return () => closeSource();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    api
      .dblpIndex()
      .then((state) => {
        if (cancelled) return;
        setDblp(state);
        // A refresh started earlier (startup or a previous session) is still
        // running: reattach to its progress stream.
        if (state.refresh_running && state.job_id) attachDblpJob(state.job_id);
      })
      .catch(() => setDblp(null));
    return () => {
      cancelled = true;
      closeDblpSource();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  function closeDblpSource() {
    if (dblpSourceRef.current) {
      dblpSourceRef.current.close();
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
      message.success("DBLP 本地索引已就绪");
    });

    source.addEventListener("error", (event) => {
      const raw = (event as MessageEvent).data;
      if (!raw) return; // transient network event; EventSource will retry
      finish();
      try {
        const data = JSON.parse(raw) as { message?: string; error?: string };
        message.error(data.error || data.message || "DBLP 索引更新失败");
      } catch {
        message.error("DBLP 索引更新失败");
      }
    });
  }

  async function startDblpRefresh() {
    try {
      const started = await api.startDblpRefresh();
      if (started.status === "started" && started.job_id) {
        message.info("DBLP 索引更新已在后台开始，可继续检索");
        attachDblpJob(started.job_id);
      } else {
        message.info("DBLP 索引更新已在进行中");
      }
      refreshDblpState();
    } catch (error) {
      message.error(errorMessage(error));
    }
  }

  function closeSource() {
    if (sourceRef.current) {
      sourceRef.current.close();
      sourceRef.current = null;
    }
  }

  function updateEntry(entryId: string, patch: Partial<AssistantEntry>) {
    setEntries((previous) =>
      previous.map((entry) =>
        entry.id === entryId && entry.kind === "assistant"
          ? { ...entry, ...patch }
          : entry,
      ),
    );
  }

  function connectJob(jobId: string, entryId: string) {
    closeSource();
    const source = new EventSource(`/api/jobs/${jobId}/events`);
    sourceRef.current = source;

    source.addEventListener("progress", (event) => {
      try {
        const data = JSON.parse((event as MessageEvent).data) as JobProgress;
        updateEntry(entryId, { job: data });
      } catch {
        /* ignore malformed frame */
      }
    });

    source.addEventListener("done", (event) => {
      source.close();
      sourceRef.current = null;
      try {
        const data = JSON.parse((event as MessageEvent).data) as {
          result?: DiscoveryResult;
        };
        const result = data.result || null;
        updateEntry(entryId, {
          status: "done",
          result,
          job: null,
          error: null,
        });
        if (result) {
          const importable = result.candidates
            .filter((candidate) => !candidate.in_library)
            .map((candidate) => candidate.cid);
          setSelected((previous) => ({ ...previous, [entryId]: importable }));
        }
      } catch {
        updateEntry(entryId, {
          status: "error",
          error: "任务结果无法解析",
          job: null,
        });
      }
    });

    source.addEventListener("error", (event) => {
      const raw = (event as MessageEvent).data;
      if (!raw) return; // transient network event; EventSource will retry
      source.close();
      sourceRef.current = null;
      try {
        const data = JSON.parse(raw) as { message?: string; error?: string };
        updateEntry(entryId, {
          status: "error",
          error: data.error || data.message || "文献发现失败",
          job: null,
        });
      } catch {
        updateEntry(entryId, {
          status: "error",
          error: "文献发现失败",
          job: null,
        });
      }
    });
  }

  function buildHistory(): { role: "user" | "assistant"; content: string }[] {
    const items: { role: "user" | "assistant"; content: string }[] = [];
    for (const entry of entries) {
      if (entry.kind === "user") {
        items.push({ role: "user", content: entry.text });
      } else if (entry.status === "done" && entry.result) {
        items.push({ role: "assistant", content: assistantSummary(entry) });
      }
    }
    return items.slice(-8);
  }

  function send(raw: string) {
    const query = raw.trim();
    if (!query || running) return;
    setInput("");
    const stamp = Date.now();
    const userId = `u_${stamp}`;
    const assistantId = `a_${stamp}`;
    const history = buildHistory();
    setEntries((previous) => [
      ...previous,
      { id: userId, kind: "user", text: query },
      {
        id: assistantId,
        kind: "assistant",
        query,
        status: "running",
        job: {
          status: "queued",
          stage: "queued",
          progress: 2,
          message: "正在发起检索…",
        },
        jobId: null,
        result: null,
        error: null,
      },
    ]);
    setSelected((previous) => ({ ...previous, [assistantId]: [] }));
    api
      .startDiscovery({ query, history, mode })
      .then((started) => {
        updateEntry(assistantId, { jobId: started.job_id });
        connectJob(started.job_id, assistantId);
      })
      .catch((error) => {
        updateEntry(assistantId, {
          status: "error",
          error: errorMessage(error),
          job: null,
        });
      });
  }

  function toggleCandidate(entryId: string, cid: string, checked: boolean) {
    setSelected((previous) => {
      const current = new Set(previous[entryId] || []);
      if (checked) current.add(cid);
      else current.delete(cid);
      return { ...previous, [entryId]: Array.from(current) };
    });
  }

  // §17-10：有用/不相关。append-only 记录，重复点击只改判不取消；
  // 写失败时回滚本地状态，允许重试。
  function rateCandidate(
    entry: AssistantEntry,
    candidate: DiscoveryCandidate,
    action: DiscoveryFeedbackAction,
  ) {
    setFeedbackByEntry((previous) => ({
      ...previous,
      [entry.id]: {
        ...(previous[entry.id] || {}),
        [candidate.cid]: action,
      },
    }));
    api
      .recordDiscoveryFeedback({
        job_id: entry.jobId || undefined,
        items: [
          {
            title: candidate.title,
            action,
            doi: candidate.doi,
            arxiv_id: candidate.arxiv_id,
          },
        ],
      })
      .catch((error) => {
        setFeedbackByEntry((previous) => {
          const next = { ...(previous[entry.id] || {}) };
          delete next[candidate.cid];
          return { ...previous, [entry.id]: next };
        });
        message.warning(`反馈未记录：${errorMessage(error)}`);
      });
  }

  async function importSelected(entry: AssistantEntry) {
    const result = entry.result;
    if (!result) return;
    const importedCids = imported[entry.id] || [];
    const chosen = new Set(selected[entry.id] || []);
    const items = result.candidates.filter(
      (candidate) =>
        chosen.has(candidate.cid) &&
        !candidate.in_library &&
        !importedCids.includes(candidate.cid),
    );
    if (items.length === 0) return;

    setImporting(entry.id);
    try {
      const payloadItems = items.map((candidate: DiscoveryCandidate) => ({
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
      }));
      const response = await api.importDiscoveredPapers({
        items: payloadItems,
        relevance: relevanceByEntry[entry.id] || "core",
        query: entry.query,
        job_id: entry.jobId || undefined,
      });
      setImported((previous) => ({
        ...previous,
        [entry.id]: [
          ...(previous[entry.id] || []),
          ...items.map((candidate) => candidate.cid),
        ],
      }));
      setSkippedByEntry((previous) => ({
        ...previous,
        [entry.id]: response.skipped,
      }));
      if (response.imported > 0) {
        message.success(
          `已导入 ${response.imported} 篇文献${response.skipped.length ? `，跳过 ${response.skipped.length} 篇` : ""}`,
        );
        onImported();
      } else if (response.skipped.length > 0) {
        message.warning("没有导入新文献：所选条目均已在库中或写入失败");
      }
    } catch (error) {
      message.error(errorMessage(error));
    } finally {
      setImporting(null);
    }
  }

  function clearConversation() {
    closeSource();
    setEntries([]);
    setSelected({});
    setImported({});
    setSkippedByEntry({});
    setRelevanceByEntry({});
    setInput("");
  }

  function renderAssistant(entry: AssistantEntry) {
    const result = entry.result;
    const selectedCids = selected[entry.id] || [];
    const importedCids = imported[entry.id] || [];
    const importable = result
      ? result.candidates.filter(
          (candidate) =>
            !candidate.in_library && !importedCids.includes(candidate.cid),
        )
      : [];
    const importableCids = importable.map((candidate) => candidate.cid);
    const selectedImportable = selectedCids.filter((cid) =>
      importableCids.includes(cid),
    );
    const skipped = skippedByEntry[entry.id] || [];
    const rankField = result ? planRankField(result.plan) : null;

    return (
      <div className="discovery-assistant" key={entry.id}>
        {entry.status === "running" && (
          <div className="discovery-running">
            <Progress
              percent={entry.job?.progress ?? 3}
              size="small"
              status="active"
              strokeColor={{ from: "#0f766e", to: "#3aa99b" }}
            />
            <div className="discovery-stage">
              {STAGE_LABELS[entry.job?.stage || ""] ||
                entry.job?.stage ||
                "准备"}{" "}
              · {entry.job?.message || "正在检索…"}
            </div>
          </div>
        )}

        {entry.status === "error" && (
          <Alert type="error" showIcon message={entry.error || "检索失败"} />
        )}

        {entry.status === "done" && result && (
          <>
            <div className="discovery-plan">
              {result.plan.mode === "references" && result.plan.reference_paper ? (
                <>
                  <Tag className="discovery-venue-tag">参考文献</Tag>
                  <Link
                    className="discovery-reference-paper"
                    to={`/papers/${result.plan.reference_paper.id}`}
                  >
                    《{result.plan.reference_paper.title}》
                  </Link>
                </>
              ) : (
                <>
                  {planVenueList(result.plan).map((abbr) => (
                    <Tag
                      className="discovery-venue-tag discovery-chip"
                      key={abbr}
                      title="点击按该会议重跑"
                      onClick={() => send(chipQuery(result.plan, "venue", abbr))}
                    >
                      {abbr}
                    </Tag>
                  ))}
                  {!planVenueList(result.plan).length && !rankField && (
                    <Tag className="discovery-venue-tag">不限会议</Tag>
                  )}
                  {!planVenueList(result.plan).length && rankField?.rank && (
                    <Tag
                      className="discovery-venue-tag discovery-chip"
                      title="点击按该等级重跑"
                      onClick={() => send(chipQuery(result.plan, "rankField"))}
                    >
                      {rankField.rank}
                    </Tag>
                  )}
                  {!planVenueList(result.plan).length && rankField?.field && (
                    <Tag
                      className="discovery-venue-tag discovery-chip"
                      title="点击按该领域重跑"
                      onClick={() => send(chipQuery(result.plan, "rankField"))}
                    >
                      {rankField.field}
                    </Tag>
                  )}
                  {planYearText(result.plan) && (
                    <Tag
                      className="discovery-venue-tag discovery-chip"
                      title="点击按该年份区间重跑"
                      onClick={() => send(chipQuery(result.plan, "years"))}
                    >
                      {planYearText(result.plan)}
                    </Tag>
                  )}
                  {(result.plan.constraints ?? []).map((constraint) => (
                    <Tag
                      className="discovery-venue-tag discovery-chip"
                      key={constraint}
                      title="点击带上该约束重跑"
                      onClick={() =>
                        send(chipQuery(result.plan, "constraint", constraint))
                      }
                    >
                      {constraint}
                    </Tag>
                  ))}
                </>
              )}
              {result.plan.keywords.map((keyword) => (
                <Tag className="mini-tag discovery-keyword" key={keyword}>
                  {keyword}
                </Tag>
              ))}
              {result.plan.topic && (
                <span className="discovery-topic">{result.plan.topic}</span>
              )}
            </div>

            {result.attempts.length > 0 && (
              <div className="discovery-attempts">
                {result.attempts.map((attempt) => (
                  <span
                    key={attempt.source}
                    className={`discovery-attempt status-${attempt.status}`}
                    title={attempt.detail || undefined}
                  >
                    {attempt.label} ·{" "}
                    {ATTEMPT_LABELS[attempt.status] || attempt.status}
                    {attempt.count ? ` ${attempt.count} 篇` : ""}
                  </span>
                ))}
              </div>
            )}

            {result.funnel && funnelSteps(result.funnel).length > 0 && (
              <div className="discovery-funnel">
                {funnelSteps(result.funnel).map((step, index) => (
                  <span key={step}>
                    {index > 0 && <span className="discovery-funnel-arrow"> → </span>}
                    {step}
                  </span>
                ))}
                {(result.funnel.budget_exceeded?.length ?? 0) > 0 && (
                  <span
                    className="discovery-funnel-budget"
                    title={`超时跳过阶段：${result.funnel?.budget_exceeded?.join("、")}`}
                  >
                    超时跳过：{result.funnel?.budget_exceeded?.join("、")}
                  </span>
                )}
              </div>
            )}

            {result.trace && tracePanel(result.trace)}

            {result.warnings && result.warnings.length > 0 && (
              <Alert
                type="warning"
                showIcon
                message={result.warnings.join("；")}
              />
            )}

            {result.candidates.length === 0 ? (
              <Alert
                type="info"
                showIcon
                message={
                  result.plan.mode === "references" && result.plan.reference_paper
                    ? `没有在《${result.plan.reference_paper.title}》的参考文献中找到与主题相关的条目`
                    : "没有找到匹配的候选文献"
                }
                description={
                  result.plan.mode === "references"
                    ? "可以换个主题表述；OpenAlex 未收录时会自动解析本地 PDF 的参考文献。"
                    : "可以换个表述、放宽会议/年份限制，或稍后重试。"
                }
              />
            ) : (
              <>
                <div className="discovery-candidates">
                  {result.candidates.map((candidate) => {
                    const isImported = importedCids.includes(candidate.cid);
                    const disabled = candidate.in_library || isImported;
                    const isSelected =
                      !disabled && selectedCids.includes(candidate.cid);
                    return (
                      <label
                        key={candidate.cid}
                        className={`candidate-item discovery-candidate ${
                          isSelected ? "is-selected" : ""
                        } ${disabled ? "is-disabled" : ""}`}
                      >
                        <Checkbox
                          checked={isSelected}
                          disabled={disabled}
                          onChange={(event) =>
                            toggleCandidate(
                              entry.id,
                              candidate.cid,
                              event.target.checked,
                            )
                          }
                        />
                        <div className="candidate-body">
                          <div className="candidate-head">
                            <span className="discovery-score">
                              相关度 {candidate.score ?? "—"}
                            </span>
                            <Tag
                              className={`discovery-ccf-tag ccf-${(
                                candidate.ccf_rank || "none"
                              ).toLowerCase()}`}
                            >
                              {candidate.ccf_rank
                                ? `CCF-${candidate.ccf_rank}`
                                : "其它"}
                            </Tag>
                            <span className="candidate-meta">
                              {[
                                candidate.venue_name || candidate.venue,
                                candidate.year,
                                candidate.citation_count != null
                                  ? `引用 ${candidate.citation_count}`
                                  : null,
                              ]
                                .filter(Boolean)
                                .join(" · ")}
                            </span>
                            {candidate.sources.map((source) => (
                              <Tag className="mini-tag" key={source}>
                                {SOURCE_LABELS[source] || source}
                              </Tag>
                            ))}
                            {candidate.in_library && (
                              <span className="note-hit-chip">已在库中</span>
                            )}
                            {isImported && (
                              <span className="note-hit-chip">已导入</span>
                            )}
                            <span className="discovery-feedback">
                              {(
                                [
                                  ["relevant", "有用", LikeOutlined],
                                  ["not_relevant", "不相关", DislikeOutlined],
                                ] as const
                              ).map(
                                (
                                  [action, label, Icon]: readonly [
                                    DiscoveryFeedbackAction,
                                    string,
                                    typeof LikeOutlined,
                                  ],
                                ) => {
                                  const active =
                                    (feedbackByEntry[entry.id] || {})[
                                      candidate.cid
                                    ] === action;
                                  return (
                                    <button
                                      key={action}
                                      type="button"
                                      className={`feedback-btn ${
                                        active
                                          ? action === "relevant"
                                            ? "is-active is-positive"
                                            : "is-active is-negative"
                                          : ""
                                      }`}
                                      title={
                                        action === "relevant"
                                          ? "标记为相关（用于校准后续筛选）"
                                          : "标记为不相关（用于校准后续筛选）"
                                      }
                                      onClick={(event) => {
                                        event.preventDefault();
                                        event.stopPropagation();
                                        rateCandidate(entry, candidate, action);
                                      }}
                                    >
                                      <Icon /> {label}
                                    </button>
                                  );
                                },
                              )}
                            </span>
                          </div>
                          <div className="candidate-title">
                            {candidate.in_library && candidate.library_paper_id ? (
                              <Link
                                to={`/papers/${candidate.library_paper_id}`}
                                onClick={(event) => event.stopPropagation()}
                              >
                                {candidate.title}
                              </Link>
                            ) : (
                              candidate.title
                            )}
                          </div>
                          {candidate.authors.length > 0 && (
                            <div className="candidate-authors">
                              {authorsText(candidate.authors, 3)}
                            </div>
                          )}
                          {candidate.reason && (
                            <div className="discovery-reason">
                              {candidate.reason}
                            </div>
                          )}
                          {candidate.url && (
                            <a
                              className="discovery-link"
                              href={candidate.url}
                              target="_blank"
                              rel="noreferrer"
                              onClick={(event) => event.stopPropagation()}
                            >
                              <LinkOutlined /> 原文链接
                            </a>
                          )}
                        </div>
                      </label>
                    );
                  })}
                </div>

                <div className="discovery-actions">
                  <Checkbox
                    checked={
                      importableCids.length > 0 &&
                      selectedImportable.length === importableCids.length
                    }
                    indeterminate={
                      selectedImportable.length > 0 &&
                      selectedImportable.length < importableCids.length
                    }
                    disabled={importableCids.length === 0}
                    onChange={(event) =>
                      setSelected((previous) => ({
                        ...previous,
                        [entry.id]: event.target.checked ? importableCids : [],
                      }))
                    }
                  >
                    全选
                  </Checkbox>
                  <span className="discovery-count">
                    已选 {selectedImportable.length} / 可导入 {importable.length}
                  </span>
                  <span className="meta-spacer" />
                  <Select<Relevance>
                    size="small"
                    value={relevanceByEntry[entry.id] || "core"}
                    onChange={(value) =>
                      setRelevanceByEntry((previous) => ({
                        ...previous,
                        [entry.id]: value,
                      }))
                    }
                    options={[
                      { value: "core", label: "导入为核心" },
                      { value: "boundary", label: "导入为边界" },
                      { value: "demo", label: "导入为 Demo" },
                    ]}
                    style={{ width: 128 }}
                  />
                  <Button
                    type="primary"
                    size="small"
                    icon={<CheckOutlined />}
                    loading={importing === entry.id}
                    disabled={selectedImportable.length === 0}
                    onClick={() => importSelected(entry)}
                  >
                    加入文献库（{selectedImportable.length}）
                  </Button>
                </div>

                {skipped.length > 0 && (
                  <Alert
                    type="info"
                    showIcon
                    className="discovery-skipped"
                    message={`${skipped.length} 篇未导入`}
                    description={skipped
                      .map((item) => `${item.title} — ${item.reason}`)
                      .join("；")}
                  />
                )}
              </>
            )}
          </>
        )}
      </div>
    );
  }

  return (
    <Modal
      title={
        <div className="discovery-title">
          <span>
            <CompassOutlined /> 文献发现
          </span>
          {entries.length > 0 && !running && (
            <Button type="text" size="small" onClick={clearConversation}>
              清空对话
            </Button>
          )}
        </div>
      }
      open={open}
      onCancel={onClose}
      footer={null}
      width={880}
      maskClosable={false}
    >
      <div className="discovery-body">
        <div className="discovery-transcript" ref={scrollRef}>
          {entries.length === 0 ? (
            <div className="discovery-empty">
              <CompassOutlined style={{ fontSize: 34, color: "#0f766e" }} />
              <p>
                描述你想找的文献：关键词、会议、年份，或一句具体要求。
                <br />
                系统会解析意图，检索 OpenAlex、会议官网、Semantic Scholar 与
                arXiv，再由大模型筛选排序。
              </p>
              <div className="discovery-suggestions">
                {SUGGESTIONS.map((suggestion) => (
                  <button
                    key={suggestion}
                    type="button"
                    className="discovery-suggestion"
                    onClick={() => send(suggestion)}
                  >
                    {suggestion}
                  </button>
                ))}
              </div>
            </div>
          ) : (
            entries.map((entry) =>
              entry.kind === "user" ? (
                <div className="discovery-user" key={entry.id}>
                  {entry.text}
                </div>
              ) : (
                renderAssistant(entry)
              ),
            )
          )}
        </div>

        {dblp && (
          <div className="discovery-dblp">
            {dblpJob ? (
              <>
                <Progress
                  percent={dblpJob.progress}
                  size="small"
                  status="active"
                  strokeColor={{ from: "#0f766e", to: "#3aa99b" }}
                />
                <div className="discovery-dblp-meta">
                  <span>
                    DBLP 本地索引 ·{" "}
                    {DBLP_STAGE_LABELS[dblpJob.stage] || dblpJob.stage} ·{" "}
                    {dblpJob.message || "正在更新…"}
                  </span>
                  <span className="meta-spacer" />
                  <span>后台运行中，可继续检索</span>
                </div>
              </>
            ) : (
              <div className="discovery-dblp-meta">
                <span>DBLP 本地索引 · {dblpStatusText(dblp)}</span>
                <span className="meta-spacer" />
                <Button
                  size="small"
                  onClick={startDblpRefresh}
                  disabled={dblp.refresh_running}
                >
                  {dblp.index.status === "missing" ? "立即下载构建" : "手动更新"}
                </Button>
              </div>
            )}
          </div>
        )}

        <div className="discovery-mode-bar">
          <span className="discovery-mode-label">模式</span>
          <Segmented<DiscoveryRunMode>
            size="small"
            value={mode}
            options={MODE_OPTIONS}
            onChange={(value) => setMode(value)}
          />
          <span className="discovery-mode-hint">
            {mode === "quick"
              ? "单次检索，最快返回"
              : mode === "balanced"
                ? "自动拆分多路子查询，补召回一轮"
                : "在均衡基础上对入选文献做引用扩展"}
            ；指定会议或参考文献检索不受模式影响
          </span>
        </div>

        <div className="discovery-input">
          <Input.TextArea
            value={input}
            onChange={(event) => setInput(event.target.value)}
            placeholder="例如：从 INFOCOM 2026 中找到核心内容采用了智能体的工作（Enter 发送，Shift+Enter 换行）"
            autoSize={{ minRows: 2, maxRows: 4 }}
            disabled={running}
            onPressEnter={(event) => {
              if (!event.shiftKey) {
                event.preventDefault();
                send(input);
              }
            }}
          />
          <Button
            type="primary"
            icon={running ? <LoadingOutlined /> : <SendOutlined />}
            onClick={() => send(input)}
            disabled={running || !input.trim()}
          >
            检索
          </Button>
        </div>
      </div>
    </Modal>
  );
}
