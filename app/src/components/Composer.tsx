// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 输入框：照 Claude Code。Enter 发送，Shift+Enter 换行；输入法选字时的 Enter 不算发送。
// 左边「＋」：加文件或照片（⌘U，也能拖进来、粘贴）、工作文件夹、斜杠命令、连接器；右边「模式」：动手前要不要问你。
// 打「/」弹出命令列表，Tab 或 Enter 补全。
import { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { api, rawUrl, uploadFile, type Upload } from "../api";
import { pickFolder } from "../tauri";
import { quotaHint } from "../quota";
import type { ResidentCtx, Worker } from "../types";
import { size } from "../util";
import { avatarOf } from "./Avatar";
import yipIcon from "../assets/icon.webp";
import { Icon } from "./Icon";
import { useExtModels } from "./ExtModels";
import { modelLabel, useChatModels } from "./ChatModels";

export interface ComposerHandle {
  focus: () => void;
  fill: (text: string) => void;
  append: (snippet: string) => void;
}

interface Props {
  sending: boolean;
  error: string;
  workspace: string;
  defaultWorkspace?: string;
  recentWorkspaces?: string[];
  connectors: number;
  workers: Worker[];
  preferredWorkerIds?: string[];
  projectFiles?: string[];
  projectMode?: boolean;
  tray?: ReactNode;
  /** 驻场选择器：value 是选中的队员 id，"yip" 表示 Yip 派活；talking 是这个目录里还在聊的队员和轮数 */
  /** model / onModel：驻场的是外部队员时，临时换它用的模型（空串用队员页配的默认），下一轮生效 */
  resident?: { value: string; talking: Record<string, number>; onChange: (wid: string) => void;
    model?: string; onModel?: (m: string) => void;
    ctx?: ResidentCtx | null; compacting?: boolean; onCompact?: () => void;
    /** 做完为止：做完一段 Yip 让它接着做，直到做完或卡住 */
    autorun?: { on: boolean; rounds: number; busy: boolean; onToggle: () => void } };
  /** 「改一下」：这一句只交给这个人，发出去就消失；点 × 照常交给选择器选的人 */
  aim?: { wid: string; label: string; onClear: () => void };
  /** 输入框空着时的建议回复，按 Tab 填进去 */
  suggest?: string;
  /** 选中的驻场队员正在干活：发送键变成停下 */
  running?: boolean;
  onStop?: () => void;
  onSend: (text: string, attachments: number[]) => Promise<boolean>;
  onFolderChanged: () => void;
  onFolderSettings: () => void;
  onConnectors: () => void;
}

export type Mode = "auto" | "ask_writes" | "plan" | "allow_all";
export const MODES: [Mode, string, string][] = [
  ["auto", "自动", "工作文件夹里直接做；发出去、删东西、碰外面的才问"],
  ["ask_writes", "手动", "写文件、跑命令都先问"],
  ["plan", "计划", "拆完先给你看，你说开工再派"],
  ["allow_all", "全部放行", "除了发邮件，什么都不问"],
];
export const SLASH: [string, string][] = [
  ["/compact", "压缩驻场上下文，新开会话并带摘要接力"],
  ["/init", "扫描当前项目，自动提炼项目结构、常用命令与协作上下文"],
  ["/新事", "不插进正在做的事，另起一件"],
  ["/自动化", "到点自动做，比如每个工作日 9 点"],
  ["/记住", "记一条偏好或事实（项目里同步沉淀进项目上下文）"],
  ["/停下", "停下正在做的事"],
  ["/计划", "这件事先给我看计划"],
  ["/清屏", "界面清空，聊天记录和 Yip 的记忆都还在"],
];

const CMD_HINTS: Record<string, string> = {
  "/compact": "可选：要重点保留什么…（回车直接压缩）",
  "/压缩": "可选：要重点保留什么…（回车直接压缩）",
  "/init": "可选：补充项目关注点…（回车直接扫描）",
  "/初始化": "可选：补充项目关注点…（回车直接扫描）",
  "/新事": "直接回车从头开始，或接着写新任务…",
  "/记住": "写一条要记住的偏好或事实…",
  "/自动化": "例如：每个工作日 9 点整理邮件…",
  "/计划": "写下要先看计划的事…",
  "/停下": "直接回车停下正在做的事",
  "/清屏": "直接回车清屏",
};

function parseCmd(raw: string): { cmd: string; rest: string } | null {
  const m = /^(\/\S+)\s([\s\S]*)$/.exec(raw);
  if (!m) return null;
  if (!(m[1] in CMD_HINTS)) return null;
  return { cmd: m[1], rest: m[2] };
}

function fmtTok(n: number): string {
  if (!n || n <= 0) return "";
  if (n >= 1000000) return `${(n / 1000000).toFixed(1)}M`;
  if (n >= 1000) return `${Math.round(n / 1000)}k`;
  return String(n);
}

type Att = Upload & { local?: string; busy?: boolean; key: number };
type Menu = "" | "plus" | "folder" | "mode" | "whom" | "model";
let seq = 0;
const home = (p: string) => p.replace(/^\/Users\/[^/]+/, "~");

export const Composer = forwardRef<ComposerHandle, Props>(function Composer(p, ref) {
  const [text, setText] = useState("");
  const [atts, setAtts] = useState<Att[]>([]);
  const [drag, setDrag] = useState(false);
  const [menu, setMenu] = useState<Menu>("");
  const [mode, setMode] = useState<Mode>("auto");
  const [pick, setPick] = useState(0);
  const [err, setErr] = useState("");
  const [rec, setRec] = useState<"idle" | "recording" | "sending">("idle");
  const [recSec, setRecSec] = useState(0);
  const recRef = useRef<{ mr: MediaRecorder; chunks: Blob[]; stream: MediaStream; timer: number; cancel: boolean } | null>(null);
  const ta = useRef<HTMLTextAreaElement>(null);
  const fileIn = useRef<HTMLInputElement>(null);
  const box = useRef<HTMLDivElement>(null);
  const mentionBox = useRef<HTMLDivElement>(null);

  useImperativeHandle(ref, () => ({
    focus: () => ta.current?.focus(),
    fill: (t: string) => {
      setText(t);
      requestAnimationFrame(() => ta.current?.focus());
    },
    append: (snippet: string) => {
      setText((prev) => {
        const s = snippet.trim();
        if (!s) return prev;
        if (!prev.trim()) return `${s} `;
        const sep = prev.endsWith(" ") || prev.endsWith("\n") ? "" : " ";
        return `${prev}${sep}${s} `;
      });
      requestAnimationFrame(() => ta.current?.focus());
    },
  }));

  useEffect(() => {  // 别处改了模式（设置页、欢迎浮层）会发 yip:settings，跟着重读
    const load = () => api<{ yip: { approval: string } }>("/api/settings")
      .then((s) => setMode((s.yip.approval === "ask_all" ? "ask_writes" : s.yip.approval) as Mode))
      .catch(() => undefined);
    load();
    window.addEventListener("yip:settings", load);
    return () => window.removeEventListener("yip:settings", load);
  }, []);

  useEffect(() => {
    if (rec !== "recording") return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.preventDefault(); stopVoice(true); }
      else if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); stopVoice(false); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rec]);

  async function startVoice() {
    if (rec !== "idle") return;
    setErr("");
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mr = new MediaRecorder(stream);
      const chunks: Blob[] = [];
      const timer = window.setInterval(() => setRecSec((s) => s + 1), 1000);
      recRef.current = { mr, chunks, stream, timer, cancel: false };
      mr.ondataavailable = (ev) => { if (ev.data.size > 0) chunks.push(ev.data); };
      mr.onstop = async () => {
        const cur = recRef.current;
        recRef.current = null;
        window.clearInterval(timer);
        stream.getTracks().forEach((t) => t.stop());
        setRecSec(0);
        window.dispatchEvent(new CustomEvent("yip:activity", { detail: { kind: "" } }));
        if (!cur || cur.cancel || !chunks.length) {
          setRec("idle");
          return;
        }
        setRec("sending");
        try {
          const blob = new Blob(chunks, { type: mr.mimeType || "audio/webm" });
          const fd = new FormData();
          fd.append("file", blob, "voice.webm");
          await api("/api/chat/voice", { method: "POST", body: fd });
        } catch (e) {
          setErr(`语音发送失败：${(e as Error).message}`);
        } finally {
          setRec("idle");
        }
      };
      mr.start();
      setRecSec(0);
      setRec("recording");
      window.dispatchEvent(new CustomEvent("yip:activity", { detail: { kind: "listen", text: "正在听…" } }));
    } catch (e) {
      setErr(`打不开麦克风：${(e as Error).message}`);
    }
  }

  function stopVoice(cancel: boolean) {
    const cur = recRef.current;
    if (!cur) return;
    cur.cancel = cancel;
    if (cur.mr.state !== "inactive") cur.mr.stop();
  }

  const fit = () => {
    const el = ta.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight, 160)}px`;
  };
  useLayoutEffect(fit, [text]);
  useEffect(() => {
    const ro = new ResizeObserver(fit);
    if (ta.current) ro.observe(ta.current.parentElement!);
    return () => ro.disconnect();
  }, []);
  useEffect(() => {
    if (!menu) return;
    const close = (e: MouseEvent) => { if (!box.current?.contains(e.target as Node)) setMenu(""); };
    const esc = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      if (e.key === "Escape") { e.preventDefault(); setMenu(""); ta.current?.focus(); }
      const n = Number(e.key);  // 模式菜单开着时按 1 到 4 直接选
      if (menu === "mode" && n >= 1 && n <= MODES.length) { e.preventDefault(); choose(MODES[n - 1][0]); }
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", esc);
    return () => { document.removeEventListener("mousedown", close); document.removeEventListener("keydown", esc); };
  }, [menu]);

  // 斜杠命令：开头是 / 且还没打空格时弹出（非目录模式隐藏 /init）；@ 队员：句首或空格后打 @ 弹出（驻场推荐小队置顶）；# 文件：目录模式下句首或空格后打 # 弹出
  const availSlash = p.projectMode ? SLASH : SLASH.filter(([c]) => c !== "/init");
  const slash = /^\/\S*$/.test(text) ? availSlash.filter(([c]) => c.startsWith(text)) : [];
  const prefIds = p.preferredWorkerIds || [];
  const prefRank = (id: string) => {
    const idx = prefIds.indexOf(id);
    return idx >= 0 ? idx : 999;
  };
  const mentionMatch = /(?:^|\s)@(\S*)$/.exec(text);
  const mentionQ = mentionMatch ? mentionMatch[1].toLowerCase() : undefined;
  const mentions = mentionQ !== undefined
    ? [...p.workers]
      .filter((w) => w.enabled && (w.name.toLowerCase().includes(mentionQ) || w.id.toLowerCase().includes(mentionQ)))
      .sort((a, b) => prefRank(a.id) - prefRank(b.id))
    : [];
  const recMentions = mentions.filter((w) => prefIds.includes(w.id));
  const otherMentions = mentions.filter((w) => !prefIds.includes(w.id));

  const fileMatch = p.projectFiles?.length ? /(?:^|\s)#(\S*)$/.exec(text) : null;
  const fileQ = fileMatch ? fileMatch[1].toLowerCase() : undefined;
  const fileHits = fileQ !== undefined
    ? (p.projectFiles || []).filter((f) => f.toLowerCase().includes(fileQ)).slice(0, 10)
    : [];
  useEffect(() => setPick(0), [text]);
  useEffect(() => {
    const opts = mentionBox.current?.querySelectorAll<HTMLElement>('[role="option"]');
    opts?.[pick]?.scrollIntoView({ block: "nearest" });
  }, [pick, mentions.length, fileHits.length]);

  async function add(files: File[]) {
    setErr("");
    for (const f of files) {
      const key = seq++;
      const local = f.type.startsWith("image/") ? URL.createObjectURL(f) : undefined;
      setAtts((a) => [...a, { key, id: -1, name: f.name || "图片", kind: local ? "image" : "file", size: f.size, mime: f.type, path: "", has_text: false, local, busy: true }]);
      try {
        const u = await uploadFile(f);
        setAtts((a) => a.map((x) => (x.key === key ? { ...x, ...u, busy: false } : x)));
      } catch (e) {
        setAtts((a) => a.filter((x) => x.key !== key));
        setErr(`${f.name} 没传上：${(e as Error).message}`);
      }
    }
  }

  async function send() {
    const t = text.trim();
    const ids = atts.filter((a) => !a.busy && a.id > 0).map((a) => a.id);
    if ((!t && !ids.length) || p.sending || atts.some((a) => a.busy)) return;
    setText("");
    const keep = atts;
    setAtts([]);
    const ok = await p.onSend(t, ids);
    if (!ok) {
      setText(t);
      setAtts(keep);
    }
    ta.current?.focus();
  }

  async function switchFolder(target: string) {
    setMenu("");
    try {
      await api("/api/settings", { method: "PUT", body: { yip: { workspace: target } } });
      p.onFolderChanged();
    } catch (e) {
      setErr(`切换文件夹失败：${(e as Error).message}`);
    }
  }

  async function changeFolder() {
    setMenu("");
    const picked = await pickFolder();
    if (picked === undefined) return p.onFolderSettings();
    if (!picked) return;
    await switchFolder(picked);
  }

  async function choose(m: Mode) {
    const old = mode;
    setMode(m);
    setMenu("");
    ta.current?.focus();
    try {
      await api("/api/settings", { method: "PUT", body: { yip: { approval: m } } });
    } catch (e) {
      setMode(old);
      setErr(`模式没切成：${(e as Error).message}`);
    }
  }

  function complete(cmd: string) {
    setText(`${cmd} `);
    requestAnimationFrame(() => ta.current?.focus());
  }

  function completeTail(re: RegExp, token: string) {
    setText((prev) => prev.replace(re, (m) => (m.startsWith(" ") || m.startsWith("\n") ? `${m[0]}${token} ` : `${token} `)));
    requestAnimationFrame(() => ta.current?.focus());
  }

  const busy = atts.some((a) => a.busy);
  const cur = MODES.find(([m]) => m === mode) || MODES[0];
  const extWorker = p.resident ? p.workers.find((x) => x.id === p.resident!.value && x.source === "external") : undefined;
  const extM = useExtModels(extWorker ? extWorker.id : null);
  // 内置队员驻场时也能临时换模型：列表用「设置 · 模型」里配好的
  const inWorker = p.resident && !extWorker ? p.workers.find((x) => x.id === p.resident!.value) : undefined;
  const chatM = useChatModels();
  const parsedCmd = parseCmd(text);
  const ctx = p.resident?.ctx;
  const showCtx = !!ctx && (ctx.turns > 0 || ctx.tokens > 0);
  const qHint = extWorker ? quotaHint(extWorker.name, extWorker.quota, Date.now()) : null;
  const tokLabel = showCtx ? fmtTok(ctx.tokens) : "";
  return (
    <div className="composer">
      {(p.error || err) && <div className="cerr">{p.error || err}</div>}
      {p.tray}
      {(showCtx || qHint) && (
        <div className="ctx-strip">
          {qHint && <span className={`quota-pill ${qHint.level}`}><span className="ctx-dot" />{qHint.text}</span>}
          {showCtx && <button
            type="button"
            className={`ctx-compact ${ctx.level}`}
            disabled={p.resident?.compacting || p.running || !ctx.can_compact}
            title={ctx.can_compact ? "当前驻场上下文水位；点一下浓缩成交接摘要并新开会话（同 /compact）" : "当前驻场上下文水位（满 2 轮后可点此压缩）"}
            onClick={() => p.resident?.onCompact?.()}
          >
            <span className="ctx-dot" />
            {p.resident?.compacting
              ? "正在压缩…"
              : [
                `${ctx.turns} 轮`,
                tokLabel,
                ctx.level === "high" ? "建议压缩" : ctx.can_compact ? "压缩" : "",
              ].filter(Boolean).join(" · ")}
          </button>}
        </div>
      )}
      <div ref={box} className={`cbox ${drag ? "drag" : ""}`}
        onDragOver={(e) => { if (e.dataTransfer.types.includes("Files")) { e.preventDefault(); setDrag(true); } }}
        onDragLeave={() => setDrag(false)}
        onDrop={(e) => { e.preventDefault(); setDrag(false); add(Array.from(e.dataTransfer.files)); }}>
        {slash.length > 0 && (
          <div className="pmenu slashm" role="listbox" aria-label="斜杠命令">
            {slash.map(([c, d], i) => (
              <button key={c} role="option" aria-selected={i === pick} className={i === pick ? "on" : ""}
                onMouseDown={(e) => { e.preventDefault(); complete(c); }}>
                <code>{c}</code><small>{d}</small>
              </button>
            ))}
          </div>
        )}
        {mentions.length > 0 && (
          <div ref={mentionBox} className="pmenu mentionm" role="listbox" aria-label="指定队员">
            {recMentions.length > 0 && (
              <>
                <div className="h">推荐驻场小队（按 1–{Math.min(recMentions.length, 9)} 或 Enter 快选）</div>
                {recMentions.map((w, i) => (
                  <button key={w.id} role="option" aria-selected={i === pick} className={`rec ${i === pick ? "on" : ""}`}
                    onMouseDown={(e) => { e.preventDefault(); completeTail(/(?:^|\s)@\S*$/, `@${w.name}`); }}>
                    <img src={avatarOf(w.id, p.workers)} alt="" />
                    <code>@{w.name}</code>
                    <span className="m-rec-tag">驻场</span>
                    <small>{w.source === "external" ? "外部队员" : w.introduction}</small>
                    {mentionQ === "" && i < 9 && <kbd>{i + 1}</kbd>}
                  </button>
                ))}
                {otherMentions.length > 0 && <div className="h m-sep">其他在岗队员</div>}
              </>
            )}
            {otherMentions.map((w, j) => {
              const idx = recMentions.length + j;
              return (
                <button key={w.id} role="option" aria-selected={idx === pick} className={idx === pick ? "on" : ""}
                  onMouseDown={(e) => { e.preventDefault(); completeTail(/(?:^|\s)@\S*$/, `@${w.name}`); }}>
                  <img src={avatarOf(w.id, p.workers)} alt="" />
                  <code>@{w.name}</code>
                  <small>{w.source === "external" ? "外部队员" : w.introduction}</small>
                </button>
              );
            })}
          </div>
        )}
        {fileHits.length > 0 && (
          <div ref={mentionBox} className="pmenu mentionm" role="listbox" aria-label="引用项目文件">
            {fileHits.map((rel, i) => (
              <button key={rel} role="option" aria-selected={i === pick} className={i === pick ? "on" : ""}
                onMouseDown={(e) => { e.preventDefault(); completeTail(/(?:^|\s)#\S*$/, `#${rel}`); }}>
                <Icon name="doc" size={14} />
                <code>#{rel}</code>
              </button>
            ))}
          </div>
        )}
        {(menu === "plus" || menu === "folder") && (
          <div className="pmenu plusm" role="menu">
            {menu === "plus" ? (
              <>
                <button role="menuitem" onClick={() => { setMenu(""); fileIn.current?.click(); }}>
                  <Icon name="paperclip" /><span className="t">添加文件或照片</span><kbd>⌘U</kbd>
                </button>
                <button role="menuitem" onClick={() => setMenu("folder")}>
                  <Icon name="folder" /><span className="t">工作文件夹<small>{home(p.workspace)}</small></span><Icon name="right" />
                </button>
                <button role="menuitem" onClick={() => { setMenu(""); complete("/"); setText("/"); }}>
                  <Icon name="slash" /><span className="t">斜杠命令</span>
                </button>
                <button role="menuitem" onClick={() => { setMenu(""); p.onConnectors(); }}>
                  <Icon name="plug" /><span className="t">连接器<small>{p.connectors ? `已接 ${p.connectors} 个` : "还没接"}</small></span><Icon name="right" />
                </button>
              </>
            ) : (
              <>
                <button role="menuitem" onClick={() => setMenu("plus")}><Icon name="back" /><span className="t">{home(p.workspace)}</span></button>
                <button role="menuitem" onClick={async () => { setMenu(""); await api("/api/workspace/reveal", { method: "POST" }); }}>
                  <Icon name="folder" /><span className="t">在访达中打开</span>
                </button>
                <button role="menuitem" onClick={changeFolder}><Icon name="swap" /><span className="t">换一个文件夹…</span></button>
                {p.defaultWorkspace && p.workspace !== p.defaultWorkspace && (
                  <button role="menuitem" onClick={() => switchFolder("~/Documents/Yip")}>
                    <Icon name="restart" />
                    <span className="t">回到默认文件夹<small>~/Documents/Yip</small></span>
                  </button>
                )}
                {(p.recentWorkspaces || []).filter((x) => x !== p.workspace && x !== p.defaultWorkspace).length > 0 && (
                  <>
                    <div className="h" style={{ padding: "6px 10px 2px", fontSize: 11, color: "var(--muted)" }}>最近用过</div>
                    {(p.recentWorkspaces || [])
                      .filter((x) => x !== p.workspace && x !== p.defaultWorkspace)
                      .slice(0, 4)
                      .map((dir) => (
                        <button key={dir} role="menuitem" onClick={() => switchFolder(dir)} title={dir}>
                          <Icon name="clock" />
                          <span className="t">{home(dir)}</span>
                        </button>
                      ))}
                  </>
                )}
              </>
            )}
          </div>
        )}
        {menu === "whom" && p.resident && (() => {
          const rs = p.resident;
          const pref = (p.preferredWorkerIds || []).map((id) => p.workers.find((w) => w.id === id && w.enabled)).filter((w): w is Worker => !!w);
          const others = p.workers.filter((w) => w.enabled && !pref.some((x) => x.id === w.id));
          const row = (w: Worker) => (
            <button key={w.id} role="menuitemradio" aria-checked={rs.value === w.id}
              onClick={() => { setMenu(""); rs.onChange(w.id); ta.current?.focus(); }}>
              <img src={avatarOf(w.id, p.workers)} alt="" />
              <span className="t">{w.name}</span>
              {rs.talking[w.id] ? <small>在聊 · {rs.talking[w.id]} 轮</small> : null}
            </button>
          );
          return (
            <div className="pmenu whom" role="menu" aria-label="这句话交给谁">
              <button role="menuitemradio" aria-checked={rs.value === "yip"}
                onClick={() => { setMenu(""); rs.onChange("yip"); ta.current?.focus(); }}>
                <img src={yipIcon} alt="" />
                <span className="t">Yip 派活</span>
                <small>按需拆给几个人</small>
              </button>
              {pref.length > 0 && <><hr /><div className="h">驻场</div>{pref.map(row)}</>}
              {others.length > 0 && <><hr /><div className="h">其他队员</div><div className="whom-more">{others.map(row)}</div></>}
            </div>
          );
        })()}
        {menu === "model" && p.resident?.onModel && inWorker && (() => {
          const rs = p.resident!;
          const pick = (m: string) => { setMenu(""); rs.onModel!(m); ta.current?.focus(); };
          return (
            <div className="pmenu modem modelm" role="menu" aria-label="用哪个模型">
              <div className="h">用哪个模型 · 下一轮生效</div>
              <button role="menuitemradio" aria-checked={!rs.model} onClick={() => pick("")}>
                <span className="ck">{!rs.model ? <Icon name="check" /> : null}</span>
                <span className="t">默认<small>{inWorker.model ? modelLabel(inWorker.model, chatM.models) : "跟着设置"}</small></span>
              </button>
              {chatM.loading && <div className="h">正在读…</div>}
              <div className="whom-more">
                {chatM.models.map((m) => (
                  <button key={m.id} role="menuitemradio" aria-checked={rs.model === m.id} onClick={() => pick(m.id)}>
                    <span className="ck">{rs.model === m.id ? <Icon name="check" /> : null}</span>
                    <span className="t">{m.name}<small>{m.provider}{m.tag ? ` · ${m.tag}` : ""}</small></span>
                  </button>
                ))}
              </div>
            </div>
          );
        })()}
        {menu === "model" && p.resident?.onModel && extWorker && (() => {
          const rs = p.resident!;
          const pick = (m: string) => { setMenu(""); rs.onModel!(m); ta.current?.focus(); };
          return (
            <div className="pmenu modem modelm" role="menu" aria-label="用哪个模型">
              <div className="h">用哪个模型 · 下一轮生效</div>
              <button role="menuitemradio" aria-checked={!rs.model} onClick={() => pick("")}>
                <span className="ck">{!rs.model ? <Icon name="check" /> : null}</span>
                <span className="t">默认<small>{extM.def || "它自己配的"}</small></span>
              </button>
              {extM.loading && <div className="h">正在读…</div>}
              {!extM.loading && !extM.models.length && <div className="h">读不到可选模型；到队员页手填默认</div>}
              {extM.models.map((m) => (
                <button key={m.id} role="menuitemradio" aria-checked={rs.model === m.id} onClick={() => pick(m.id)}>
                  <span className="ck">{rs.model === m.id ? <Icon name="check" /> : null}</span>
                  <span className="t">{m.name}</span>
                </button>
              ))}
            </div>
          );
        })()}
        {menu === "mode" && (
          <div className="pmenu modem" role="menu" aria-label="动手前要不要问你">
            <div className="h">动手前要不要问你</div>
            {MODES.map(([m, label, desc], i) => (
              <button key={m} role="menuitemradio" aria-checked={m === mode} onClick={() => choose(m)}>
                <span className="ck">{m === mode ? <Icon name="check" /> : null}</span>
                <span className="t">{label}<small>{desc}</small></span><kbd>{i + 1}</kbd>
              </button>
            ))}
          </div>
        )}
        {p.aim && (
          <span className="aim-pill">
            <img src={avatarOf(p.aim.wid, p.workers)} alt="" />
            <span>{p.aim.label}</span>
            <button type="button" aria-label="不定向" onClick={p.aim.onClear}><Icon name="x" size={10} /></button>
          </span>
        )}
        {atts.length > 0 && (
          <div className="atts">
            {atts.map((a) => (
              <div key={a.key} className={`att ${a.kind}`} title={a.name}>
                {a.kind === "image" ? <img src={a.local || rawUrl(`/api/uploads/${a.id}/raw`)} alt="" />
                  : <span className="fi sm other">{a.name.split(".").pop()?.toUpperCase().slice(0, 4)}</span>}
                {a.kind === "file" && <span className="an"><b>{a.name}</b><small>{a.busy ? "正在传…" : size(a.size)}</small></span>}
                {a.busy && a.kind === "image" && <span className="ab"><span className="dots"><i /><i /><i /></span></span>}
                <button className="ax" aria-label="去掉" onClick={() => setAtts(atts.filter((x) => x.key !== a.key))}><Icon name="x" size={11} /></button>
              </div>
            ))}
          </div>
        )}
        <div className={`cbox-edit ${parsedCmd ? "has-cmd" : ""}`}>
          {parsedCmd && (
            <span className="cmd-pill" title="点 × 或按退格键取消命令">
              <code>{parsedCmd.cmd}</code>
              <button
                type="button"
                aria-label="取消命令"
                onClick={() => {
                  setText(parsedCmd.rest);
                  requestAnimationFrame(() => ta.current?.focus());
                }}
              >
                <Icon name="x" size={10} />
              </button>
            </span>
          )}
          <textarea
            ref={ta}
            rows={1}
            value={parsedCmd ? parsedCmd.rest : text}
            autoFocus
            placeholder={
              drag
                ? "松手就加进来"
                : parsedCmd
                  ? CMD_HINTS[parsedCmd.cmd]
                  : p.suggest
                    ? `${p.suggest}　Tab 填入`
                  : p.resident && p.resident.value !== "yip"
                    ? "接着说，或 #文件…"
                    : p.projectMode
                      ? "交代项目里的任务，@队员 #文件…"
                      : "跟 Yip 说点什么，输入 @ 可指定队员…"
            }
            onChange={(e) => setText(parsedCmd ? `${parsedCmd.cmd} ${e.target.value}` : e.target.value)}
            onPaste={(e) => {
              const fs = Array.from(e.clipboardData.files);
              if (fs.length) { e.preventDefault(); add(fs); }
            }}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (parsedCmd && e.key === "Backspace" && parsedCmd.rest === "") {
                e.preventDefault();
                setText("");
                return;
              }
              if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "u") {
              e.preventDefault();
              fileIn.current?.click();
              return;
            }
            if (slash.length) {
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                setPick((i) => (i + (e.key === "ArrowDown" ? 1 : slash.length - 1)) % slash.length);
                return;
              }
              if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey && text !== slash[pick][0])) {
                e.preventDefault();
                complete(slash[pick][0]);
                return;
              }
              if (e.key === "Escape") {
                e.preventDefault();
                setText("");
                return;
              }
            }
            if (mentions.length) {
              // 刚打出 `@` 尚未输入字母时，按数字 1–9 直接秒选推荐驻场队员
              if (mentionQ === "" && /^[1-9]$/.test(e.key)) {
                const numIdx = Number(e.key) - 1;
                if (numIdx < recMentions.length) {
                  e.preventDefault();
                  completeTail(/(?:^|\s)@\S*$/, `@${recMentions[numIdx].name}`);
                  return;
                }
              }
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                setPick((i) => (i + (e.key === "ArrowDown" ? 1 : mentions.length - 1)) % mentions.length);
                return;
              }
              if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) {
                e.preventDefault();
                completeTail(/(?:^|\s)@\S*$/, `@${mentions[pick].name}`);
                return;
              }
              if (e.key === "Escape") {
                e.preventDefault();
                setText((prev) => prev.replace(/(?:^|\s)@\S*$/, ""));
                return;
              }
            }
            if (fileHits.length) {
              if (e.key === "ArrowDown" || e.key === "ArrowUp") {
                e.preventDefault();
                setPick((i) => (i + (e.key === "ArrowDown" ? 1 : fileHits.length - 1)) % fileHits.length);
                return;
              }
              if (e.key === "Tab" || (e.key === "Enter" && !e.shiftKey)) {
                e.preventDefault();
                completeTail(/(?:^|\s)#\S*$/, `#${fileHits[pick]}`);
                return;
              }
              if (e.key === "Escape") {
                e.preventDefault();
                setText((prev) => prev.replace(/(?:^|\s)#\S*$/, ""));
                return;
              }
            }
            if (e.key === "Tab" && !e.shiftKey && p.suggest && !text) {
              e.preventDefault();
              setText(p.suggest);
              return;
            }
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              send();
            }
          }}
          />
        </div>
        <div className="row">
          {rec === "recording" && (
            <div className="rec-bar">
              <span>● 正在听 {Math.floor(recSec / 60)}:{String(recSec % 60).padStart(2, "0")}　回车发送 · Esc 取消</span>
              <button type="button" className="btn sm" onClick={() => stopVoice(true)}>取消</button>
              <button type="button" className="btn sm p" onClick={() => stopVoice(false)}>发送</button>
            </div>
          )}
          <button className={`plus ${menu === "plus" || menu === "folder" ? "on" : ""}`} aria-label="加文件、换文件夹、斜杠命令、连接器"
            aria-expanded={menu === "plus"} onClick={() => setMenu(menu ? "" : "plus")}>
            <Icon name="plus" />
          </button>
          <input ref={fileIn} type="file" multiple hidden onChange={(e) => { add(Array.from(e.target.files || [])); e.target.value = ""; }} />
          {p.resident && (() => {
            const w = p.workers.find((x) => x.id === p.resident!.value);
            return (
              <button className={`whom-pick ${w ? "" : "yip"} ${menu === "whom" ? "on" : ""}`} aria-expanded={menu === "whom"}
                onClick={() => setMenu(menu ? "" : "whom")}>
                <img src={w ? avatarOf(w.id, p.workers) : yipIcon} alt="" />
                <span className="whom-lbl">{w ? w.name : "Yip 派活"}</span>
                <Icon name="chev" />
              </button>
            );
          })()}
          {inWorker && p.resident?.onModel && (
            <button className={`whom-pick model ${menu === "model" ? "on" : ""}`} aria-expanded={menu === "model"}
              title="这个队员用哪个模型" onClick={() => setMenu(menu === "model" ? "" : "model")}>
              <span className="whom-lbl">
                {p.resident!.model ? modelLabel(p.resident!.model, chatM.models)
                  : inWorker.model ? modelLabel(inWorker.model, chatM.models) : "默认模型"}
              </span>
              <Icon name="chev" />
            </button>
          )}
          {extWorker && p.resident?.onModel && (
            <button className={`whom-pick model ${menu === "model" ? "on" : ""}`} aria-expanded={menu === "model"}
              title="这个队员用哪个模型" onClick={() => setMenu(menu === "model" ? "" : "model")}>
              <span className="whom-lbl">
                {(() => {
                  const id = p.resident!.model || extM.def;
                  return id ? extM.models.find((m) => m.id === id)?.name || id : "默认模型";
                })()}
              </span>
              <Icon name="chev" />
            </button>
          )}
          {p.resident?.autorun && p.resident.value !== "yip" && (() => {
            const a = p.resident!.autorun!;
            return (
              <button className={`whom-pick model autorun ${a.on ? "lit" : ""}`} aria-pressed={a.on} disabled={a.busy}
                title={a.on ? "点一下停下；这一段做完再停" : "队员一段做完自动接着做，提问按推荐的定，每段提交一次；做完或卡住再叫你"}
                onClick={a.onToggle}>
                <span className="whom-lbl">{a.on && a.rounds ? `做完为止 · 第 ${a.rounds + 1} 轮` : "做完为止"}</span>
              </button>
            );
          })()}
          <span className="sp" />
          <button className={`mode ${mode} ${menu === "mode" ? "on" : ""}`} aria-expanded={menu === "mode"} title={cur[2]}
            onClick={() => setMenu(menu === "mode" ? "" : "mode")}>
            <Icon name="shield" />{cur[1]}<Icon name="chev" />
          </button>
          <button
            type="button"
            className={`mic-btn ${rec === "recording" ? "on" : ""}`}
            disabled={rec === "sending"}
            title={rec === "recording" ? "点一下发送语音（Esc 取消）" : "说话"}
            aria-label={rec === "recording" ? "发送语音" : "说话"}
            onClick={() => (rec === "recording" ? stopVoice(false) : void startVoice())}
          >
            {rec === "recording" ? <Icon name="stop" size={14} /> : rec === "sending" ? "…" : <Icon name="mic" size={16} />}
          </button>
          {p.running && p.onStop && !text.trim() && !atts.length ? (
            <button className="go stop" onClick={p.onStop} aria-label="停下">
              <i className="stop-sq" />
            </button>
          ) : (
            <button className="go" disabled={(!text.trim() && !atts.length) || p.sending || busy} onClick={send} aria-label="发送">
              <Icon name="send" />
            </button>
          )}
        </div>
      </div>
    </div>
  );
});
