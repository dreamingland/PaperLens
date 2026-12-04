import { ArrowLeftOutlined } from "@ant-design/icons";
import { Button, Spin } from "antd";
import { useCallback, useEffect, useState } from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { NoteWorkspace } from "../components/NoteWorkspace";
import type { Paper } from "../types";

export function NoteReader() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [paper, setPaper] = useState<Paper | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!id) return;
    setLoading(true);
    setError(null);
    try {
      const result = await api.paper(id);
      setPaper(result);
      document.title = `${result.title} · 笔记 · PaperLens`;
    } catch (err) {
      setError(errorMessage(err));
    } finally {
      setLoading(false);
    }
  }, [id]);

  useEffect(() => {
    void load();
    return () => {
      document.title = "PaperLens · Agentic 文献调研";
    };
  }, [load]);

  return (
    <div className="detail-shell note-reader-shell">
      <div className="detail-topbar">
        <Link to="/" className="brand compact">
          <span className="brand-mark">P</span>
          <span className="brand-name">PaperLens</span>
        </Link>
        <Button
          icon={<ArrowLeftOutlined />}
          disabled={!paper}
          onClick={() => {
            if (paper) navigate(`/papers/${paper.id}?tab=note`);
          }}
        >
          返回论文页
        </Button>
      </div>

      <Spin spinning={loading}>
        {error && (
          <div className="error-banner note-reader-error">
            {error}
            <Button size="small" onClick={() => void load()}>
              重试
            </Button>
          </div>
        )}

        {paper && (
          <>
            <header className="note-reader-hero">
              <div className="eyebrow">READING NOTE</div>
              <h1 className="note-reader-title">{paper.title}</h1>
              <div className="note-reader-meta">
                {paper.venue.display_name} · 修改自动保存，可与论文页同时打开
              </div>
            </header>
            <NoteWorkspace
              key={paper.id}
              paper={paper}
              onPaperUpdated={() => undefined}
              standalone
            />
          </>
        )}
      </Spin>
    </div>
  );
}
