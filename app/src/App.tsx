// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 布局：左侧图标栏 + 主区（对话 / 记录 / 队员 / 技能 / 连接器）+ 对话页右栏（进度｜产物）。
import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { emit, on } from "./bus";
import { useData } from "./store";
import { inShell, notify } from "./tauri";
import type { Artifact } from "./types";
import { Boot } from "./components/Boot";
import { Chat } from "./components/Chat";
import type { ComposerHandle } from "./components/Composer";
import { Rail } from "./components/Rail";
import type { LegacySettingsTab } from "./components/Settings";
import { Side, type View } from "./components/Side";

// 非首屏重型视图与浮层按需懒加载，压低首屏主包体积与冷启动解析开销
const Goals = lazy(() => import("./components/Goals").then((m) => ({ default: m.Goals })));
const HeardPage = lazy(() => import("./components/HeardPane").then((m) => ({ default: m.HeardPage })));
const Records = lazy(() => import("./components/Records").then((m) => ({ default: m.Records })));
const BrowserPane = lazy(() => import("./components/BrowserPane").then((m) => ({ default: m.BrowserPane })));
const Connectors = lazy(() => import("./components/Connectors").then((m) => ({ default: m.Connectors })));
const FilePane = lazy(() => import("./components/FilePane").then((m) => ({ default: m.FilePane })));
const MemberPane = lazy(() => import("./components/MemberPane").then((m) => ({ default: m.MemberPane })));
const History = lazy(() => import("./components/History").then((m) => ({ default: m.History })));
const Members = lazy(() => import("./components/Members").then((m) => ({ default: m.Members })));
const Memory = lazy(() => import("./components/Memory").then((m) => ({ default: m.Memory })));
const SettingsPage = lazy(() => import("./components/Settings").then((m) => ({ default: m.SettingsPage })));
const Skills = lazy(() => import("./components/Skills").then((m) => ({ default: m.Skills })));
const Studio = lazy(() => import("./components/Studio").then((m) => ({ default: m.Studio })));
const Welcome = lazy(() => import("./components/Welcome").then((m) => ({ default: m.Welcome })));

