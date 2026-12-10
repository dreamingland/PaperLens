import { CheckOutlined, DownOutlined } from "@ant-design/icons";
import { useMemo, useState } from "react";
import { SOURCE_LABELS } from "../../lib/discoveryView";
import { MarkdownArticle } from "../MarkdownArticle";
import type {
  DiscoveryAnalysisResult,
  DiscoveryFilterCard,
  DiscoveryFilterConditions,
  DiscoveryFilterOther,
  DiscoveryPoolEntry,
  Relevance,
} from "../../types";

const SCOPE_LABELS: Record<"current" | "all", string> = {
  current: "当前讨论",
  all: "全部结果",
};

const SCOPE_TITLES: Record<"current" | "all", string> = {
  current: "只在前面讨论到的论文里找（上一轮筛选或回答涉及的）",
  all: "在本次检索的全部结果里找",
};

/** 互补范围只在命中不同时才值得切换：当前讨论 ⊆ 全部结果，数量相等即同一批论文。 */
function otherScope(card: DiscoveryFilterCard | null): DiscoveryFilterOther | null {
  return card?.other && card.other.count !== card.count ? card.other : null;
}

/** 范围切换按钮；计数为「另命中」口径（已扣除提到的论文），调用方保证两范围集合不同。 */
function ScopeSwitch({
  scope,
  count,
  otherScope,
  otherCount,
  viewScope,
  onViewScope,
}: {
  scope: "current" | "all";
  count: number;
  otherScope: "current" | "all";
  otherCount: number;
  viewScope: "current" | "all" | null;
  onViewScope: (scope: "current" | "all" | null) => void;
}) {
  return (
    <div className="af-scope">
      <button
        type="button"
        className={viewScope == null ? "on" : ""}
        title={SCOPE_TITLES[scope]}
        onClick={() => onViewScope(null)}
      >
        {SCOPE_LABELS[scope]} · 命中 {count} 篇
      </button>
      <button
        type="button"
        className={viewScope != null ? "on" : ""}
        title={SCOPE_TITLES[otherScope]}
        onClick={() => onViewScope(otherScope)}
      >
        {SCOPE_LABELS[otherScope]} · 命中 {otherCount} 篇
      </button>
    </div>
  );
}

/** 筛选条件 → 展示 chips。 */
export function conditionChips(c: DiscoveryFilterConditions): string[] {
  const chips: string[] = [];
  for (const rank of c.ccf ?? []) chips.push(`CCF ${rank}`);
  if (c.year_from != null && c.year_to != null) {
    chips.push(
      c.year_from === c.year_to
        ? `${c.year_from} 年`
        : `${c.year_from}–${c.year_to} 年`,
    );
  } else if (c.year_from != null) {
    chips.push(`${c.year_from} 年起`);
  } else if (c.year_to != null) {
    chips.push(`截至 ${c.year_to} 年`);
  }
  for (const venue of c.venue ?? []) chips.push(venue);
  if (c.author) chips.push(`作者含 ${c.author}`);
  if (c.keywords?.length) {
    const list = c.keywords;
    chips.push(
      list.length <= 3
        ? `关键词 ${list.join(" / ")}`
        : `关键词 ${list.slice(0, 3).join(" / ")} 等 ${list.length} 个`,
    );
  }
  if (c.citations_min != null) chips.push(`被引 ≥ ${c.citations_min}`);
  for (const source of c.sources ?? []) {
    chips.push(`来源 ${SOURCE_LABELS[source] || source}`);
  }
  if (c.has_pdf) chips.push("有 PDF");
  if (c.top) chips.push(`前 ${c.top} 篇`);
  return chips;
}

