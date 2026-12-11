import { Spin } from "antd";
import { useEffect, useState } from "react";
import { api, errorMessage } from "../api/client";
import type { UsageSummary } from "../types";

/** purpose → 中文任务名（与 client.ts LLM_TASK_ROUTES 的展示口径一致）。 */
const PURPOSE_LABELS: Record<string, string> = {
  discovery_plan: "检索规划",
  discovery_rerank: "智能排序 Selector",
  discovery_analysis: "会话内追问分析",
  chat: "阅读台对话",
  discovery_reference_parse: "参考文献解析",
  guide_compose: "导读撰写",
  section_digest: "章节摘要",
  discovery_crawler: "爬虫子查询",
  discovery_followup: "追问补漏",
  figure_vision: "图表识别",
  discovery_bucket: "预分桶",
};

function purposeLabel(purpose: string): string {
  return PURPOSE_LABELS[purpose] || purpose;
}

function fmtK(value: number): string {
  return value >= 10000
    ? `${(value / 1000).toFixed(1)}k`
    : value.toLocaleString("en-US");
}

function hitPct(hit: number, miss: number): number {
  const total = hit + miss;
  return total ? Math.round((hit / total) * 1000) / 10 : 0;
}

function timeLabel(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso.slice(0, 16).replace("T", " ");
  const hh = String(date.getHours()).padStart(2, "0");
  const mm = String(date.getMinutes()).padStart(2, "0");
  if (date.toDateString() === new Date().toDateString()) return `今天 ${hh}:${mm}`;
  const md = `${String(date.getMonth() + 1).padStart(2, "0")}-${String(
    date.getDate(),
  ).padStart(2, "0")}`;
  return `${md} ${hh}:${mm}`;
}

const SUB_NOTE =
  "本地 llm_calls 账本 · 命中率 = 缓存命中输入 ÷（命中 + 未命中）· token 为估算，实际消耗以模型平台账单为准";

