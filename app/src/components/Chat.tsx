// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 和 Yip 的唯一一条对话：按时间分段，派活卡片、回执、文件卡片穿插其中。
import { JumpToLatest, useStickToBottom } from "../stickToBottom";
import { forwardRef, useEffect, useState, type RefObject } from "react";
import { api, rawUrl } from "../api";
import { on } from "../bus";
import type { AppState, Artifact, Message, StarterPack, Worker } from "../types";
import { dayLabel, echoed, isLive, openDirPage } from "../util";
import { Composer, type ComposerHandle } from "./Composer";
import { Icon } from "./Icon";
import { MessageRow, Say } from "./Messages";
import { MsgContextMenu, type MsgMenuState } from "./MsgContextMenu";
import { Markdown } from "./Markdown";
import { Tray } from "./Tray";
import icon from "../assets/icon.webp";
import wave from "../assets/wave.webp";
import working from "../assets/working.webp";
import animIdle from "../assets/anim/idle.mp4";
import animThink from "../assets/anim/think.mp4";
import animWork from "../assets/anim/working.mp4";
import animAsk from "../assets/anim/ask.mp4";
import animPhoto from "../assets/anim/photo.mp4";
import animVideo from "../assets/anim/video.mp4";
import animListen from "../assets/anim/listen.mp4";
import animSpeak from "../assets/anim/speak.mp4";

const ANIM: Record<string, string> = {
  idle: animIdle, think: animThink, work: animWork, ask: animAsk,
  photo: animPhoto, video: animVideo, listen: animListen, speak: animSpeak,
};  // 茉莉的八段循环动画（待命 / 想 / 干活 / 等确认 / 拍照 / 录视频 / 倾听 / 说话）

interface Props {
  state: AppState;
  workers: Worker[];
  pending: { text: string; channel: "pc" | "phone" } | null;
  sending: boolean;
  stream?: { text: string; status: string };
  error: string;
  railOpen: boolean;
  onToggleRail: () => void;
  browserOpen: boolean;
  onToggleBrowser: () => void;
  wechatOnline?: boolean;
  onRemoteSettings?: () => void;
  onSend: (t: string, attachments: number[], source?: "wechat") => Promise<boolean>;
  onOpenFile: (a: Artifact) => void;
  onConnectors: () => void;
  onMemory: () => void;
  onAutomations: () => void;
  onMember: (taskId: string) => void;
  onHistory: () => void;
  onClear: () => void;
  clearedAt: number;  // 刚点了清屏、前情还在写：先按这个 id 把界面清掉
  onFolder: () => void;
  onFolderChanged: () => void;
  onError: (m: string) => void;
  onChanged: () => void;
}

const STARTERS = [
  "帮我查一下 DeepSeek 和 Kimi 的 API 公开定价，整理成一页对比",
  "整理三家竞品的简报，重点看定价和渠道",
  "工作文件夹里有哪些文件？",
];

