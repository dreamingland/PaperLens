import {
  ClearOutlined,
  RobotOutlined,
  SendOutlined,
  SwapOutlined,
  UserOutlined,
} from "@ant-design/icons";
import {
  Alert,
  App,
  Button,
  Input,
  Popconfirm,
  Spin,
  Tag,
  Tooltip,
} from "antd";
import { useEffect, useRef, useState } from "react";
import { api, errorMessage } from "../api/client";
import type { ChatMessage, Paper } from "../types";
import { MarkdownArticle } from "./MarkdownArticle";

const SUGGESTIONS = [
  "这篇论文的核心贡献是什么？",
  "图 2 应该怎么读？",
  "实验中最关键的发现是什么？",
  "这个方法的主要局限是什么？",
];

function makeTempMessage(
  paperId: string,
  role: "user" | "assistant",
  content: string,
): ChatMessage {
  return {
    id: `local-${role}-${Date.now()}-${Math.random().toString(16).slice(2)}`,
    thread_id: "",
    role,
    content_md: content,
    citations: [],
    status: "streaming",
    model: null,
    created_at: new Date().toISOString(),
  };
}

export function ChatPanel({
  paper,
  swapped = false,
  onToggleSwap,
}: {
  paper: Paper;
  /** 问答面板是否已被交换到导读宽位（控制 Tooltip 文案） */
  swapped?: boolean;
  /** 提供时才显示 ⇄ 按钮（仅导读页内使用；交换由 GuideWorkspace 的布局状态驱动） */
  onToggleSwap?: () => void;
}) {
  const { message: uiMessage } = App.useApp();
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [input, setInput] = useState("");
  const [loadingHistory, setLoadingHistory] = useState(true);
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    let alive = true;
    setLoadingHistory(true);
    setError(null);
    setMessages([]);
    api
      .getChat(paper.id)
      .then((data) => {
        if (alive) setMessages(data.messages || []);
      })
      .catch((err) => {
        if (alive) setError(errorMessage(err));
      })
      .finally(() => {
        if (alive) setLoadingHistory(false);
      });
    return () => {
      alive = false;
      abortRef.current?.abort();
    };
  }, [paper.id]);

  useEffect(() => {
    const node = scrollRef.current;
    if (node) node.scrollTop = node.scrollHeight;
  }, [messages]);

  async function send(question?: string) {
    const text = (question ?? input).trim();
    if (!text || streaming || !paper.has_pdf) return;
    setInput("");
    setError(null);
    const userMessage = makeTempMessage(paper.id, "user", text);
    const assistantMessage = makeTempMessage(paper.id, "assistant", "");
    setMessages((prev) => [...prev, userMessage, assistantMessage]);
    setStreaming(true);
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      const response = await fetch(
        `/api/papers/${encodeURIComponent(paper.id)}/chat/stream`,
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ message: text }),
          signal: controller.signal,
        },
      );
      if (!response.ok) {
        let detail = `HTTP ${response.status}`;
        try {
          const payload = await response.json();
          if (typeof payload.detail === "string") detail = payload.detail;
        } catch {
          // keep status text
        }
        throw new Error(detail);
      }
      if (!response.body) throw new Error("浏览器不支持流式响应");

      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";

      const handleEvent = (event: Record<string, unknown>) => {
        if (event.type === "meta") {
          const userId = String(event.user_message_id || "");
          if (userId) {
            setMessages((prev) =>
              prev.map((item) =>
                item.id === userMessage.id ? { ...item, id: userId } : item,
              ),
            );
          }
        } else if (event.type === "delta") {
          const delta = String(event.text || "");
          setMessages((prev) =>
            prev.map((item) =>
              item.id === assistantMessage.id
                ? { ...item, content_md: item.content_md + delta }
                : item,
            ),
          );
        } else if (event.type === "done") {
          const messageId = String(event.message_id || "");
          const citations = Array.isArray(event.citations)
            ? (event.citations as string[])
            : [];
          setMessages((prev) =>
            prev.map((item) =>
              item.id === assistantMessage.id
                ? {
                    ...item,
                    id: messageId || item.id,
                    citations,
                    status: "complete",
                  }
                : item,
            ),
          );
          setStreaming(false);
        } else if (event.type === "error") {
          const text = String(event.message || "回答失败");
          setError(text);
          setMessages((prev) =>
            prev.map((item) =>
              item.id === assistantMessage.id
                ? { ...item, status: "error" }
                : item,
            ),
          );
          setStreaming(false);
        }
      };

      const processFrame = (frame: string) => {
        for (const line of frame.split("\n")) {
          if (!line.startsWith("data:")) continue;
          const payload = line.slice(5).trim();
          if (!payload) continue;
          try {
            handleEvent(JSON.parse(payload));
          } catch {
            // Ignore malformed partial frames.
          }
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let index = buffer.indexOf("\n\n");
        while (index >= 0) {
          const frame = buffer.slice(0, index);
          buffer = buffer.slice(index + 2);
          processFrame(frame);
          index = buffer.indexOf("\n\n");
        }
      }
      if (buffer.trim()) processFrame(buffer);
    } catch (err) {
      if ((err as Error).name !== "AbortError") {
        setError(errorMessage(err));
      }
      setMessages((prev) =>
        prev.map((item) =>
          item.id === assistantMessage.id && item.status === "streaming"
            ? { ...item, status: "error" }
            : item,
        ),
      );
      setStreaming(false);
    } finally {
      abortRef.current = null;
    }
  }

  async function clear() {
    try {
      await api.clearChat(paper.id);
      setMessages([]);
      setError(null);
      uiMessage.success("已清空当前论文的问答");
    } catch (err) {
      uiMessage.error(errorMessage(err));
    }
  }

  return (
    <aside className="chat-panel">
      <div className="chat-header">
        <div>
          <div className="chat-title">
            <RobotOutlined /> 论文问答
          </div>
          <div className="chat-subtitle">基于原文回答 · 标注页码</div>
        </div>
        <div className="chat-header-actions">
          <Tag color="cyan" className="chat-badge">
            原文
          </Tag>
          <Popconfirm
            title="清空这篇论文的全部问答？"
            okText="清空"
            cancelText="取消"
            onConfirm={() => void clear()}
            disabled={!messages.length || streaming}
          >
            <Button
              size="small"
              type="text"
              icon={<ClearOutlined />}
              disabled={!messages.length || streaming}
            />
          </Popconfirm>
          {onToggleSwap && (
            <Tooltip
              title={swapped ? "问答面板移到右侧" : "问答面板移到左侧"}
            >
              <Button
                size="small"
                type="text"
                icon={<SwapOutlined />}
                onClick={onToggleSwap}
                aria-label={swapped ? "问答面板移到右侧" : "问答面板移到左侧"}
              />
            </Tooltip>
          )}
        </div>
      </div>

      <div className="chat-messages" ref={scrollRef}>
        {loadingHistory ? (
          <div className="chat-loading">
            <Spin size="small" /> 读取对话…
          </div>
        ) : !paper.has_pdf ? (
          <div className="chat-empty">
            <RobotOutlined />
            <p>为这篇论文导入 PDF 后，就可以基于原文提问。</p>
          </div>
        ) : messages.length === 0 ? (
          <div className="chat-empty">
            <RobotOutlined />
            <p>读完导读后还有疑惑？直接问这篇论文。</p>
            <div className="chat-suggestions">
              {SUGGESTIONS.map((suggestion) => (
                <button
                  key={suggestion}
                  type="button"
                  onClick={() => void send(suggestion)}
                >
                  {suggestion}
                </button>
              ))}
            </div>
          </div>
        ) : (
          messages.map((item) => (
            <div
              key={item.id}
              className={`chat-message chat-message-${item.role}`}
            >
              <div className="chat-avatar">
                {item.role === "user" ? <UserOutlined /> : <RobotOutlined />}
              </div>
              <div className="chat-bubble-wrap">
                <div className="chat-bubble">
                  {item.role === "assistant" ? (
                    item.content_md ? (
                      <MarkdownArticle
                        markdown={item.content_md}
                        className="chat-markdown"
                      />
                    ) : (
                      <span className="typing-indicator">思考中…</span>
                    )
                  ) : (
                    <div className="chat-user-text">{item.content_md}</div>
                  )}
                </div>
                {item.role === "assistant" &&
                  item.status === "streaming" &&
                  item.content_md && <span className="stream-cursor" />}
                {item.status === "error" && (
                  <div className="chat-message-error">回答中断</div>
                )}
                {item.role === "assistant" && item.citations.length > 0 && (
                  <div className="chat-citations">
                    {item.citations.map((page) => (
                      <span key={page}>p. {page}</span>
                    ))}
                  </div>
                )}
              </div>
            </div>
          ))
        )}
        {error && (
          <Alert
            className="chat-error"
            type="error"
            showIcon
            message={error}
            closable
            onClose={() => setError(null)}
          />
        )}
      </div>

      <div className="chat-input-area">
        <Input.TextArea
          value={input}
          onChange={(event) => setInput(event.target.value)}
          placeholder={
            paper.has_pdf
              ? "就论文内容提问，Enter 发送，Shift/Ctrl+Enter 换行"
              : "请先导入 PDF"
          }
          autoSize={{ minRows: 2, maxRows: 5 }}
          disabled={!paper.has_pdf || streaming}
          onPressEnter={(event) => {
            // 中文输入法选词确认的 Enter 不算发送
            if (event.nativeEvent.isComposing || event.nativeEvent.keyCode === 229) return;
            if (!event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey) {
              // Enter 提交；Shift+Enter 换行走 textarea 原生行为
              event.preventDefault();
              void send();
              return;
            }
            if (event.ctrlKey || event.metaKey) {
              // Ctrl/Cmd+Enter 也换行：手动补换行符
              event.preventDefault();
              const ta = event.currentTarget;
              const start = ta.selectionStart ?? input.length;
              const end = ta.selectionEnd ?? start;
              setInput(`${input.slice(0, start)}\n${input.slice(end)}`);
              requestAnimationFrame(() => {
                ta.selectionStart = start + 1;
                ta.selectionEnd = start + 1;
              });
            }
          }}
        />
        <div className="chat-input-footer">
          <span>
            {streaming ? "正在回答…" : "回答仅依据论文，可能不完整"}
          </span>
          <Button
            type="primary"
            size="small"
            icon={<SendOutlined />}
            loading={streaming}
            disabled={!paper.has_pdf || !input.trim()}
            onClick={() => void send()}
          >
            发送
          </Button>
        </div>
      </div>
    </aside>
  );
}
