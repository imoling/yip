// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 基于 xterm.js + FitAddon 的多页签保活终端：按 (projectPath, tab.id) 连接后端 PTY 会话池，收起仅隐藏不卸载。
import { useCallback, useEffect, useRef, useState } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import { wsUrl } from "../api";
import { Icon } from "./Icon";
import { MAX_TERM_TABS, type TermTab } from "./studio/studioUtils";

type ConnStatus = "connecting" | "open" | "closed" | "exited";

interface PaneHandle {
  clear: () => void;
  focus: () => void;
  readTail: (maxLines: number) => string;
  reconnect: () => void;
}

interface Props {
  projectPath: string;
  tabs: TermTab[];
  activeId: string;
  visible: boolean;
  onSelectTab: (id: string) => void;
  onNewTab: () => void;
  onCloseTab: (id: string) => void;
  onRefOutput: (snippet: string) => void;
  onHide: () => void;
}

const home = (p: string) => p.replace(/^\/Users\/[^/]+/, "~");

function tabLabel(tab: TermTab): string {
  if (tab.service) return tab.service;
  if (!tab.subDir) return `终端 ${tab.num}`;
  const leaf = tab.subDir.split("/").filter(Boolean).pop() || tab.subDir;
  return `${leaf} · ${tab.num}`;
}

function tabTitle(projectPath: string, tab: TermTab): string {
  return tab.subDir ? `${home(projectPath)}/${tab.subDir}` : home(projectPath);
}

const THEME = {
  background: "#222423",
  foreground: "#dfe3e0",
  cursor: "#6fcf97",
  cursorAccent: "#222423",
  selectionBackground: "rgba(111, 207, 151, 0.28)",
  black: "#2b2e2c",
  red: "#e57373",
  green: "#6fcf97",
  yellow: "#e5c07b",
  blue: "#6fa8dc",
  magenta: "#c678dd",
  cyan: "#56b6c2",
  white: "#dfe3e0",
  brightBlack: "#6d7570",
  brightRed: "#ef9a9a",
  brightGreen: "#8be0ad",
  brightYellow: "#f0d28c",
  brightBlue: "#8ec0eb",
  brightMagenta: "#d79ae8",
  brightCyan: "#7ad0db",
  brightWhite: "#ffffff",
};

interface SessionPaneProps {
  projectPath: string;
  tab: TermTab;
  isCurrent: boolean;
  isVisible: boolean;
  onStateChange: (tabId: string, status: ConnStatus, hasOut: boolean) => void;
  registerHandle: (tabId: string, handle: PaneHandle | null) => void;
}

