"use client";

import { useState, useRef, useEffect, useCallback } from "react";
import { Message, DataSource, ChatMode, InterruptPolicy, ChartSpec } from "@/lib/types";
import { getChatStreamUrl, getChatResumeUrl } from "@/lib/api";
import { streamSSE } from "@/lib/sse";
import ChatInput from "./ChatInput";
import MessageBubble from "./MessageBubble";

interface Props {
  apiKey: string;
  dataSource: DataSource | null;
}

interface Conversation {
  threadId: string;
  title: string;
  messages: Message[];
  updatedAt: number;
}

const USER_ID_KEY = "sql-a…r-id";
const CONV_KEY_PREFIX = "sql-agent-conversations";
const MAX_CONVERSATIONS = 50;

function generateId() {
  return crypto.randomUUID();
}

function loadConversations(userId: string): Conversation[] {
  try {
    const raw = localStorage.getItem(`${CONV_KEY_PREFIX}:${userId}`);
    return raw ? (JSON.parse(raw) as Conversation[]) : [];
  } catch {
    return [];
  }
}

function saveConversations(userId: string, convs: Conversation[]) {
  try {
    localStorage.setItem(
      `${CONV_KEY_PREFIX}:${userId}`,
      JSON.stringify(convs)
    );
  } catch {
    // storage full or unavailable — ignore
  }
}

