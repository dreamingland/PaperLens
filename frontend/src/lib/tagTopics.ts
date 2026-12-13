import type { Paper } from "../types";

/**
 * 标签主题归纳表（手工别名表，对应原型定稿）。
 * 近义/子话题标签归并为一个主题词：词云展示主题名，筛选按成员标签任一命中。
 * 后续若标签规模变大，可替换为模型一次性归纳 + 人工复核的结果表。
 */
export const TOPIC_MAP: Record<string, string[]> = {
  异常检测: ["异常检测", "在线异常检测"],
  微服务: ["微服务", "微服务系统", "微服务监控"],
  根因分析: ["根因分析", "根因定位", "调用链根因", "指标级定位"],
  故障诊断: ["故障诊断", "故障检测", "故障管理", "故障传播"],
  日志分析: ["日志分析", "日志解析"],
  调用链分析: ["调用链分析", "调用链", "分布式追踪"],
  跨域数据共享: ["跨域数据共享", "跨域共享"],
  检索增强生成: ["检索增强生成", "检索增强"],
  智能体: ["LLM智能体", "生成式智能体", "多智能体系统", "智能体互操作"],
  多模态: ["多模态融合", "多模态", "多模态数据"],
  云监控: ["云监控", "自适应监控", "自适应监测"],
  隐私保护: ["隐私保护", "数据隐私"],
};

export function topicMembers(topic: string): string[] {
  return TOPIC_MAP[topic] ?? [topic];
}

export function topicOf(tag: string): string {
  for (const [topic, members] of Object.entries(TOPIC_MAP)) {
    if (members.includes(tag)) return topic;
  }
  return tag;
}

export interface MergedTopic {
  topic: string;
  count: number;
  members: { tag: string; count: number }[];
}

/** 统计一组成员标签里是否有一个出现在论文标签中（主题筛选的匹配语义：任一命中）。 */
export function paperMatchesTopics(paper: Paper, topics: string[]): boolean {
  if (topics.length === 0) return true;
  const members = new Set(topics.flatMap(topicMembers));
  return paper.tags.some((tag) => members.has(tag));
}

/** 原始标签计数按主题归并，返回按篇数降序的主题列表。 */
export function buildMergedTopics(counter: Map<string, number>): MergedTopic[] {
  const acc = new Map<string, MergedTopic>();
  for (const [tag, count] of counter) {
    const topic = topicOf(tag);
    let entry = acc.get(topic);
    if (!entry) {
      entry = { topic, count: 0, members: [] };
      acc.set(topic, entry);
    }
    entry.count += count;
    entry.members.push({ tag, count });
  }
  return [...acc.values()].sort(
    (left, right) =>
      right.count - left.count || left.topic.localeCompare(right.topic, "zh"),
  );
}

/** 论文集合 → 原始标签计数（一篇论文内重复标签只计一次）。 */
export function countTags(papers: Paper[]): Map<string, number> {
  const counter = new Map<string, number>();
  for (const paper of papers) {
    for (const tag of new Set(paper.tags)) {
      counter.set(tag, (counter.get(tag) ?? 0) + 1);
    }
  }
  return counter;
}
