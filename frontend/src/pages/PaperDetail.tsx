import {
  ArrowLeftOutlined,
  BookOutlined,
  CloudDownloadOutlined,
  CloudUploadOutlined,
  CompassOutlined,
  DeleteOutlined,
  ExclamationCircleOutlined,
  FilePdfOutlined,
  LinkOutlined,
  MenuUnfoldOutlined,
  RestOutlined,
  StarFilled,
} from "@ant-design/icons";
import { App } from "antd";
import { useEffect, useRef, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { api, errorDetail, errorMessage } from "../api/client";
import { GuideWorkspace } from "../components/GuideWorkspace";
import { NoteWorkspace } from "../components/NoteWorkspace";
import { PdfFetchModal } from "../components/PdfFetchModal";
import { DeskSide } from "../components/search/DeskSide";
import { useDeskCollapsed } from "../lib/deskLayout";
import { authorsText, formatDate } from "../lib/format";
import type { Paper, PdfFetchResult, ReadingStatus, Venue } from "../types";

function CcfBadge({ rank }: { rank: string | null | undefined }) {
  const cls = rank ? rank.toLowerCase() : "none";
  const label = rank ? `CCF ${rank}` : "其它";
  return <span className={`ccf ${cls}`}>{label}</span>;
}

const READING_STATUS_LABEL: Record<ReadingStatus, string> = {
  unread: "未读",
  reading: "在读",
  done: "已读",
};

export function PaperDetail() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const { message, modal } = App.useApp();
  const [paper, setPaper] = useState<Paper | null>(null);
  const [venues, setVenues] = useState<Venue[]>([]);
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
  const [collapsed, setCollapsed] = useDeskCollapsed();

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

  useEffect(() => {
    let alive = true;
    api
      .venues()
      .then((venueList) => {
        if (alive) setVenues(venueList);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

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

  function removePaper() {
    if (!paper) return;
    modal.confirm({
      title: "删除这篇文献？",
      content: (
        <div>
          <p>
            《{paper.title}》将从库里删除，同时清掉它的本地 PDF、导读、图表、笔记与问答记录，不可恢复。
          </p>
          <p className="muted">导入记录（来源会话）不受影响。</p>
        </div>
      ),
      width: 480,
      okText: "删除",
      okButtonProps: { danger: true },
      cancelText: "取消",
      onOk: async () => {
        try {
          await api.deletePaper(paper.id);
          message.success("文献已删除");
          navigate("/");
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

  function goField(field: string) {
    navigate(field ? `/?field=${encodeURIComponent(field)}` : "/");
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
            <span className="fetch-source-tag">
              {paper.pdf_provenance.source_label}
            </span>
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
      <div className="pdf-empty">
        <p>还没有挂载 PDF。可以手动导入，或让 PaperLens 尝试从开放获取来源获取。</p>
        <div className="pdf-empty-actions">
          <button
            type="button"
            className="btn pri"
            onClick={() => fileRef.current?.click()}
          >
            <CloudUploadOutlined /> 导入 PDF
          </button>
          <button type="button" className="btn" onClick={() => setFetchOpen(true)}>
            <CloudDownloadOutlined /> 尝试获取开放版
          </button>
        </div>
      </div>
    </div>
  );

  const trackSession = [paper?.track, paper?.session].filter(Boolean).join(" · ");

  return (
    <div className={collapsed ? "desk-shell collapsed" : "desk-shell"}>
      <DeskSide
        venues={venues}
        field=""
        onField={goField}
        onCollapse={() => setCollapsed(true)}
      />

      <main className="desk-main">
        <div className="main-in">
          <div className="topbar">
            {collapsed && (
              <button
                type="button"
                className="icon-btn"
                aria-label="显示侧栏"
                title="显示侧栏"
                onClick={() => setCollapsed(false)}
              >
                <MenuUnfoldOutlined />
              </button>
            )}
            <button
              type="button"
              className="btn ghost sm"
              onClick={() => navigate("/")}
            >
              <ArrowLeftOutlined /> 返回文献库
            </button>
            <span className="spacer" />
            <span className="ttl">文献阅读台</span>
          </div>

          <div className="main-scroll">
            <div className="detail-in">
              {loading && !paper && (
                <div>
                  <div className="skeleton-line w-30" />
                  <div className="skeleton-line w-90 tall" />
                  <div className="skeleton-line w-50" />
                  <div className="skeleton-line w-100" />
                </div>
              )}

              {error && (
                <div className="error-banner">
                  {error}
                  <button
                    type="button"
                    className="btn sm"
                    onClick={() => void load()}
                  >
                    重试
                  </button>
                </div>
              )}

              {paper && (
                <>
                  <div className="dtop">
                    <div className="dmeta">
                      <span className="vtag">{paper.venue.display_name}</span>
                      <CcfBadge rank={paper.venue.ccf_rank} />
                      <span>{paper.venue.year}</span>
                      <span>{paper.venue.field_label}</span>
                      {paper.is_recommended && (
                        <span className="st-on">
                          <StarFilled /> 建议优先阅读
                        </span>
                      )}
                      {paper.needs_review && (
                        <span className="st-on">元信息待补全</span>
                      )}
                    </div>
                    <h1 className="dt">{paper.title}</h1>
                    <div className="authors">{authorsText(paper.authors, 8)}</div>
                  </div>

                  <div className="dacts">
                    <button
                      type="button"
                      className="btn pri"
                      disabled={!paper.has_pdf}
                      title={
                        paper.has_pdf
                          ? "打开导读页；没有导读时可一键生成"
                          : "先导入 PDF 才能生成导读"
                      }
                      onClick={() => switchTab("guide")}
                    >
                      <BookOutlined /> {paper.has_guide ? "查看导读" : "生成导读"}
                    </button>
                    <button
                      type="button"
                      className="btn"
                      disabled={uploading}
                      onClick={() => fileRef.current?.click()}
                    >
                      <CloudUploadOutlined /> {paper.has_pdf ? "替换 PDF" : "导入 PDF"}
                    </button>
                    {!paper.has_pdf && (
                      <button
                        type="button"
                        className="btn"
                        onClick={() => setFetchOpen(true)}
                      >
                        <CloudDownloadOutlined /> 尝试获取开放版
                      </button>
                    )}
                    {paper.has_pdf && (
                      <button
                        type="button"
                        className="btn danger"
                        onClick={removePdf}
                      >
                        <DeleteOutlined /> 移除 PDF
                      </button>
                    )}
                    {paper.external_url && (
                      <a
                        className="btn"
                        href={paper.external_url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        <LinkOutlined /> 原文链接
                      </a>
                    )}
                    <button
                      type="button"
                      className="btn"
                      onClick={() =>
                        navigate("/search", {
                          state: {
                            prefill: `从《${paper.title}》的参考文献中找与它主题相关的论文`,
                          },
                        })
                      }
                    >
                      <CompassOutlined /> 查找相关文献
                    </button>
                    <button
                      type="button"
                      className="btn danger"
                      onClick={removePaper}
                    >
                      <RestOutlined /> 删除文献
                    </button>
                  </div>

                  {paper.needs_review && (
                    <div className="warn">
                      <ExclamationCircleOutlined />
                      <span>
                        该条目来自调研文档的边界列表，作者或链接可能缺失；导入 PDF
                        或后续补全元信息即可完善。
                      </span>
                    </div>
                  )}

                  <div
                    className={`detail-grid ${
                      tab === "guide"
                        ? "guide-mode"
                        : tab === "note"
                          ? "note-mode"
                          : ""
                    }`}
                  >
                    <main className="detail-main">
                      <section className="dsec">
                        <h3>CORE CONTENT</h3>
                        <p>{paper.core_content || paper.summary_short || "暂无简介"}</p>
                        {paper.abstract && paper.abstract !== paper.core_content && (
                          <>
                            <h3>ABSTRACT</h3>
                            <p className="abstract-text">{paper.abstract}</p>
                          </>
                        )}
                      </section>

                      <div className="detail-tabs">
                        <div className="tabs" role="tablist">
                          <button
                            type="button"
                            role="tab"
                            aria-selected={tab === "guide"}
                            className={`tab${tab === "guide" ? " on" : ""}`}
                            onClick={() => switchTab("guide")}
                          >
                            导读
                          </button>
                          <button
                            type="button"
                            role="tab"
                            aria-selected={tab === "note"}
                            className={`tab${tab === "note" ? " on" : ""}`}
                            onClick={() => switchTab("note")}
                          >
                            笔记
                          </button>
                          <button
                            type="button"
                            role="tab"
                            aria-selected={tab === "pdf"}
                            className={`tab${tab === "pdf" ? " on" : ""}`}
                            onClick={() => switchTab("pdf")}
                          >
                            {paper.has_pdf ? "原文 PDF" : "原文 PDF (未挂载)"}
                          </button>
                        </div>

                        {tab === "pdf" ? (
                          pdfTab
                        ) : (
                          <div className="tab-panel">
                            {tab === "guide" ? guideTab : noteTab}
                          </div>
                        )}
                      </div>
                    </main>

                    <aside className="detail-aside">
                      <div className="meta-card">
                        <div className="section-eyebrow">METADATA</div>
                        <dl className="meta-list">
                          <div>
                            <dt>会议/期刊</dt>
                            <dd>{paper.venue.display_name}</dd>
                          </div>
                          <div>
                            <dt>领域 / CCF</dt>
                            <dd>
                              {paper.venue.ccf_rank
                                ? `${paper.venue.field_label} · CCF ${paper.venue.ccf_rank} 类`
                                : paper.venue.field_label}
                            </dd>
                          </div>
                          <div>
                            <dt>轨道/会话</dt>
                            <dd>{trackSession || "—"}</dd>
                          </div>
                          <div>
                            <dt>DOI</dt>
                            <dd>
                              {paper.doi ? (
                                <a
                                  href={`https://doi.org/${paper.doi}`}
                                  target="_blank"
                                  rel="noreferrer"
                                >
                                  {paper.doi}
                                </a>
                              ) : (
                                "—"
                              )}
                            </dd>
                          </div>
                          <div>
                            <dt>本地 PDF</dt>
                            <dd>
                              {paper.has_pdf
                                ? `${paper.page_count || "?"} 页`
                                : "未挂载"}
                            </dd>
                          </div>
                          {paper.pdf_provenance && (
                            <div>
                              <dt>PDF 来源</dt>
                              <dd>
                                {paper.pdf_provenance.landing_url ? (
                                  <a
                                    href={paper.pdf_provenance.landing_url}
                                    target="_blank"
                                    rel="noreferrer"
                                  >
                                    {paper.pdf_provenance.source_label}
                                  </a>
                                ) : (
                                  paper.pdf_provenance.source_label
                                )}
                              </dd>
                            </div>
                          )}
                          <div>
                            <dt>导入日期</dt>
                            <dd>{formatDate(paper.created_at)}</dd>
                          </div>
                        </dl>

                        <div className="reading-status">
                          <span>阅读状态</span>
                          <div className="pills">
                            {(
                              ["unread", "reading", "done"] as ReadingStatus[]
                            ).map((status) => (
                              <button
                                key={status}
                                type="button"
                                className={`pill${
                                  paper.reading_status === status ? " on" : ""
                                }`}
                                onClick={() => void updateReadingStatus(status)}
                              >
                                {READING_STATUS_LABEL[status]}
                              </button>
                            ))}
                          </div>
                        </div>

                        {paper.tags.length > 0 && (
                          <div className="meta-tags">
                            {paper.tags.map((tag) => (
                              <span className="mini" key={tag}>
                                {tag}
                              </span>
                            ))}
                          </div>
                        )}

                        {paper.links.length > 0 && (
                          <div className="meta-links">
                            {paper.links.map((link) => (
                              <a
                                key={`${link.kind}-${link.url}`}
                                href={link.url}
                                target="_blank"
                                rel="noreferrer"
                              >
                                <LinkOutlined /> {link.label || link.kind}
                              </a>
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
                </>
              )}
            </div>
          </div>
        </div>
      </main>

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

      {paper && (
        <PdfFetchModal
          paper={paper}
          open={fetchOpen}
          onClose={() => setFetchOpen(false)}
          onAttached={handleFetchAttached}
        />
      )}
    </div>
  );
}
