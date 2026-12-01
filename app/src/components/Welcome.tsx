// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 第一次见面：主窗口内的浮层，四步（称呼、模型、文件夹和模式、队员），每步都能跳过；
// 配好模型后右上角能换成「在对话里聊着配」，Yip 在对话里一件件问（server/soul.welcome_hint）。
import { useEffect, useState } from "react";
import { api } from "../api";
import { pickFolder } from "../tauri";
import type { Soul } from "../types";
import { Art, type ArtName } from "./Art";
import { avatarOf } from "./Avatar";
import { MODES } from "./Composer";
import { TONES } from "./Settings";

interface Ext { id: string; name: string; avatar: string; enabled: boolean; introduction: string; default_on: boolean }
interface W {
  show: boolean; configured: boolean; named: boolean; soul: Soul; workspace: string; approval: string;
  local: { switchboard: boolean; ollama: string[] }; externals: Ext[];
}

const STEPS: [ArtName, string][] = [["soul", "怎么称呼"], ["model", "用哪个模型"], ["folder", "在哪干活"], ["team", "谁来干活"]];

export function Welcome({ start = 0, onDone, onOpenModel }: { start?: number; onDone: () => void; onOpenModel: () => void }) {
  const [w, setW] = useState<W | null>(null);
  const [i, setI] = useState(start);
  const [soul, setSoul] = useState<Pick<Soul, "name" | "call_me" | "tone">>({ name: "", call_me: "", tone: "steady" });
  const [ws, setWs] = useState("");
  const [mode, setMode] = useState("auto");
  const [on, setOn] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState({ cls: "", text: "" });

  const load = () => api<W>("/api/welcome").then((r) => {
    setW(r);
    setSoul({ name: r.soul.name, call_me: r.soul.call_me, tone: r.soul.tone });
    setWs(r.workspace);
    setMode(r.approval);
    setOn(Object.fromEntries(r.externals.map((e) => [e.id, e.enabled || e.default_on])));
  });
  useEffect(() => { load().catch(() => onDone()); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!w) return null;
  const last = i === STEPS.length - 1;

  async function useLocal(use: "switchboard" | "ollama") {
    setBusy(use);
    setNote({ cls: "", text: "正在连…" });
    try {
      const r = await api<{ ok: boolean; error: string }>("/api/welcome/model", { body: { use } });
      setNote(r.ok ? { cls: "ok", text: "已连上" } : { cls: "bad", text: `没连上：${r.error}` });
      const nw = await api<W>("/api/welcome");
      setW({ ...w!, configured: nw.configured });
    } catch (e) {
      setNote({ cls: "bad", text: `没连上：${(e as Error).message}` });
    } finally {
      setBusy("");
    }
  }

  async function saveStep(): Promise<void> {
    if (i === 0 && (soul.name || soul.call_me || soul.tone !== w!.soul.tone)) {
      await api("/api/settings", { method: "PUT", body: { yip: { soul: { ...soul, asked: true } } } });
    }
    if (i === 2) {
      await api("/api/settings", { method: "PUT", body: { yip: { workspace: ws, approval: mode } } });
      window.dispatchEvent(new Event("yip:settings"));
    }
    if (i === 3) {
      for (const e of w!.externals) {
        if (!!on[e.id] !== e.enabled) await api(`/api/external-agents/${e.id}`, { method: "PUT", body: { enabled: !!on[e.id] } });
      }
    }
  }

  async function next(skip = false) {
    setNote({ cls: "", text: "" });
    try {
      if (!skip) await saveStep();
      if (last) await finish(false);
      else setI(i + 1);
    } catch (e) {
      setNote({ cls: "bad", text: `保存失败：${(e as Error).message}` });
    }
  }

  async function finish(chat: boolean) {
    await api("/api/welcome/done", { body: { chat } });
    onDone();
  }

  const body = [
    <div key="soul">
      <div className="grid2">
        <label className="field"><span>叫它什么</span>
          <input className="input" maxLength={8} value={soul.name} autoFocus
            onChange={(e) => setSoul({ ...soul, name: e.target.value })} placeholder="Yip" /></label>
        <label className="field"><span>它怎么叫你</span>
          <input className="input" maxLength={8} value={soul.call_me}
            onChange={(e) => setSoul({ ...soul, call_me: e.target.value })} placeholder="不填就不刻意称呼" /></label>
      </div>
      <div className="field">
        <span>性格</span>
        <div className="seg big" style={{ justifySelf: "start" }}>
          {TONES.map(([v, label]) => <button key={v} className={soul.tone === v ? "on" : ""} onClick={() => setSoul({ ...soul, tone: v })}>{label}</button>)}
        </div>
        <small>{TONES.find((t) => t[0] === soul.tone)?.[2]}</small>
      </div>
    </div>,
    <div key="model" className="wl-cards">
      {w.configured && <div className="note ok">模型已经配好，可以直接下一步</div>}
      {w.local.switchboard && (
        <button className="wl-card" disabled={!!busy} onClick={() => useLocal("switchboard")}>
          <b>Switchboard</b><small>本机已装，按难易自己挑模型</small>
          <span className="btn sm p">{busy === "switchboard" ? "正在连…" : "用它"}</span>
        </button>
      )}
      {w.local.ollama.length > 0 && (
        <button className="wl-card" disabled={!!busy} onClick={() => useLocal("ollama")}>
          <b>Ollama</b><small>本机模型 {w.local.ollama[0]}，不花钱，慢一些</small>
          <span className="btn sm p">{busy === "ollama" ? "正在连…" : "用它"}</span>
        </button>
      )}
      <button className="wl-card" onClick={onOpenModel}>
        <b>填一个模型服务的密钥</b><small>DeepSeek、Kimi、通义、智谱等，按量计费</small>
        <span className="btn sm">去填</span>
      </button>
    </div>,
    <div key="folder">
      <div className="field">
        <span>工作文件夹</span>
        <div className="wl-row">
          <input className="input" value={ws} onChange={(e) => setWs(e.target.value)} />
          <button className="btn" onClick={async () => { const d = await pickFolder(); if (d) setWs(d); }}>选…</button>
        </div>
        <small>队员只在这里面读写</small>
      </div>
      <div className="field">
        <span>动手前要不要问</span>
        <div className="seg big" style={{ justifySelf: "start" }}>
          {MODES.map(([v, label]) => <button key={v} className={mode === v ? "on" : ""} onClick={() => setMode(v)}>{label}</button>)}
        </div>
        <small>{MODES.find((m) => m[0] === mode)?.[2]}；发邮件任何模式都问</small>
      </div>
    </div>,
    <div key="team" className="wl-cards">
      {w.externals.length === 0 && <div className="note">内置队员已经都在了，开工时 Yip 按活挑人</div>}
      {w.externals.map((e) => (
        <label key={e.id} className={`wl-card ${on[e.id] ? "on" : ""}`}>
          <img src={avatarOf(e.id)} alt="" />
          <span className="wl-t"><b>{e.name}</b><small>{e.introduction}</small></span>
          <input type="checkbox" checked={!!on[e.id]} onChange={(x) => setOn({ ...on, [e.id]: x.target.checked })} />
        </label>
      ))}
      {w.externals.length > 0 && <small className="note">勾上的上岗，Yip 派活时会考虑它们；内置队员已经都在</small>}
    </div>,
  ];

  return (
    <div className="overlay">
      <div className="sheet wl" role="dialog" aria-modal="true" aria-label="欢迎">
        <div className="sheet-head">
          <h2>{STEPS[i][1]}</h2>
          <span className="sp" />
          {w.configured && <button className="btn sm" onClick={() => finish(true)}>在对话里聊着配</button>}
        </div>
        <div className="sheet-body">
          <div className="wl-top">
            <Art name={STEPS[i][0]} size={72} />
            <ol className="wl-dots">{STEPS.map((s, k) => <li key={s[1]} className={k === i ? "on" : k < i ? "done" : ""} />)}</ol>
          </div>
          {body[i]}
        </div>
        <div className="sheet-foot acts">
          {i > 0 && <button className="btn" onClick={() => setI(i - 1)}>上一步</button>}
          <span className={`note ${note.cls}`}>{note.text}</span>
          <span className="sp" />
          <button className="btn" onClick={() => next(true)}>{last ? "先不配" : "跳过"}</button>
          <button className="btn p" disabled={!!busy} onClick={() => next(false)}>{last ? "开始用" : "下一步"}</button>
        </div>
      </div>
    </div>
  );
}
