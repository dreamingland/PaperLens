import {
  BookOutlined,
  FilePdfOutlined,
  ReloadOutlined,
} from "@ant-design/icons";
import { Alert, App, Button, Progress, Spin, Tag } from "antd";
import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../api/client";
import type { Guide, JobProgress, Paper } from "../types";
import { extractToc } from "../lib/markdown";
import { formatDate } from "../lib/format";
import { ChatPanel } from "./ChatPanel";
import { MarkdownArticle } from "./MarkdownArticle";

const STAGE_LABELS: Record<string, string> = {
  queued: "排队",
  parse: "解析 PDF",
  figures: "抽取关键图表",
  digest: "压缩章节",
  writing: "撰写导读",
  validate: "校验结构",
  done: "完成",
};

// 导读/问答交换布局：问答面板放到导读的宽位（问答左宽、导读右窄）。
// 存 localStorage（与 pl.desk.collapsed 同套路），换论文、刷新后保持。
const LS_GUIDE_CHAT_SIDE = "pl.guide.chatSide";

function readChatLeft(): boolean {
  try {
    return window.localStorage.getItem(LS_GUIDE_CHAT_SIDE) === "left";
  } catch {
    return false;
  }
}

interface Props {
  paper: Paper;
  onPaperUpdated: () => void;
  onRequestPdf: () => void;
}

export function GuideWorkspace({ paper, onPaperUpdated, onRequestPdf }: Props) {
  const { message } = App.useApp();
  const [guide, setGuide] = useState<Guide | null>(null);
  const [loadingGuide, setLoadingGuide] = useState(true);
  const [starting, setStarting] = useState(false);
  const [job, setJob] = useState<JobProgress | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [chatLeft, setChatLeft] = useState<boolean>(readChatLeft);
  const sourceRef = useRef<EventSource | null>(null);

  function toggleChatSide() {
    setChatLeft((value) => {
      const next = !value;
      try {
        window.localStorage.setItem(LS_GUIDE_CHAT_SIDE, next ? "left" : "right");
      } catch {
        // 隐私模式 / 存储被禁时忽略
      }
      return next;
    });
  }

  async function loadGuide() {
    setLoadingGuide(true);
    setError(null);
    try {
      const result = await api.getGuide(paper.id);
      setGuide(result);
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoadingGuide(false);
    }
  }

  useEffect(() => {
    void loadGuide();
    return () => {
      sourceRef.current?.close();
      sourceRef.current = null;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [paper.id]);

  function connectJob(jobId: string) {
    sourceRef.current?.close();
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

    source.addEventListener("done", async () => {
      source.close();
      sourceRef.current = null;
      setJob(null);
      setStarting(false);
      await loadGuide();
      onPaperUpdated();
      message.success("导读已生成");
    });

    source.addEventListener("error", (event) => {
      const raw = (event as MessageEvent).data;
      if (!raw) return; // transient network event; EventSource will retry
      source.close();
      sourceRef.current = null;
      setStarting(false);
      setJob(null);
      try {
        const data = JSON.parse(raw) as { message?: string; error?: string };
        setError(data.error || data.message || "导读生成失败");
      } catch {
        setError("导读生成失败");
      }
    });
  }

  async function startGeneration() {
    if (!paper.has_pdf || starting) return;
    setStarting(true);
    setError(null);
    setJob({
      status: "queued",
      stage: "queued",
      progress: 1,
      message: "已提交生成任务…",
    });
    try {
      const result = await api.generateGuide(paper.id);
      connectJob(result.job_id);
    } catch (err) {
      setStarting(false);
      setJob(null);
      setError(errorMessage(err));
    }
  }

  const toc = guide ? extractToc(guide.content_md) : [];
  const activeJob = starting || Boolean(job);

  return (
    <div className={`guide-workspace${chatLeft ? " swapped" : ""}`}>
      <div className="guide-main">
        {activeJob && (
          <div className="guide-progress-card">
            <div className="guide-progress-head">
              <span>
                正在生成导读 · {STAGE_LABELS[job?.stage || ""] || job?.stage || "准备"}
              </span>
              <span>{job?.progress ?? 1}%</span>
            </div>
            <Progress
              percent={job?.progress ?? 1}
              showInfo={false}
              strokeColor="#0f766e"
              size="small"
            />
            <div className="guide-progress-message">
              {job?.message || "已提交任务，等待模型…"}
            </div>
          </div>
        )}

        {error && (
          <Alert
            className="guide-error"
            type="error"
            showIcon
            message="导读生成失败"
            description={error}
            action={
              paper.has_pdf ? (
                <Button size="small" onClick={() => void startGeneration()}>
                  重试
                </Button>
              ) : undefined
            }
            closable
            onClose={() => setError(null)}
          />
        )}

        <Spin spinning={loadingGuide && !guide}>
          {guide ? (
            <article className="guide-article-card">
              <div className="guide-toolbar">
                <div>
                  <div className="section-eyebrow">READING GUIDE</div>
                  <h2 className="guide-heading">精读导读</h2>
                  <div className="guide-meta">
                    <Tag color="cyan">v{guide.version}</Tag>
                    <span>{guide.model}</span>
                    <span>{formatDate(guide.created_at)}</span>
                    <span>
                      {guide.token_in || 0} in / {guide.token_out || 0} out tokens
                    </span>
                  </div>
                </div>
                <Button
                  icon={<ReloadOutlined />}
                  loading={activeJob}
                  disabled={!paper.has_pdf}
                  onClick={() => void startGeneration()}
                >
                  重新生成
                </Button>
              </div>

              {toc.length > 0 && (
                <nav className="guide-toc">
                  <span className="toc-label">目录</span>
                  {toc.map((item) => (
                    <a key={item.id} href={`#${item.id}`}>
                      {item.text}
                    </a>
                  ))}
                </nav>
              )}

              <MarkdownArticle markdown={guide.content_md} />
            </article>
          ) : (
            <div className="guide-empty" hidden={Boolean(activeJob)}>
              <div className="guide-empty-icon">
                <BookOutlined />
              </div>
              <h2>为这篇论文生成精读导读</h2>
              <p>
                自动提取关键图表、分节理解全文，由 DeepSeek 撰写中文精读长文，
                千问负责读图；图表与页码来自原文。
              </p>
              <div className="guide-steps">
                <div>
                  <strong>01</strong>
                  <span>解析全文</span>
                </div>
                <div>
                  <strong>02</strong>
                  <span>裁剪图表 + 千问读图</span>
                </div>
                <div>
                  <strong>03</strong>
                  <span>DeepSeek 撰写</span>
                </div>
                <div>
                  <strong>04</strong>
                  <span>页码/图表回填</span>
                </div>
              </div>
              {paper.has_pdf ? (
                <Button
                  type="primary"
                  size="large"
                  icon={<BookOutlined />}
                  onClick={() => void startGeneration()}
                >
                  生成导读
                </Button>
              ) : (
                <Button
                  type="primary"
                  size="large"
                  icon={<FilePdfOutlined />}
                  onClick={onRequestPdf}
                >
                  先导入 PDF
                </Button>
              )}
              <div className="guide-note">
                生成约需 1–3 分钟；会调用 DeepSeek 与千问。重新生成会保留旧版本。
              </div>
            </div>
          )}
        </Spin>
      </div>

      <ChatPanel paper={paper} swapped={chatLeft} onToggleSwap={toggleChatSide} />
    </div>
  );
}
