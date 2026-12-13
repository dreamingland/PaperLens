import type { CSSProperties } from "react";
import { topicMembers, type MergedTopic } from "../lib/tagTopics";

/** 频次 → 字号（对数缩放；以当前范围内的最高频为满档）。 */
function wordSize(count: number, max: number): number {
  const scale = Math.log(Math.max(max, 2));
  const size = 12.5 + (17.5 * Math.log(Math.max(count, 1))) / scale;
  return Math.round(Math.min(size, 30) * 10) / 10;
}

/** 青绿深浅分档：高频深、低频浅。 */
function wordColor(count: number): [string, number] {
  if (count >= 9) return ["#0b5f59", 700];
  if (count >= 5) return ["#0f766e", 600];
  if (count >= 3) return ["#17877c", 500];
  if (count === 2) return ["#4e8d85", 500];
  return ["#8b8272", 400];
}

function tipText(topic: MergedTopic, total: number): string {
  const pct = total > 0 ? Math.round((topic.count / total) * 100) : 0;
  const head = `${topic.topic} · ${topic.count} 篇（${pct}%）`;
  if (topic.members.length <= 1) return head;
  return `${head}｜含：${topic.members
    .map((member) => `${member.tag} ${member.count}`)
    .join(" · ")}`;
}

/**
 * 话题词云（原型的变体 A：全宽横带，放在工具栏与文献列表之间）。
 * 点词 = 多选（OR，任一命中）；待确认的自选词高亮，确认后成为侧栏分组。
 */
export function TagCloud({
  scopeText,
  topics,
  totalPapers,
  selected,
  onToggleTopic,
  showTail,
  onToggleTail,
  layout,
  onLayoutChange,
}: {
  scopeText: string;
  topics: MergedTopic[];
  totalPapers: number;
  selected: string[];
  onToggleTopic: (topic: string) => void;
  showTail: boolean;
  onToggleTail: () => void;
  layout: "flow" | "centered";
  onLayoutChange: (layout: "flow" | "centered") => void;
}) {
  const head = topics.filter((topic) => topic.count >= 2);
  const tail = topics.filter((topic) => topic.count === 1);
  const max = head.length > 0 ? head[0].count : 1;
  const selectedSet = new Set(selected);

  const renderWord = (topic: MergedTopic, isTail: boolean) => {
    const [color, weight] = isTail ? ["#8b8272", 400] : wordColor(topic.count);
    const size = isTail ? 12.5 : wordSize(topic.count, max);
    const style: CSSProperties = {
      fontSize: `${size}px`,
      color,
      fontWeight: weight,
    };
    // 居中排版时高频词轻微旋转（原型同款，营造词云感）
    if (layout === "centered" && !isTail && topic.count >= 3) {
      style.transform = `rotate(${((topic.topic.charCodeAt(0) % 13) - 6) * 0.7}deg)`;
    }
    return (
      <button
        type="button"
        key={topic.topic}
        className={
          selectedSet.has(topic.topic) ? "tc-word picked" : "tc-word"
        }
        style={style}
        title={tipText(topic, totalPapers)}
        onClick={() => onToggleTopic(topic.topic)}
      >
        {topic.topic}
      </button>
    );
  };

  return (
    <section className="tag-cloud" aria-label="话题全景">
      <div className="tc-head">
        <span className="tc-title">话题全景</span>
        <span className="tc-scope">{scopeText}</span>
        <span className="spacer" />
        {tail.length > 0 && (
          <button type="button" className="link-btn" onClick={onToggleTail}>
            {showTail ? "收起长尾" : `显示长尾（${tail.length} 个单次标签）`}
          </button>
        )}
        <span className="tc-layout" role="group" aria-label="词云排版">
          <button
            type="button"
            className={layout === "flow" ? "on" : ""}
            aria-pressed={layout === "flow"}
            onClick={() => onLayoutChange("flow")}
          >
            流式
          </button>
          <button
            type="button"
            className={layout === "centered" ? "on" : ""}
            aria-pressed={layout === "centered"}
            onClick={() => onLayoutChange("centered")}
          >
            居中
          </button>
        </span>
      </div>
      <div className={layout === "centered" ? "tc-words centered" : "tc-words"}>
        {head.map((topic) => renderWord(topic, false))}
        {tail.length > 0 && !showTail && (
          <button type="button" className="tc-tail-btn" onClick={onToggleTail}>
            +{tail.length} 个低频标签
          </button>
        )}
        {showTail && tail.map((topic) => renderWord(topic, true))}
      </div>
    </section>
  );
}

/** 主题成员标签集合（卡片标签高亮用）。 */
export function memberTagSet(topics: string[]): Set<string> {
  return new Set(topics.flatMap(topicMembers));
}
