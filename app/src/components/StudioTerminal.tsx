// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 同色系暖暗灰真终端：去掉多余的第二层输入框，聚焦面板直接在光标处键入，支持粘贴、上下方向键与一键把输出发给小队。
import { useEffect, useRef, useState } from "react";
import { wsUrl } from "../api";
import { Icon } from "./Icon";

interface Props {
  projectPath: string;
  onRefOutput: (snippet: string) => void;
  onClose: () => void;
}

const ANSI_RE = /\x1b(?:\][^\x07\x1b]*(?:\x07|\x1b\\)|\[[0-9;?]*[ -/]*[@-~]|[@-Z\\-_])/g;

function cleanChunk(raw: string): string {
  return raw.replace(ANSI_RE, "").replace(/\r\n/g, "\n").replace(/\r/g, "\n");
}

const KEY_MAP: Record<string, string> = {
  Enter: "\r",
  Backspace: "\x7f",
  Tab: "\t",
  Escape: "\x1b",
  ArrowUp: "\x1b[A",
  ArrowDown: "\x1b[B",
  ArrowRight: "\x1b[C",
  ArrowLeft: "\x1b[D",
};

const home = (p: string) => p.replace(/^\/Users\/[^/]+/, "~");

export function StudioTerminal({ projectPath, onRefOutput, onClose }: Props) {
  const [log, setLog] = useState("");
  const [status, setStatus] = useState<"connecting" | "open" | "closed">("connecting");
  const [focused, setFocused] = useState(false);
  const [seq, setSeq] = useState(0);
  const wsRef = useRef<WebSocket | null>(null);
  const outRef = useRef<HTMLDivElement>(null);
  const sinkRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    setLog("");
    setStatus("connecting");
    const ws = new WebSocket(wsUrl(`/api/projects/terminal?path=${encodeURIComponent(projectPath)}`));
    wsRef.current = ws;
    ws.onopen = () => {
      setStatus("open");
      ws.send(JSON.stringify({ type: "resize", cols: 110, rows: 22 }));
      sinkRef.current?.focus(); // 切到终端就能直接打字，不会打进对话框
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg?.type === "output" && typeof msg.data === "string") {
          let nextChunk = cleanChunk(msg.data);
          // 处理退格回显 (\b)
          setLog((prev) => {
            let acc = prev;
            for (const ch of nextChunk) {
              if (ch === "\b") acc = acc.slice(0, -1);
              else acc += ch;
            }
            return acc.length > 60000 ? acc.slice(-50000) : acc;
          });
        }
      } catch { /* ignore */ }
    };
    ws.onclose = () => setStatus("closed");
    ws.onerror = () => setStatus("closed");
    return () => {
      ws.close();
      if (wsRef.current === ws) wsRef.current = null;
    };
  }, [projectPath, seq]);

  useEffect(() => {
    const el = outRef.current;
    if (el) el.scrollTop = el.scrollHeight;
  }, [log]);

  function sendRaw(data: string) {
    if (wsRef.current?.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: "input", data }));
    }
  }

  function sendTailToTeam() {
    const lines = log.trim().split("\n").slice(-25).join("\n").trim();
    if (!lines) return;
    onRefOutput(`终端最近输出如下，帮我排查或接着处理：\n\`\`\`\n${lines.slice(-1500)}\n\`\`\``);
  }

  return (
    <div className="st-term" onClick={() => sinkRef.current?.focus()}>
      <div className="st-term-h">
        <Icon name="terminal" size={13} />
        <span>终端 · {home(projectPath)}</span>
        <span className="st-term-st">{status === "open" ? "" : status === "connecting" ? "正在连接…" : "已断开"}</span>
        <span className="sp" />
        <button className="st-term-act accent" disabled={!log.trim()} onClick={(e) => { e.stopPropagation(); sendTailToTeam(); }}>
          把报错发给小队 ↗
        </button>
        <span className="st-term-dot">·</span>
        <button className="st-term-act" onClick={(e) => { e.stopPropagation(); setLog(""); }}>清屏</button>
        {status === "closed" && (
          <button className="st-term-act" onClick={(e) => { e.stopPropagation(); setSeq((n) => n + 1); }}>重连</button>
        )}
        <button className="st-term-act" title="收起终端" onClick={(e) => { e.stopPropagation(); onClose(); }}>×</button>
      </div>
      <div ref={outRef} className="st-term-body mono sel">
        <span>{log || (status === "connecting" ? "正在启动本机终端…" : "")}</span>
        {status === "open" && <i className={`st-term-cur ${focused ? "on" : ""}`} />}
        <textarea
          ref={sinkRef}
          className="st-term-sink"
          aria-label="终端输入"
          value=""
          onFocus={() => setFocused(true)}
          onBlur={() => setFocused(false)}
          onChange={(e) => {
            if (e.target.value) sendRaw(e.target.value);
          }}
          onPaste={(e) => {
            const pasted = e.clipboardData.getData("text");
            if (pasted) {
              e.preventDefault();
              sendRaw(pasted);
            }
          }}
          onKeyDown={(e) => {
            if (e.nativeEvent.isComposing || e.keyCode === 229) return;
            if (e.ctrlKey && e.key.toLowerCase() === "c") {
              e.preventDefault();
              sendRaw("\x03");
              return;
            }
            if (e.ctrlKey && e.key.toLowerCase() === "l") {
              e.preventDefault();
              setLog("");
              return;
            }
            if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "v") return;
            const mapped = KEY_MAP[e.key];
            if (mapped) {
              e.preventDefault();
              sendRaw(mapped);
            }
          }}
        />
      </div>
    </div>
  );
}
