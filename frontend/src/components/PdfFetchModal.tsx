import {
  CheckCircleFilled,
  CloudDownloadOutlined,
  ExclamationCircleOutlined,
  LinkOutlined,
} from "@ant-design/icons";
import { Alert, App, Button, Modal, Progress, Tag } from "antd";
import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../api/client";
import type { JobProgress, Paper, PdfFetchResult } from "../types";

const STAGE_LABELS: Record<string, string> = {
  queued: "排队",
  searching: "检索开放来源",
  downloading: "下载 PDF",
  verifying: "校验 PDF",
  attaching: "挂载",
  done: "完成",
};

const ATTEMPT_LABELS: Record<string, string> = {
  no_match: "未找到匹配",
  error: "查询失败",
  download_failed: "下载失败",
};

const VERSION_LABELS: Record<string, string> = {
  preprint: "预印本",
  accepted: "接收版",
  published: "正式版",
  open_access: "开放获取",
};

type Phase = "running" | "attached" | "needs_confirm" | "not_found" | "error";

interface Props {
  paper: Paper;
  open: boolean;
  onClose: () => void;
  onAttached: (result: PdfFetchResult) => void;
}

export function PdfFetchModal({ paper, open, onClose, onAttached }: Props) {
  const { message } = App.useApp();
  const [phase, setPhase] = useState<Phase>("running");
  const [job, setJob] = useState<JobProgress | null>(null);
  const [result, setResult] = useState<PdfFetchResult | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const sourceRef = useRef<EventSource | null>(null);
  const resultRef = useRef<PdfFetchResult | null>(null);

  function closeSource() {
    sourceRef.current?.close();
    sourceRef.current = null;
  }

  function connectJob(jobId: string) {
    closeSource();
    const source = new EventSource(`/api/jobs/${jobId}/events`);
    sourceRef.current = source;

    source.addEventListener("progress", (event) => {
      try {
        const data = JSON.parse((event as MessageEvent).data) as JobProgress;
        setJob(data);
      } catch {
        // ignore malformed frame
      }
    });

    source.addEventListener("done", (event) => {
      source.close();
      sourceRef.current = null;
      setJob(null);
      try {
        const data = JSON.parse((event as MessageEvent).data) as {
          result?: PdfFetchResult;
        };
        const payload = data.result || { status: "not_found" };
        resultRef.current = payload;
        setResult(payload);
        if (payload.status === "attached") {
          setPhase("attached");
          message.success(
            `已挂载 ${payload.source_label || "开放版 PDF"}${
              payload.page_count ? `（${payload.page_count} 页）` : ""
            }`,
          );
          onAttached(payload);
        } else if (payload.status === "needs_confirm") {
          setPhase("needs_confirm");
        } else {
          setPhase("not_found");
        }
      } catch {
        setPhase("error");
        setError("任务结果无法解析");
      }
    });

    source.addEventListener("error", (event) => {
      const raw = (event as MessageEvent).data;
      if (!raw) return; // transient network event; EventSource will retry
      source.close();
      sourceRef.current = null;
      setJob(null);
      try {
        const data = JSON.parse(raw) as { message?: string; error?: string };
        setError(data.error || data.message || "获取 PDF 失败");
      } catch {
        setError("获取 PDF 失败");
      }
      setPhase("error");
    });
  }

  useEffect(() => {
    if (!open) {
      closeSource();
      return;
    }
    setPhase("running");
    setResult(null);
    resultRef.current = null;
    setError(null);
    setJob({
      status: "queued",
      stage: "queued",
      progress: 2,
      message: "正在发起检索…",
    });
    let cancelled = false;
    (async () => {
      try {
        const started = await api.startPdfFetch(paper.id);
        if (!cancelled) connectJob(started.job_id);
      } catch (err) {
        if (!cancelled) {
          setPhase("error");
          setError(errorMessage(err));
        }
      }
    })();
    return () => {
      cancelled = true;
      closeSource();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, paper.id]);

  async function confirmAttach() {
    const current = resultRef.current;
    if (!current?.token) return;
    setConfirming(true);
    try {
      const attached = await api.confirmFetchedPdf(paper.id, current.token);
      message.success(`已挂载 PDF（${attached.page_count} 页）`);
      resultRef.current = { ...current, status: "attached", token: undefined };
      onAttached({ ...current, status: "attached" });
      onClose();
    } catch (err) {
      message.error(errorMessage(err));
    } finally {
      setConfirming(false);
    }
  }

  async function discardCandidate() {
    const current = resultRef.current;
    if (current?.token) {
      try {
        await api.cancelFetchedPdf(paper.id, current.token);
      } catch {
        // stale candidate is cleaned up by the server later
      }
    }
    resultRef.current = null;
    onClose();
  }

  function handleClose() {
    if (phase === "running") return;
    const current = resultRef.current;
    if (phase === "needs_confirm" && current?.token) {
      void api.cancelFetchedPdf(paper.id, current.token).catch(() => undefined);
    }
    onClose();
  }

  const running = phase === "running";
  const version = result?.version ? VERSION_LABELS[result.version] || result.version : null;

  const footer = running
    ? null
    : phase === "needs_confirm"
      ? [
          <Button key="discard" danger onClick={() => void discardCandidate()}>
            放弃
          </Button>,
          <Button
            key="attach"
            type="primary"
            loading={confirming}
            onClick={() => void confirmAttach()}
          >
            仍然挂载
          </Button>,
        ]
      : [
          <Button key="close" type="primary" onClick={handleClose}>
            完成
          </Button>,
        ];

  return (
    <Modal
      title={
        <span>
          <CloudDownloadOutlined /> 获取开放版 PDF
        </span>
      }
      open={open}
      onCancel={handleClose}
      footer={footer}
      closable={!running}
      maskClosable={false}
      keyboard={!running}
      width={560}
    >
      <div className="fetch-modal-body">
        {running && (
          <>
            <Progress
              percent={job?.progress ?? 3}
              status="active"
              strokeColor={{ from: "#0f766e", to: "#3aa99b" }}
            />
            <div className="fetch-stage">
              {STAGE_LABELS[job?.stage || ""] || job?.stage || "准备"} ·{" "}
              {job?.message || "正在查询 arXiv、OpenAlex、Semantic Scholar…"}
            </div>
            <p className="fetch-hint">
              仅查询合法开放获取来源，不会绕过付费墙。通常需要 30–90 秒。
            </p>
          </>
        )}

        {phase === "attached" && result && (
          <div className="fetch-result">
            <CheckCircleFilled className="fetch-ok" />
            <div>
              <div className="fetch-result-title">
                已挂载 {result.source_label || "开放版 PDF"}
                {version && <Tag className="fetch-version-tag">{version}</Tag>}
              </div>
              <div className="fetch-result-meta">
                {result.page_count ? `${result.page_count} 页 · ` : ""}
                标题匹配度 {Math.round((result.similarity || 0) * 100)}%
                {result.license ? ` · ${result.license}` : ""}
              </div>
              {result.landing_url && (
                <a href={result.landing_url} target="_blank" rel="noreferrer">
                  <LinkOutlined /> 查看来源页面
                </a>
              )}
            </div>
          </div>
        )}

        {phase === "needs_confirm" && result && (
          <>
            <Alert
              type="warning"
              showIcon
              icon={<ExclamationCircleOutlined />}
              message="找到的 PDF 与文献标题差异较大"
              description="可能是一份相关但不同的文档。请核对后再决定是否挂载。"
            />
            <div className="fetch-compare">
              <div>
                <strong>候选 PDF：</strong>
                {result.extracted_title || "未能识别标题"}
              </div>
              <div>
                <strong>当前文献：</strong>
                {paper.title}
              </div>
              <div className="muted">
                相似度 {Math.round((result.similarity || 0) * 100)}% · 来源{" "}
                {result.source_label || result.resolver}
              </div>
            </div>
          </>
        )}

        {phase === "not_found" && (
          <>
            <Alert
              type="info"
              showIcon
              message="没有找到可用的开放获取版本"
              description="可能是付费墙论文，或该会议还没有开放版本。可以手动下载后导入。"
            />
            {result?.attempts && result.attempts.length > 0 && (
              <ul className="fetch-attempts">
                {result.attempts.map((attempt) => (
                  <li key={`${attempt.resolver}-${attempt.status}`}>
                    <span>{attempt.resolver}</span>
                    <span className="muted">
                      {ATTEMPT_LABELS[attempt.status] || attempt.status}
                      {attempt.detail ? ` · ${attempt.detail}` : ""}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            {result?.manual_links && result.manual_links.length > 0 && (
              <div className="fetch-links">
                {result.manual_links.map((link) => (
                  <Button
                    key={link.url}
                    size="small"
                    type="link"
                    href={link.url}
                    target="_blank"
                  >
                    <LinkOutlined /> {link.label}
                  </Button>
                ))}
              </div>
            )}
          </>
        )}

        {phase === "error" && (
          <Alert
            type="error"
            showIcon
            message="获取 PDF 失败"
            description={error || "请稍后重试，或手动下载后导入。"}
          />
        )}
      </div>
    </Modal>
  );
}
