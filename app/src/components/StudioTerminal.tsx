// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 基于 xterm.js + FitAddon 的同色系暖暗灰真终端：完整支持 ANSI 配色、光标控制、自适应列宽与一键把输出发给小队。
import { useEffect, useRef, useState } from "react";
import { Terminal } from "@xterm/xterm";
import { FitAddon } from "@xterm/addon-fit";
import "@xterm/xterm/css/xterm.css";
import { wsUrl } from "../api";
import { Icon } from "./Icon";

interface Props {
  projectPath: string;
  subDir?: string;
  onRefOutput: (snippet: string) => void;
  onClose: () => void;
}

const home = (p: string) => p.replace(/^\/Users\/[^/]+/, "~");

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

export function StudioTerminal({ projectPath, subDir = "", onRefOutput, onClose }: Props) {
  const [status, setStatus] = useState<"connecting" | "open" | "closed">("connecting");
  const [hasOut, setHasOut] = useState(false);
  const [seq, setSeq] = useState(0);
  const hostRef = useRef<HTMLDivElement>(null);
  const termRef = useRef<Terminal | null>(null);
  const wsRef = useRef<WebSocket | null>(null);

  useEffect(() => {
    const host = hostRef.current;
    if (!host) return;
    setStatus("connecting");
    setHasOut(false);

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
    try { fit.fit(); } catch { /* ignore */ }
    termRef.current = term;

    // ⌘K 清屏；⌘C 有选区时复制而不拦截无选区行为
    term.attachCustomKeyEventHandler((ev) => {
      if (ev.type === "keydown" && (ev.metaKey || ev.ctrlKey) && ev.key.toLowerCase() === "k") {
        ev.preventDefault();
        term.clear();
        return false;
      }
      if (ev.type === "keydown" && ev.metaKey && ev.key.toLowerCase() === "c" && term.hasSelection()) {
        navigator.clipboard?.writeText(term.getSelection()).catch(() => {});
        return false;
      }
      return true;
    });

    const cols = Math.max(20, term.cols || 100);
    const rows = Math.max(5, term.rows || 24);
    const qs = new URLSearchParams({
      path: projectPath,
      cols: String(cols),
      rows: String(rows),
    });
    if (subDir) qs.set("sub", subDir);

    const ws = new WebSocket(wsUrl(`/api/projects/terminal?${qs.toString()}`));
    wsRef.current = ws;

    const sendResize = () => {
      if (ws.readyState !== WebSocket.OPEN) return;
      ws.send(JSON.stringify({ type: "resize", cols: term.cols, rows: term.rows }));
    };

    const dataSub = term.onData((data) => {
      if (ws.readyState === WebSocket.OPEN) {
        ws.send(JSON.stringify({ type: "input", data }));
      }
    });

    ws.onopen = () => {
      setStatus("open");
      try { fit.fit(); } catch { /* ignore */ }
      sendResize();
      term.focus();
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg?.type === "output" && typeof msg.data === "string") {
          term.write(msg.data);
          setHasOut(true);
        }
      } catch { /* ignore */ }
    };
    ws.onclose = () => setStatus("closed");
    ws.onerror = () => setStatus("closed");

    let timer: number | null = null;
    const ro = new ResizeObserver(() => {
      if (timer) window.clearTimeout(timer);
      timer = window.setTimeout(() => {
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
      term.dispose();
      if (termRef.current === term) termRef.current = null;
    };
  }, [projectPath, subDir, seq]);

  function sendTailToTeam() {
    const term = termRef.current;
    if (!term) return;
    const buf = term.buffer.active;
    const lines: string[] = [];
    const total = buf.length;
    for (let i = Math.max(0, total - 40); i < total; i++) {
      const line = buf.getLine(i);
      if (line) lines.push(line.translateToString(true));
    }
    const text = lines.join("\n").trim();
    if (!text) return;
    onRefOutput(`终端最近输出如下，帮我排查或接着处理：\n\`\`\`\n${text.slice(-1500)}\n\`\`\``);
  }

  function clearScreen() {
    const term = termRef.current;
    if (!term) return;
    term.clear();
    term.focus();
  }

  const label = subDir ? `${home(projectPath)}/${subDir}` : home(projectPath);

  return (
    <div className="st-term" onClick={() => termRef.current?.focus()}>
      <div className="st-term-h">
        <Icon name="terminal" size={13} />
        <span title={label}>终端 · {label}</span>
        <span className="st-term-st">{status === "open" ? "" : status === "connecting" ? "正在连接…" : "已断开"}</span>
        <span className="sp" />
        <button className="st-term-act accent" disabled={!hasOut} onClick={(e) => { e.stopPropagation(); sendTailToTeam(); }}>
          把报错发给小队 ↗
        </button>
        <span className="st-term-dot">·</span>
        <button className="st-term-act" onClick={(e) => { e.stopPropagation(); clearScreen(); }}>清屏</button>
        {status === "closed" && (
          <button className="st-term-act" onClick={(e) => { e.stopPropagation(); setSeq((n) => n + 1); }}>重连</button>
        )}
        <button className="st-term-act" title="收起终端" onClick={(e) => { e.stopPropagation(); onClose(); }}>×</button>
      </div>
      <div ref={hostRef} className="st-term-xterm" />
    </div>
  );
}
