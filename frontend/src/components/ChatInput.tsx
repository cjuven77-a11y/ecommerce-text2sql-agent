"use client";

import { useState, useRef } from "react";
import { ChatMode, InterruptPolicy } from "@/lib/types";

interface Props {
  onSend: (content: string, mode: ChatMode, policy: InterruptPolicy) => void;
  disabled: boolean;
  streaming: boolean;
  onStop: () => void;
}

export default function ChatInput({ onSend, disabled, streaming, onStop }: Props) {
  const [text, setText] = useState("");
  const [mode, setMode] = useState<ChatMode>("generate");
  const [policy, setPolicy] = useState<InterruptPolicy>("always");
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  const handleSubmit = () => {
    const trimmed = text.trim();
    if (!trimmed || disabled) return;
    onSend(trimmed, mode, policy);
    setText("");
    if (textareaRef.current) {
      textareaRef.current.style.height = "auto";
    }
  };

  const modeBtnCls = (m: ChatMode) =>
    `px-2.5 py-1 rounded-md text-xs font-medium transition-colors ${
      mode === m
        ? "bg-accent/15 text-accent"
        : "text-muted hover:text-foreground"
    }`;

  const policyOptions: { value: InterruptPolicy; label: string }[] = [
    { value: "never", label: "无需审批" },
    { value: "final", label: "仅最终结果" },
    { value: "always", label: "每次都审批" },
  ];

  return (
    <div className="border-t border-border bg-card p-4">
      <div className="flex gap-1 mb-2 items-center">
        <button className={modeBtnCls("generate")} onClick={() => setMode("generate")}>
          生成查询
        </button>
        <button className={modeBtnCls("explain")} onClick={() => setMode("explain")}>
          解释 SQL
        </button>
        <button className={modeBtnCls("optimize")} onClick={() => setMode("optimize")}>
          优化 SQL
        </button>
        <span className="text-muted text-xs ml-2">审批策略：</span>
        <select
          value={policy}
          onChange={(e) => setPolicy(e.target.value as InterruptPolicy)}
          className="px-2 py-1 rounded-md text-xs bg-background border border-border text-foreground focus:outline-none focus:border-accent"
        >
          {policyOptions.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      </div>

      <div className="flex gap-2 items-end">
        <textarea
          ref={textareaRef}
          value={text}
          onChange={(e) => {
            setText(e.target.value);
            e.target.style.height = "auto";
            e.target.style.height = Math.min(e.target.scrollHeight, 160) + "px";
          }}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              handleSubmit();
            }
          }}
          placeholder={
            mode === "generate"
              ? "请输入关于数据的问题..."
              : mode === "explain"
              ? "请粘贴需要解释的 SQL..."
              : "请粘贴需要优化的 SQL..."
          }
          disabled={disabled && !streaming}
          rows={1}
          className="flex-1 resize-none px-3 py-2 rounded-lg bg-background border border-border text-sm placeholder:text-zinc-600 focus:outline-none focus:border-accent disabled:opacity-50"
        />

        {streaming ? (
          <button
            onClick={onStop}
            className="shrink-0 px-4 py-2 rounded-lg bg-red-500/20 text-red-400 text-sm font-medium hover:bg-red-500/30 transition-colors"
          >
            停止
          </button>
        ) : (
          <button
            onClick={handleSubmit}
            disabled={disabled || !text.trim()}
            className="shrink-0 px-4 py-2 rounded-lg bg-accent text-white text-sm font-medium hover:bg-accent/90 disabled:opacity-30 transition-colors"
          >
            发送
          </button>
        )}
      </div>
    </div>
  );
}