/** 「模型与用量」弹窗的用量页：只读聚合，数据来自 GET /api/usage/summary。 */
export function UsageStats({ range }: { range: "week" | "all" }) {
  const [data, setData] = useState<UsageSummary | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setData(null);
    setError(null);
    api
      .usageSummary(range)
      .then((summary) => {
        if (alive) setData(summary);
      })
      .catch((err) => {
        if (alive) setError(errorMessage(err));
      });
    return () => {
      alive = false;
    };
  }, [range]);

  if (error) {
    return (
      <>
        <p className="llm-sub">{SUB_NOTE}</p>
        <p className="llm-empty">读取失败：{error}</p>
      </>
    );
  }
  if (!data) {
    return (
      <>
        <p className="llm-sub">{SUB_NOTE}</p>
        <p className="llm-empty">
          <Spin size="small" /> 正在统计…
        </p>
      </>
    );
  }

  const hitRate = hitPct(data.hit_tokens, data.miss_tokens);
  const successRate = data.calls
    ? Math.round((data.ok_calls / data.calls) * 1000) / 10
    : 0;
  // 图表最多展示最近 14 个自然日，避免「全部」范围把柱子挤成一排
  const series = data.daily.slice(-14);
  const chartMax = Math.max(...series.map((point) => point.hit + point.miss), 1);
  const chartSub = series.length
    ? `${series[0].date.slice(5)} 至 ${series[series.length - 1].date.slice(5)} · ${data.calls} 次调用`
    : "暂无记录";
  const today = new Date();
  const todayKey = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(
    2,
    "0",
  )}-${String(today.getDate()).padStart(2, "0")}`;

  return (
    <>
      <p className="llm-sub">{SUB_NOTE}</p>

      <div className="lu-tiles">
        <div className="lu-tile">
          <div className="lu-tile-label">调用次数</div>
          <div className="lu-tile-val">{data.calls}</div>
          <div className="lu-tile-cap">成功率 {successRate}%</div>
        </div>
        <div className="lu-tile">
          <div className="lu-tile-label">输入 TOKENS</div>
          <div className="lu-tile-val">{fmtK(data.input_tokens)}</div>
          <div className="lu-tile-cap">
            平均 {fmtK(Math.round(data.input_tokens / Math.max(data.calls, 1)))} / 次
          </div>
        </div>
        <div className="lu-tile hot">
          <div className="lu-tile-label">缓存命中率</div>
          <div className="lu-tile-val">{hitRate.toFixed(1)}%</div>
          <div className="lu-tile-cap">
            <b>{fmtK(data.hit_tokens)}</b> 命中 / {fmtK(data.miss_tokens)} 未命中
          </div>
        </div>
        <div className="lu-tile">
          <div className="lu-tile-label">输出 TOKENS</div>
          <div className="lu-tile-val">{fmtK(data.output_tokens)}</div>
          <div className="lu-tile-cap">
            平均 {Math.round(data.output_tokens / Math.max(data.calls, 1))} / 次
          </div>
        </div>
      </div>

      {data.calls === 0 ? (
        <p className="llm-empty">
          暂无用量记录。缓存字段从 2026-12-11 起记录，之前的调用不计入。
        </p>
      ) : (
        <>
          <div className="lu-card">
            <div className="lu-cardhead">
              <span className="lu-cardtitle">每日输入 token</span>
              <span className="lu-cardsub">{chartSub}</span>
              <span className="lu-legend">
                <span>
                  <i className="hit" />
                  缓存命中
                </span>
                <span>
                  <i className="miss" />
                  未命中
                </span>
              </span>
            </div>
            <div className="lu-bars">
              {series.map((point) => {
                const total = point.hit + point.miss;
                const hitHeight = Math.round((point.hit / chartMax) * 96);
                const missHeight = Math.round((point.miss / chartMax) * 96);
                return (
                  <div
                    className="lu-bar-col"
                    key={point.date}
                    title={`${point.date} · 命中 ${fmtK(point.hit)} · 未命中 ${fmtK(
                      point.miss,
                    )} · 命中率 ${hitPct(point.hit, point.miss).toFixed(1)}%`}
                  >
                    <div
                      className="lu-bar-stack"
                      style={{ height: `${Math.max(hitHeight + missHeight, 4)}px` }}
                    >
                      <div className="lu-bar-miss" style={{ height: `${missHeight}px` }} />
                      <div className="lu-bar-hit" style={{ height: `${hitHeight}px` }} />
                    </div>
                  </div>
                );
              })}
            </div>
            <div className="lu-bar-labels">
              {series.map((point) => (
                <span
                  key={point.date}
                  className={point.date === todayKey ? "today" : undefined}
                >
                  {point.date.slice(5)}
                </span>
              ))}
            </div>
          </div>

          <div className="lu-table-wrap">
            <table className="lu-table">
              <thead>
                <tr>
                  <th>任务</th>
                  <th>模型</th>
                  <th className="num">调用</th>
                  <th className="num">输入</th>
                  <th className="num">命中率</th>
                  <th className="num">输出</th>
                </tr>
              </thead>
              <tbody>
                {data.tasks.map((row) => {
                  const rate = hitPct(row.hit_tokens, row.miss_tokens);
                  return (
                    <tr key={`${row.purpose}:${row.model}`}>
                      <td>
                        <span className="lu-task">{purposeLabel(row.purpose)}</span>
                        <span className="lu-code">{row.purpose}</span>
                      </td>
                      <td>
                        <span className="lu-modeltag">{row.model}</span>
                      </td>
                      <td className="num">{row.calls}</td>
                      <td className="num">{fmtK(row.input_tokens)}</td>
                      <td>
                        <div className="lu-hitcell">
                          <span className="lu-hitbar">
                            <i style={{ width: `${Math.max(rate, 2)}%` }} />
                          </span>
                          <span
                            className={`lu-hitpct ${
                              rate === 0 ? "none" : rate < 30 ? "low" : ""
                            }`}
                          >
                            {rate.toFixed(1)}%
                          </span>
                        </div>
                      </td>
                      <td className="num">{fmtK(row.output_tokens)}</td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>

          <div className="lu-recent">
            <div className="lu-recent-head">
              最近调用 <span>按时间倒序 · 仅显示已记录缓存字段的调用</span>
            </div>
            {data.recent.map((call, index) => {
              const rate = hitPct(call.hit_tokens, call.miss_tokens);
              return (
                <div className="lu-recent-row" key={`${call.created_at}:${index}`}>
                  <span className="lu-recent-time">{timeLabel(call.created_at)}</span>
                  <span className="lu-recent-task">
                    {purposeLabel(call.purpose)}{" "}
                    <span className="lu-modeltag">{call.model}</span>
                  </span>
                  <span className="lu-recent-tok">
                    {fmtK(call.prompt_tokens)} in · {call.completion_tokens} out
                  </span>
                  <span className={`lu-recent-pill ${rate < 30 ? "low" : ""}`}>
                    命中 {rate}%
                  </span>
                </div>
              );
            })}
          </div>
        </>
      )}
    </>
  );
}