/** 编号 + 标题 + 元信息 + 一句说明的紧凑行（检索结果行去掉反馈按钮的变体）。 */
export function PoolEntryRow({
  entry,
  checked,
  imported,
  onCheck,
  onOpen,
}: {
  entry: DiscoveryPoolEntry;
  checked?: boolean;
  imported?: boolean;
  onCheck?: (checked: boolean) => void;
  onOpen: () => void;
}) {
  const ccf = (entry.ccf_rank || "").toUpperCase();
  // 「提到的论文」显示本轮回答对该篇的说明；筛选结果和早先的轮次只有检索理由
  const line = entry.note || entry.reason;
  return (
    <div className={`row${checked ? " sel" : ""}`}>
      {onCheck && (
        <input
          type="checkbox"
          className="chk"
          checked={!!checked}
          onChange={(event) => onCheck(event.target.checked)}
        />
      )}
      <div className="rbody">
        <div className="rtitle-wrap">
          <span className="rno">{entry.n}</span>
          <button
            type="button"
            className="rtitle"
            onClick={onOpen}
            title="查看摘要与详情"
          >
            {entry.title}
          </button>
        </div>
        <div className="rmeta">
          <span>{entry.venue_name || entry.venue || "未分类"}</span>
          {entry.year != null && <span>{entry.year}</span>}
          <span className={`ccf ${ccf ? ccf.toLowerCase() : "none"}`}>
            {entry.ccf_rank ? `CCF-${entry.ccf_rank}` : "其它"}
          </span>
          {entry.citation_count != null && <span>被引 {entry.citation_count}</span>}
          {entry.score != null && <span className="rscore">相关度 {entry.score}</span>}
          {imported && <span className="lib-chip in">已导入</span>}
        </div>
        {line && <div className="rreason">{line}</div>}
      </div>
    </div>
  );
}

/** 完成的分析卡片：回答 → 提到的论文（主列表，每轮都有）→ 另命中的折叠 → 导入栏。
 * 主列表可折叠：搜索轮默认展开，追问轮默认收起（defaultListOpen）。 */
