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
import { DeskSide, type SideTagGroup } from "../components/search/DeskSide";
import { TagCloud, memberTagSet } from "../components/TagCloud";
import { useDeskCollapsed } from "../lib/deskLayout";
import { authorsText } from "../lib/format";
import { useTagGroups } from "../lib/tagGroups";
import {
  buildMergedTopics,
  countTags,
  paperMatchesTopics,
} from "../lib/tagTopics";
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
  highlightTags,
}: {
  paper: Paper;
  onOpen: (paper: Paper) => void;
  highlightTags?: Set<string>;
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
            <span
              className={
                highlightTags?.has(tag) ? "mini hl" : "mini"
              }
              key={tag}
              title={tag}
            >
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
  // 词云两段式确认：已确认分组（侧栏每轮一行，localStorage 持久化）、待确认草稿
  const {
    groups: tagGroups,
    active: activeGroup,
    addGroup,
    activate: activateGroup,
    remove: removeGroup,
  } = useTagGroups();
  const [pendingTags, setPendingTags] = useState<string[] | null>(null);
  const [showTail, setShowTail] = useState(false);
  const [cloudLayout, setCloudLayout] = useState<"flow" | "centered">("centered");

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

  // 词云范围 = 当前领域（或全部文献）；分组视图与领域互斥，此时范围为全部
  const scopedPapers = useMemo(
    () =>
      field
        ? allPapers.filter((paper) => paper.venue.field === field)
        : allPapers,
    [allPapers, field],
  );
  const topics = useMemo(
    () => buildMergedTopics(countTags(scopedPapers)),
    [scopedPapers],
  );
  const topicHeadCount = useMemo(
    () => topics.filter((topic) => topic.count >= 2).length,
    [topics],
  );
  const activeGroupObj =
    tagGroups.find((group) => group.id === activeGroup) ?? null;
  const activeTags = activeGroupObj?.tags ?? [];
  const highlightTags = useMemo(() => memberTagSet(activeTags), [activeTags]);
  // 分组筛选在服务端筛选结果之上再按标签过滤（主题匹配 = 成员标签任一命中）
  const visiblePapers = useMemo(
    () =>
      activeTags.length > 0
        ? papers.filter((paper) => paperMatchesTopics(paper, activeTags))
        : papers,
    [papers, activeTags],
  );
  const sideTagGroups: SideTagGroup[] = useMemo(
    () =>
      tagGroups.map((group) => ({
        ...group,
        count: allPapers.filter((paper) =>
          paperMatchesTopics(paper, group.tags),
        ).length,
      })),
    [tagGroups, allPapers],
  );
  const hiddenByGroup = papers.length - visiblePapers.length;

  function applyField(nextField: string) {
    setField(nextField);
    const next = new URLSearchParams(searchParams);
    if (nextField) next.set("field", nextField);
    else next.delete("field");
    setSearchParams(next, { replace: true });
  }

  function changeField(nextField: string) {
    activateGroup(null);
    setPendingTags(null);
    applyField(nextField);
  }

  function openTagGroup(id: string) {
    activateGroup(id);
    applyField("");
    setPendingTags(null);
  }

  function toggleTopic(topic: string) {
    setPendingTags((current) => {
      const base = current ?? [];
      return base.includes(topic)
        ? base.filter((item) => item !== topic)
        : base.concat(topic);
    });
  }

  function confirmSelection() {
    if (!pendingTags || pendingTags.length === 0) {
      setPendingTags(null);
      return;
    }
    // 相同标签集合（顺序无关）不重复建行：激活已有分组并弹出提示
    const key = [...pendingTags].sort().join("\u0000");
    const existing = tagGroups.find(
      (group) => [...group.tags].sort().join("\u0000") === key,
    );
    if (existing) {
      activateGroup(existing.id);
      message.info("该标签组合已在左侧栏，已切换到已有分组");
      setPendingTags(null);
      return;
    }
    addGroup(pendingTags);
    setPendingTags(null);
  }

  // URL 带领域筛选（?field=）时，恢复的标签分组激活态不再适用
  useEffect(() => {
    if (field) activateGroup(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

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
        tagGroups={sideTagGroups}
        activeGroup={activeGroup}
        onField={changeField}
        onTagGroup={openTagGroup}
        onTagGroupRemove={removeGroup}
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
              <CompassOutlined /> 文献发现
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
                  <h1>
                    {activeGroupObj
                      ? `${activeGroupObj.tags.join("、")} · 相关文献`
                      : activeField
                        ? activeField.label
                        : "你的文献，都在手边"}
                  </h1>
                  <p>
                    {activeField
                      ? `${activeField.full} · 共 ${activeField.total} 篇；领域与分级依据 CCF 推荐目录（2026）。`
                      : "PDF、笔记、导读与评价保存在本机；需要新文献时，切换到「文献发现」。"}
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

              {allPapers.length > 0 && (
              <TagCloud
                scopeText={`${activeField ? `${activeField.label}领域` : "全部文献"} · ${scopedPapers.length} 篇 · ${topicHeadCount} 个主题`}
                topics={topics}
                totalPapers={scopedPapers.length}
                selected={pendingTags ?? activeTags}
                onToggleTopic={toggleTopic}
                showTail={showTail}
                onToggleTail={() => setShowTail((value) => !value)}
                layout={cloudLayout}
                onLayoutChange={setCloudLayout}
              />
              )}

              <div className="lmeta">
                <span>
                  {loading
                    ? "检索中…"
                    : `共 ${visiblePapers.length} 篇${activeGroupObj ? " · 与所选标签相关" : ""}`}
                  {hasFilters && !loading ? "（已筛选）" : ""}
                </span>
                {hasFilters && (
                  <button type="button" className="link-btn" onClick={clearFilters}>
                    清除筛选
                  </button>
                )}
                {pendingTags !== null ? (
                  <span className="draft-sel">
                    <span className="draft-label">本次选择：</span>
                    {pendingTags.length === 0 ? (
                      <span className="draft-empty">（尚未选择标签）</span>
                    ) : (
                      pendingTags.map((tag) => (
                        <span className="draft-chip" key={tag}>
                          {tag}
                          <button
                            type="button"
                            aria-label={`移除 ${tag}`}
                            onClick={() =>
                              setPendingTags((current) =>
                                (current ?? []).filter((item) => item !== tag),
                              )
                            }
                          >
                            ✕
                          </button>
                        </span>
                      ))
                    )}
                    <button
                      type="button"
                      className="btn pri sm"
                      onClick={confirmSelection}
                    >
                      确认
                    </button>
                    <button
                      type="button"
                      className="draft-cancel"
                      onClick={() => setPendingTags(null)}
                    >
                      取消
                    </button>
                  </span>
                ) : (
                  activeGroupObj &&
                  hiddenByGroup > 0 && (
                    <span className="hidden-note">
                      已隐藏 {hiddenByGroup} 篇不相关
                    </span>
                  )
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

              {loading && visiblePapers.length === 0 ? (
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
              ) : visiblePapers.length === 0 ? (
                <div className="empty-lib">
                  {activeGroupObj
                    ? "没有与所选标签相关的文献，试试删除该分组或更换标签"
                    : hasFilters
                      ? "没有符合当前筛选条件的文献，试试清除筛选"
                      : "文献库为空。请先在 backend 运行 python -m app.seed 初始化初始文献。"}
                </div>
              ) : (
                <div className="pgrid">
                  {visiblePapers.map((paper) => (
                    <PaperCardView
                      key={paper.id}
                      paper={paper}
                      onOpen={openPaper}
                      highlightTags={highlightTags}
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
