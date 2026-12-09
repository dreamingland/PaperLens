/**
 * 论文搜索工作台的展示辅助（从 DiscoveryModal 的纯函数迁移而来；
 * 弹窗保留自己的副本到 Phase D 删除，期间不互相依赖）。
 */
import type {
  DiscoveryCandidate,
  DiscoveryFeedbackAction,
  DiscoveryFunnel,
  DiscoveryPlan,
  DiscoveryResult,
  DiscoveryRunMode,
  DiscoverySession,
  DiscoveryTraceStep,
  DblpIndexStatus,
  DblpRefreshState,
} from "../types";

export const STAGE_LABELS: Record<string, string> = {
  queued: "排队",
  parsing: "理解需求",
  reading_references: "读取参考文献",
  searching: "检索来源",
  merging: "合并去重",
  enriching: "富集摘要",
  selecting: "模型筛选",
  ranking: "智能排序",
  done: "完成",
};

export const DBLP_STAGE_LABELS: Record<string, string> = {
  queued: "排队",
  download: "下载 dump",
  parse: "解析建库",
  done: "完成",
};

export const DBLP_STATUS_LABELS: Record<
  DblpRefreshState["index"]["status"],
  string
> = {
  missing: "未构建",
  stale: "已过期",
  ready: "已就绪",
};

export const SOURCE_LABELS: Record<string, string> = {
  dblp: "DBLP",
  openalex: "OpenAlex",
  conference: "会议官网",
  semantic_scholar: "S2",
  arxiv: "arXiv",
  references: "引文",
};

export const ATTEMPT_LABELS: Record<string, string> = {
  ok: "成功",
  empty: "无结果",
  error: "失败",
  rate_limited: "限流",
  skipped: "跳过",
};

export const MODE_OPTIONS: { value: DiscoveryRunMode; label: string }[] = [
  { value: "quick", label: "快速" },
  { value: "balanced", label: "均衡" },
  { value: "deep", label: "深入" },
];

