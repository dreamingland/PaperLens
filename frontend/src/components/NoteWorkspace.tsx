import {
  DownloadOutlined,
  ExportOutlined,
  HistoryOutlined,
  ImportOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Drawer,
  Empty,
  Modal,
  Spin,
  Tooltip,
} from "antd";
import { useCallback, useEffect, useRef, useState } from "react";
import { api, errorDetail, errorMessage } from "../api/client";
import { countNoteChars } from "../lib/markdown";
import { formatDateTime } from "../lib/format";
import type { Note, NoteRevision, NoteRevisionDetail, Paper } from "../types";
import { MarkdownArticle } from "./MarkdownArticle";
import { NoteEditor, type NoteEditorHandle } from "./NoteEditor";

type SaveStatus = "loading" | "saved" | "dirty" | "saving" | "error" | "conflict";

const STATUS_META: Record<SaveStatus, { text: string; className: string }> = {
  loading: { text: "加载中…", className: "is-muted" },
  saved: { text: "已保存", className: "is-saved" },
  dirty: { text: "未保存", className: "is-dirty" },
  saving: { text: "保存中…", className: "is-saving" },
  error: { text: "保存失败", className: "is-error" },
  conflict: { text: "版本冲突", className: "is-error" },
};

const AUTOSAVE_DELAY = 1500;

interface Props {
  paper: Paper;
  onPaperUpdated: () => void;
  /** 独立窗口模式：隐藏"新窗口"按钮，其余编辑能力保持一致。 */
  standalone?: boolean;
}

