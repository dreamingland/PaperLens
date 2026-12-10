import { CloseOutlined } from "@ant-design/icons";
import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { api, errorMessage } from "../api/client";
import type { HealthResponse } from "../types";

type ModelsInfo = HealthResponse["models"];

const SLOT_LABELS: Record<string, string> = {
  main: "主力",
  subquery: "轻量",
  vision: "图像",
};

/** 「模型设置」只读弹窗：槽位卡片 + 任务路由表，数据来自 /api/health。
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

  useEffect(() => {
    if (!open) return;
    let alive = true;
    setInfo(null);
    setError(null);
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
        className="llm-dialog"
        role="dialog"
        aria-modal="true"
        aria-label="模型设置"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="llm-head">
          <h3>模型设置</h3>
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
        <p className="llm-sub">
          各任务使用的模型槽位 · key 永不显示 · 修改请编辑 config/api_models.json
          并重启后端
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
                      <span className={cfg.configured ? "llm-tag ok" : "llm-tag warn"}>
                        {cfg.configured ? "key ✓" : "key 未配置"}
                      </span>
                    </div>
                  </div>
                ))}
              </div>
            ) : (
              <p className="llm-empty">未找到模型配置（config/api_models.json 缺失）</p>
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
    </div>,
    document.body,
  );
}
