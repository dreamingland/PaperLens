import {
  CheckOutlined,
  CompassOutlined,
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
  Select,
  Tag,
} from "antd";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { authorsText } from "../lib/format";
import type {
  DiscoveryCandidate,
  DiscoveryResult,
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

export function DiscoveryModal({ open, onClose, onImported }: Props) {
  const { message } = App.useApp();
  const [entries, setEntries] = useState<Entry[]>([]);
  const [input, setInput] = useState("");
  const [selected, setSelected] = useState<Record<string, string[]>>({});
  const [imported, setImported] = useState<Record<string, string[]>>({});
  const [relevanceByEntry, setRelevanceByEntry] = useState<
    Record<string, Relevance>
  >({});
  const [skippedByEntry, setSkippedByEntry] = useState<
    Record<string, { title: string; reason: string }[]>
  >({});
  const [importing, setImporting] = useState<string | null>(null);
  const sourceRef = useRef<EventSource | null>(null);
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
      .startDiscovery({ query, history })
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
                <Tag className="discovery-venue-tag">
                  {result.plan.venue_name
                    ? `${result.plan.venue_name}${result.plan.venue_year ? ` ${result.plan.venue_year}` : ""}`
                    : "不限会议"}
                </Tag>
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
