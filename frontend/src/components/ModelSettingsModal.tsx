import { CloseOutlined } from "@ant-design/icons";
import { Segmented } from "antd";
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { api, errorMessage } from "../api/client";
import type { HealthResponse } from "../types";
import { UsageStats } from "./UsageStats";

type ModelsInfo = HealthResponse["models"];
type Tab = "settings" | "usage";
type UsageRange = "week" | "all";

const SLOT_LABELS: Record<string, string> = {
  main: "主力",
  subquery: "轻量",
  vision: "图像",
};

/** 「模型与用量」只读弹窗：模型设置（槽位 + 任务路由，数据来自 /api/health）
 *  ｜ 用量统计（llm_calls 聚合，数据来自 /api/usage/summary）两个页签。
 *  health 返回的配置本来就是脱敏的，这里不会出现 api_key。 */
export function ModelSettingsModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const [info, setInfo] = useState<ModelsInfo | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tab, setTab] = useState<Tab>("settings");
  const [range, setRange] = useState<UsageRange>("week");

  useEffect(() => {
    if (!open) return;
    let alive = true;
    setInfo(null);
    setError(null);
    setTab("settings");
    setRange("week");
    api
      .health()
      .then((health) => {
        if (alive) setInfo(health.models);
      })
      .catch((err) => {
        if (alive) setError(errorMessage(err));
      });
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => {
      alive = false;
      window.removeEventListener("keydown", onKey);
    };
  }, [open, onClose]);

  if (!open) return null;

  const providers = Object.entries(info?.providers ?? {});
  const configuredCount = providers.filter(([, cfg]) => cfg.configured).length;

  return createPortal(
    <div className="llm-overlay" onClick={onClose}>
      <div
        className="llm-dialog llm-usage-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="模型与用量"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="llm-head">
          <h3>模型与用量</h3>
          <span className="llm-ro">只读</span>
          <button
            type="button"
            className="llm-close"
            aria-label="关闭"
            onClick={onClose}
          >
            <CloseOutlined />
          </button>
        </div>

        <div className="lu-tabrow">
          <Segmented
            size="small"
            value={tab}
            onChange={(value) => setTab(value as Tab)}
            options={[
              { label: "模型设置", value: "settings" },
              { label: "用量统计", value: "usage" },
            ]}
          />
          {tab === "usage" && (
            <Segmented
              size="small"
              className="lu-range"
              value={range}
              onChange={(value) => setRange(value as UsageRange)}
              options={[
                { label: "近 7 天", value: "week" },
                { label: "全部", value: "all" },
              ]}
            />
          )}
        </div>

        {/* 标题与页签行钉住，只有内容区滚动（长列表时不丢方向感） */}
        <div className="lu-scroll">
          <div hidden={tab !== "settings"}>
            <p className="llm-sub">
              各任务使用的模型槽位 · key 永不显示 · 修改请编辑
              config/api_models.json 并重启后端
            </p>
            {error ? (
            <p className="llm-empty">读取失败：{error}</p>
          ) : !info ? (
            <p className="llm-empty">正在读取配置…</p>
          ) : (
            <>
              {providers.length > 0 ? (
                <div className="llm-slots">
                  {providers.map(([name, cfg]) => (
                    <div key={name} className="llm-slot">
                      <div className="llm-slot-name">
                        {name.toUpperCase()}
                        {SLOT_LABELS[name] ? ` · ${SLOT_LABELS[name]}` : ""}
                      </div>
                      <div className="llm-slot-model">{cfg.model || "未配置"}</div>
                      <div className="llm-slot-tags">
                        {cfg.vision && <span className="llm-tag vis">支持图像</span>}
                        <span
                          className={cfg.configured ? "llm-tag ok" : "llm-tag warn"}
                        >
                          {cfg.configured ? "key ✓" : "key 未配置"}
                        </span>
                      </div>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="llm-empty">
                  未找到模型配置（config/api_models.json 缺失）
                </p>
              )}
              <div className="llm-table-wrap">
                <table className="llm-table">
                  <thead>
                    <tr>
                      <th>任务</th>
                      <th>槽位</th>
                      <th>状态</th>
                    </tr>
                  </thead>
                  <tbody>
                    {(info.tasks ?? []).map((row) => (
                      <tr key={row.task}>
                        <td>{row.task}</td>
                        <td className="llm-slotref">{row.slot ?? "未配置"}</td>
                        <td>
                          {row.enabled ? (
                            <span className="llm-st ok">启用</span>
                          ) : (
                            <span className="llm-st off">未启用</span>
                          )}
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <p className="llm-foot">
                API key {configuredCount}/{providers.length}
                已配置。此面板数据来自 /api/health 的 models.tasks 字段。
              </p>
            </>
          )}
        </div>

        <div hidden={tab !== "usage"}>
          <UsageStats range={range} />
        </div>
        </div>
      </div>
    </div>,
    document.body,
  );
}