export const Chat = forwardRef<ComposerHandle, Props>(function Chat(p, composer) {
  const [packs, setPacks] = useState<StarterPack[]>([]);
  const [channel, setChannel] = useState<"pc" | "phone">("pc");
  const [seenPhoneId, setSeenPhoneId] = useState(0);
  const [ctxMenu, setCtxMenu] = useState<MsgMenuState | null>(null);
  const [activity, setActivity] = useState<{ kind: string; text?: string }>({ kind: "" });
  const [olderMsgs, setOlderMsgs] = useState<Message[]>([]);
  const [hasMoreOlder, setHasMoreOlder] = useState(true);
  const [loadingOlder, setLoadingOlder] = useState(false);
  useEffect(() => {
    api<StarterPack[]>("/api/starters").then(setPacks).catch(() => {});
  }, []);
  useEffect(() => on("yip:activity", (d) => {
    setActivity({ kind: d?.kind || "", text: d?.text || "" });
  }), []);
  // 清屏只清界面：只显示最后一次清屏之后的话，之前的在「聊天记录」里
  const liveMsgs = p.state.messages as Message[];
  const liveIdsSet = new Set(liveMsgs.map((m) => m.id));
  const all = [...olderMsgs.filter((m) => !liveIdsSet.has(m.id)), ...liveMsgs];
  const cut = Math.max(p.clearedAt, all.reduce((n, m) => (m.meta?.kind === "clear" ? m.id : n), 0));
  const afterClear = cut ? all.filter((m) => m.id > cut) : all;
  const oldestId = all.length > 0 ? all[0].id : 0;
  const canLoadOlder = !cut && hasMoreOlder && liveMsgs.length >= 400 && oldestId > 0;
  async function loadOlder() {
    if (!canLoadOlder || loadingOlder) return;
    setLoadingOlder(true);
    const el = chatStick.el;
    const prevHeight = el ? el.scrollHeight : 0;
    const prevTop = el ? el.scrollTop : 0;
    try {
      const r = await api<{ messages: Message[]; has_more: boolean }>(`/api/messages?before_id=${oldestId}&limit=100`);
      if (r.messages?.length) {
        setOlderMsgs((prev) => {
          const seen = new Set(prev.map((m) => m.id));
          return [...r.messages.filter((m) => !seen.has(m.id)), ...prev];
        });
        window.requestAnimationFrame(() => {
          if (el) el.scrollTop = prevTop + (el.scrollHeight - prevHeight);
        });
      }
      setHasMoreOlder(Boolean(r.has_more));
    } catch (e) {
      p.onError(`加载更早消息失败：${(e as Error).message}`);
    } finally {
      setLoadingOlder(false);
    }
  }
  const phoneMsgs = afterClear.filter((m) => (m.meta as { source?: string } | undefined)?.source === "wechat");
  const pcMsgs = afterClear.filter((m) => (m.meta as { source?: string } | undefined)?.source !== "wechat");
  const lastPhoneId = phoneMsgs.length ? phoneMsgs[phoneMsgs.length - 1].id : 0;
  const hasUnreadPhone = channel === "pc" && lastPhoneId > seenPhoneId;
  useEffect(() => {
    if (channel === "phone" && lastPhoneId > seenPhoneId) {
      setSeenPhoneId(lastPhoneId);
    }
  }, [channel, lastPhoneId, seenPhoneId]);
  const showChannelSwitch = Boolean(p.wechatOnline || phoneMsgs.length > 0);
  const msgs = channel === "phone" ? phoneMsgs : pcMsgs;
  const chPending = p.pending && p.pending.channel === channel ? p.pending.text : null;
  const chatStick = useStickToBottom(channel, msgs.length);
  const lastInCh = msgs[msgs.length - 1];
  // 只在当前通道最后一条是 2 分钟内未回复的用户闲聊时显示「正在想…」，不跨通道串台、也不被重启遗留消息永久卡住
  const chThinking = !chPending && !!lastInCh && lastInCh.role === "user" && lastInCh.task_id === null
    && (Date.now() - (lastInCh.created_at || 0)) < 120_000;
  const activeStreamChannel: "pc" | "phone" = p.pending ? p.pending.channel
    : ((afterClear[afterClear.length - 1]?.meta as { source?: string } | undefined)?.source === "wechat" ? "phone" : "pc");
  const chStream = activeStreamChannel === channel ? p.stream : undefined;
  const live = p.state.jobs.filter((j) => isLive(j));
  const busy = live.flatMap((j) => j.children).filter((k) => k.status === "running").length;
  // 拆完等主人看大纲 / 计划：不算「正在拆」，算等你确认
  const outline = live.filter((j) => j.children.length === 0 && j.note === "等你点头");
  const planning = live.some((j) => j.children.length === 0 && j.note !== "等你点头");
  const liveIds = new Set(live.map((j) => j.id));
  const asks = p.state.approvals.length
    + p.state.decisions.filter((d) => d.status === "pending_confirm" && liveIds.has(d.task_id)).length
    + outline.length;
  const thinkingNow = !!chPending || chThinking || planning;
  // 四种状态：等你确认 > 干活 > 想 > 待命
  const mood = asks ? "ask" : busy ? "work" : thinkingNow ? "think" : "idle";
  const still = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;  // 减少动态效果：用静态图
  const face = mood === "work" ? working : mood === "ask" ? wave : icon;
  const label = mood === "ask" ? (outline.length && asks === outline.length ? "等你看大纲" : `${asks} 件事等你确认`) : mood === "work" ? `${busy} 位队员在干活` : mood === "think" ? (planning ? "正在拆活" : "正在想") : "随时待命";

  // 自己刚说了话：不管翻到哪儿都回到最新，看得到回话
  useEffect(() => {
    if (chPending) chatStick.jump();
  }, [chPending]); // eslint-disable-line react-hooks/exhaustive-deps

  // 卡片上的选项：上一句还在路上就不再发，免得连点发出好几遍
  const ctx = { state: p.state, workers: p.workers, onOpenFile: p.onOpenFile, onError: p.onError, onChanged: p.onChanged, onMemory: p.onMemory, onAutomations: p.onAutomations, onMember: p.onMember, onSay: (t: string) => { if (!p.sending) p.onSend(t, []); } };
  const rows: JSX.Element[] = [];
  let last = 0;
  // 主人又说了话，之前消息下的按钮就收起来
  const lastYou = Math.max(0, ...(msgs as Message[]).filter((m) => m.role === "user").map((m) => m.id));
  for (const m of msgs as Message[]) {
    if (m.role === "decision") continue;
    if (m.created_at - last > 30 * 60 * 1000) rows.push(<div className="day" key={`d${m.id}`}>{dayLabel(m.created_at)}</div>);
    last = m.created_at;
    rows.push(
      <div
        key={m.id}
        className="msg-row-wrap"
        onContextMenu={(e) => {
          e.preventDefault();
          const sel = window.getSelection?.()?.toString().trim() || "";
          setCtxMenu({ x: e.clientX, y: e.clientY, msg: m, selection: sel });
        }}
      >
        <MessageRow m={m} ctx={ctx} stale={m.id < lastYou} />
      </div>
    );
  }

  const activeAnim = (activity.kind && ANIM[activity.kind]) ? activity.kind : mood;

  return (
    <main className="main">
      <div className="top" data-tauri-drag-region>
        <div className={`yip ${mood} ${activity.kind ? `act-${activity.kind}` : ""}`} role="status" aria-live="polite">
          <span className="face">
            {p.state.avatar ? (
              <img src={rawUrl(p.state.avatar)} alt="" />
            ) : still ? (
              <img src={face} alt="" />
            ) : (
              <video key={activeAnim} src={ANIM[activeAnim]} autoPlay loop muted playsInline aria-hidden="true" />
            )}
            {activity.kind === "photo" && <i className="yip-fx-flash" aria-hidden="true" />}
            {activity.kind === "video" && <i className="yip-fx-rec" aria-hidden="true" />}
            {activity.kind === "speak" && <i className="yip-fx-ripple" aria-hidden="true" />}
          </span>
          <b>{p.state.name || "Yip"}</b>
          <span>{activity.kind ? (activity.text || label) : label}</span>
          {activity.kind === "listen" && (
            <span className="yip-fx-eq" aria-hidden="true"><i /><i /><i /><i /></span>
          )}
        </div>
        <div className="r">
          {showChannelSwitch && (
            <div className="chat-ch-seg" role="tablist" aria-label="切换对话通道">
              <button
                type="button"
                role="tab"
                aria-selected={channel === "pc"}
                className={channel === "pc" ? "on" : ""}
                onClick={() => setChannel("pc")}
              >
                <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <rect x="2" y="2.5" width="12" height="8.5" rx="1.6" />
                  <path d="M5.5 13.5h5M8 11v2.5" />
                </svg>
                <span>电脑</span>
              </button>
              <button
                type="button"
                role="tab"
                aria-selected={channel === "phone"}
                className={channel === "phone" ? "on" : ""}
                onClick={() => {
                  setChannel("phone");
                  if (lastPhoneId) setSeenPhoneId(lastPhoneId);
                }}
              >
                <svg width="12" height="12" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                  <rect x="4" y="1.5" width="8" height="13" rx="1.8" />
                  <path d="M7.2 12h1.6" />
                </svg>
                <span>手机</span>
                {hasUnreadPhone && <i className="chat-ch-dot" aria-hidden="true" />}
              </button>
            </div>
          )}
          <button className="icon-btn" onClick={p.onHistory} title="聊天记录"><Icon name="history" /></button>
          <button className="icon-btn" onClick={p.onClear} disabled={!msgs.length} title="清屏：之前的话在聊天记录里，Yip 也记得"><Icon name="eraser" /></button>
          <button className={`icon-btn ${p.browserOpen ? "on" : ""}`} onClick={p.onToggleBrowser} title={p.browserOpen ? "收起浏览器" : "打开浏览器"}>
            <Icon name="globe" />
          </button>
          <button className="icon-btn" onClick={p.onToggleRail} title={p.railOpen ? "收起右栏" : "展开右栏"}>
            <Icon name="rail" />
          </button>
        </div>
      </div>
      <div className="stick-wrap">
      <div className="chat" ref={chatStick.ref} onScroll={chatStick.onScroll}>
        {msgs.length === 0 && !chPending ? (
          channel === "phone" ? (
            <div className="empty phone-empty">
              <div className="phone-empty-ic" aria-hidden="true">
                <svg width="28" height="28" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
                  <rect x="6" y="2" width="12" height="20" rx="2.5" />
                  <path d="M10.5 18.5h3" />
                </svg>
              </div>
              <h2>手机消息</h2>
              <p className="note">
                {p.wechatOnline
                  ? "微信已在线，手机发来的消息和回复会单独同步在这里，不打扰电脑对话"
                  : "连接微信后，手机发来的消息和回复会单独显示在这里"}
              </p>
              {!p.wechatOnline && p.onRemoteSettings && (
                <button type="button" className="btn sm p" style={{ marginTop: 10 }} onClick={p.onRemoteSettings}>去连接微信</button>
              )}
            </div>
          ) : (
            <div className="empty">
              <img src={wave} alt="" />
              <h2>有事交给我</h2>
              <ul>
                <li><Icon name="split" />一件事拆成几块，派给对口的队员同时做</li>
                <li><Icon name="swap" />中途直接插话，补充、追加、推翻我自己判断</li>
                <li><Icon name="doc" />做完的文件放进工作文件夹，对话里直接打开</li>
              </ul>
              <div className="starters">
                {(packs.length ? packs : STARTERS.map((s, i): StarterPack => ({ id: String(i), title: s, tag: "", prompt: s, mode: "once" }))).map((s) => (
                  <button key={s.id} className="starter" onClick={async () => {
                    if (s.mode === "schedule" && s.rule) {
                      try {
                        await api("/api/automations", { body: { name: s.title, text: s.prompt, rule: s.rule, enabled: true } });
                        p.onAutomations();
                      } catch (e) {
                        p.onError(`没建成：${(e as Error).message}`);
                      }
                    } else {
                      (composer as RefObject<ComposerHandle>).current?.fill(s.prompt);
                    }
                  }}>
                    <Icon name={s.mode === "schedule" ? "timer" : "arrow"} />
                    <span>{s.title}{s.when ? ` · ${s.when}` : ""}</span>
                  </button>
                ))}
              </div>
            </div>
          )
        ) : (
          <div className="col">
            {canLoadOlder && (
              <div style={{ display: "flex", justifyContent: "center", padding: "8px 0 4px" }}>
                <button type="button" className="btn sm" disabled={loadingOlder} onClick={() => void loadOlder()}>
                  {loadingOlder ? "正在加载…" : "加载更早的对话"}
                </button>
              </div>
            )}
            {rows}
            {chPending && !echoed(msgs, chPending) && <div className="you pend"><span>{chPending}</span></div>}
            {chStream?.text ? (
              <Say><Markdown text={chStream.text} /></Say>
            ) : (chPending || chThinking || chStream?.status) ? (
              <Say think>{chStream?.status || "正在想"}<span className="dots"><i /><i /><i /></span></Say>
            ) : null}
            {!chPending && !chThinking && !chStream?.text && !chStream?.status && channel === "pc" && planning && <Say think>正在拆成几块，挑对口的队员<span className="dots"><i /><i /><i /></span></Say>}
            <div style={{ height: 24 }} />
          </div>
        )}
      </div>
      <JumpToLatest away={chatStick.away} fresh={chatStick.fresh} unit="条" onJump={chatStick.jump} />
      </div>
      <Composer
        ref={composer}
        sending={p.sending}
        error={p.error}
        workspace={p.state.workspace}
        defaultWorkspace={p.state.default_workspace}
        recentWorkspaces={p.state.recent_workspaces}
        connectors={p.state.connectors}
        workers={p.workers}
        onSend={(t, atts) => p.onSend(t, atts, channel === "phone" ? "wechat" : undefined)}
        onFolderSettings={p.onFolder}
        onFolderChanged={p.onFolderChanged}
        onConnectors={p.onConnectors}
        tray={<>
          {(p.state.elsewhere || []).length > 0 && (
            <div className="fchips elsewhere">
              {(p.state.elsewhere || []).map((e) => (
                <button key={e.path} className="fchip" onClick={() => openDirPage(e.path)}>
                  <Icon name={e.goal ? "target" : "folder"} />「{e.title}」里 {e.count} 件事等你确认
                </button>
              ))}
            </div>
          )}
          <Tray state={p.state} workers={p.workers} onError={p.onError} onChanged={p.onChanged} />
        </>}
      />
      {ctxMenu && (
        <MsgContextMenu
          menu={ctxMenu}
          onClose={() => setCtxMenu(null)}
          onQuote={(txt) => (composer as RefObject<ComposerHandle>).current?.fill(txt)}
          onDeleted={p.onChanged}
          onError={p.onError}
        />
      )}
    </main>
  );
});
