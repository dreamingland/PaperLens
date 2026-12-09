import { ArrowLeftOutlined, MenuUnfoldOutlined } from "@ant-design/icons";
import { useCallback, useEffect, useState } from "react";
import { useNavigate, useParams } from "react-router-dom";
import { api, errorMessage } from "../api/client";
import { NoteWorkspace } from "../components/NoteWorkspace";
import { DeskSide } from "../components/search/DeskSide";
import { useDeskCollapsed } from "../lib/deskLayout";
import { authorsText } from "../lib/format";
import type { Paper, Venue } from "../types";

export function NoteReader() {
  const { id } = useParams<{ id: string }>();
  const navigate = useNavigate();
  const [paper, setPaper] = useState<Paper | null>(null);
  const [venues, setVenues] = useState<Venue[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [collapsed, setCollapsed] = useDeskCollapsed();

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

  useEffect(() => {
    let alive = true;
    api
      .venues()
      .then((venueList) => {
        if (alive) setVenues(venueList);
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, []);

  function goField(field: string) {
    navigate(field ? `/?field=${encodeURIComponent(field)}` : "/");
  }

  return (
    <div className={collapsed ? "desk-shell collapsed" : "desk-shell"}>
      <DeskSide
        venues={venues}
        field=""
        onField={goField}
        onCollapse={() => setCollapsed(true)}
      />

      <main className="desk-main">
        <div className="main-in">
          <div className="topbar">
            {collapsed && (
              <button
                type="button"
                className="icon-btn"
                aria-label="显示侧栏"
                title="显示侧栏"
                onClick={() => setCollapsed(false)}
              >
                <MenuUnfoldOutlined />
              </button>
            )}
            <button
              type="button"
              className="btn ghost sm"
              disabled={!paper}
              onClick={() => {
                if (paper) navigate(`/papers/${paper.id}?tab=note`);
              }}
            >
              <ArrowLeftOutlined /> 返回论文页
            </button>
            <span className="spacer" />
            <span className="ttl">文献阅读台</span>
          </div>

          <div className="main-scroll">
            <div className="detail-in">
              {loading && !paper && (
                <div>
                  <div className="skeleton-line w-30" />
                  <div className="skeleton-line w-90 tall" />
                  <div className="skeleton-line w-50" />
                  <div className="skeleton-line w-100" />
                </div>
              )}

              {error && (
                <div className="error-banner">
                  {error}
                  <button
                    type="button"
                    className="btn sm"
                    onClick={() => void load()}
                  >
                    重试
                  </button>
                </div>
              )}

              {paper && (
                <>
                  <div className="dtop">
                    <div className="dmeta">
                      <span className="vtag">{paper.venue.display_name}</span>
                      <span>{paper.venue.year}</span>
                      <span>阅读笔记 · 修改自动保存，可与论文页同时打开</span>
                    </div>
                    <h1 className="dt">{paper.title}</h1>
                    <div className="authors">{authorsText(paper.authors, 8)}</div>
                  </div>

                  <NoteWorkspace
                    key={paper.id}
                    paper={paper}
                    onPaperUpdated={() => undefined}
                    standalone
                  />
                </>
              )}
            </div>
          </div>
        </div>
      </main>
    </div>
  );
}
