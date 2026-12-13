import { useCallback, useEffect, useState } from "react";

export interface TagGroup {
  id: string;
  tags: string[];
}

const LS_TAG_GROUPS = "pl.desk.tagGroups";

interface StoredTagGroups {
  groups: TagGroup[];
  active: string | null;
  seq: number;
}

function readStored(): StoredTagGroups {
  try {
    const raw = window.localStorage.getItem(LS_TAG_GROUPS);
    if (!raw) return { groups: [], active: null, seq: 0 };
    const parsed = JSON.parse(raw) as Partial<StoredTagGroups>;
    const groups = Array.isArray(parsed.groups)
      ? parsed.groups
          .filter(
            (group): group is TagGroup =>
              Boolean(group) &&
              typeof group.id === "string" &&
              Array.isArray(group.tags) &&
              group.tags.every((tag) => typeof tag === "string"),
          )
          .map((group) => ({ id: group.id, tags: group.tags }))
      : [];
    const active =
      typeof parsed.active === "string" &&
      groups.some((group) => group.id === parsed.active)
        ? parsed.active
        : null;
    const seq =
      typeof parsed.seq === "number" && Number.isFinite(parsed.seq)
        ? parsed.seq
        : groups.length;
    return { groups, active, seq };
  } catch {
    return { groups: [], active: null, seq: 0 };
  }
}

/**
 * 词云确认生成的侧栏标签分组（含当前激活项），持久化到 localStorage。
 * 刷新 / 切页后保留；存储被禁时退化为仅内存状态。
 */
export function useTagGroups() {
  const [state, setState] = useState<StoredTagGroups>(readStored);

  useEffect(() => {
    try {
      window.localStorage.setItem(LS_TAG_GROUPS, JSON.stringify(state));
    } catch {
      // 隐私模式 / 存储被禁时忽略
    }
  }, [state]);

  /** 追加分组并激活；与已有分组标签集合相同（顺序无关）时不重复建行，直接激活已有行。 */
  const addGroup = useCallback((tags: string[]) => {
    if (tags.length === 0) return;
    setState((prev) => {
      const key = [...tags].sort().join("\u0000");
      const existing = prev.groups.find(
        (group) => [...group.tags].sort().join("\u0000") === key,
      );
      if (existing) return { ...prev, active: existing.id };
      const id = `g${prev.seq + 1}`;
      return {
        groups: prev.groups.concat({ id, tags: [...tags] }),
        active: id,
        seq: prev.seq + 1,
      };
    });
  }, []);

  const activate = useCallback((id: string | null) => {
    setState((prev) => ({
      ...prev,
      active: id && prev.groups.some((group) => group.id === id) ? id : null,
    }));
  }, []);

  const remove = useCallback((id: string) => {
    setState((prev) => ({
      ...prev,
      groups: prev.groups.filter((group) => group.id !== id),
      active: prev.active === id ? null : prev.active,
    }));
  }, []);

  return {
    groups: state.groups,
    active: state.active,
    addGroup,
    activate,
    remove,
  };
}