function TermSessionPane({
  projectPath,
  tab,
  isCurrent,
  isVisible,
  onStateChange,
  registerHandle,
}: SessionPaneProps) {
  const [seq, setSeq] = useState(0);
  const hostRef = useRef<HTMLDivElement>(null);
  const termRef = useRef<Terminal | null>(null);
  const fitRef = useRef<FitAddon | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const statusRef = useRef<ConnStatus>("connecting");
  const hasOutRef = useRef(false);

  const report = useCallback((st: ConnStatus, out: boolean) => {
    statusRef.current = st;
    hasOutRef.current = out;
    onStateChange(tab.id, st, out);
  }, [onStateChange, tab.id]);

  useEffect(() => {
    const handle: PaneHandle = {
      clear: () => {
        const t = termRef.current;
        if (!t) return;
        t.clear();
        t.focus();
      },
      focus: () => {
        termRef.current?.focus();
      },
      readTail: (maxLines: number) => {
        const t = termRef.current;
        if (!t) return "";
        const buf = t.buffer.active;
        const lines: string[] = [];
        const total = buf.length;
        for (let i = Math.max(0, total - maxLines); i < total; i++) {
          const line = buf.getLine(i);
          if (line) lines.push(line.translateToString(true));
        }
        return lines.join("\n").trim();
      },
      reconnect: () => setSeq((n) => n + 1),
    };
    registerHandle(tab.id, handle);
    return () => registerHandle(tab.id, null);
  }, [registerHandle, tab.id]);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    report("connecting", false);

    const term = new Terminal({
      cursorBlink: true,
      cursorStyle: "block",
      fontFamily: 'ui-monospace, "SF Mono", Menlo, Monaco, Consolas, monospace',
      fontSize: 12.5,
      lineHeight: 1.38,
      scrollback: 3000,
      macOptionIsMeta: true,
      theme: THEME,
    });
    const fit = new FitAddon();
    term.loadAddon(fit);
    term.open(host);
    if (host.offsetWidth > 0 && host.offsetHeight > 0) {
      try { fit.fit(); } catch { /* ignore */ }
    }
    termRef.current = term;
    fitRef.current = fit;

    term.attachCustomKeyEventHandler((ev) => {
      if (ev.type !== "keydown") return true;
      if ((ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        term.clear();
        return false;
      }
      if (ev.metaKey && ev.key.toLowerCase() === "c" && term.hasSelection()) {
        navigator.clipboard?.writeText(term.getSelection()).catch(() => {});
        return false;
      }
      return true;
    });

    const cols = Math.max(20, term.cols || 100);
    const rows = Math.max(5, term.rows || 24);
    const qs = new URLSearchParams({
      path: projectPath,
      sid: tab.id,
      cols: String(cols),
      rows: String(rows),
    });
    if (tab.subDir) qs.set("sub", tab.subDir);

    const ws = new WebSocket(wsUrl(`/api/projects/terminal?${qs.toString()}`));
    wsRef.current = ws;

    const sendResize = () => {
      if (ws.readyState !== WebSocket.OPEN) return;
      if (!host.offsetWidth || !host.offsetHeight) return;
      ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
    };

    const dataSub = term.onData((data) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "input", data }));
      }
    });

    ws.onopen = () => {
      report("open", hasOutRef.current);
      if (host.offsetWidth > 0 && host.offsetHeight > 0) {
        try { fit.fit(); } catch { /* ignore */ }
        sendResize();
        term.focus();
      }
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg?.type === "output" && typeof msg.data === "string") {
          term.write(msg.data);
          if (!hasOutRef.current) report(statusRef.current, true);
          return;
        }
        if (msg?.type === "exit") {
          report("exited", hasOutRef.current);
        }
      } catch { /* ignore */ }
    };
    ws.onclose = () => {
      if (statusRef.current !== "exited") report("closed", hasOutRef.current);
    };
    ws.onerror = () => {
      if (statusRef.current !== "exited") report("closed", hasOutRef.current);
    };

    let timer: number | null = null;
    const ro = new ResizeObserver(() => {
      if (!host.offsetWidth || !host.offsetHeight) return;
      if (timer) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        if (!host.offsetWidth || !host.offsetHeight) return;
        try {
          fit.fit();
          sendResize();
        } catch { /* ignore */ }
      }, 40);
    });
    ro.observe(host);

    return () => {
      if (timer) window.clearTimeout(timer);
      ro.disconnect();
      dataSub.dispose();
      ws.close();
      if (wsRef.current === ws) wsRef.current = null;
      fitRef.current = null;
      term.dispose();
      if (termRef.current === term) termRef.current = null;
    };
  }, [projectPath, tab.id, tab.subDir, seq, report]);

  // 面板从隐藏变为展开、或切到当前页签时，重新自适应列宽并聚焦光标
  useEffect(() => {
    if (!isVisible || !isCurrent) return;
    const id = window.requestAnimationFrame(() => {
      const host = hostRef.current;
      const term = termRef.current;
      const fit = fitRef.current;
      const ws = wsRef.current;
      if (!host || !term || !fit || !host.offsetWidth || !host.offsetHeight) return;
      try {
        fit.fit();
        if (ws && ws.readyState === WebSocket.OPEN) {
          ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
        }
        term.focus();
      } catch { /* ignore */ }
    });
    return () => window.cancelAnimationFrame(id);
  }, [isVisible, isCurrent]);

  return (
    <div
      ref={hostRef}
      className="st-term-xterm"
      style={isCurrent ? undefined : { display: "none" }}
    />
  );
}

