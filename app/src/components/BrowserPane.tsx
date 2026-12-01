// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 右侧实时浏览器工作区：CDP Screencast 实时画面 + 鼠键双向操控 + 队员动作可视化叠加与一键停下。
import { useEffect, useRef, useState } from "react";
import { api, wsUrl } from "../api";
import { Icon } from "./Icon";

interface TabItem {
  key: string;
  url: string;
  title: string;
  active: boolean;
  is_ai: boolean;
}

interface ActionState {
  busy: boolean;
  label: string;
  box?: { x: number; y: number; w: number; h: number } | null;
  task_id?: string | null;
}

interface BrowserState {
  open: boolean;
  url: string;
  title: string;
  headed: boolean;
  who: string;
  viewport: { w: number; h: number };
  tabs: TabItem[];
  action: ActionState | null;
}

const SPECIAL_KEYS = new Set([
  "Enter", "Backspace", "Delete", "Tab", "Escape",
  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
  "Home", "End", "PageUp", "PageDown",
]);

export function BrowserPane({ jumpUrl, onClearJump, onClose, onError }: {
  jumpUrl?: string | null; onClearJump?: () => void; onClose: () => void; onError: (m: string) => void;
}) {
  const [st, setSt] = useState<BrowserState>({
    open: false, url: "", title: "", headed: false, who: "",
    viewport: { w: 1280, h: 800 }, tabs: [], action: null,
  });
  const [addr, setAddr] = useState("");
  const [editing, setEditing] = useState(false);
  const [connected, setConnected] = useState(false);
  const [hasFrame, setHasFrame] = useState(false);
  const [loading, setLoading] = useState(false);
  const [forceBuiltIn, setForceBuiltIn] = useState(false);

  useEffect(() => {
    if (jumpUrl) {
      setForceBuiltIn(false);
      setAddr(jumpUrl);
    }
  }, [jumpUrl]);

  const wsRef = useRef<WebSocket | null>(null);
  const stageRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const imeRef = useRef<HTMLInputElement>(null);
  const composingRef = useRef(false);
  const vpRef = useRef({ w: 1280, h: 800 });
  const editingRef = useRef(false);
  editingRef.current = editing;
  const hadTabsRef = useRef(false);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  function send(msg: Record<string, unknown>) {
    const ws = wsRef.current;
    if (ws && ws.readyState === WebSocket.OPEN) {
      ws.send(JSON.stringify(msg));
    }
  }

  useEffect(() => {
    let alive = true;
    let retryTimer: number | undefined;

    function connect() {
      if (!alive) return;
      const ws = new WebSocket(wsUrl("/api/browser/ws"));
      wsRef.current = ws;
      ws.onopen = () => {
        if (!alive) return;
        setConnected(true);
        const el = stageRef.current;
        if (el && el.clientWidth > 100 && el.clientHeight > 100) {
          ws.send(JSON.stringify({ type: "resize", w: Math.round(el.clientWidth), h: Math.round(el.clientHeight) }));
        }
      };
      ws.onmessage = (ev) => {
        if (!alive) return;
        let m: any;
        try { m = JSON.parse(ev.data); } catch { return; }
        if (m.type === "frame" && m.data) {
          const w = m.w || vpRef.current.w;
          const h = m.h || vpRef.current.h;
          vpRef.current = { w, h };
          const img = new Image();
          img.onload = () => {
            const c = canvasRef.current;
            if (!c) return;
            if (c.width !== img.naturalWidth || c.height !== img.naturalHeight) {
              c.width = img.naturalWidth;
              c.height = img.naturalHeight;
            }
            const ctx = c.getContext("2d");
            if (ctx) ctx.drawImage(img, 0, 0);
            setHasFrame(true);
            setLoading(false);
          };
          img.src = `data:image/jpeg;base64,${m.data}`;
        } else if (m.type === "state" && m.data) {
          const d = m.data as BrowserState;
          const had = hadTabsRef.current;
          hadTabsRef.current = (d.tabs?.length || 0) > 0;
          if (had && !hadTabsRef.current) {  // 网页都关了：右栏跟着收起，不留一张空白页
            setSt(d);
            setHasFrame(false);
            onCloseRef.current();
            return;
          }
          setSt(d);
          if (d.viewport) vpRef.current = d.viewport;
          if (!editingRef.current) setAddr(d.url || "");
          if (!d.open) setHasFrame(false);
        } else if (m.type === "action") {
          setSt((prev) => ({ ...prev, action: m.data || null }));
        } else if (m.type === "error" && m.message) {
          setLoading(false);
          onError(m.message);
        }
      };
      ws.onclose = () => {
        if (!alive) return;
        setConnected(false);
        retryTimer = window.setTimeout(connect, 1500);
      };
    }

    connect();
    return () => {
      alive = false;
      window.clearTimeout(retryTimer);
      wsRef.current?.close();
    };
  }, [onError]);

  // 跟随容器宽度同步浏览器视口，避免缩放发糊或裁切
  useEffect(() => {
    const el = stageRef.current;
    if (!el) return;
    let timer: number | undefined;
    const ro = new ResizeObserver(() => {
      window.clearTimeout(timer);
      timer = window.setTimeout(() => {
        if (el.clientWidth > 200 && el.clientHeight > 200) {
          send({ type: "resize", w: Math.round(el.clientWidth), h: Math.round(el.clientHeight) });
        }
      }, 260);
    });
    ro.observe(el);
    return () => {
      ro.disconnect();
      window.clearTimeout(timer);
    };
  }, []);

  function coords(e: React.MouseEvent<HTMLCanvasElement>): [number, number] | null {
    const c = canvasRef.current;
    if (!c) return null;
    const r = c.getBoundingClientRect();
    if (!r.width || !r.height) return null;
    const x = ((e.clientX - r.left) / r.width) * vpRef.current.w;
    const y = ((e.clientY - r.top) / r.height) * vpRef.current.h;
    return [Math.round(x), Math.round(y)];
  }

  function btnName(b: number): string {
    return b === 2 ? "right" : b === 1 ? "middle" : "left";
  }

  function openUrl(raw: string) {
    const u = raw.trim();
    if (!u) return;
    onClearJump?.();
    setForceBuiltIn(false);
    setLoading(true);
    setEditing(false);
    send({ type: "navigate", url: u });
  }

  async function openExternal(overrideUrl?: string) {
    const raw = (overrideUrl || jumpUrl || addr || st.url || "").trim();
    const fallback = (window as unknown as { __yipLastUrl?: string }).__yipLastUrl || "";
    // 若当前页已被重定向到风控/频控拦截页，优先用主人刚才点的原始链接在系统浏览器打开
    let target = /frequent|reason=403|passport|login|punish|baxia|waf/i.test(raw) && fallback ? fallback : raw;
    if (!target || target === "about:blank") return;
    if (!/^https?:\/\//i.test(target)) target = `https://${target}`;
    try {
      await api("/api/browser/open_external", { body: { url: target } });
    } catch {
      const w = window.open(target, "_blank", "noopener,noreferrer");
      if (!w) onError("没打开系统浏览器，请重启下后端后再试");
    }
  }

  async function toggleHeaded() {
    try {
      const next = !st.headed;
      const d = await api<BrowserState>("/api/browser/show", { body: { show: next } });
      setSt(d);
    } catch (e) {
      onError(`切换失败：${(e as Error).message}`);
    }
  }

  function handleKeyDown(e: React.KeyboardEvent) {
    if (composingRef.current) return;
    const meta = e.metaKey || e.ctrlKey;
    if (meta && ["a", "c", "v", "x", "z"].includes(e.key.toLowerCase())) {
      e.preventDefault();
      send({ type: "key", key: `${e.metaKey ? "Meta" : "Control"}+${e.key.toLowerCase()}` });
      return;
    }
    if (SPECIAL_KEYS.has(e.key)) {
      e.preventDefault();
      send({ type: "key", key: e.key });
    }
  }

  const curUrl = (st.url || addr || "").trim();
  const isBlocked = !forceBuiltIn && /(?:pc-frequent|frequent-pro|reason=403|punish|baxia|sec\.taobao|\/waf\/|captcha|anti-?bot|riskcontrol)/i.test(curUrl);
  const jumpTarget = jumpUrl || (isBlocked ? ((window as unknown as { __yipLastUrl?: string }).__yipLastUrl || curUrl) : "");
  const showJumpPage = Boolean(jumpTarget) && !forceBuiltIn;
  const action = st.action;
  const box = action?.box;
  const boxStyle = box && vpRef.current.w > 0 && vpRef.current.h > 0 ? {
    left: `${(box.x / vpRef.current.w) * 100}%`,
    top: `${(box.y / vpRef.current.h) * 100}%`,
    width: `${(box.w / vpRef.current.w) * 100}%`,
    height: `${(box.h / vpRef.current.h) * 100}%`,
  } : undefined;

  return (
    <aside className="rail bpane">
      <div className="btabs">
        <div className="btab-list">
          {st.tabs.map((t) => (
            <div key={t.key} className={`btab ${t.active ? "on" : ""}`} onClick={() => send({ type: "switch_tab", key: t.key })} title={t.url || t.title}>
              {t.is_ai && <i className="bdot" />}
              <span>{t.title || "新标签页"}</span>
              <button className="bclose" onClick={(e) => { e.stopPropagation(); send({ type: "close_tab", key: t.key }); }} aria-label="关闭标签页">
                <Icon name="x" size={11} />
              </button>
            </div>
          ))}
          <button className="icon-btn bnew" onClick={() => send({ type: "new_tab" })} title="新建标签页">
            <Icon name="plus" size={14} />
          </button>
        </div>
        <button className="icon-btn" onClick={onClose} title="收起浏览器">
          <Icon name="x" size={15} />
        </button>
      </div>

      <form className="bbar" onSubmit={(e) => { e.preventDefault(); openUrl(addr); }}>
        <button type="button" className="icon-btn" disabled={!st.open} onClick={() => send({ type: "back" })} title="后退">
          <Icon name="back" size={15} />
        </button>
        <button type="button" className="icon-btn" disabled={!st.open} onClick={() => send({ type: "forward" })} title="前进">
          <Icon name="right" size={15} />
        </button>
        <button type="button" className="icon-btn" disabled={!st.open} onClick={() => { setLoading(true); send({ type: "reload" }); }} title="刷新">
          <Icon name="restart" size={14} />
        </button>
        <input
          className="burl"
          value={addr}
          placeholder="输入或粘贴网页地址，回车打开"
          onFocus={(e) => { setEditing(true); e.currentTarget.select(); }}
          onBlur={() => setEditing(false)}
          onChange={(e) => setAddr(e.target.value)}
        />
        <button
          type="button"
          className="icon-btn"
          disabled={!(jumpTarget || addr || st.url)}
          onClick={() => openExternal()}
          title="用系统默认浏览器打开"
        >
          <Icon name="globe" size={14} />
        </button>
        <button
          type="button"
          className={`icon-btn ${st.headed ? "on" : ""}`}
          onClick={toggleHeaded}
          title={st.headed ? "收回后台" : "弹出内置 Chrome 窗口"}
        >
          <Icon name="external" size={14} />
        </button>
      </form>

      <div className="bstage" ref={stageRef}>
        {showJumpPage ? (
          <div className="bempty" style={{ textAlign: "center" }}>
            <Icon name="globe" size={30} />
            <div style={{ color: "var(--ink)", fontWeight: 600, fontSize: 15 }}>
              目标站点限制内置预览
            </div>
            <div className="sel" style={{ fontSize: 12, wordBreak: "break-all", opacity: 0.78, maxWidth: "100%" }}>
              {jumpTarget}
            </div>
            <button type="button" className="btn p" onClick={() => openExternal(jumpTarget)}>
              在系统浏览器中打开
            </button>
            <button
              type="button"
              className="lk"
              style={{ fontSize: 12 }}
              onClick={() => {
                setForceBuiltIn(true);
                if (jumpUrl) {
                  const u = jumpUrl;
                  onClearJump?.();
                  setLoading(true);
                  send({ type: "navigate", url: u });
                }
              }}
            >
              仍要在内置浏览器查看
            </button>
          </div>
        ) : st.open ? (
          <>
            <canvas
              ref={canvasRef}
              className="bcanvas"
              onContextMenu={(e) => e.preventDefault()}
              onMouseDown={(e) => {
                imeRef.current?.focus();
                const pt = coords(e);
                if (pt) send({ type: "mouse", kind: "down", x: pt[0], y: pt[1], button: btnName(e.button) });
              }}
              onMouseUp={(e) => {
                const pt = coords(e);
                if (pt) send({ type: "mouse", kind: "up", x: pt[0], y: pt[1], button: btnName(e.button) });
              }}
              onDoubleClick={(e) => {
                const pt = coords(e);
                if (pt) send({ type: "mouse", kind: "dblclick", x: pt[0], y: pt[1], button: btnName(e.button) });
              }}
              onWheel={(e) => {
                const pt = coords(e);
                if (pt) send({ type: "mouse", kind: "wheel", x: pt[0], y: pt[1], dx: Math.round(e.deltaX), dy: Math.round(e.deltaY) });
              }}
            />
            <input
              ref={imeRef}
              className="bime"
              aria-label="网页输入"
              onKeyDown={handleKeyDown}
              onCompositionStart={() => { composingRef.current = true; }}
              onCompositionEnd={(e) => {
                composingRef.current = false;
                const val = e.currentTarget.value;
                e.currentTarget.value = "";
                if (val) send({ type: "text", text: val });
              }}
              onInput={(e) => {
                if (composingRef.current) return;
                const val = e.currentTarget.value;
                e.currentTarget.value = "";
                if (val) send({ type: "text", text: val });
              }}
            />
            {(!hasFrame || loading) && (
              <div className="bmask">{connected ? "正在打开…" : "正在连接…"}</div>
            )}
            {boxStyle && <div className="bhl" style={boxStyle} />}
            {action?.label && (
              <div className="bcap">
                <i className="bdot" />
                <span>{action.label}</span>
              </div>
            )}
            {action?.busy && (
              <button className="bstop" onClick={() => send({ type: "stop" })}>
                <i />停下
              </button>
            )}
          </>
        ) : (
          <div className="bempty">
            <Icon name="globe" size={28} />
            <form onSubmit={(e) => { e.preventDefault(); openUrl(addr); }}>
              <input
                className="input"
                value={addr}
                placeholder="粘贴网址回车打开，或直接让 Yip 去查网页"
                onChange={(e) => setAddr(e.target.value)}
              />
            </form>
          </div>
        )}
      </div>
    </aside>
  );
}