export function App() {
  const [ready, setReady] = useState(false);
  const [view, setView] = useState<View>("chat");
  const [prevView, setPrevView] = useState<View>("chat");
  const [studioDir, setStudioDir] = useState<string | null>(null);
  const [railOpen, setRailOpen] = useState(() => localStorage.getItem("yip.rail") !== "0");
  const [railW, setRailW] = useState<number>(() => Number(localStorage.getItem("yip.railW")) || 336);
  const [docRightW, setDocRightW] = useState<number | null>(() => {
    const v = Number(localStorage.getItem("yip.docRightW"));
    return v >= 280 ? v : null;
  });
  const [resizing, setResizing] = useState(false);
  const [settingsTab, setSettingsTab] = useState<LegacySettingsTab>("soul");

  const openSettings = useCallback((tab: LegacySettingsTab = "soul") => {
    setSettingsTab(tab);
    setView((cur) => {
      if (cur !== "settings") setPrevView(cur);
      return "settings";
    });
  }, []);
  const [file, setFile] = useState<Artifact | null>(null);
  const [browserOpen, setBrowserOpen] = useState(false);
  const [goalPage, setGoalPage] = useState(false); // 工作台里开的是目标文件夹：侧栏亮「目标」
  const [jumpUrl, setJumpUrl] = useState<string | null>(null);
  const [member, setMember] = useState<string | null>(null);  // 右栏在看哪个队员的进展
  const onBrowserEvent = useCallback(() => {
    setFile(null);
    setMember(null);
    setJumpUrl(null);
    setBrowserOpen(true);
  }, []);
  const { state, workers, settings, stream, fsTick, fileTick, changedPath, offline, reload } = useData(ready, onBrowserEvent);
  // 第一次见面：没走过欢迎、又没配模型或没起名时弹；去设置里填密钥时先收起，关掉设置从「模型」那步接着
  const [welcome, setWelcome] = useState<null | number>(null);
  const sendRef = useRef<(t: string) => Promise<boolean>>(async () => false);  // 「交给 Yip」用，Hook 要在提前 return 之前
  const welcomeParked = useRef(false);
  useEffect(() => {
    if (!ready) return;
    api<{ show: boolean }>("/api/welcome").then((r) => { if (r.show) setWelcome(0); }).catch(() => {});
  }, [ready]);
  useEffect(() => on("yip:ask", (raw) => {  // 别处出了问题「交给 Yip」：切到对话，把情况当成主人的话发出去
    const text = String(raw || "").trim();
    if (!text) return;
    setView("chat");
    void sendRef.current(text);
  }), []);
  useEffect(() => on("yip:welcome", () => {  // 设置 · 关于里「再走一遍欢迎」
    setView("chat");
    setWelcome(0);
  }), []);
  // 图标主题：侧栏、设置页签、分组标题按它在线条和毛绒之间切（样式里按 data-icons 显示一套）
  useEffect(() => { document.documentElement.dataset.icons = settings?.yip?.icons || "simple"; }, [settings?.yip?.icons]);
  (window as unknown as { __yipAvatar?: string }).__yipAvatar = state.avatar || "";
  const [history, setHistory] = useState(false);
  const [clearedAt, setClearedAt] = useState(0);
  const [pending, setPending] = useState<{ text: string; channel: "pc" | "phone" } | null>(null);
  const [sending, setSending] = useState(false);
  const [err, setErr] = useState("");
  const composer = useRef<ComposerHandle>(null);
  const onReady = useCallback(() => setReady(true), []);
  const refresh = useCallback(() => { reload().catch(() => {}); }, [reload]);

  // 兜底：按钮里调接口失败又没人接（删连接器、删记忆这类一行写完的），别让它悄悄吞掉，在错误条上说一声
  useEffect(() => {
    const onRej = (e: PromiseRejectionEvent) => {
      const msg = e.reason instanceof Error ? e.reason.message : String(e.reason || "");
      if (!msg || msg === "连不上后台" || /aborted|AbortError/i.test(msg)) return;
      setErr(msg.length > 80 ? `${msg.slice(0, 80)}…` : msg);
    };
    window.addEventListener("unhandledrejection", onRej);
    return () => window.removeEventListener("unhandledrejection", onRej);
  }, []);

  // 关窗只是藏到菜单栏，活照常干；要我确认的事多了，窗口不在前台时发通知
  const elsewhereN = (state.elsewhere || []).reduce((n, e) => n + e.count, 0);  // 项目、目标里等你确认的
  const waitingNow = elsewhereN + state.approvals.length + state.decisions.filter((d) => d.status === "pending_confirm").length
    + state.jobs.filter((j) => j.status === "running" && j.children.length === 0 && j.note === "等你点头").length;
  const lastWaiting = useRef(0);
  useEffect(() => {
    if (waitingNow > lastWaiting.current) notify(state.name || "Yip", `有 ${waitingNow} 件事等你确认`);
    lastWaiting.current = waitingNow;
  }, [waitingNow, state.name]);

  useEffect(() => {  // 目标卡、跳转卡：去某个目录的工作台，或回主对话
    const offDir = on("yip:open-dir", (d) => { setStudioDir(d); setView("studio"); });
    const offChat = on("yip:open-chat", () => setView("chat"));
    return () => { offDir(); offChat(); };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || !(e.metaKey || e.ctrlKey)) return;
      if (e.key === ",") {
        e.preventDefault();
        openSettings(settings?.configured ? "soul" : "model");
      } else if (e.key === "1") {
        e.preventDefault();
        setView("chat");
      } else if (e.key === "2") {
        e.preventDefault();
        emit("yip:studio-home");
        setView("studio");
      } else if (e.key === "3") {
        e.preventDefault();
        setView("automations");
      } else if (e.key === "4") {
        e.preventDefault();
        setView("records");
      } else if (e.key === "5") {
        e.preventDefault();
        setView("heard");
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const hasLoginAsk = state.approvals.some((a) => a.tool === "browser_login");
  useEffect(() => {
    if (hasLoginAsk) {
      setFile(null);
      setBrowserOpen(true);
    }
  }, [hasLoginAsk]);

  useEffect(() => {
    const STRICT_HOST = /^https?:\/\/(?:item\.jd\.com|item\.m\.jd\.com|npcitem\.jd\.hk|item\.taobao\.com|detail\.tmall\.com)\//i;
    return on("yip:open-url", (raw) => {
      const url = String(raw || "").trim();
      if (!url) return;
      (window as unknown as { __yipLastUrl?: string }).__yipLastUrl = url;
      setHistory(false);
      setView("chat");
      setFile(null);
      setMember(null);
      setBrowserOpen(true);
      if (STRICT_HOST.test(url)) {
        // 已知强风控电商商品页：不白撞 403，直接呈现干净的外链跳转页
        setJumpUrl(url);
        return;
      }
      setJumpUrl(null);
      api("/api/browser/open", { body: { url } }).catch((e) => setErr(`打不开网页：${(e as Error).message}`));
    });
  }, []);

  if (!ready) return <Boot onReady={onReady} />;

  sendRef.current = (t: string) => send(t);
  async function send(text: string, attachments: number[] = [], source?: "wechat"): Promise<boolean> {
    setSending(true);
    setErr("");
    setPending({ text: text || "（附件）", channel: source === "wechat" ? "phone" : "pc" });
    try {
      const body: Record<string, unknown> = { text, attachments };
      if (source) body._source = source;
      await api("/api/say", { body });
      await reload();
      return true;
    } catch (e) {
      setErr(`发送失败：${(e as Error).message}`);
      return false;
    } finally {
      setPending(null);
      setSending(false);
    }
  }

  const waiting = elsewhereN + state.approvals.length + state.decisions.filter((d) => d.status === "pending_confirm").length;
  const busy = {
    working: (state.projects || []).filter((x) => x.run_status === "working").length,
    confirm: (state.projects || []).filter((x) => x.run_status === "confirm").length,
    listening: Boolean(state.heard_active),
  };
  const toggleRail = () => {
    localStorage.setItem("yip.rail", railOpen ? "0" : "1");
    setRailOpen(!railOpen);
  };
  const showRail = view === "chat" && railOpen;
  const showFile = view === "chat" && !!file;
  const showBrowser = view === "chat" && !file && browserOpen;
  const showWideRight = showFile || showBrowser;
  const hasRight = showWideRight || showRail;

  const startResizeRight = (e: React.MouseEvent) => {
    e.preventDefault();
    const startX = e.clientX;
    const vw = window.innerWidth;
    const isDoc = showWideRight;
    const startW = isDoc ? (docRightW ?? Math.round((vw - 84) * 0.52)) : railW;
    setResizing(true);
    document.body.style.userSelect = "none";
    document.body.style.cursor = "col-resize";
    let last = startW;
    const onMove = (ev: MouseEvent) => {
      const minW = isDoc ? 320 : 260;
      const maxW = Math.max(minW, vw - 84 - 320);
      last = Math.max(minW, Math.min(maxW, Math.round(startW + (startX - ev.clientX))));
      if (isDoc) setDocRightW(last);
      else setRailW(last);
    };
    const onUp = () => {
      setResizing(false);
      document.body.style.userSelect = "";
      document.body.style.cursor = "";
      localStorage.setItem(isDoc ? "yip.docRightW" : "yip.railW", String(last));
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  };

  const resetResizeRight = () => {
    if (showWideRight) {
      setDocRightW(null);
      localStorage.removeItem("yip.docRightW");
    } else {
      setRailW(336);
      localStorage.removeItem("yip.railW");
    }
  };

  const winCols = showWideRight
    ? `84px minmax(320px, 1fr) 4px ${docRightW ? `${docRightW}px` : "minmax(360px, 1.1fr)"}`
    : showRail
      ? `84px minmax(320px, 1fr) 4px ${railW}px`
      : "84px minmax(0, 1fr)";

  return (
    <div className={`win ${showWideRight ? "doc" : showRail ? "" : "wide"} ${resizing ? "resizing" : ""}`} style={{ gridTemplateColumns: winCols }}>
      <Side view={view === "studio" && goalPage ? "automations" : view} waiting={waiting} busy={busy} settings={settings}
        onView={(v) => {
          if (v === "studio" && view === "studio") emit("yip:studio-home");
          setView(v);
        }}
        onSettings={() => openSettings(settings?.configured ? "soul" : "model")} />
      {view === "chat" && (
        <Chat ref={composer} state={state} workers={workers} pending={pending} sending={sending}
          stream={stream}
          error={err || (offline ? "后台连接已断开，正在重连…" : "")} railOpen={railOpen} onToggleRail={toggleRail}
          browserOpen={showBrowser} onToggleBrowser={() => { setFile(null); setBrowserOpen((v) => !v); }}
          wechatOnline={Boolean(settings?.wechat?.connected)}
          onRemoteSettings={() => openSettings("remote")}
          onSend={send}
          onOpenFile={(a) => { setBrowserOpen(false); setFile(a); }}
          onConnectors={() => setView("connectors")} onMemory={() => setView("memory")} onAutomations={() => setView("automations")} onMember={(id) => { setMember(id); setFile(null); setBrowserOpen(false); if (!railOpen) toggleRail(); }}
          onHistory={() => setHistory(true)}
          clearedAt={clearedAt}
          onClear={() => {  // 点了就清，前情在后台写
            setClearedAt(Math.max(0, ...state.messages.map((m) => m.id)));
            api("/api/chat/clear", { body: {} }).then(refresh).catch((e) => { setClearedAt(0); setErr(`没清成：${(e as Error).message}`); });
          }}
          onFolder={() => openSettings("work")} onFolderChanged={refresh}
          onError={setErr} onChanged={refresh} />
      )}
      <Suspense fallback={null}>
      {view === "studio" && (
        <Studio
          workers={workers}
          defaultWorkspace={state.workspace}
          recentProjects={state.projects || []}
          connectors={state.connectors}
          fsTick={fsTick}
          fileTick={fileTick}
          changedPath={changedPath}
          initialPath={studioDir}
          onConsumeInitial={() => setStudioDir(null)}
          onConnectors={() => setView("connectors")}
          onMemory={() => setView("memory")}
          onAutomations={() => setView("automations")}
          onGoalPage={setGoalPage}
          onError={setErr}
          onChanged={refresh}
        />
      )}
      {view === "records" && <Records workers={workers} />}
      {view === "heard" && <HeardPage />}
      {view === "members" && <Members workers={workers} configured={!!settings?.configured} onChanged={refresh} />}
      {view === "memory" && <Memory />}
      {view === "automations" && <Goals inShell={inShell} />}
      {view === "skills" && <Skills workers={workers} configured={!!settings?.configured} />}
      {view === "connectors" && <Connectors onChanged={refresh} />}
      {view === "settings" && settings && (
        <SettingsPage
          settings={settings}
          initial={settingsTab}
          onSaved={refresh}
          onClose={() => {
            setView(prevView === "settings" ? "chat" : prevView);
            if (welcomeParked.current) {
              welcomeParked.current = false;
              setWelcome(1);
            }
          }}
        />
      )}
      </Suspense>
      {hasRight && (
        <div
          className="win-resizer"
          title="拖动调整宽度，双击恢复默认"
          onMouseDown={startResizeRight}
          onDoubleClick={resetResizeRight}
        />
      )}
      <Suspense fallback={null}>
      {showFile && file && <FilePane a={file} onClose={() => setFile(null)} />}
      {showBrowser && <BrowserPane jumpUrl={jumpUrl} onClearJump={() => setJumpUrl(null)} onClose={() => { setJumpUrl(null); setBrowserOpen(false); }} onError={setErr} />}
      {showRail && !showWideRight && member && view === "chat" && (
        <MemberPane taskId={member} state={state} workers={workers} onClose={() => setMember(null)} onOpenFile={(a) => { setBrowserOpen(false); setFile(a); }} />
      )}
      </Suspense>
      {showRail && !showWideRight && !(member && view === "chat") && (
        <Rail state={state} workers={workers} onRecords={() => setView("records")} onOpenFile={(a) => { setBrowserOpen(false); setFile(a); }} onError={setErr} onChanged={refresh} onMember={setMember} />
      )}
      <Suspense fallback={null}>
      {history && <History name={state.name || "Yip"} onClose={() => setHistory(false)} onOpenFile={(a) => { setHistory(false); setView("chat"); setFile(a); }} />}
      {welcome !== null && view !== "settings" && (
        <Welcome
          start={welcome}
          onDone={() => { setWelcome(null); refresh(); }}
          onOpenModel={() => { welcomeParked.current = true; setWelcome(null); openSettings("model"); }}
          onOpenRemote={() => { welcomeParked.current = true; setWelcome(null); openSettings("remote"); }}
        />
      )}
      </Suspense>
    </div>
  );
}
