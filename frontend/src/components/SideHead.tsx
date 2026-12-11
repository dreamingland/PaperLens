import { MenuFoldOutlined, SettingOutlined } from "@ant-design/icons";
import { useState } from "react";
import { Link } from "react-router-dom";
import { ModelSettingsModal } from "./ModelSettingsModal";

/** 侧栏第一行（论文搜索 / 文献阅读台共用）：
 *  Logo + 页面副标题 ····· [模型设置齿轮] [收起]。
 *  两页只传不同副标题与收起行为，其余结构和样式完全一致。 */
export function SideHead({
  subtitle,
  brandTitle = "返回首页",
  collapseTitle = "收起侧栏",
  onBrandClick,
  onCollapse,
}: {
  subtitle: string;
  brandTitle?: string;
  collapseTitle?: string;
  onBrandClick?: () => void;
  onCollapse?: () => void;
}) {
  const [settingsOpen, setSettingsOpen] = useState(false);
  return (
    <>
      <div className="side-head">
        <Link to="/" className="brand" onClick={onBrandClick} title={brandTitle}>
          <span className="brand-mark">P</span>
          <span className="brand-txt">
            <span className="brand-name">PaperLens</span>
            <span className="brand-sub">{subtitle}</span>
          </span>
        </Link>
        <span className="spacer" />
        <button
          type="button"
          className="icon-btn"
          title="模型与用量"
          aria-label="模型与用量"
          onClick={() => setSettingsOpen(true)}
        >
          <SettingOutlined />
        </button>
        {onCollapse && (
          <button
            type="button"
            className="icon-btn"
            title={collapseTitle}
            aria-label={collapseTitle}
            onClick={onCollapse}
          >
            <MenuFoldOutlined />
          </button>
        )}
      </div>
      <ModelSettingsModal
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
      />
    </>
  );
}
