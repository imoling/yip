// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 数据层：/api/state 一次拿齐对话、事、待确认、产物；SSE 有动静就防抖 120 ms 重拉。
// 交互状态（菜单、浮层、确认）留在各自组件里，重拉只换数据。
import { useCallback, useEffect, useState } from "react";
import { api, streamUrl } from "./api";
import { emit } from "./bus";
import type { AppState, Settings, Worker } from "./types";

const EMPTY: AppState = { jobs: [], messages: [], decisions: [], approvals: [], artifacts: [], workspace: "", connectors: 0 };

export interface ChatStream {
  text: string;
  status: string;
  done?: boolean;
}

// 队员正在想的话：边出边显示，不进 state、不触发重拉，按 taskId 精准通知，说完就清掉
const liveText = new Map<string, string>();
const liveSubs = new Map<string, Set<() => void>>();

function notifyTaskStream(taskId: string) {
  const subs = liveSubs.get(taskId);
  if (subs) subs.forEach((f) => f());
}

export function useTaskStream(taskId: string): string {
  const [, bump] = useState(0);
  useEffect(() => {
    if (!taskId) return;
    const f = () => bump((n) => n + 1);
    let set = liveSubs.get(taskId);
    if (!set) {
      set = new Set();
      liveSubs.set(taskId, set);
    }
    set.add(f);
    return () => {
      set?.delete(f);
      if (set && set.size === 0) liveSubs.delete(taskId);
    };
  }, [taskId]);
  return liveText.get(taskId) || "";
}

export function useData(ready: boolean, onBrowser?: () => void) {
  const [state, setState] = useState<AppState>(EMPTY);
  const [workers, setWorkers] = useState<Worker[]>([]);
  const [settings, setSettings] = useState<Settings | null>(null);
  const [stream, setStream] = useState<ChatStream>({ text: "", status: "" });
  const [fsTick, setFsTick] = useState(0);      // 有东西变了（任务、事件、文件）：刷对话状态
  const [fileTick, setFileTick] = useState(0);  // 只在文件真变了时跳：刷文件树、预览
  const [changedPath, setChangedPath] = useState(""); // 最近一次文件变动对应的项目目录，空表示全局刷新
  const [offline, setOffline] = useState(false);      // SSE 断连状态，用于界面轻提示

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
        if (prev && prev.yip.approval !== se.yip.approval) emit("yip:settings");
        return se;
      });
    }
    setStream((prev) => (prev.done ? { text: "", status: "" } : prev));
  }, []);

  useEffect(() => {
    if (!ready) return;
    reload().catch(() => {});
    let timer: number | undefined;
    let projTimer: number | undefined;
    let wantFull = false;
    let lastFull = Date.now();
    let disconnected = false;
    const es = new EventSource(streamUrl());
    es.onerror = () => {
      disconnected = true;
      setOffline(true);
    };
    es.onopen = () => {
      setOffline(false);
      if (!disconnected) return;
      disconnected = false;
      lastFull = Date.now();
      reload(true).catch(() => {});
      setChangedPath("");
      setFsTick((n) => n + 1);
      setFileTick((n) => n + 1);
    };
    es.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg?.type === "activity") {
          emit("yip:activity", msg.data || {});
          return;
        }
        if (msg?.type === "heard_state") {  // 不 return：落到下面防抖重拉，左侧导航的录音红点跟着变
          const on = Boolean(msg.data?.active);
          emit("yip:activity", on ? { kind: "listen", text: "正在听会…" } : { kind: "" });
          emit("yip:heard", msg);
        }
        if (typeof msg?.type === "string" && msg.type.startsWith("heard_") && msg.type !== "heard_state") {
          emit("yip:heard", msg);
          return;
        }
        if (msg?.type === "quota") {  // 外部队员额度变了：队员页重读，驻场输入框跟着队员列表刷新
          emit("yip:quota", msg.data || {});
          wantFull = true;
        }
        if (msg?.type === "services") {  // 项目服务起停、清单改了：左栏「服务」重读
          emit("yip:services", msg.data || {});
          return;
        }
        if (msg?.type === "pipeline") {  // 出片流程：步骤、渲染进度变了
          emit("yip:pipeline", msg.data || {});
          return;
        }
        if (msg?.type === "fs_changed" || msg?.type === "project_updated") {
          setChangedPath(String(msg.data?.path || ""));
          setFsTick((n) => n + 1);
          setFileTick((n) => n + 1);
          return;
        }
        if (msg?.type === "task_stream") {
          const d = msg.data || {};
          const tid = String(d.task_id || "");
          if (tid) {
            if (d.done) liveText.delete(tid);
            else liveText.set(tid, String(d.text || ""));
            notifyTaskStream(tid);
          }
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
            return; // 项目内对话消息只刷工作台，避免重复重拉全局 /api/state
          }
        }
        if (msg?.type === "task" && msg.data?.project_path) {
          setFsTick((n) => n + 1);
          // 项目进度刷工作台；全局 /api/state 最多 1.5 秒拉一次，左侧导航「项目」的在干活数跟得上又不刷屏
          if (projTimer === undefined) {
            projTimer = window.setTimeout(() => { projTimer = undefined; reload(false).catch(() => {}); }, 1500);
          }
          return;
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
      window.clearTimeout(projTimer);
    };
  }, [ready, reload, onBrowser]);

  return { state, workers, settings, stream, fsTick, fileTick, changedPath, offline, reload };
}

export type Data = ReturnType<typeof useData>;
