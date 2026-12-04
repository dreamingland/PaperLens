import {
  ArrowLeftOutlined,
  BookOutlined,
  CloudDownloadOutlined,
  CloudUploadOutlined,
  DeleteOutlined,
  FilePdfOutlined,
  LinkOutlined,
  StarFilled,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Descriptions,
  Divider,
  Empty,
  Segmented,
  Spin,
  Tabs,
  Tag,
  Tooltip,
} from "antd";
import { useEffect, useRef, useState } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, errorDetail, errorMessage } from "../api/client";
import { GuideWorkspace } from "../components/GuideWorkspace";
import { NoteWorkspace } from "../components/NoteWorkspace";
import { PdfFetchModal } from "../components/PdfFetchModal";
import type { Paper, PdfFetchResult, ReadingStatus } from "../types";
import {
  authorsText,
  formatDate,
  relevanceClass,
  relevanceLabel,
  venueTagStyle,
} from "../lib/format";

export function PaperDetail() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const { message, modal } = App.useApp();
  const [paper, setPaper] = useState<Paper | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [uploading, setUploading] = useState(false);
  const [fetchOpen, setFetchOpen] = useState(false);
  const [searchParams, setSearchParams] = useSearchParams();
  const [tab, setTab] = useState(() => {
    const value = searchParams.get("tab");
    return value === "note" || value === "pdf" ? value : "guide";
  });
  const fileRef = useRef<HTMLInputElement>(null);

  function switchTab(key: string) {
    setTab(key);
    const next = new URLSearchParams(searchParams);
    if (key === "guide") {
      next.delete("tab");
    } else {
      next.set("tab", key);
    }
    setSearchParams(next, { replace: true });
  }

  async function load() {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const result = await api.paper(id);
      setPaper(result);
      document.title = `${result.title} · PaperLens`;
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    void load();
    return () => {
      document.title = "PaperLens · Agentic 文献调研";
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [id]);

  async function doUpload(file: File, force = false) {
    if (!paper) return;
    setUploading(true);
    try {
      const result = await api.uploadPdf(paper.id, file, force);
      message.success(
        `已挂载 PDF（${result.page_count} 页），标题匹配度 ${Math.round(
          (result.similarity || 0) * 100,
        )}%`,
      );
      await load();
      setTab("pdf");
    } catch (err) {
      const detail = errorDetail(err);
      if (detail?.code === "title_mismatch") {
        modal.confirm({
          title: "PDF 标题与文献标题不一致，仍然挂载？",
          width: 520,
          content: (
            <div className="mismatch-content">
              <div>
                <strong>PDF 识别标题：</strong>
                {String(detail.extracted_title || "未能识别")}
              </div>
              <div>
                <strong>当前文献：</strong>
                {paper.title}
              </div>
              <div className="muted">
                相似度 {Math.round(Number(detail.similarity || 0) * 100)}%。
                若 PDF 是扫描件或标题字段不规范，可以继续。
              </div>
            </div>
          ),
          okText: "仍然挂载",
          cancelText: "取消",
          onOk: () => doUpload(file, true),
        });
      } else {
        message.error(errorMessage(err));
      }
    } finally {
      setUploading(false);
    }
  }

  function chooseFile(file: File | null | undefined) {
    if (!file || !paper) return;
    if (paper.has_pdf) {
      modal.confirm({
        title: "替换已挂载的 PDF？",
        content:
          "该文献已有 PDF。重新挂载会替换当前文件，旧文件会保留为 source.prev.pdf。",
        okText: "替换",
        cancelText: "取消",
        onOk: () => doUpload(file),
      });
    } else {
      void doUpload(file);
    }
  }

  function removePdf() {
    if (!paper) return;
    modal.confirm({
      title: "移除已挂载的 PDF？",
      content:
        "只删除本地副本，不影响原文链接、导读与笔记；旧文件会保留为 source.prev.pdf。",
      okText: "移除",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: async () => {
        try {
          await api.deletePdf(paper.id);
          message.success("已移除 PDF");
          await load();
        } catch (err) {
          message.error(errorMessage(err));
        }
      },
    });
  }

  async function updateReadingStatus(value: ReadingStatus) {
    if (!paper) return;
    try {
      const updated = await api.patchPaper(paper.id, { reading_status: value });
      setPaper(updated);
    } catch (err) {
      message.error(errorMessage(err));
    }
  }

  function handleFetchAttached(_result: PdfFetchResult) {
    setFetchOpen(false);
    switchTab("pdf");
    void load();
  }

  const guideTab = paper ? (
    <GuideWorkspace
      paper={paper}
      onPaperUpdated={() => void load()}
      onRequestPdf={() => fileRef.current?.click()}
    />
  ) : null;

  const noteTab = paper ? (
    <NoteWorkspace
      key={paper.id}
      paper={paper}
      onPaperUpdated={() => void load()}
    />
  ) : null;

  const pdfTab = paper?.has_pdf ? (
    <div className="tab-panel pdf-panel">
      <div className="pdf-toolbar">
        <span>
          <FilePdfOutlined /> {paper.pdf_filename || "source.pdf"}
          {paper.page_count ? ` · ${paper.page_count} 页` : ""}
          {paper.pdf_provenance && (
            <Tag className="fetch-source-tag">
              {paper.pdf_provenance.source_label}
            </Tag>
          )}
        </span>
        <a href={paper.pdf_url || "#"} target="_blank" rel="noreferrer">
          在新窗口打开
        </a>
      </div>
      <iframe
        className="pdf-frame"
        src={paper.pdf_url || undefined}
        title={`${paper.title} PDF`}
      />
    </div>
  ) : (
    <div className="tab-panel">
      <Empty
        className="pdf-empty"
        description="还没有挂载 PDF。可以手动导入，或让 PaperLens 尝试从开放获取来源获取。"
      >
        <div className="pdf-empty-actions">
          <Button
            type="primary"
            icon={<CloudUploadOutlined />}
            onClick={() => fileRef.current?.click()}
          >
            导入 PDF
          </Button>
          <Button
            icon={<CloudDownloadOutlined />}
            onClick={() => setFetchOpen(true)}
          >
            尝试获取开放版
          </Button>
        </div>
      </Empty>
    </div>
  );

  return (
    <div className="detail-shell">
      <div className="detail-topbar">
        <Link to="/" className="brand compact">
          <span className="brand-mark">P</span>
          <span className="brand-name">PaperLens</span>
        </Link>
        <Button
          type="text"
          icon={<ArrowLeftOutlined />}
          onClick={() => navigate("/")}
        >
          返回文献库
        </Button>
      </div>

      <Spin spinning={loading}>
        {error && (
          <div className="error-banner detail-error">
            {error}
            <Button size="small" onClick={() => void load()}>
              重试
            </Button>
          </div>
        )}

        {paper && (
          <>
            <header className="detail-hero">
              <div className="tag-row">
                <Tag className="venue-tag" style={venueTagStyle(paper.venue.color)}>
                  {paper.venue.display_name}
                </Tag>
                <span className={`relevance-pill ${relevanceClass[paper.relevance]}`}>
                  {relevanceLabel[paper.relevance]}
                </span>
                {paper.is_recommended && (
                  <span className="recommend-mark">
                    <StarFilled /> 建议优先阅读
                  </span>
                )}
                {paper.needs_review && <span className="review-mark">元信息待补全</span>}
              </div>

              <h1 className="detail-title">{paper.title}</h1>
              <div className="detail-authors">{authorsText(paper.authors, 8)}</div>

              <div className="detail-actions">
                <Tooltip
                  title={
                    paper.has_pdf
                      ? "打开导读页；没有导读时可一键生成"
                      : "先导入 PDF 才能生成导读"
                  }
                >
                  <span>
                    <Button
                      type="primary"
                      disabled={!paper.has_pdf}
                      icon={<BookOutlined />}
                      onClick={() => switchTab("guide")}
                    >
                      {paper.has_guide ? "查看导读" : "生成导读"}
                    </Button>
                  </span>
                </Tooltip>
                <Button
                  loading={uploading}
                  icon={<CloudUploadOutlined />}
                  onClick={() => fileRef.current?.click()}
                >
                  {paper.has_pdf ? "替换 PDF" : "导入 PDF"}
                </Button>
                {!paper.has_pdf && (
                  <Button
                    icon={<CloudDownloadOutlined />}
                    onClick={() => setFetchOpen(true)}
                  >
                    尝试获取开放版
                  </Button>
                )}
                {paper.has_pdf && (
                  <Button danger icon={<DeleteOutlined />} onClick={removePdf}>
                    移除 PDF
                  </Button>
                )}
                {paper.external_url && (
                  <Button
                    icon={<LinkOutlined />}
                    href={paper.external_url}
                    target="_blank"
                  >
                    原文链接
                  </Button>
                )}
              </div>
              <input
                ref={fileRef}
                type="file"
                accept=".pdf,application/pdf"
                hidden
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  event.target.value = "";
                  chooseFile(file);
                }}
              />
            </header>

            {paper.needs_review && (
              <Alert
                className="detail-alert"
                type="warning"
                showIcon
                message="该条目来自调研文档的边界列表，作者或链接可能缺失"
                description="不影响浏览；导入 PDF 或后续补全元信息即可完善。"
              />
            )}

            <div
              className={`detail-grid ${
                tab === "guide" ? "guide-mode" : tab === "note" ? "note-mode" : ""
              }`}
            >
              <main className="detail-main">
                <section className="summary-panel">
                  <div className="section-eyebrow">CORE CONTENT</div>
                  <p>{paper.core_content || paper.summary_short || "暂无简介"}</p>
                  {paper.abstract && paper.abstract !== paper.core_content && (
                    <>
                      <Divider />
                      <div className="section-eyebrow">ABSTRACT</div>
                      <p className="abstract-text">{paper.abstract}</p>
                    </>
                  )}
                </section>

                <Tabs
                  className="detail-tabs"
                  activeKey={tab}
                  onChange={switchTab}
                  items={[
                    { key: "guide", label: "导读", children: guideTab },
                    { key: "note", label: "笔记", children: noteTab },
                    {
                      key: "pdf",
                      label: paper.has_pdf ? "原文 PDF" : "原文 PDF (未挂载)",
                      children: pdfTab,
                    },
                  ]}
                />
              </main>

              <aside className="detail-aside">
                <div className="meta-card">
                  <div className="section-eyebrow">METADATA</div>
                  <Descriptions
                    column={1}
                    size="small"
                    colon={false}
                    items={[
                      {
                        key: "venue",
                        label: "会议/期刊",
                        children: paper.venue.display_name,
                      },
                      {
                        key: "field",
                        label: "领域 / CCF",
                        children: paper.venue.ccf_rank
                          ? `${paper.venue.field_label} · CCF ${paper.venue.ccf_rank} 类`
                          : paper.venue.field_label,
                      },
                      {
                        key: "track",
                        label: "轨道/会话",
                        children:
                          [paper.track, paper.session].filter(Boolean).join(" · ") ||
                          "—",
                      },
                      {
                        key: "doi",
                        label: "DOI",
                        children: paper.doi ? (
                          <a
                            href={`https://doi.org/${paper.doi}`}
                            target="_blank"
                            rel="noreferrer"
                          >
                            {paper.doi}
                          </a>
                        ) : (
                          "—"
                        ),
                      },
                      {
                        key: "pages",
                        label: "本地 PDF",
                        children: paper.has_pdf
                          ? `${paper.page_count || "?"} 页`
                          : "未挂载",
                      },
                      ...(paper.pdf_provenance
                        ? [
                            {
                              key: "pdf_source",
                              label: "PDF 来源",
                              children: paper.pdf_provenance.landing_url ? (
                                <a
                                  href={paper.pdf_provenance.landing_url}
                                  target="_blank"
                                  rel="noreferrer"
                                >
                                  {paper.pdf_provenance.source_label}
                                </a>
                              ) : (
                                paper.pdf_provenance.source_label
                              ),
                            },
                          ]
                        : []),
                      {
                        key: "added",
                        label: "导入日期",
                        children: formatDate(paper.created_at),
                      },
                    ]}
                  />

                  <div className="reading-status">
                    <span>阅读状态</span>
                    <Segmented
                      size="small"
                      value={paper.reading_status}
                      onChange={(value) =>
                        void updateReadingStatus(value as ReadingStatus)
                      }
                      options={[
                        { label: "未读", value: "unread" },
                        { label: "在读", value: "reading" },
                        { label: "已读", value: "done" },
                      ]}
                    />
                  </div>

                  {paper.tags.length > 0 && (
                    <div className="meta-tags">
                      {paper.tags.map((tag) => (
                        <Tag key={tag}>{tag}</Tag>
                      ))}
                    </div>
                  )}

                  {paper.links.length > 0 && (
                    <div className="meta-links">
                      {paper.links.map((link) => (
                        <Button
                          key={`${link.kind}-${link.url}`}
                          size="small"
                          type="link"
                          href={link.url}
                          target="_blank"
                          className="link-button"
                        >
                          <LinkOutlined /> {link.label || link.kind}
                        </Button>
                      ))}
                    </div>
                  )}
                </div>

                <div className="next-card">
                  <div className="section-eyebrow">NEXT</div>
                  <p>
                    M1 导读、M2 阅读笔记与开放 PDF 获取已完成；
                    M3 将支持标题/链接搜索并导入新文献。
                  </p>
                  <div className="local-note">
                    <FilePdfOutlined /> PDF 仅保存在本机
                  </div>
                </div>
              </aside>
            </div>

            <PdfFetchModal
              paper={paper}
              open={fetchOpen}
              onClose={() => setFetchOpen(false)}
              onAttached={handleFetchAttached}
            />
          </>
        )}
      </Spin>
    </div>
  );
}
