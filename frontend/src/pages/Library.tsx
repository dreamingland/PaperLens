import {
  BookOutlined,
  CloudUploadOutlined,
  CompassOutlined,
  EditOutlined,
  FilePdfOutlined,
  MenuUnfoldOutlined,
  SearchOutlined,
  StarFilled,
} from "@ant-design/icons";
import { App, Tooltip } from "antd";
import { useEffect, useMemo, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { PdfImportModal } from "../components/PdfImportModal";
import { DeskSide } from "../components/search/DeskSide";
import { useDeskCollapsed } from "../lib/deskLayout";
import { authorsText } from "../lib/format";
import { computeFieldGroups, computeVenueStats } from "../lib/venueStats";
import type { Paper, Venue } from "../types";

function useDebounced<T>(value: T, delay = 260): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

function CcfBadge({ rank }: { rank: string | null | undefined }) {
  const cls = rank ? rank.toLowerCase() : "none";
  const label = rank ? `CCF ${rank}` : "其它";
  return <span className={`ccf ${cls}`}>{label}</span>;
}

function PaperStatusIcons({ paper }: { paper: Paper }) {
  // 卡片状态图标：全文（本地 PDF）/ 导读 / 读书笔记。有 = 青绿底，无 = 浅灰，
  // 两种状态都显示，扫视整页即可看出哪些缺全文、哪些没有导读或笔记。
  return (
    <span className="pstat">
      <Tooltip title={paper.has_pdf ? "已有全文（本地 PDF）" : "暂无全文，仅元数据"}>
        <span
          className={`pic ${paper.has_pdf ? "on" : "off"}`}
          aria-label={paper.has_pdf ? "已有全文" : "暂无全文"}
        >
          <FilePdfOutlined />
        </span>
      </Tooltip>
      <Tooltip title={paper.has_guide ? "已有导读" : "暂无导读"}>
        <span
          className={`pic ${paper.has_guide ? "on" : "off"}`}
          aria-label={paper.has_guide ? "已有导读" : "暂无导读"}
        >
          <BookOutlined />
        </span>
      </Tooltip>
      <Tooltip title={paper.has_note ? "已有读书笔记" : "暂无读书笔记"}>
        <span
          className={`pic ${paper.has_note ? "on" : "off"}`}
          aria-label={paper.has_note ? "已有读书笔记" : "暂无读书笔记"}
        >
          <EditOutlined />
        </span>
      </Tooltip>
    </span>
  );
}

function PaperCardView({
  paper,
  onOpen,
}: {
  paper: Paper;
  onOpen: (paper: Paper) => void;
}) {
  // 标签最多显示 3 个，其余折叠为「+N」（悬停看全部；搜索仍匹配完整标签集）
  const visibleTags = paper.tags.filter((tag) => tag !== "推荐");
  const shownTags = visibleTags.slice(0, 3);
  const hiddenCount = visibleTags.length - shownTags.length;
  return (
    <button
      type="button"
      className="pcard"
      onClick={() => onOpen(paper)}
    >
      <div className="ptop">
        <span className="vtag">{paper.venue.display_name}</span>
        <CcfBadge rank={paper.venue.ccf_rank} />
        <span className="note-line">{paper.venue.year}</span>
      </div>
      <span className="ptitle">{paper.title}</span>
      <div className="pauth">{authorsText(paper.authors, 3)}</div>
      <p className="psum">
        {paper.summary_short || paper.core_content || "暂无简介"}
      </p>
      <div className="pfoot">
        {/* 标签只占一行：最多 3 个 + 「+N」，超宽时收缩省略，绝不折行 */}
        <span className="ptags">
          {shownTags.map((tag) => (
            <span className="mini" key={tag} title={tag}>
              {tag}
            </span>
          ))}
          {hiddenCount > 0 && (
            <Tooltip title={visibleTags.join("、")}>
              <span className="mini more">+{hiddenCount}</span>
            </Tooltip>
          )}
        </span>
        {paper.is_recommended && <span className="st-on">已推荐</span>}
      </div>
      <PaperStatusIcons paper={paper} />
    </button>
  );
}

export function Library() {
  const { message } = App.useApp();
  const navigate = useNavigate();
  const [searchParams, setSearchParams] = useSearchParams();
  const [venues, setVenues] = useState<Venue[]>([]);
  const [papers, setPapers] = useState<Paper[]>([]);
  const [allPapers, setAllPapers] = useState<Paper[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [field, setField] = useState<string>(
    () => searchParams.get("field") ?? "",
  );
  const [query, setQuery] = useState("");
  const debouncedQuery = useDebounced(query);
  const [yearWindow, setYearWindow] = useState<"" | "1" | "3">("");
  const [ccfRank, setCcfRank] = useState<"" | "A" | "B" | "C" | "other">("");
  const [pdfFilter, setPdfFilter] = useState<string>("");
  const [sort, setSort] = useState("added");
  const [recommendedOnly, setRecommendedOnly] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);
  const [collapsed, setCollapsed] = useDeskCollapsed();

  const currentYear = new Date().getFullYear();
  const yearFrom =
    yearWindow === "1"
      ? currentYear
      : yearWindow === "3"
        ? currentYear - 2
        : undefined;
  const yearTo = yearWindow ? currentYear : undefined;

  const stats = useMemo(() => computeVenueStats(venues), [venues]);
  const fieldGroups = useMemo(() => computeFieldGroups(venues), [venues]);
  const activeField = fieldGroups.find((group) => group.field === field);

  function changeField(nextField: string) {
    setField(nextField);
    const next = new URLSearchParams(searchParams);
    if (nextField) next.set("field", nextField);
    else next.delete("field");
    setSearchParams(next, { replace: true });
  }

  useEffect(() => {
    let alive = true;
    Promise.all([api.venues(), api.papers({ page_size: 500, sort: "added" })])
      .then(([venueList, all]) => {
        if (!alive) return;
        setVenues(venueList);
        setAllPapers(all.items);
      })
      .catch((err) => {
        if (alive) message.error(errorMessage(err));
      });
    return () => {
      alive = false;
    };
  }, [message, refreshKey]);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    setError(null);
    api
      .papers({
        field: field || undefined,
        ccf_rank: ccfRank || undefined,
        year_from: yearFrom,
        year_to: yearTo,
        q: debouncedQuery || undefined,
        pdf: pdfFilter || undefined,
        recommended: recommendedOnly ? true : undefined,
        sort,
        page_size: 500,
      })
      .then((response) => {
        if (!alive) return;
        setPapers(response.items);
      })
      .catch((err) => {
        if (alive) setError(errorMessage(err));
      })
      .finally(() => {
        if (alive) setLoading(false);
      });
    return () => {
      alive = false;
    };
  }, [
    field,
    ccfRank,
    yearWindow,
    pdfFilter,
    recommendedOnly,
    sort,
    debouncedQuery,
    refreshKey,
  ]);

  const hasFilters =
    Boolean(field) ||
    Boolean(ccfRank) ||
    Boolean(yearWindow) ||
    Boolean(pdfFilter) ||
    Boolean(debouncedQuery) ||
    recommendedOnly;

  function refresh() {
    setRefreshKey((value) => value + 1);
  }

  function clearFilters() {
    changeField("");
    setCcfRank("");
    setYearWindow("");
    setPdfFilter("");
    setQuery("");
    setRecommendedOnly(false);
  }

  const openPaper = (paper: Paper) => navigate(`/papers/${paper.id}`);

  return (
    <div className={collapsed ? "desk-shell collapsed" : "desk-shell"}>
      <DeskSide
        venues={venues}
        field={field}
        onField={changeField}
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
            <span className="ttl">文献阅读台</span>
            <span className="spacer" />
            <button
              type="button"
              className="btn sm"
              onClick={() => navigate("/search")}
            >
              <CompassOutlined /> 论文搜索
            </button>
            <button
              type="button"
              className="btn pri sm"
              onClick={() => setImportOpen(true)}
            >
              <CloudUploadOutlined /> 导入 PDF
            </button>
          </div>

          <div className="main-scroll">
            <div className="desk-in">
              <div className="hero">
                <div>
                  <span className="eyebrow">LOCAL-FIRST LIBRARY</span>
                  <h1>{activeField ? activeField.label : "你的文献，都在手边"}</h1>
                  <p>
                    {activeField
                      ? `${activeField.full} · 共 ${activeField.total} 篇；领域与分级依据 CCF 推荐目录（2026）。`
                      : "PDF、笔记、导读与评价保存在本机；需要新文献时，切换到「论文搜索」。"}
                  </p>
                </div>
                <div className="hstats">
                  <div>
                    <b>{stats.total}</b>
                    <span>篇文献</span>
                  </div>
                  <div>
                    <b>{stats.localPdf}</b>
                    <span>篇已挂载 PDF</span>
                  </div>
                  <div>
                    <b>{stats.recommended}</b>
                    <span>篇已推荐</span>
                  </div>
                </div>
              </div>

              <div className="toolbar">
                <label className="search">
                  <SearchOutlined />
                  <input
                    type="search"
                    placeholder="搜索标题、作者、标签"
                    value={query}
                    aria-label="搜索文献"
                    onChange={(event) => setQuery(event.target.value)}
                  />
                </label>
                <select
                  className="sel"
                  value={field}
                  aria-label="领域"
                  onChange={(event) => changeField(event.target.value)}
                >
                  <option value="">全部文献</option>
                  {fieldGroups.map((group) => (
                    <option key={group.field} value={group.field}>
                      {group.label}
                    </option>
                  ))}
                </select>
                <select
                  className="sel"
                  value={yearWindow}
                  aria-label="年份"
                  onChange={(event) =>
                    setYearWindow(event.target.value as "" | "1" | "3")
                  }
                >
                  <option value="">全部时间</option>
                  <option value="1">近一年（{currentYear}）</option>
                  <option value="3">
                    近三年（{currentYear - 2}–{currentYear}）
                  </option>
                </select>
                <select
                  className="sel"
                  value={ccfRank}
                  aria-label="等级"
                  onChange={(event) =>
                    setCcfRank(event.target.value as "" | "A" | "B" | "C" | "other")
                  }
                >
                  <option value="">全部级别</option>
                  <option value="A">CCF-A</option>
                  <option value="B">CCF-B</option>
                  <option value="C">CCF-C</option>
                  <option value="other">其他</option>
                </select>
                <select
                  className="sel"
                  value={pdfFilter}
                  aria-label="PDF 状态"
                  onChange={(event) => setPdfFilter(event.target.value)}
                >
                  <option value="">全部 PDF 状态</option>
                  <option value="local">已挂载 PDF</option>
                  <option value="none">未挂载 PDF</option>
                </select>
                <select
                  className="sel"
                  value={sort}
                  aria-label="排序"
                  onChange={(event) => setSort(event.target.value)}
                >
                  <option value="added">排序：导入时间</option>
                  <option value="venue">排序：会议 / 推荐</option>
                  <option value="priority">排序：优先级</option>
                  <option value="title">排序：标题</option>
                  <option value="relevance">排序：相关度</option>
                </select>
                <button
                  type="button"
                  className={`btn tog${recommendedOnly ? " on" : ""}`}
                  aria-pressed={recommendedOnly}
                  onClick={() => setRecommendedOnly((value) => !value)}
                >
                  <StarFilled /> 仅推荐
                </button>
              </div>

              <div className="lmeta">
                <span>
                  {loading ? "检索中…" : `共 ${papers.length} 篇`}
                  {hasFilters && !loading ? "（已筛选）" : ""}
                </span>
                {hasFilters && (
                  <button type="button" className="link-btn" onClick={clearFilters}>
                    清除筛选
                  </button>
                )}
                <span className="hint">点击卡片查看详情</span>
              </div>

              {error && (
                <div className="error-banner">
                  {error}
                  <button type="button" className="btn sm" onClick={refresh}>
                    重试
                  </button>
                </div>
              )}

              {loading && papers.length === 0 ? (
                <div className="pgrid">
                  {Array.from({ length: 6 }).map((_, index) => (
                    <div className="pcard" key={index} style={{ minHeight: 180 }}>
                      <div className="skeleton-line w-30" />
                      <div className="skeleton-line w-90 tall" />
                      <div className="skeleton-line w-50" />
                      <div className="skeleton-line w-100" />
                    </div>
                  ))}
                </div>
              ) : papers.length === 0 ? (
                <div className="empty-lib">
                  {hasFilters
                    ? "没有符合当前筛选条件的文献，试试清除筛选"
                    : "文献库为空。请先在 backend 运行 python -m app.seed 初始化初始文献。"}
                </div>
              ) : (
                <div className="pgrid">
                  {papers.map((paper) => (
                    <PaperCardView
                      key={paper.id}
                      paper={paper}
                      onOpen={openPaper}
                    />
                  ))}
                </div>
              )}

              <footer className="page-foot">
                <span>PaperLens · 本地文献工作台</span>
                <span>M3 文献发现已上线 · 下一步：批量 PDF 获取 · 导读/笔记联动</span>
              </footer>
            </div>
          </div>
        </div>
      </main>

      <PdfImportModal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={refresh}
        allPapers={allPapers}
      />
    </div>
  );
}