export const TRACE_ACTION_LABELS: Record<string, string> = {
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

export const JOB_STATUS_LABELS: Record<string, string> = {
  queued: "排队中",
  running: "检索中",
  succeeded: "已完成",
  failed: "失败",
  interrupted: "服务重启，任务已中断",
};

export const SUGGESTIONS = [
  "从 INFOCOM 2026 中找到核心内容采用了智能体（agent）的工作",
  "2025 年以来 LLM agent 与数据系统结合的代表性论文",
  "帮我找几篇 agentic RAG / agentic memory 方向的综述",
  "2024 年以来 CCF-A 数据库方向的查询优化论文",
  "从 OSDI 2024 和 SOSP 2024 找内存管理相关论文",
  "2023 年以来联邦学习隐私保护方向的论文",
];

export const PREFILL_SUGGESTIONS: { title: string; query: string }[] = [
  { title: "微服务异常检测", query: "2023 年以来微服务与云原生系统的异常检测、根因定位与故障诊断论文" },
  { title: "大模型智能体综述", query: "帮我找几篇大模型智能体方向的综述（2024 年以来）" },
  { title: "查询优化", query: "2024 年以来 CCF-A 数据库方向的查询优化论文" },
  { title: "网络测量", query: "从 CoNEXT 找 2021 年以来网络测量与流量分析方向的论文" },
];

/** assistant 消息的 history 摘要；沿用弹窗逻辑。 */
export function resultSummary(query: string, result: DiscoveryResult): string {
  const plan = result.plan;
  const venue = plan.venue_name
    ? `（${plan.venue_name}${plan.venue_year ? ` ${plan.venue_year}` : ""}）`
    : "";
  const titles = result.candidates
    .slice(0, 6)
    .map((candidate) => candidate.title)
    .join("；");
  if (plan.mode === "references" && plan.reference_paper) {
    return `筛选《${plan.reference_paper.title}》的参考文献：「${query}」，${plan.topic || "无主题约束"}；候选 ${result.candidates.length} 篇${titles ? `：${titles}` : ""}`;
  }
  return `检索「${query}」：${plan.topic || ""}${venue}；候选 ${result.candidates.length} 篇${titles ? `：${titles}` : ""}`;
}

const EMPTY_PLAN: DiscoveryPlan = {
  keywords: [],
  venue_name: null,
  venue_year: null,
  venue_homepage: null,
  topic: null,
  notes: null,
};

/** 残缺结果兜底：手工种下或中断的任务可能缺 plan、stats、attempts 等字段，
    进 state 前补成完整形状，避免单条坏数据让整个工作台白屏。 */
export function normalizeDiscoveryResult(
  raw: Partial<DiscoveryResult>,
): DiscoveryResult {
  const candidates = raw.candidates ?? [];
  return {
    ...raw,
    query: raw.query ?? "",
    candidates,
    attempts: raw.attempts ?? [],
    plan: raw.plan ?? EMPTY_PLAN,
    stats: raw.stats ?? {
      fetched: candidates.length,
      merged: candidates.length,
      reranked: candidates.length,
      displayed: candidates.length,
    },
  };
}

/** 计划里的会议缩写；旧结果只有 venue_name，作兜底。 */
export function planVenueList(plan: DiscoveryPlan): string[] {
  if (plan.venues?.length) return plan.venues;
  return plan.venue_name ? [plan.venue_name] : [];
}

export function planYearText(plan: DiscoveryPlan): string {
  const from = plan.year_from ?? null;
  const to = plan.year_to ?? null;
  if (from && to && from !== to) return `${from}到${to}年`;
  if (from) return `${from}年`;
  return "";
}

/** B′ 计划（§8.3）的等级/领域；无具体会议时以「CCF-A · database」样式展示。 */
export function planRankField(plan: DiscoveryPlan): { rank: string; field: string } | null {
  const rank = (plan.venue_rank ?? "").trim();
  const field = (plan.venue_field ?? "").trim();
  if (!rank && !field) return null;
  return { rank: rank ? `CCF-${rank.toUpperCase()}` : "", field };
}

/** chip 修正文本：以计划为底、按点击槽位替换，回填查询框重跑（不做原地编辑）。 */
export function chipQuery(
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
export function funnelSteps(funnel: DiscoveryFunnel): string[] {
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

export function dblpStatusText(state: DblpRefreshState): string {
  const index = state.index;
  if (index.status === "ready") {
    return `DBLP（${(index.record_count ?? 0).toLocaleString()} 条）`;
  }
  if (index.status === "stale") {
    return `已过期（>${index.max_age_days} 天未更新）`;
  }
  return "未构建（首次启动会在后台自动下载，期间检索不受影响）";
}

/** 距上次构建的相对时长：刚刚 / N 分钟前 / N 小时前 / N 天前 / N 个月前 / N 年前。 */
export function dblpAgeText(index: DblpIndexStatus): string {
  if (!index.built_at) return "";
  const ms = Date.now() - new Date(index.built_at).getTime();
  if (!Number.isFinite(ms) || ms < 0) return "";
  const minutes = Math.floor(ms / 60000);
  if (minutes < 1) return "刚刚";
  if (minutes < 60) return `${minutes} 分钟前`;
  const hours = Math.floor(minutes / 60);
  if (hours < 24) return `${hours} 小时前`;
  const days = Math.floor(hours / 24);
  if (days < 30) return `${days} 天前`;
  const months = Math.floor(days / 30);
  if (months < 12) return `${months} 个月前`;
  return `${Math.floor(months / 12)} 年前`;
}

/* ---------- 结果行：复合排序与筛选 ---------- */

export type ResultSort = "composite" | "score" | "year";

/** 与后端展示排序一致的复合排序：相关度 10 分一档 > 年份新→旧 > CCF A>B>C。 */
const CCF_ORDER: Record<string, number> = { A: 0, B: 1, C: 2 };

export function sortCandidates(
  candidates: DiscoveryCandidate[],
  sort: ResultSort,
): DiscoveryCandidate[] {
  const list = [...candidates];
  if (sort === "score") {
    list.sort((a, b) => (b.score ?? -1) - (a.score ?? -1));
  } else if (sort === "year") {
    list.sort((a, b) => (b.year ?? 0) - (a.year ?? 0));
  } else {
    list.sort((a, b) => {
      const bandA = a.score == null ? -1 : Math.floor(a.score / 10);
      const bandB = b.score == null ? -1 : Math.floor(b.score / 10);
      if (bandA !== bandB) return bandB - bandA;
      if ((a.year ?? 0) !== (b.year ?? 0)) return (b.year ?? 0) - (a.year ?? 0);
      const ccfA = CCF_ORDER[(a.ccf_rank || "").toUpperCase()] ?? 3;
      const ccfB = CCF_ORDER[(b.ccf_rank || "").toUpperCase()] ?? 3;
      return ccfA - ccfB;
    });
  }
  return list;
}

export function candidateYearOptions(candidates: DiscoveryCandidate[]): number[] {
  return [...new Set(candidates.map((c) => c.year).filter((y): y is number => y != null))].sort(
    (a, b) => b - a,
  );
}

/* ---------- 会话侧栏分组 ---------- */

function dayKey(iso: string): number {
  const parsed = new Date(iso);
  return Number.isNaN(parsed.getTime()) ? 0 : parsed.getTime();
}

export type SessionGroup = { key: string; label: string; sessions: DiscoverySession[] };

/** 今天 / 昨天 / 前 7 天 / 更早；组内已按 updated_at 倒序。 */
export function groupSessions(sessions: DiscoverySession[], now = new Date()): SessionGroup[] {
  const startOfToday = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  const dayMs = 86_400_000;
  const buckets: Record<string, DiscoverySession[]> = {
    today: [],
    yesterday: [],
    week: [],
    older: [],
  };
  for (const session of sessions) {
    const t = dayKey(session.updated_at);
    if (t >= startOfToday) buckets.today.push(session);
    else if (t >= startOfToday - dayMs) buckets.yesterday.push(session);
    else if (t >= startOfToday - 7 * dayMs) buckets.week.push(session);
    else buckets.older.push(session);
  }
  return [
    { key: "today", label: "今天", sessions: buckets.today },
    { key: "yesterday", label: "昨天", sessions: buckets.yesterday },
    { key: "week", label: "前 7 天", sessions: buckets.week },
    { key: "older", label: "更早", sessions: buckets.older },
  ].filter((group) => group.sessions.length > 0);
}