export default function ChatWindow({ apiKey, dataSource }: Props) {
  const [messages, setMessages] = useState<Message[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [error, setError] = useState("");
  // 待审批的 SQL（HITL 中断触发后有值）
  const [pendingApproval, setPendingApproval] = useState<{
    query: string;
    purpose?: string;
    explanation?: string;
  } | null>(null);
  const [editSql, setEditSql] = useState("");
  const [reason, setReason] = useState("");
  // 对话历史
  const [conversations, setConversations] = useState<Conversation[]>([]);
  const [showHistory, setShowHistory] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  const userIdRef = useRef<string>("");
  const threadIdRef = useRef<string>(generateId());
  const dataSourceRef = useRef<DataSource | null>(dataSource);

  // 挂载时：恢复/生成稳定的 user_id，并加载历史会话
  useEffect(() => {
    let id = localStorage.getItem(USER_ID_KEY);
    if (!id) {
      id = generateId();
      localStorage.setItem(USER_ID_KEY, id);
    }
    userIdRef.current = id;
    setConversations(loadConversations(id));
  }, []);

  // 消息变化时自动保存当前会话（防抖 + 流式期间只写 localStorage，
  // 不触发 setState——避免 高频 setMessages 与 setConversations 级联
  // 引发 Maximum update depth）。仅历史面板打开时才同步 state。
  useEffect(() => {
    const uid = userIdRef.current;
    const tid = threadIdRef.current;
    if (!uid || messages.length === 0) return;
    const timer = window.setTimeout(() => {
      const title =
        messages.find((m) => m.role === "user")?.content.slice(0, 30) ||
        "New chat";
      const prev = loadConversations(uid);
      const next: Conversation[] = [
        { threadId: tid, title, messages, updatedAt: Date.now() },
        ...prev.filter((c) => c.threadId !== tid),
      ].slice(0, MAX_CONVERSATIONS);
      saveConversations(uid, next);
      if (showHistory) setConversations(next);
    }, 300);
    return () => window.clearTimeout(timer);
  }, [messages, showHistory]);

  // Bug A 修复：数据源变更（重新上传/重连）时开新线程，
  // 避免旧对话历史中的旧表名污染 LLM 上下文
  useEffect(() => {
    if (
      dataSourceRef.current !== null &&
      dataSource !== dataSourceRef.current
    ) {
      setMessages([]);
      setPendingApproval(null);
      setError("");
      threadIdRef.current = generateId();
    }
    dataSourceRef.current = dataSource;
  }, [dataSource]);

  useEffect(() => {
    if (scrollRef.current) {
      scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
    }
  }, [messages, pendingApproval]);

  /**
   * 消费一次 SSE 流（普通对话或 resume 均走这里），
   * 把内容累积到最后一条 assistant 消息。
   */
  const runStream = useCallback(
    async (url: string, body: Record<string, unknown>) => {
      const controller = new AbortController();
      abortRef.current = controller;

      let currentText = "";
      let currentSql = "";
      let currentResults: Record<string, unknown>[] = [];
      let currentCharts: ChartSpec[] = [];
      let blockType = "";
      let toolInputBuffer = "";

      const patchLastAssistant = () => {
        setMessages((prev) => {
          const last = prev[prev.length - 1];
          if (last?.role !== "assistant") return prev;
          const patched: Message = {
            ...last,
            content: currentText,
            sql: currentSql || undefined,
            results: currentResults.length ? currentResults : undefined,
            charts: currentCharts.length ? currentCharts : undefined,
          };
          // 内容无变化时返回原引用，避免无意义 re-render 触发级联更新
          if (
            patched.content === last.content &&
            patched.sql === last.sql &&
            patched.results === last.results &&
            patched.charts === last.charts
          ) {
            return prev;
          }
          const updated = [...prev];
          updated[updated.length - 1] = patched;
          return updated;
        });
      };

      setStreaming(true);
      setError("");

      try {
        for await (const event of streamSSE(url, body, apiKey, controller.signal)) {
          const parsed = JSON.parse(event.data);

          switch (event.event) {
            case "__interrupt__": {
              // LangGraph 中断事件：data 为 [{value: {query, purpose, explanation}, id: "..."}]
              const item = Array.isArray(parsed) ? parsed[0] : parsed;
              const payload = item?.value;
              const sql =
                typeof payload === "string"
                  ? payload
                  : typeof payload === "object" && payload?.query
                  ? payload.query
                  : "";
              const explanation =
                typeof payload === "object" ? payload?.explanation : "";
              const purpose = typeof payload === "object" ? payload?.purpose : "";
              if (sql) {
                setPendingApproval({ query: sql, purpose, explanation });
                setEditSql(sql);
                setReason("");
              }
              break;
            }
            case "block-start": {
              blockType = typeof parsed === "string" ? parsed : String(parsed);
              if (blockType === "tool-input") {
                toolInputBuffer = "";
              }
              break;
            }
            case "text": {
              const delta = typeof parsed === "string" ? parsed : String(parsed);
              currentText += delta;
              patchLastAssistant();
              break;
            }
            case "tool-input": {
              const delta = typeof parsed === "string" ? parsed : String(parsed);
              toolInputBuffer += delta;
              break;
            }
            case "tool-output": {
              const outputStr = typeof parsed === "string" ? parsed : JSON.stringify(parsed);
              try {
                const toolResult = JSON.parse(outputStr);
                if (toolResult.results) {
                  currentResults = toolResult.results;
                }
                if (toolResult.chart_spec) {
                  currentCharts = [...currentCharts, toolResult.chart_spec as ChartSpec];
                  patchLastAssistant();
                }
              } catch {
                // non-JSON tool output
              }
              break;
            }
            case "block-end": {
              if (blockType === "tool-input" && toolInputBuffer) {
                try {
                  const toolInput = JSON.parse(toolInputBuffer);
                  if (toolInput.query) {
                    currentSql = toolInput.query;
                  }
                } catch {
                  // malformed tool input JSON
                }
              }
              patchLastAssistant();
              blockType = "";
              break;
            }
            case "error": {
              const errMsg = parsed.error || "An error occurred";
              setError(errMsg);
              break;
            }
            case "complete":
              break;
          }
        }
      } catch (e) {
        if ((e as Error).name !== "AbortError") {
          setError(e instanceof Error ? e.message : "Stream failed");
        }
      } finally {
        setStreaming(false);
        abortRef.current = null;
      }
    },
    [apiKey]
  );

  const handleSend = useCallback(
    async (content: string, mode: ChatMode, policy: InterruptPolicy) => {
      if (!apiKey || !dataSource) return;

      const userMsg: Message = { id: generateId(), role: "user", content };
      const assistantMsg: Message = { id: generateId(), role: "assistant", content: "" };

      setMessages((prev) => [...prev, userMsg, assistantMsg]);

      const body: Record<string, unknown> = { content, mode, interrupt_policy: policy };
      if (dataSource.type === "connection") {
        body.connection_id = dataSource.connectionId;
      } else {
        body.tables_schema_xml = dataSource.tablesSchemaXml;
      }

      const url = getChatStreamUrl(userIdRef.current, threadIdRef.current);
      await runStream(url, body);
    },
    [apiKey, dataSource, runStream]
  );

  /** 用户确认（可能修改过 SQL）后，调用 resume 接口恢复执行 */
  const handleApprove = useCallback(
    async (approvedQuery: string, approveReason?: string) => {
      if (!apiKey || !dataSource) return;

      setPendingApproval(null);

      const assistantMsg: Message = { id: generateId(), role: "assistant", content: "" };
      setMessages((prev) => [...prev, assistantMsg]);

      const body: Record<string, unknown> = {
        query: approvedQuery,
        reason: approveReason || null,
      };
      if (dataSource.type === "connection") {
        body.connection_id = dataSource.connectionId;
      } else {
        body.tables_schema_xml = dataSource.tablesSchemaXml;
      }

      const url = getChatResumeUrl(userIdRef.current, threadIdRef.current);
      await runStream(url, body);
    },
    [apiKey, dataSource, runStream]
  );

  const handleCancelApproval = () => {
    setPendingApproval(null);
    setEditSql("");
    setReason("");
  };

  const handleStop = () => {
    abortRef.current?.abort();
  };

  const handleNewChat = () => {
    setMessages([]);
    setError("");
    setPendingApproval(null);
    threadIdRef.current = generateId();
    setShowHistory(false);
  };

  /** 点击历史项：切换到该会话，复用其 threadId（后端 checkpointer 上下文无缝衔接） */
  const handleSelectConversation = (conv: Conversation) => {
    threadIdRef.current = conv.threadId;
    setMessages(conv.messages);
    setError("");
    setPendingApproval(null);
    setShowHistory(false);
  };

  const handleDeleteConversation = (
    e: React.MouseEvent,
    threadId: string
  ) => {
    e.stopPropagation();
    const uid = userIdRef.current;
    setConversations((prev) => {
      const next = prev.filter((c) => c.threadId !== threadId);
      if (uid) saveConversations(uid, next);
      return next;
    });
    // 删除的是当前会话时，重置为新的空白线程
    if (threadIdRef.current === threadId) {
      setMessages([]);
      threadIdRef.current = generateId();
    }
  };

  const isReady = !!apiKey && !!dataSource;
  const sqlEdited = pendingApproval !== null && editSql.trim() !== pendingApproval.query.trim();

  return (
    <div className="flex flex-col h-full">
      {/* Header */}
      <div className="flex items-center justify-between px-4 py-3 border-b border-border bg-card">
        <div className="flex items-center gap-2">
          <div
            className={`w-2 h-2 rounded-full ${isReady ? "bg-emerald-400" : "bg-zinc-600"}`}
          />
          <span className="text-sm text-muted">
            {!apiKey
              ? "请输入接口密钥以开始"
              : !dataSource
              ? "请上传数据文件或连接数据库"
              : "就绪"}
          </span>
        </div>
        <div className="flex items-center gap-3">
          {messages.length > 0 && (
            <button
              onClick={handleNewChat}
              className="text-xs text-muted hover:text-foreground transition-colors"
            >
              新对话
            </button>
          )}
          {/* 时钟按钮：显示对话历史 */}
          <div className="relative">
            <button
              onClick={() => setShowHistory((v) => !v)}
              title="对话历史"
              className={`p-1.5 rounded-md transition-colors ${
                showHistory
                  ? "bg-accent/15 text-accent"
                  : "text-muted hover:text-foreground hover:bg-background"
              }`}
            >
              <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                <path
                  strokeLinecap="round"
                  strokeLinejoin="round"
                  strokeWidth={1.5}
                  d="M12 6v6h4.5m4.5 0a9 9 0 11-18 0 9 9 0 0118 0z"
                />
              </svg>
            </button>

            {/* 历史面板 */}
            {showHistory && (
              <div className="absolute right-0 top-full mt-1 w-72 max-h-80 overflow-y-auto rounded-lg border border-border bg-card shadow-xl z-50">
                <p className="px-3 py-2 text-xs font-medium uppercase tracking-wider text-muted border-b border-border sticky top-0 bg-card">
                  对话历史
                </p>
                {conversations.length === 0 && (
                  <p className="px-3 py-3 text-xs text-zinc-600">
                    暂无对话记录
                  </p>
                )}
                {conversations.map((conv) => (
                  <div
                    key={conv.threadId}
                    onClick={() => handleSelectConversation(conv)}
                    className={`group flex items-center gap-2 px-3 py-2 text-xs cursor-pointer hover:bg-background border-b border-border/50 last:border-b-0 ${
                      conv.threadId === threadIdRef.current
                        ? "text-accent"
                        : "text-zinc-300"
                    }`}
                  >
                    <div className="flex-1 min-w-0">
                      <p className="truncate">{conv.title}</p>
                      <p className="text-[10px] text-muted mt-0.5">
                        {new Date(conv.updatedAt).toLocaleString()}
                      </p>
                    </div>
                    <button
                      onClick={(e) =>
                        handleDeleteConversation(e, conv.threadId)
                      }
                      title="删除对话"
                      className="shrink-0 opacity-0 group-hover:opacity-100 px-1 text-muted hover:text-red-400 transition-all"
                    >
                      ×
                    </button>
                  </div>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>

      {/* Messages */}
      <div ref={scrollRef} className="flex-1 overflow-y-auto px-4 py-4 space-y-4">
        {messages.length === 0 && isReady && (
          <div className="flex flex-col items-center justify-center h-full text-center">
            <svg className="w-12 h-12 text-zinc-700 mb-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1} d="M8 12h.01M12 12h.01M16 12h.01M21 12c0 4.418-4.03 8-9 8a9.863 9.863 0 01-4.255-.949L3 20l1.395-3.72C3.512 15.042 3 13.574 3 12c0-4.418 4.03-8 9-8s9 3.582 9 8z" />
            </svg>
            <p className="text-sm text-muted mb-1">请输入关于数据的问题</p>
            <p className="text-xs text-zinc-600">
              试试：&quot;显示前10条数据&quot; 或 &quot;做一个汇总统计&quot;
            </p>
          </div>
        )}
        {messages.map((msg) => (
          <MessageBubble key={msg.id} message={msg} />
        ))}
        {streaming && (
          <div className="flex items-center gap-2 text-xs text-muted">
            <span className="inline-flex gap-1">
              <span className="w-1.5 h-1.5 bg-accent rounded-full animate-bounce" style={{ animationDelay: "0ms" }} />
              <span className="w-1.5 h-1.5 bg-accent rounded-full animate-bounce" style={{ animationDelay: "150ms" }} />
              <span className="w-1.5 h-1.5 bg-accent rounded-full animate-bounce" style={{ animationDelay: "300ms" }} />
            </span>
          </div>
        )}
      </div>

      {/* HITL 审批面板 */}
      {pendingApproval !== null && (
        <div className="mx-4 mb-2 p-3 rounded-lg border border-amber-500/30 bg-amber-500/5">
          <div className="mb-3">
            <p className="text-xs font-medium text-amber-400 mb-1">
              人工审批
            </p>
            {pendingApproval.explanation && (
              <p className="text-xs text-zinc-300 mb-1">
                <span className="text-amber-300">查询说明：</span>
                {pendingApproval.explanation}
              </p>
            )}
            {pendingApproval.purpose && (
              <span
                className={`inline-block px-2 py-0.5 rounded text-xs ${
                  pendingApproval.purpose === "final"
                    ? "bg-blue-500/20 text-blue-400"
                    : "bg-zinc-500/20 text-zinc-400"
                }`}
              >
                {pendingApproval.purpose === "final" ? "最终结果" : "中间探索"}
              </span>
            )}
          </div>
          <textarea
            value={editSql}
            onChange={(e) => setEditSql(e.target.value)}
            rows={4}
            className="w-full resize-none px-2 py-1.5 rounded-md bg-background border border-border font-mono text-xs text-zinc-200 focus:outline-none focus:border-accent mb-2"
          />
          <input
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            placeholder="修改原因（可选）"
            className="w-full px-2 py-1.5 rounded-md bg-background border border-border text-xs placeholder:text-zinc-600 focus:outline-none focus:border-accent mb-2"
          />
          <div className="flex gap-2 justify-end">
            <button
              onClick={handleCancelApproval}
              className="px-3 py-1.5 rounded-md text-xs text-muted hover:text-foreground transition-colors"
            >
              取消
            </button>
            <button
              onClick={() => handleApprove(pendingApproval.query)}
              className="px-3 py-1.5 rounded-md text-xs font-medium bg-emerald-500/20 text-emerald-400 hover:bg-emerald-500/30 transition-colors"
            >
              执行原始 SQL
            </button>
            <button
              onClick={() => handleApprove(editSql.trim(), reason.trim() || undefined)}
              disabled={!editSql.trim() || !sqlEdited}
              className="px-3 py-1.5 rounded-md text-xs font-medium bg-accent text-white hover:bg-accent/90 disabled:opacity-30 transition-colors"
            >
              执行修改后 SQL
            </button>
          </div>
        </div>
      )}

      {error && (
        <div className="mx-4 mb-2 px-3 py-2 rounded-lg bg-red-500/10 border border-red-500/20 text-sm text-red-400">
          {error}
        </div>
      )}

      <ChatInput
        onSend={handleSend}
        disabled={!isReady || pendingApproval !== null}
        streaming={streaming}
        onStop={handleStop}
      />
    </div>
  );
}
