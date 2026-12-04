import {
  BookOutlined,
  CheckCircleFilled,
  FilePdfOutlined,
  LinkOutlined,
  StarFilled,
} from "@ant-design/icons";
import { Tag, Tooltip } from "antd";
import { useNavigate } from "react-router-dom";
import type { Paper } from "../types";
import {
  authorsText,
  relevanceClass,
  relevanceLabel,
  venueTagStyle,
} from "../lib/format";

interface Props {
  paper: Paper;
}

export function PaperCard({ paper }: Props) {
  const navigate = useNavigate();

  const open = () => navigate(`/papers/${paper.id}`);

  return (
    <article
      className={`paper-card ${paper.is_recommended ? "is-recommended" : ""}`}
      onClick={open}
      role="button"
      tabIndex={0}
      onKeyDown={(event) => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          open();
        }
      }}
    >
      <div className="paper-card-top">
        <div className="tag-row">
          <Tag className="venue-tag" style={venueTagStyle(paper.venue.color)}>
            {paper.venue.display_name}
          </Tag>
          <span className={`relevance-pill ${relevanceClass[paper.relevance]}`}>
            {relevanceLabel[paper.relevance]}
          </span>
          {paper.venue.ccf_rank && (
            <Tooltip
              title={`${paper.venue.field_label} · CCF ${paper.venue.ccf_rank} 类`}
            >
              <span className={`ccf-pill ccf-${paper.venue.ccf_rank}`}>
                CCF-{paper.venue.ccf_rank}
              </span>
            </Tooltip>
          )}
          {paper.is_recommended && (
            <span className="recommend-mark">
              <StarFilled /> 推荐
            </span>
          )}
          {paper.needs_review && <span className="review-mark">待补全</span>}
          {paper.note_match && (
            <Tooltip title="该结果命中了笔记正文">
              <span className="note-hit-chip">笔记命中</span>
            </Tooltip>
          )}
        </div>
        <div className="card-status">
          <Tooltip title={paper.has_pdf ? "已挂载本地 PDF" : "尚未挂载 PDF"}>
            <span className={paper.has_pdf ? "status-on" : "status-off"}>
              <FilePdfOutlined />
            </span>
          </Tooltip>
          <Tooltip title={paper.has_guide ? "已有导读" : "暂无导读"}>
            <span className={paper.has_guide ? "status-on" : "status-off"}>
              <BookOutlined />
            </span>
          </Tooltip>
          <Tooltip title={paper.has_note ? "已有笔记" : "暂无笔记"}>
            <span className={paper.has_note ? "status-on" : "status-off"}>
              <CheckCircleFilled />
            </span>
          </Tooltip>
        </div>
      </div>

      <h3 className="paper-title">{paper.title}</h3>
      <div className="paper-authors">{authorsText(paper.authors)}</div>
      <p className="paper-summary">
        {paper.summary_short || paper.core_content || "暂无简介"}
      </p>

      <div className="paper-card-footer">
        <div className="paper-tags">
          {paper.tags
            .filter((tag) => tag !== "推荐")
            .slice(0, 2)
            .map((tag) => (
              <span className="mini-tag" key={tag}>
                {tag}
              </span>
            ))}
        </div>
        <div className="paper-card-actions">
          {paper.external_url && (
            <Tooltip title="打开原文链接">
              <a
                href={paper.external_url}
                target="_blank"
                rel="noreferrer"
                onClick={(event) => event.stopPropagation()}
                aria-label="打开原文链接"
              >
                <LinkOutlined />
              </a>
            </Tooltip>
          )}
          <span className="open-hint">打开 →</span>
        </div>
      </div>
    </article>
  );
}
