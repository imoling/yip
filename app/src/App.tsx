// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 布局：左侧图标栏 + 主区（对话 / 记录 / 队员 / 技能 / 连接器）+ 对话页右栏（进度｜产物）。
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { useData } from "./store";
import { inShell, notify } from "./tauri";
import type { Artifact } from "./types";
import { Goals } from "./components/Goals";
import { Records } from "./components/Records";
import { Boot } from "./components/Boot";
import { Chat } from "./components/Chat";
import type { ComposerHandle } from "./components/Composer";
import { BrowserPane } from "./components/BrowserPane";
import { Connectors } from "./components/Connectors";
import { FilePane } from "./components/FilePane";
import { MemberPane } from "./components/MemberPane";
import { History } from "./components/History";
import { Members } from "./components/Members";
import { Memory } from "./components/Memory";
import { Rail } from "./components/Rail";
import { SettingsSheet } from "./components/Settings";
import { Side, type View } from "./components/Side";
import { Skills } from "./components/Skills";
import { Studio } from "./components/Studio";
import { Welcome } from "./components/Welcome";

export function App() {
  const [ready, setReady] = useState(false);
  const [view, setView] = useState<View>("chat");
  const [studioDir, setStudioDir] = useState<string | null>(null);
  const [railOpen, setRailOpen] = useState(() => localStorage.getItem("yip.rail") !== "0");
  const [settingsTab, setSettingsTab] = useState<null | "general" | "model" | "about">(null);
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
  const { state, workers, settings, stream, fsTick, reload } = useData(ready, onBrowserEvent);
  // 第一次见面：没走过欢迎、又没配模型或没起名时弹；去设置里填密钥时先收起，关掉设置从「模型」那步接着
  const [welcome, setWelcome] = useState<null | number>(null);
  const welcomeParked = useRef(false);
  useEffect(() => {
    if (!ready) return;
    api<{ show: boolean }>("/api/welcome").then((r) => { if (r.show) setWelcome(0); }).catch(() => {});
  }, [ready]);
  useEffect(() => {  // 设置 · 关于里「再走一遍欢迎」
    const again = () => { setSettingsTab(null); setWelcome(0); };
    window.addEventListener("yip:welcome", again);
    return () => window.removeEventListener("yip:welcome", again);
  }, []);
  // 图标主题：侧栏、设置页签、分组标题按它在线条和毛绒之间切（样式里按 data-icons 显示一套）
  useEffect(() => { document.documentElement.dataset.icons = settings?.yip?.icons || "simple"; }, [settings?.yip?.icons]);
  const [history, setHistory] = useState(false);
  const [clearedAt, setClearedAt] = useState(0);
  const [pending, setPending] = useState<string | null>(null);
  const [thinking, setThinking] = useState(false);
  const [sending, setSending] = useState(false);
  const [err, setErr] = useState("");
  const composer = useRef<ComposerHandle>(null);
  const onReady = useCallback(() => setReady(true), []);
  const refresh = useCallback(() => { reload().catch(() => {}); }, [reload]);

  // Yip 回闲聊是异步的：最后一条是你说的话、又没有正在派的活时，显示「正在想…」
  useEffect(() => {
    const last = state.messages[state.messages.length - 1];
    setThinking(!!last && last.role === "user" && last.task_id === null);
  }, [state.messages]);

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
    const dir = (e: Event) => { setStudioDir((e as CustomEvent<string>).detail); setView("studio"); };
    const chat = () => setView("chat");
    window.addEventListener("yip:open-dir", dir);
    window.addEventListener("yip:open-chat", chat);
    return () => { window.removeEventListener("yip:open-dir", dir); window.removeEventListener("yip:open-chat", chat); };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented || !(e.metaKey || e.ctrlKey)) return;
      if (e.key === ",") {
        e.preventDefault();
        setSettingsTab("general");
      } else if (e.key === "1") {
        e.preventDefault();
        setView("chat");
      } else if (e.key === "2") {
        e.preventDefault();
        window.dispatchEvent(new CustomEvent("yip:studio-home"));
        setView("studio");
      } else if (e.key === "3") {
        e.preventDefault();
        setView("automations");
      } else if (e.key === "4") {
        e.preventDefault();
        setView("records");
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
    const onOpenUrl = (ev: Event) => {
      const url = String((ev as CustomEvent<string>).detail || "").trim();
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
    };
    window.addEventListener("yip:open-url", onOpenUrl);
    return () => window.removeEventListener("yip:open-url", onOpenUrl);
  }, []);

  if (!ready) return <Boot onReady={onReady} />;

  async function send(text: string, attachments: number[] = []): Promise<boolean> {
    setSending(true);
    setErr("");
    setPending(text || "（附件）");
    try {
      await api("/api/say", { body: { text, attachments } });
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
  const toggleRail = () => {
    localStorage.setItem("yip.rail", railOpen ? "0" : "1");
    setRailOpen(!railOpen);
  };
  const showRail = view === "chat" && railOpen;
  const showFile = view === "chat" && !!file;
  const showBrowser = view === "chat" && !file && browserOpen;
  const showWideRight = showFile || showBrowser;

  return (
    <div className={`win ${showWideRight ? "doc" : showRail ? "" : "wide"}`}>
      <Side view={view === "studio" && goalPage ? "automations" : view} waiting={waiting} settings={settings}
        onView={(v) => {
          if (v === "studio" && view === "studio") window.dispatchEvent(new CustomEvent("yip:studio-home"));
          setView(v);
        }}
        onSettings={() => setSettingsTab(settings?.configured ? "general" : "model")} />
      {view === "chat" && (
        <Chat ref={composer} state={state} workers={workers} pending={pending} thinking={thinking && !pending} sending={sending}
          stream={stream}
          error={err} railOpen={railOpen} onToggleRail={toggleRail}
          browserOpen={showBrowser} onToggleBrowser={() => { setFile(null); setBrowserOpen((v) => !v); }}
          onSend={send}
          onOpenFile={(a) => { setBrowserOpen(false); setFile(a); }}
          onConnectors={() => setView("connectors")} onMemory={() => setView("memory")} onAutomations={() => setView("automations")} onMember={(id) => { setMember(id); setFile(null); setBrowserOpen(false); if (!railOpen) toggleRail(); }}
          onHistory={() => setHistory(true)}
          clearedAt={clearedAt}
          onClear={() => {  // 点了就清，前情在后台写
            setClearedAt(Math.max(0, ...state.messages.map((m) => m.id)));
            api("/api/chat/clear", { body: {} }).then(refresh).catch((e) => { setClearedAt(0); setErr(`没清成：${(e as Error).message}`); });
          }}
          onFolder={() => setSettingsTab("general")} onFolderChanged={refresh}
          onError={setErr} onChanged={refresh} />
      )}
      {view === "studio" && (
        <Studio
          workers={workers}
          defaultWorkspace={state.workspace}
          recentProjects={state.projects || []}
          connectors={state.connectors}
          fsTick={fsTick}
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
      {view === "members" && <Members workers={workers} configured={!!settings?.configured} onChanged={refresh} />}
      {view === "memory" && <Memory />}
      {view === "automations" && <Goals inShell={inShell} />}
      {view === "skills" && <Skills workers={workers} configured={!!settings?.configured} />}
      {view === "connectors" && <Connectors onChanged={refresh} />}
      {showFile && file && <FilePane a={file} onClose={() => setFile(null)} />}
      {showBrowser && <BrowserPane jumpUrl={jumpUrl} onClearJump={() => setJumpUrl(null)} onClose={() => { setJumpUrl(null); setBrowserOpen(false); }} onError={setErr} />}
      {showRail && !showWideRight && member && view === "chat" && (
        <MemberPane taskId={member} state={state} workers={workers} onClose={() => setMember(null)} onOpenFile={(a) => { setBrowserOpen(false); setFile(a); }} />
      )}
      {showRail && !showWideRight && !(member && view === "chat") && (
        <Rail state={state} workers={workers} onRecords={() => setView("records")} onOpenFile={(a) => { setBrowserOpen(false); setFile(a); }} onError={setErr} onChanged={refresh} onMember={setMember} />
      )}
      {history && <History name={state.name || "Yip"} onClose={() => setHistory(false)} onOpenFile={(a) => { setHistory(false); setView("chat"); setFile(a); }} />}
      {settingsTab && settings && (
        <SettingsSheet settings={settings} initial={settingsTab} onSaved={refresh} onClose={() => {
          setSettingsTab(null);
          if (welcomeParked.current) {
            welcomeParked.current = false;
            setWelcome(1);
          }
        }} />
      )}
      {welcome !== null && !settingsTab && (
        <Welcome start={welcome} onDone={() => { setWelcome(null); refresh(); }}
          onOpenModel={() => { welcomeParked.current = true; setWelcome(null); setSettingsTab("model"); }} />
      )}
    </div>
  );
}
