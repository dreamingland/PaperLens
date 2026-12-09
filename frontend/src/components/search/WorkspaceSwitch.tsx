import { BookOutlined, CompassOutlined } from "@ant-design/icons";
import { Tooltip } from "antd";
import type { ReactNode } from "react";
import { useLocation, useNavigate } from "react-router-dom";

/**
 * 工作区切换（文献阅读台 | 论文搜索）：出现在每个页面的左上区域。
 * compact 用于论文详情 / 笔记页的顶栏；vert 用于搜索工作台收起后的 64px 侧栏。
 * vert 模式下文字被隐藏，用 antd Tooltip 悬停提示（秒出、随主题配色）。
 */
export function WorkspaceSwitch({
  compact = false,
  vert = false,
}: {
  compact?: boolean;
  vert?: boolean;
}) {
  const navigate = useNavigate();
  const { pathname } = useLocation();
  const active: "desk" | "search" = pathname.startsWith("/search")
    ? "search"
    : "desk";

  function renderButton(
    kind: "desk" | "search",
    label: string,
    icon: ReactNode,
    to: string,
  ) {
    const button = (
      <button
        type="button"
        role="tab"
        aria-selected={active === kind}
        aria-label={label}
        className={active === kind ? "on" : ""}
        onClick={() => {
          if (active !== kind) navigate(to);
        }}
      >
        {icon}
        <span>{label}</span>
      </button>
    );
    return vert ? (
      <Tooltip
        title={label}
        placement="right"
        mouseEnterDelay={0}
        mouseLeaveDelay={0}
        color="#ffffff"
        overlayInnerStyle={{
          color: "#22303c",
          fontSize: "11px",
          fontWeight: 500,
          lineHeight: "16px",
          textAlign: "center",
          padding: "4px 10px",
          borderRadius: "7px",
          minHeight: "auto",
          minWidth: "auto",
          boxShadow:
            "0 2px 8px rgba(34,48,60,0.12), 0 10px 24px rgba(34,48,60,0.14)",
        }}
      >
        {button}
      </Tooltip>
    ) : (
      button
    );
  }

  return (
    <div
      className={`wswitch${compact ? " compact" : ""}${vert ? " vert" : ""}`}
      role="tablist"
      aria-label="工作区切换"
    >
      {renderButton("desk", "文献阅读台", <BookOutlined />, "/")}
      {renderButton("search", "论文搜索", <CompassOutlined />, "/search")}
    </div>
  );
}
