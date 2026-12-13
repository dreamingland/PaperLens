import { computeFieldGroups, computeVenueStats } from "../../lib/venueStats";
import type { Venue } from "../../types";
import { SideHead } from "../SideHead";
import { WorkspaceSwitch } from "./WorkspaceSwitch";

export interface SideTagGroup {
  id: string;
  tags: string[];
  count: number;
}

/**
 * 文献阅读台左侧导航（原型 .side.desk）：品牌 + 工作区切换 + 已选标签分组 + 领域导航。
 * 分组行（每轮词云确认一行）放在最上面，与下方领域分类之间以分隔线隔开；
 * 「全部文献」归入分类块首行。venues 为空数组时（尚未加载）计数显示 0。
 */
export function DeskSide({
  venues,
  field,
  tagGroups = [],
  activeGroup = null,
  onField,
  onTagGroup,
  onTagGroupRemove,
  onCollapse,
}: {
  venues: Venue[];
  field: string;
  tagGroups?: SideTagGroup[];
  activeGroup?: string | null;
  onField: (field: string) => void;
  onTagGroup?: (id: string) => void;
  onTagGroupRemove?: (id: string) => void;
  onCollapse?: () => void;
}) {
  const stats = computeVenueStats(venues);
  const fieldGroups = computeFieldGroups(venues);

  return (
    <aside className="desk-side" aria-label="文献阅读台导航">
      <div className="side-in roomy">
        <SideHead
          subtitle="文献阅读台"
          brandTitle="返回文献阅读台"
          collapseTitle="收起侧栏"
          onBrandClick={() => onField("")}
          onCollapse={onCollapse}
        />

        <WorkspaceSwitch />

        <div className="dscroll">
          <nav className="dnav" aria-label="领域">
            {tagGroups.map((group) => (
              <button
                type="button"
                key={group.id}
                className={activeGroup === group.id ? "on" : ""}
                title={group.tags.join("、")}
                onClick={() => onTagGroup?.(group.id)}
              >
                <span className="taglabel">{group.tags.join("、")}</span>
                <span className="cnt">{group.count}</span>
                <span
                  className="tagx"
                  role="button"
                  tabIndex={0}
                  aria-label={`删除分组：${group.tags.join("、")}`}
                  onClick={(event) => {
                    event.stopPropagation();
                    onTagGroupRemove?.(group.id);
                  }}
                  onKeyDown={(event) => {
                    if (event.key === "Enter" || event.key === " ") {
                      event.stopPropagation();
                      event.preventDefault();
                      onTagGroupRemove?.(group.id);
                    }
                  }}
                >
                  ✕
                </span>
              </button>
            ))}
            {tagGroups.length > 0 && <div className="dnav-sep" />}
            <button
              type="button"
              className={field === "" && !activeGroup ? "on" : ""}
              onClick={() => onField("")}
            >
              <span>全部文献</span>
              <span className="cnt">{stats.total}</span>
            </button>
            {fieldGroups.map((group) => (
              <button
                type="button"
                key={group.field}
                className={field === group.field && !activeGroup ? "on" : ""}
                onClick={() => onField(group.field)}
                title={group.full}
              >
                <span>{group.label}</span>
                <span className="cnt">{group.total}</span>
              </button>
            ))}
          </nav>
        </div>

        <div className="side-foot">
          <span className="t">本地优先 · SQLite · 全文索引</span>
        </div>
      </div>
    </aside>
  );
}