export function AnalysisCard({
  result,
  importing,
  importedNs,
  onImport,
  onOpenPaper,
  defaultListOpen = true,
}: {
  result: DiscoveryAnalysisResult;
  importing: boolean;
  importedNs: number[];
  onImport: (entries: DiscoveryPoolEntry[], relevance: Relevance) => void;
  onOpenPaper: (entry: DiscoveryPoolEntry) => void;
  defaultListOpen?: boolean;
}) {
  const filter = result.filter;
  const [viewScope, setViewScope] = useState<"current" | "all" | null>(null);
  const [expanded, setExpanded] = useState(false);
  const [listOpen, setListOpen] = useState(defaultListOpen);
  const [relevance, setRelevance] = useState<Relevance>("core");
  // 列表默认不选中，由用户自己勾选
  const [selected, setSelected] = useState<number[]>([]);

  const entryByN = useMemo(() => {
    const map = new Map<number, DiscoveryPoolEntry>();
    for (const entry of filter?.candidates ?? []) map.set(entry.n, entry);
    for (const entry of filter?.other?.candidates ?? []) map.set(entry.n, entry);
    for (const entry of result.cited_papers) map.set(entry.n, entry);
    return map;
  }, [filter, result.cited_papers]);

  const other = otherScope(filter);

  function toggle(n: number, checked: boolean) {
    setSelected((previous) =>
      checked
        ? [...new Set([...previous, n])]
        : previous.filter((item) => item !== n),
    );
  }

  function importSelected() {
    const entries = [...selected]
      .sort((a, b) => a - b)
      .map((n) => entryByN.get(n))
      .filter(
        (entry): entry is DiscoveryPoolEntry =>
          !!entry && !importedNs.includes(entry.n),
      );
    if (entries.length === 0) return;
    onImport(entries, relevance);
    setSelected([]);
  }

  // 主列表是被点名的论文；折叠里放命中的其余论文（未点名的），避免重复展示
  const citedNs = useMemo(
    () => new Set(result.cited_papers.map((entry) => entry.n)),
    [result.cited_papers],
  );
  const extraCurrent = (filter?.candidates ?? []).filter(
    (entry) => !citedNs.has(entry.n),
  );
  const extraOther = (other?.candidates ?? []).filter(
    (entry) => !citedNs.has(entry.n),
  );
  // 切换按钮的计数与折叠列表同口径（扣除提到的论文，避免与上面重复计数）。
  // 扣除同一批 citedNs 后子集关系不变，两列表等长且互含即同一集合。
  // other.candidates 后端封顶 100 条，超出时列表不完整，退回原始计数判断。
  const sameExtra =
    other != null &&
    other.count <= 100 &&
    extraCurrent.length === extraOther.length &&
    extraOther.every((entry) => extraCurrent.some((cur) => cur.n === entry.n));
  const switchable = other != null && !sameExtra;
  const activeViewScope = switchable ? viewScope : null;
  const viewingOther = activeViewScope != null;
  const extraEntries = viewingOther ? extraOther : extraCurrent;
  const showCollapse =
    filter != null && (extraCurrent.length > 0 || extraOther.length > 0);

  const importBar = (
    <div className="mact">
      <label>
        <input
          type="checkbox"
          className="chk"
          checked={
            entryByN.size > 0 && selected.length === [...entryByN.keys()].length
          }
          onChange={(event) =>
            setSelected(event.target.checked ? [...entryByN.keys()] : [])
          }
        />
        全选
      </label>
      <span className="rcount">已选 {selected.length} 篇</span>
      <select
        className="sel"
        value={relevance}
        onChange={(event) => setRelevance(event.target.value as Relevance)}
      >
        <option value="core">导入为核心</option>
        <option value="boundary">导入为边界</option>
        <option value="demo">导入为 Demo</option>
      </select>
      <button
        className="btn pri"
        disabled={selected.length === 0 || importing}
        onClick={importSelected}
      >
        <CheckOutlined /> 加入文献库（{selected.length}）
      </button>
    </div>
  );

  return (
    <div className="acard">
      <div className="aanswer">
        <MarkdownArticle markdown={result.answer} />
      </div>

      {result.cited_papers.length > 0 && (
        <div className={`acited results${listOpen ? " open" : ""}`}>
          <button
            type="button"
            className="proc-head"
            onClick={() => setListOpen((value) => !value)}
          >
            <span className="sum">
              提到的论文 · 引用 {result.cited_papers.length} 篇
            </span>
            <DownOutlined className="chev" />
          </button>
          {listOpen &&
            result.cited_papers.map((entry) => (
              <PoolEntryRow
                key={entry.n}
                entry={entry}
                checked={selected.includes(entry.n)}
                imported={importedNs.includes(entry.n)}
                onCheck={(checked) => toggle(entry.n, checked)}
                onOpen={() => onOpenPaper(entry)}
              />
            ))}
        </div>
      )}

      {filter && showCollapse && (
        /* 单层框：与检索结果卡同构（.results 提供边框，头部/行都是直接子元素） */
        <div className={`afcard results${expanded ? " open" : ""}`}>
          <div className="af-head">
            <button
              type="button"
              className="af-toggle"
              onClick={() => setExpanded((value) => !value)}
            >
              {expanded ? "▾" : "▸"} 另命中 {extraEntries.length} 篇 ·{" "}
              {expanded ? "收起" : "展开查看"}
            </button>
            <div className="chips">
              {conditionChips(filter.conditions).map((chip) => (
                <span key={chip} className="chip acc">
                  {chip}
                </span>
              ))}
            </div>
          </div>
          {expanded && (
            <>
              {switchable && other && (
                <ScopeSwitch
                  scope={filter.scope}
                  count={extraCurrent.length}
                  otherScope={other.scope}
                  otherCount={extraOther.length}
                  viewScope={activeViewScope}
                  onViewScope={setViewScope}
                />
              )}
              {extraEntries.length === 0 ? (
                <p className="af-empty">该范围下没有额外的论文</p>
              ) : (
                extraEntries.map((entry) => (
                  <PoolEntryRow
                    key={entry.n}
                    entry={entry}
                    checked={selected.includes(entry.n)}
                    imported={importedNs.includes(entry.n)}
                    onCheck={(checked) => toggle(entry.n, checked)}
                    onOpen={() => onOpenPaper(entry)}
                  />
                ))
              )}
            </>
          )}
        </div>
      )}

      {/* 主列表与另命中都没展开时没有可勾选的行，导入栏一并收起 */}
      {entryByN.size > 0 && (listOpen || expanded) && importBar}
    </div>
  );
}
