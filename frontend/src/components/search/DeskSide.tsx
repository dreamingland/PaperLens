import { CloudUploadOutlined, MenuFoldOutlined } from "@ant-design/icons";
import { useNavigate } from "react-router-dom";
import { computeFieldGroups, computeVenueStats } from "../../lib/venueStats";
import type { Venue } from "../../types";
import { WorkspaceSwitch } from "./WorkspaceSwitch";

/**
 * 文献阅读台左侧导航（原型 .side.desk）：品牌 + 工作区切换 + 领域导航 + 状态。
 * venues 为空数组时（尚未加载）计数显示 0。
 */
export function DeskSide({
  venues,
  field,
  onField,
  onImport,
  onCollapse,
}: {
  venues: Venue[];
  field: string;
  onField: (field: string) => void;
  onImport?: () => void;
  onCollapse?: () => void;
}) {
  const navigate = useNavigate();
  const stats = computeVenueStats(venues);
  const fieldGroups = computeFieldGroups(venues);

  return (
    <aside className="desk-side" aria-label="文献阅读台导航">
      <div className="side-in roomy">
        <div className="side-head">
          <button
            type="button"
            className="brand"
            onClick={() => {
              onField("");
              navigate("/");
            }}
            title="返回文献阅读台"
          >
            <span className="brand-mark">P</span>
            <span className="brand-txt">
              <span className="brand-name">PaperLens</span>
              <span className="brand-sub">文献阅读台</span>
            </span>
          </button>
          <span className="spacer" />
          {onImport && (
            <button
              type="button"
              className="icon-btn"
              title="导入 PDF"
              aria-label="导入 PDF"
              onClick={onImport}
            >
              <CloudUploadOutlined />
            </button>
          )}
          {onCollapse && (
            <button
              type="button"
              className="icon-btn"
              title="收起侧栏"
              aria-label="收起侧栏"
              onClick={onCollapse}
            >
              <MenuFoldOutlined />
            </button>
          )}
        </div>

        <WorkspaceSwitch />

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

        <span className="side-label">状态</span>
        <div className="dstat">
          <span>本地 PDF</span>
          <b>{stats.localPdf}</b>
        </div>
        <div className="dstat">
          <span>推荐优先读</span>
          <b>{stats.recommended}</b>
        </div>
        <div className="dstat">
          <span>核心论文</span>
          <b>{stats.core}</b>
        </div>

        <div className="side-foot">
          <span className="t">本地优先 · SQLite · 全文索引</span>
        </div>
      </div>
    </aside>
  );
}
