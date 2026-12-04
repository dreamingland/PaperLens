import {
  CloudUploadOutlined,
  CompassOutlined,
  SearchOutlined,
  StarFilled,
} from "@ant-design/icons";
import {
  App,
  Button,
  Empty,
  Input,
  Select,
  Spin,
  Tag,
  Tooltip,
} from "antd";
import { useEffect, useMemo, useState } from "react";
import { Link } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { DiscoveryModal } from "../components/DiscoveryModal";
import { PaperCard } from "../components/PaperCard";
import { PdfImportModal } from "../components/PdfImportModal";
import type { Paper, Venue } from "../types";

function useDebounced<T>(value: T, delay = 260): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = window.setTimeout(() => setDebounced(value), delay);
    return () => window.clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}

export function Library() {
  const { message } = App.useApp();
  const [venues, setVenues] = useState<Venue[]>([]);
  const [papers, setPapers] = useState<Paper[]>([]);
  const [allPapers, setAllPapers] = useState<Paper[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [venueId, setVenueId] = useState<string | undefined>();
  const [query, setQuery] = useState("");
  const debouncedQuery = useDebounced(query);
  const [relevance, setRelevance] = useState<string>("");
  const [pdfFilter, setPdfFilter] = useState<string>("");
  const [sort, setSort] = useState("venue");
  const [recommendedOnly, setRecommendedOnly] = useState(false);
  const [importOpen, setImportOpen] = useState(false);
  const [discoveryOpen, setDiscoveryOpen] = useState(false);
  const [refreshKey, setRefreshKey] = useState(0);

  const stats = useMemo(() => {
    return venues.reduce(
      (acc, venue) => ({
        total: acc.total + venue.total,
        core: acc.core + venue.core,
        localPdf: acc.localPdf + venue.local_pdf,
        recommended: acc.recommended + venue.recommended,
      }),
      { total: 0, core: 0, localPdf: 0, recommended: 0 },
    );
  }, [venues]);

  useEffect(() => {
    let alive = true;
    Promise.all([api.venues(), api.papers({ page_size: 500, sort: "venue" })])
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
        venue_id: venueId,
        relevance: relevance || undefined,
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
    venueId,
    relevance,
    pdfFilter,
    recommendedOnly,
    sort,
    debouncedQuery,
    refreshKey,
  ]);

  const activeVenue = venues.find((venue) => venue.id === venueId);
  const hasFilters =
    Boolean(venueId) ||
    Boolean(relevance) ||
    Boolean(pdfFilter) ||
    Boolean(debouncedQuery) ||
    recommendedOnly;

  function refresh() {
    setRefreshKey((value) => value + 1);
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <Link to="/" className="brand">
          <span className="brand-mark">P</span>
          <span>
            <span className="brand-name">PaperLens</span>
            <span className="brand-sub">Agentic Data Systems</span>
          </span>
        </Link>

        <div className="side-section">
          <div className="side-label">COLLECTIONS</div>
          <button
            type="button"
            className={`side-item ${!venueId ? "is-active" : ""}`}
            onClick={() => setVenueId(undefined)}
          >
            <span className="side-item-name">全部文献</span>
            <span className="side-count">{stats.total}</span>
          </button>
          {venues.map((venue) => (
            <button
              key={venue.id}
              type="button"
              className={`side-item ${venueId === venue.id ? "is-active" : ""}`}
              onClick={() => setVenueId(venue.id)}
            >
              <span
                className="venue-dot"
                style={{ background: venue.color || "#0f766e" }}
              />
              <span className="side-item-name">
                {venue.name} <span className="side-year">{venue.year}</span>
              </span>
              <span className="side-count">{venue.total}</span>
            </button>
          ))}
        </div>

        <div className="side-section">
          <div className="side-label">STATUS</div>
          <div className="side-stat">
            <span>本地 PDF</span>
            <strong>{stats.localPdf}</strong>
          </div>
          <div className="side-stat">
            <span>推荐优先读</span>
            <strong>{stats.recommended}</strong>
          </div>
          <div className="side-stat">
            <span>核心论文</span>
            <strong>{stats.core}</strong>
          </div>
        </div>

        <div className="sidebar-foot">
          <Tooltip title="论文 PDF 由你自行下载，再通过“导入 PDF”挂载；系统不会自动抓取。">
            <span className="foot-note">
              <CloudUploadOutlined /> PDF 自备 · 本地优先
            </span>
          </Tooltip>
          <span className="foot-version">v0.1 · M3</span>
        </div>
      </aside>

      <main className="main">
        <header className="library-hero">
          <div className="eyebrow">AGENTIC DATA SYSTEMS · LITERATURE</div>
          <div className="hero-row">
            <div>
              <h1>{activeVenue ? activeVenue.display_name : "文献调研库"}</h1>
              <p className="hero-desc">
                {activeVenue
                  ? `浏览 ${activeVenue.display_name} 中与 LLM Agent 相关的论文。`
                  : "按会议浏览论文，挂载本地 PDF，为下一步的精读导读与个人笔记做准备。"}
              </p>
            </div>
            <div className="hero-stats">
              <div>
                <strong>{stats.total}</strong>
                <span>篇文献</span>
              </div>
              <div>
                <strong>{stats.core}</strong>
                <span>核心</span>
              </div>
              <div>
                <strong>{stats.localPdf}</strong>
                <span>本地 PDF</span>
              </div>
              <div>
                <strong>{stats.recommended}</strong>
                <span>推荐</span>
              </div>
            </div>
          </div>
        </header>

        <section className="toolbar">
          <Input
            className="search-input"
            size="large"
            allowClear
            prefix={<SearchOutlined />}
            placeholder="搜索标题、作者、简介、笔记…"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          <Select
            size="large"
            value={relevance}
            onChange={setRelevance}
            options={[
              { value: "", label: "全部相关度" },
              { value: "core", label: "核心论文" },
              { value: "boundary", label: "边界/相关" },
              { value: "demo", label: "Demo" },
            ]}
          />
          <Select
            size="large"
            value={pdfFilter}
            onChange={setPdfFilter}
            options={[
              { value: "", label: "全部 PDF 状态" },
              { value: "local", label: "已挂载 PDF" },
              { value: "none", label: "未挂载 PDF" },
            ]}
          />
          <Select
            size="large"
            value={sort}
            onChange={setSort}
            options={[
              { value: "venue", label: "按会议 / 推荐排序" },
              { value: "priority", label: "按优先级" },
              { value: "title", label: "按标题" },
              { value: "added", label: "按导入时间" },
              { value: "relevance", label: "按相关度" },
            ]}
          />
          <Button
            size="large"
            className={recommendedOnly ? "filter-toggle is-on" : "filter-toggle"}
            icon={<StarFilled />}
            onClick={() => setRecommendedOnly((value) => !value)}
          >
            仅推荐
          </Button>
          <Button
            size="large"
            icon={<CompassOutlined />}
            onClick={() => setDiscoveryOpen(true)}
          >
            文献发现
          </Button>
          <Button
            size="large"
            type="primary"
            icon={<CloudUploadOutlined />}
            onClick={() => setImportOpen(true)}
          >
            导入 PDF
          </Button>
        </section>

        <div className="list-meta">
          <span>
            {loading
              ? "检索中…"
              : `共 ${papers.length} 条${hasFilters ? "（已筛选）" : ""}`}
          </span>
          {hasFilters && (
            <Button
              type="link"
              size="small"
              onClick={() => {
                setVenueId(undefined);
                setRelevance("");
                setPdfFilter("");
                setQuery("");
                setRecommendedOnly(false);
              }}
            >
              清除筛选
            </Button>
          )}
          <span className="meta-spacer" />
          <span className="meta-hint">
            点击卡片查看详情 · 由调研文档 + 8 篇 SIGMOD 本地论文初始化
          </span>
        </div>

        {error && (
          <div className="error-banner">
            {error}
            <Button size="small" onClick={refresh}>
              重试
            </Button>
          </div>
        )}

        {loading && papers.length === 0 ? (
          <div className="paper-grid">
            {Array.from({ length: 6 }).map((_, index) => (
              <div className="paper-card skeleton-card" key={index}>
                <div className="skeleton-line w-30" />
                <div className="skeleton-line w-90 tall" />
                <div className="skeleton-line w-50" />
                <div className="skeleton-line w-100" />
                <div className="skeleton-line w-80" />
              </div>
            ))}
          </div>
        ) : papers.length === 0 ? (
          <Empty
            className="library-empty"
            description={
              hasFilters
                ? "没有符合当前筛选条件的文献"
                : "文献库为空。请先在 backend 运行 python -m app.seed 初始化初始文献。"
            }
          />
        ) : (
          <Spin spinning={loading}>
            <div className="paper-grid">
              {papers.map((paper) => (
                <PaperCard key={paper.id} paper={paper} />
              ))}
            </div>
          </Spin>
        )}

        <footer className="page-footer">
          <span>
            PaperLens · 本地文献工作台 ·{" "}
            <Tag className="tiny-tag">DeepSeek + Qwen 配置就绪</Tag>
          </span>
          <span>M3 文献发现已上线 · 下一步：批量 PDF 获取 · 导读/笔记联动</span>
        </footer>
      </main>

      <PdfImportModal
        open={importOpen}
        onClose={() => setImportOpen(false)}
        onImported={refresh}
        allPapers={allPapers}
      />
      <DiscoveryModal
        open={discoveryOpen}
        onClose={() => setDiscoveryOpen(false)}
        onImported={refresh}
      />
    </div>
  );
}