export function StudioTerminal({
  projectPath,
  tabs,
  activeId,
  visible,
  onSelectTab,
  onNewTab,
  onCloseTab,
  onRefOutput,
  onHide,
}: Props) {
  const [paneStates, setPaneStates] = useState<Record<string, { status: ConnStatus; hasOut: boolean }>>({});
  const handlesRef = useRef<Map<string, PaneHandle>>(new Map());

  const registerHandle = useCallback((tabId: string, handle: PaneHandle | null) => {
    if (handle) handlesRef.current.set(tabId, handle);
    else handlesRef.current.delete(tabId);
  }, []);

  const onStateChange = useCallback((tabId: string, status: ConnStatus, hasOut: boolean) => {
    setPaneStates((prev) => {
      const cur = prev[tabId];
      if (cur && cur.status === status && cur.hasOut === hasOut) return prev;
      return { ...prev, [tabId]: { status, hasOut } };
    });
  }, []);

  const curId = tabs.some((t) => t.id === activeId) ? activeId : (tabs[0]?.id || "");
  const curState = paneStates[curId] || { status: "connecting" as ConnStatus, hasOut: false };
  const statusText = curState.status === "open"
    ? ""
    : curState.status === "connecting"
      ? "正在连接…"
      : curState.status === "exited"
        ? "已退出"
        : "已断开";

  function sendTailToTeam() {
    const h = handlesRef.current.get(curId);
    if (!h) return;
    const text = h.readTail(40);
    if (!text) return;
    onRefOutput(`终端最近输出如下，帮我排查或接着处理：\n\`\`\`\n${text.slice(-1500)}\n\`\`\``);
  }

  function clearCurrent() {
    handlesRef.current.get(curId)?.clear();
  }

  function reconnectCurrent() {
    handlesRef.current.get(curId)?.reconnect();
  }

  const atMax = tabs.filter((t) => !t.service).length >= MAX_TERM_TABS;

  return (
    <div className="st-term" onClick={() => handlesRef.current.get(curId)?.focus()}>
      <div className="st-term-h" onClick={(e) => e.stopPropagation()}>
        <div className="st-term-tabs" role="tablist">
          {tabs.map((tab) => {
            const on = tab.id === curId;
            return (
              <div key={tab.id} className={`st-term-tab ${on ? "on" : ""}`} title={tabTitle(projectPath, tab)}>
                <button
                  className="st-term-tab-btn"
                  role="tab"
                  aria-selected={on}
                  onClick={() => onSelectTab(tab.id)}
                >
                  <Icon name="terminal" size={12} />
                  <span>{tabLabel(tab)}</span>
                </button>
                <button
                  className="st-term-tab-x"
                  title="关闭这个终端"
                  aria-label="关闭这个终端"
                  onClick={() => onCloseTab(tab.id)}
                >
                  ×
                </button>
              </div>
            );
          })}
          <button
            className="st-term-add"
            disabled={atMax}
            title={atMax ? "每个项目最多开 4 个终端" : "新建终端"}
            aria-label="新建终端"
            onClick={onNewTab}
          >
            +
          </button>
        </div>
        {statusText && <span className="st-term-st">{statusText}</span>}
        <span className="sp" />
        <button className="st-term-act accent" disabled={!curState.hasOut} onClick={sendTailToTeam}>
          把报错发给小队 ↗
        </button>
        <span className="st-term-dot">·</span>
        <button className="st-term-act" onClick={clearCurrent}>清屏</button>
        {(curState.status === "closed" || curState.status === "exited") && (
          <button className="st-term-act" onClick={reconnectCurrent}>重连</button>
        )}
        <button className="st-term-act" title="收起终端 ⌘J" aria-label="收起终端" onClick={onHide}>
          <Icon name="chev" size={13} />
        </button>
      </div>
      {tabs.map((tab) => (
        <TermSessionPane
          key={`${projectPath}:${tab.id}`}
          projectPath={projectPath}
          tab={tab}
          isCurrent={tab.id === curId}
          isVisible={visible}
          onStateChange={onStateChange}
          registerHandle={registerHandle}
        />
      ))}
    </div>
  );
}
