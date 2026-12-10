import { computeFieldGroups, computeVenueStats } from "../../lib/venueStats";
import type { Venue } from "../../types";
import { SideHead } from "../SideHead";
import { WorkspaceSwitch } from "./WorkspaceSwitch";

/**
 * 文献阅读台左侧导航（原型 .side.desk）：品牌 + 工作区切换 + 领域导航。
 * venues 为空数组时（尚未加载）计数显示 0。
 */
export function DeskSide({
  venues,
  field,
  onField,
  onCollapse,
}: {
  venues: Venue[];
  field: string;
  onField: (field: string) => void;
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
            <button
              type="button"
              className={field === "" ? "on" : ""}
              onClick={() => onField("")}
            >
              <span>全部文献</span>
              <span className="cnt">{stats.total}</span>
            </button>
            {fieldGroups.map((group) => (
              <button
                type="button"
                key={group.field}
                className={field === group.field ? "on" : ""}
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