export function NoteWorkspace({
  paper,
  onPaperUpdated,
  standalone = false,
}: Props) {
  const { message, modal } = App.useApp();
  const editorRef = useRef<NoteEditorHandle | null>(null);
  const savedContentRef = useRef("");
  const localContentRef = useRef("");
  const expectedTokenRef = useRef<string | null>(null);
  const dirtyRef = useRef(false);
  const savingRef = useRef(false);
  const pendingRef = useRef(false);
  const timerRef = useRef<number | null>(null);
  const noteExistedRef = useRef(false);
  const loadSeqRef = useRef(0);
  const importInputRef = useRef<HTMLInputElement | null>(null);
  const saveRef = useRef<(options?: { snapshot?: boolean }) => Promise<boolean>>(
    async () => false,
  );

  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [note, setNote] = useState<Note | null>(null);
  const [status, setStatus] = useState<SaveStatus>("loading");
  const [localChars, setLocalChars] = useState(0);
  const [editorReady, setEditorReady] = useState(false);
  const [conflictOpen, setConflictOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [revisions, setRevisions] = useState<NoteRevision[]>([]);
  const [revisionsLoading, setRevisionsLoading] = useState(false);
  const [preview, setPreview] = useState<NoteRevisionDetail | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [importing, setImporting] = useState(false);

  const clearTimer = useCallback(() => {
    if (timerRef.current !== null) {
      window.clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  const loadNote = useCallback(async () => {
    const seq = ++loadSeqRef.current;
    setLoading(true);
    setLoadError(null);
    setEditorReady(false);
    try {
      const value = await api.getNote(paper.id);
      if (seq !== loadSeqRef.current) return;
      savedContentRef.current = value.content_md;
      localContentRef.current = value.content_md;
      expectedTokenRef.current = value.updated_at;
      noteExistedRef.current = Boolean(value.content_md.trim());
      dirtyRef.current = false;
      setNote(value);
      setLocalChars(countNoteChars(value.content_md));
      setStatus("saved");
    } catch (error) {
      if (seq !== loadSeqRef.current) return;
      setLoadError(errorMessage(error));
      setStatus("error");
    } finally {
      if (seq === loadSeqRef.current) setLoading(false);
    }
  }, [paper.id]);

  useEffect(() => {
    void loadNote();
    return () => {
      loadSeqRef.current += 1;
      clearTimer();
    };
  }, [loadNote, clearTimer]);

  async function refreshRevisions() {
    setRevisionsLoading(true);
    try {
      const response = await api.listNoteRevisions(paper.id);
      setRevisions(response.items);
    } catch (error) {
      message.error(errorMessage(error));
    } finally {
      setRevisionsLoading(false);
    }
  }

  function scheduleSave() {
    clearTimer();
    timerRef.current = window.setTimeout(() => {
      timerRef.current = null;
      void saveRef.current();
    }, AUTOSAVE_DELAY);
  }

  async function save(options: { snapshot?: boolean } = {}): Promise<boolean> {
    if (savingRef.current) {
      pendingRef.current = true;
      return false;
    }
    clearTimer();
    const content = localContentRef.current;
    if (!options.snapshot && content === savedContentRef.current) {
      dirtyRef.current = false;
      setStatus("saved");
      return true;
    }
    savingRef.current = true;
    setStatus("saving");
    try {
      const result = await api.saveNote(paper.id, {
        content_md: content,
        expected_updated_at: expectedTokenRef.current,
        snapshot: options.snapshot,
      });
      expectedTokenRef.current = result.updated_at;
      savedContentRef.current = result.content_md;
      setNote(result);
      dirtyRef.current = localContentRef.current !== result.content_md;
      if (dirtyRef.current) {
        setStatus("dirty");
        scheduleSave();
      } else {
        setStatus("saved");
      }
      if (!noteExistedRef.current && result.content_md.trim()) {
        noteExistedRef.current = true;
        onPaperUpdated();
      }
      if (options.snapshot) message.success("已为当前内容创建快照");
      if (historyOpen) void refreshRevisions();
      return true;
    } catch (error) {
      const detail = errorDetail(error);
      if (detail && detail.code === "conflict") {
        setStatus("conflict");
        dirtyRef.current = true;
        setConflictOpen(true);
      } else {
        setStatus("error");
        message.error(errorMessage(error));
      }
      return false;
    } finally {
      savingRef.current = false;
      if (pendingRef.current) {
        pendingRef.current = false;
        scheduleSave();
      }
    }
  }
  saveRef.current = save;

  function handleEditorChange(markdown: string) {
    localContentRef.current = markdown;
    setLocalChars(countNoteChars(markdown));
    if (markdown === savedContentRef.current) {
      clearTimer();
      dirtyRef.current = false;
      setStatus("saved");
      return;
    }
    dirtyRef.current = true;
    setStatus("dirty");
    scheduleSave();
  }

  useEffect(() => {
    function handleKeyDown(event: KeyboardEvent) {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        void saveRef.current();
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, []);

  useEffect(() => {
    function handleBeforeUnload(event: BeforeUnloadEvent) {
      if (!dirtyRef.current) return;
      event.preventDefault();
      event.returnValue = "";
    }
    function handleVisibility() {
      if (document.visibilityState === "hidden" && dirtyRef.current) {
        void saveRef.current();
      }
    }
    window.addEventListener("beforeunload", handleBeforeUnload);
    document.addEventListener("visibilitychange", handleVisibility);
    return () => {
      window.removeEventListener("beforeunload", handleBeforeUnload);
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, []);

  // 离开页面（组件卸载）时尽力保存一次；较长的笔记交给 beforeunload 提示。
  useEffect(() => {
    return () => {
      if (!dirtyRef.current) return;
      const content = localContentRef.current;
      if (content.length > 60_000) return;
      void fetch(`/api/papers/${encodeURIComponent(paper.id)}/note`, {
        method: "PUT",
        keepalive: true,
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          content_md: content,
          expected_updated_at: expectedTokenRef.current,
        }),
      }).catch(() => undefined);
    };
  }, [paper.id]);

  const handleUpload = useCallback(
    async (file: File) => {
      const asset = await api.uploadNoteAsset(paper.id, file);
      message.success("图片已上传");
      return asset.url;
    },
    [message, paper.id],
  );

  async function useServerVersion() {
    try {
      const latest = await api.getNote(paper.id);
      expectedTokenRef.current = latest.updated_at;
      savedContentRef.current = latest.content_md;
      localContentRef.current = latest.content_md;
      dirtyRef.current = false;
      setNote(latest);
      setLocalChars(countNoteChars(latest.content_md));
      editorRef.current?.replaceContent(latest.content_md);
      setStatus("saved");
      setConflictOpen(false);
      message.success("已载入服务器上的最新版本");
    } catch (error) {
      message.error(errorMessage(error));
    }
  }

  async function overwriteWithLocal() {
    let latest: Note;
    try {
      latest = await api.getNote(paper.id);
    } catch (error) {
      message.error(errorMessage(error));
      return;
    }
    expectedTokenRef.current = latest.updated_at;
    setConflictOpen(false);
    await saveRef.current({ snapshot: true });
  }

  function openHistory() {
    setHistoryOpen(true);
    void refreshRevisions();
  }

  async function openRevision(item: NoteRevision) {
    setPreviewLoading(true);
    try {
      const detail = await api.getNoteRevision(paper.id, item.id);
      setPreview(detail);
    } catch (error) {
      message.error(errorMessage(error));
    } finally {
      setPreviewLoading(false);
    }
  }

  function restorePreview() {
    if (!preview) return;
    modal.confirm({
      title: "恢复这个历史版本？",
      content: "当前内容会先进入历史版本，然后被这个快照覆盖。",
      okText: "恢复",
      cancelText: "取消",
      onOk: async () => {
        if (dirtyRef.current && !(await saveRef.current())) {
          message.error("当前修改未能保存，已取消恢复");
          return;
        }
        try {
          const restored = await api.restoreNoteRevision(paper.id, preview.id);
          expectedTokenRef.current = restored.updated_at;
          savedContentRef.current = restored.content_md;
          localContentRef.current = restored.content_md;
          dirtyRef.current = false;
          setNote(restored);
          setLocalChars(countNoteChars(restored.content_md));
          editorRef.current?.replaceContent(restored.content_md);
          setStatus("saved");
          setPreview(null);
          await refreshRevisions();
          message.success("已恢复历史版本");
        } catch (error) {
          message.error(errorMessage(error));
        }
      },
    });
  }

  async function runImport(file: File) {
    if (dirtyRef.current && !(await saveRef.current())) {
      message.error("当前修改未能保存，已取消导入");
      return;
    }
    setImporting(true);
    try {
      const imported = await api.importNote(paper.id, file);
      expectedTokenRef.current = imported.updated_at;
      savedContentRef.current = imported.content_md;
      localContentRef.current = imported.content_md;
      dirtyRef.current = false;
      setNote(imported);
      setLocalChars(countNoteChars(imported.content_md));
      editorRef.current?.replaceContent(imported.content_md);
      setStatus("saved");
      noteExistedRef.current = Boolean(imported.content_md.trim());
      onPaperUpdated();
      if (historyOpen) void refreshRevisions();
      message.success("已导入 Markdown，原内容已进入历史版本");
    } catch (error) {
      message.error(errorMessage(error));
    } finally {
      setImporting(false);
    }
  }

  async function handleImportFile(file: File) {
    if (file.size > 5 * 1024 * 1024) {
      message.error("Markdown 文件超过 5MB 限制");
      return;
    }
    if (localContentRef.current.trim()) {
      modal.confirm({
        title: "导入会覆盖当前笔记",
        content: "当前内容会先保存为历史版本。",
        okText: "导入并覆盖",
        cancelText: "取消",
        onOk: () => runImport(file),
      });
    } else {
      await runImport(file);
    }
  }

  async function exportNote() {
    if (dirtyRef.current && !(await saveRef.current())) return;
    if (!savedContentRef.current.trim()) return;
    window.location.href = api.noteExportUrl(paper.id);
  }

  async function openReader() {
    if (dirtyRef.current && !(await saveRef.current())) return;
    window.open(`/papers/${encodeURIComponent(paper.id)}/note`, "_blank", "noopener");
  }

  const meta = STATUS_META[status];
  const showSavingHint =
    status === "dirty" || status === "saving" || status === "error";

  return (
    <div className="note-workspace">
      <div className="note-shell">
        <div className="note-toolbar">
          <div className="note-status">
            <span className={`note-status-dot ${meta.className}`} />
            <span className="note-status-text">{meta.text}</span>
            {status === "saved" && note?.updated_at && (
              <span className="note-status-time">
                · {formatDateTime(note.updated_at)}
              </span>
            )}
            {showSavingHint && (
              <span className="note-status-shortcut">Ctrl+S 手动保存</span>
            )}
          </div>
          <span className="note-char-count">
            {localChars.toLocaleString("zh-CN")} 字
          </span>
          <div className="note-actions">
            <Button
              size="small"
              icon={<ImportOutlined />}
              loading={importing}
              disabled={status === "saving" || status === "conflict"}
              onClick={() => importInputRef.current?.click()}
            >
              导入 .md
            </Button>
            <Tooltip title={localChars === 0 ? "笔记为空，暂无可导出内容" : "导出 Markdown（含图片时打包 zip）"}>
              <Button
                size="small"
                icon={<DownloadOutlined />}
                disabled={localChars === 0}
                onClick={() => void exportNote()}
              >
                导出
              </Button>
            </Tooltip>
            <Button
              size="small"
              icon={<HistoryOutlined />}
              onClick={openHistory}
            >
              历史版本
            </Button>
            {!standalone && (
              <Tooltip title="在新窗口打开笔记编辑页（先保存当前修改）">
                <Button
                  size="small"
                  icon={<ExportOutlined />}
                  onClick={() => void openReader()}
                >
                  新窗口
                </Button>
              </Tooltip>
            )}
          </div>
        </div>

        {loadError ? (
          <div className="note-load-error">
            <Alert
              type="error"
              showIcon
              message="笔记加载失败"
              description={loadError}
              action={
                <Button size="small" onClick={() => void loadNote()}>
                  重试
                </Button>
              }
            />
          </div>
        ) : loading || !note ? (
          <div className="note-loading">
            <Spin size="large" />
          </div>
        ) : (
          <div className="note-editor">
            <NoteEditor
              ref={editorRef}
              paperId={paper.id}
              initialMarkdown={note.content_md}
              onChange={handleEditorChange}
              onReady={() => setEditorReady(true)}
              onUpload={handleUpload}
              onUploadError={(error) => message.error(errorMessage(error))}
            />
            {!editorReady && (
              <div className="note-editor-boot">
                <Spin />
              </div>
            )}
          </div>
        )}
      </div>

      <input
        ref={importInputRef}
        type="file"
        accept=".md,.markdown,text/markdown"
        hidden
        onChange={(event) => {
          const file = event.target.files?.[0];
          event.target.value = "";
          if (file) void handleImportFile(file);
        }}
      />

      <Modal
        open={conflictOpen}
        title="笔记版本冲突"
        maskClosable={false}
        onCancel={() => setConflictOpen(false)}
        footer={[
          <Button key="later" onClick={() => setConflictOpen(false)}>
            稍后处理
          </Button>,
          <Button key="server" onClick={() => void useServerVersion()}>
            载入服务器版本
          </Button>,
          <Button
            key="local"
            danger
            type="primary"
            onClick={() => void overwriteWithLocal()}
          >
            用本地内容覆盖
          </Button>,
        ]}
      >
        <p>这篇笔记已在其他窗口或会话中被修改。请选择保留哪个版本：</p>
        <ul className="note-conflict-hint">
          <li>载入服务器版本：放弃本地未保存的修改；</li>
          <li>用本地内容覆盖：服务器上的当前内容会进入历史版本。</li>
        </ul>
      </Modal>

      <Drawer
        open={historyOpen}
        onClose={() => setHistoryOpen(false)}
        title="历史版本"
        width={430}
        extra={
          <Button
            size="small"
            disabled={status === "saving" || status === "conflict"}
            onClick={() => void saveRef.current({ snapshot: true })}
          >
            快照当前内容
          </Button>
        }
      >
        {revisionsLoading ? (
          <div className="note-history-loading">
            <Spin />
          </div>
        ) : revisions.length === 0 ? (
          <Empty description="还没有历史版本。自动保存会定期生成快照，也可以手动创建。" />
        ) : (
          <div className="note-history-list">
            {revisions.map((item) => (
              <button
                key={item.id}
                type="button"
                className="note-history-item"
                onClick={() => void openRevision(item)}
              >
                <span className="note-history-time">
                  {formatDateTime(item.created_at)}
                </span>
                <span className="note-history-chars">
                  {item.word_count.toLocaleString("zh-CN")} 字
                </span>
                <span className="note-history-open">预览 →</span>
              </button>
            ))}
          </div>
        )}
      </Drawer>

      <Modal
        open={Boolean(preview)}
        title={
          preview
            ? `历史版本 · ${formatDateTime(preview.created_at)}`
            : "历史版本"
        }
        width={860}
        onCancel={() => setPreview(null)}
        footer={[
          <Button key="close" onClick={() => setPreview(null)}>
            关闭
          </Button>,
          <Button key="restore" danger type="primary" onClick={restorePreview}>
            恢复此版本
          </Button>,
        ]}
      >
        <div className="note-revision-preview">
          {previewLoading ? (
            <Spin />
          ) : preview ? (
            <MarkdownArticle markdown={preview.content_md} />
          ) : null}
        </div>
      </Modal>
    </div>
  );
}
