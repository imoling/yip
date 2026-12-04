// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 数据层：/api/state 一次拿齐对话、事、待确认、产物；SSE 有动静就防抖 120 ms 重拉。
// 交互状态（菜单、浮层、确认）留在各自组件里，重拉只换数据。
import { useCallback, useEffect, useState } from "react";
import { api, streamUrl } from "./api";
import type { AppState, Settings, Worker } from "./types";

const EMPTY: AppState = { jobs: [], messages: [], decisions: [], approvals: [], artifacts: [], workspace: "", connectors: 0 };

export interface ChatStream {
  text: string;
  status: string;
  done?: boolean;
}

// 队员正在想的话：边出边显示，不进 state、不触发重拉，说完就清掉
const liveText = new Map<string, string>();
const liveSubs = new Set<() => void>();

export function useTaskStream(taskId: string): string {
  const [, bump] = useState(0);
  useEffect(() => {
    const f = () => bump((n) => n + 1);
    liveSubs.add(f);
    return () => { liveSubs.delete(f); };
  }, []);
  return liveText.get(taskId) || "";
}

export function useData(ready: boolean, onBrowser?: () => void) {
  const [state, setState] = useState<AppState>(EMPTY);
  const [workers, setWorkers] = useState<Worker[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [stream, setStream] = useState<ChatStream>({ text: "", status: "" });
  const [fsTick, setFsTick] = useState(0);      // 有东西变了（任务、事件、文件）：刷对话状态
  const [fileTick, setFileTick] = useState(0);  // 只在文件真变了时跳：刷文件树、预览

  // full：连队员和设置一起拉（启动、手动刷新、设置或队员变了）；平时只拉 state
  const reload = useCallback(async (full = true) => {
    const [st, ws, se] = await Promise.all([
      api<AppState>("/api/state"),
      full ? api<Worker[]>("/api/workers") : Promise.resolve(null),
      full ? api<Settings>("/api/settings") : Promise.resolve(null),
    ]);
    setState(st);
    if (ws) setWorkers(ws);
    if (se) {
      setSettings((prev) => {  // Yip 在对话里改了模式：输入框跟着变
        if (prev && prev.yip.approval !== se.yip.approval) window.dispatchEvent(new Event("yip:settings"));
        return se;
      });
    }
    setStream((prev) => (prev.done ? { text: "", status: "" } : prev));
  }, []);

  useEffect(() => {
    if (!ready) return;
    reload().catch(() => {});
    let timer: number | undefined;
    let wantFull = false;
    let lastFull = Date.now();
    const es = new EventSource(streamUrl());
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg?.type === "activity") {
          window.dispatchEvent(new CustomEvent("yip:activity", { detail: msg.data || {} }));
          return;
        }
        if (msg?.type === "heard_state") {
          const on = Boolean(msg.data?.active);
          window.dispatchEvent(new CustomEvent("yip:activity", {
            detail: on ? { kind: "listen", text: "正在听会…" } : { kind: "" },
          }));
          window.dispatchEvent(new CustomEvent("yip:heard", { detail: msg }));
          return;
        }
        if (typeof msg?.type === "string" && msg.type.startsWith("heard_")) {
          window.dispatchEvent(new CustomEvent("yip:heard", { detail: msg }));
          return;
        }
        if (msg?.type === "fs_changed" || msg?.type === "project_updated") {
          setFsTick((n) => n + 1);
          setFileTick((n) => n + 1);
          return;
        }
        if (msg?.type === "task_stream") {
          const d = msg.data || {};
          if (d.done) liveText.delete(d.task_id);
          else liveText.set(d.task_id, String(d.text || ""));
          liveSubs.forEach((f) => f());
          return;
        }
        if (msg?.type === "chat_stream") {
          const d = msg.data || {};
          if (d.done) {
            // 保留已吐出的文本顶住画面，等正式 message 落位后再同一帧替换，避免闪烁
            setStream((prev) => (prev.text ? { text: prev.text, status: "", done: true } : { text: "", status: "" }));
          } else {
            setStream((prev) => ({
              text: d.reset ? "" : (prev.done ? "" : prev.text) + (typeof d.delta === "string" ? d.delta : ""),
              status: typeof d.status === "string" ? d.status : (d.delta ? "" : prev.status),
              done: false,
            }));
          }
          return;  // 流式增量不触发全量 /api/state 重拉
        }
        if (msg?.type === "message" && msg.data?.id) {
          const row = msg.data;
          if (!row.project_path) {
            setState((prev) => (
              prev.messages.some((m) => m.id === row.id)
                ? prev
                : { ...prev, messages: [...prev.messages, row] }
            ));
            if (row.role === "assistant") {
              setStream({ text: "", status: "" });
            }
          } else {
            setFsTick((n) => n + 1);
          }
        }
        if (msg?.type === "task" || msg?.type === "event" || msg?.type === "decision" || msg?.type === "approval" || msg?.type === "artifact") {
          setFsTick((n) => n + 1);
        }
        if (onBrowser && msg?.type === "browser") onBrowser();
        if (msg?.type === "settings" || msg?.type === "memory") wantFull = true;
      } catch { /* ignore */ }
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        const full = wantFull || Date.now() - lastFull > 30000;  // 队员状态之类的兜底：最多 30 秒全量一次
        wantFull = false;
        if (full) lastFull = Date.now();
        reload(full).catch(() => {});
      }, 120);
    };
    return () => {
      es.close();
      window.clearTimeout(timer);
    };
  }, [ready, reload, onBrowser]);

  return { state, workers, settings, stream, fsTick, fileTick, reload };
}

export type Data = ReturnType<typeof useData>;
