import { useCallback, useState } from "react";

const LS_DESK_COLLAPSED = "pl.desk.collapsed";

/**
 * 文献阅读台左侧栏的收起/展开状态。
 * Library / PaperDetail / NoteReader 三个页面各自挂载时读取 localStorage，
 * 因此切换页面也能保持一致；收起时右侧内容区自动居中（占满全宽）。
 */
export function useDeskCollapsed() {
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return window.localStorage.getItem(LS_DESK_COLLAPSED) === "1";
    } catch {
      return false;
    }
  });

  const set = useCallback((value: boolean) => {
    setCollapsed(value);
    try {
      window.localStorage.setItem(LS_DESK_COLLAPSED, value ? "1" : "0");
    } catch {
      // 隐私模式 / 存储被禁时忽略
    }
  }, []);

  return [collapsed, set] as const;
}
