// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 第一次见面：四步现代引导（选搭档、接大脑、定边界与手机连接、选队员），每步均可跳过或自由切换；
// 配好模型后右上角支持「在对话里聊着配」。
import { useEffect, useState } from "react";
import { api, rawUrl } from "../api";
import { pickFolder } from "../tauri";
import type { Soul } from "../types";
import icon from "../assets/icon.webp";
import { avatarOf } from "./Avatar";
import { MODES } from "./Composer";
import { TONES } from "./Settings";

interface Ext { id: string; name: string; avatar: string; enabled: boolean; introduction: string; default_on: boolean }
interface Preset {
  id: "gentle" | "smart" | "sweet" | "steady_m" | "warm_m" | "bright_m";
  name: string;
  gender?: "female" | "male";
  label: string;
  sub: string;
  tone: Soul["tone"];
  voice: string;
  desc: string;
}
interface CapRow { slot: string; title: string; ok: boolean; who: string }
interface W {
  show: boolean;
  configured: boolean;
  named: boolean;
  soul: Soul;
  workspace: string;
  approval: string;
  local: { switchboard: boolean; ollama: string[] };
  externals: Ext[];
  human_presets?: Preset[];
  xfyun_ready?: boolean;
  wechat_connected?: boolean;
  caps_ready?: CapRow[];
}

const STEPS = [
  { key: "soul", title: "选搭档" },
  { key: "model", title: "接大脑" },
  { key: "work", title: "定边界" },
  { key: "team", title: "选队员" },
] as const;

export function Welcome({
  start = 0,
  onDone,
  onOpenModel,
  onOpenRemote,
}: {
  start?: number;
  onDone: () => void;
  onOpenModel: () => void;
  onOpenRemote?: () => void;
}) {
  const [w, setW] = useState<W | null>(null);
  const [i, setI] = useState(start);
  const [soul, setSoul] = useState<Pick<Soul, "name" | "call_me" | "tone" | "appearance_kind" | "human_preset" | "appearance_desc">>({
    name: "",
    call_me: "",
    tone: "steady",
    appearance_kind: "mascot",
    human_preset: "gentle",
    appearance_desc: "",
  });
  const [ws, setWs] = useState("");
  const [mode, setMode] = useState("auto");
  const [on, setOn] = useState<Record<string, boolean>>({});
  const [busy, setBusy] = useState("");
  const [refVer, setRefVer] = useState(0);
  const [customRefs, setCustomRefs] = useState<Record<string, boolean>>({});
  const [note, setNote] = useState({ cls: "", text: "" });

  const load = () => api<W>("/api/welcome").then((r) => {
    setW(r);
    setSoul({
      name: r.soul.name || "",
      call_me: r.soul.call_me || "",
      tone: r.soul.tone || "steady",
      appearance_kind: r.soul.appearance_kind || "mascot",
      human_preset: r.soul.human_preset || "gentle",
      appearance_desc: r.soul.appearance_desc || "",
    });
    setWs(r.workspace);
    setMode(r.approval);
    setOn(Object.fromEntries(r.externals.map((e) => [e.id, e.enabled || e.default_on])));
    api<{ custom_refs?: { human_by_preset?: { custom?: Record<string, boolean> } } }>("/api/soul/examples?kind=human&preset=custom")
      .then((ex) => setCustomRefs(ex.custom_refs?.human_by_preset?.custom || {}))
      .catch(() => {});
  });

  useEffect(() => {
    load().catch(() => onDone());
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!w) return null;
  const last = i === STEPS.length - 1;
  const curKind = soul.appearance_kind || "mascot";
  const curPreset = soul.human_preset || "gentle";
  const isCustomHuman = curKind === "human" && curPreset === "custom";
  const presets = w.human_presets || [];
  const activePreset = presets.find((p) => p.id === curPreset);
  const drawReady = Boolean(w.caps_ready?.find((c) => c.slot === "draw")?.ok);

  function pickPreset(pr: Preset) {
    const presetNames = new Set(["", "Yip", ...presets.map((x) => x.name)]);
    setSoul((prev) => ({
      ...prev,
      appearance_kind: "human",
      human_preset: pr.id,
      name: presetNames.has((prev.name || "").trim()) ? pr.name : prev.name,
      tone: pr.tone || prev.tone,
      appearance_desc: pr.desc,
    }));
  }

  function pickCustom() {
    const presetNames = new Set(presets.map((x) => x.name));
    setSoul((prev) => ({
      ...prev,
      appearance_kind: "human",
      human_preset: "custom",
      name: presetNames.has((prev.name || "").trim()) ? "" : prev.name,
    }));
  }

  async function uploadCustomRef(slot: "front" | "full" | "side", file: File) {
    setBusy(`ref-${slot}`);
    setNote({ cls: "", text: "正在上传参考图…" });
    try {
      const fd = new FormData();
      fd.append("file", file, file.name || `${slot}.png`);
      await api(`/api/soul/refs/${slot}?kind=human&preset=custom`, { method: "POST", body: fd });
      setCustomRefs((prev) => ({ ...prev, [slot]: true }));
      setRefVer((v) => v + 1);
      setNote({ cls: "ok", text: "参考图已上传" });
    } catch (e) {
      setNote({ cls: "bad", text: `上传失败：${(e as Error).message}` });
    } finally {
      setBusy("");
    }
  }

  async function generateCustomSet() {
    setBusy("gen");
    setNote({ cls: "", text: "正在按描述 AI 生成三视图（约 30 秒）…" });
    try {
      const r = await api<{ ok: boolean; error?: string }>("/api/soul/human/generate", {
        method: "POST",
        body: { human_preset: "custom", appearance_desc: soul.appearance_desc || "" },
      });
      if (r.ok) {
        setCustomRefs({ front: true, full: true, side: true });
        setRefVer((v) => v + 1);
        setNote({ cls: "ok", text: "三视图已生成" });
      } else {
        setNote({ cls: "bad", text: r.error || "生成失败" });
      }
    } finally {
      setBusy("");
    }
  }

  async function useLocal(use: "switchboard" | "ollama") {
    setBusy(use);
    setNote({ cls: "", text: "正在连…" });
    try {
      const r = await api<{ ok: boolean; error: string }>("/api/welcome/model", { body: { use } });
      setNote(r.ok ? { cls: "ok", text: "已连上" } : { cls: "bad", text: `没连上：${r.error}` });
      const nw = await api<W>("/api/welcome");
      setW(nw);
    } catch (e) {
      setNote({ cls: "bad", text: `没连上：${(e as Error).message}` });
    } finally {
      setBusy("");
    }
  }

  async function saveStep(): Promise<void> {
    if (i === 0) {
      await api("/api/settings", { method: "PUT", body: { yip: { soul: { ...soul, asked: true } } } });
      if (curKind === "human" && w!.xfyun_ready && activePreset?.voice) {
        await api("/api/caps/services/xfyun-tts/secrets", { method: "PUT", body: { secrets: { default_vcn: activePreset.voice } } }).catch(() => {});
        await api("/api/caps/slots", { method: "PUT", body: { speak: `xfyun-tts:${activePreset.voice}` } }).catch(() => {});
      }
      window.dispatchEvent(new Event("yip:settings"));
    }
    if (i === 2) {
      await api("/api/settings", { method: "PUT", body: { yip: { workspace: ws, approval: mode } } });
      window.dispatchEvent(new Event("yip:settings"));
    }
    if (i === 3) {
      for (const e of w!.externals) {
        if (!!on[e.id] !== e.enabled) {
          await api(`/api/external-agents/${e.id}`, { method: "PUT", body: { enabled: !!on[e.id] } });
        }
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

  const avatarSrc = curKind === "human"
    ? (isCustomHuman
        ? (customRefs.front ? rawUrl(`/api/soul/refs/front?kind=human&preset=custom&v=${refVer}`) : icon)
        : rawUrl(`/api/soul/refs/front?kind=human&preset=${curPreset}`))
    : icon;

  return (
    <div className="overlay">
      <div className="sheet wl wl-v2" role="dialog" aria-modal="true" aria-label="欢迎使用 Yip">
        <div className="sheet-head wl-head">
          <div className="wl-steps" role="tablist">
            {STEPS.map((st, idx) => (
              <button
                key={st.key}
                type="button"
                role="tab"
                aria-selected={idx === i}
                className={`wl-step ${idx === i ? "on" : idx < i ? "done" : ""}`}
                onClick={() => setI(idx)}
              >
                <span className="wl-step-n">{idx + 1}</span>
                <span>{st.title}</span>
              </button>
            ))}
          </div>
          <span className="sp" />
          {w.configured && (
            <button type="button" className="btn sm" onClick={() => void finish(true)}>在对话里聊着配</button>
          )}
        </div>

        <div className="sheet-body wl-body">
          {i === 0 && (
            <div className="wl-pane">
              <div className="wl-hero">
                <img src={avatarSrc} alt="" className="wl-hero-av" />
                <div className="wl-hero-info">
                  <h3>{soul.name || (curKind === "human" && activePreset ? activePreset.name : "Yip")}</h3>
                  <div className="seg" style={{ justifySelf: "start" }}>
                    <button
                      type="button"
                      className={curKind === "mascot" ? "on" : ""}
                      onClick={() => {
                        const presetNames = new Set(presets.map((x) => x.name));
                        setSoul((prev) => ({
                          ...prev,
                          appearance_kind: "mascot",
                          name: presetNames.has((prev.name || "").trim()) ? "" : prev.name,
                        }));
                      }}
                    >
                      吉祥物（茉莉）
                    </button>
                    <button
                      type="button"
                      className={curKind === "human" ? "on" : ""}
                      onClick={() => {
                        const first = activePreset || presets[0];
                        if (first) pickPreset(first);
                        else setSoul((prev) => ({ ...prev, appearance_kind: "human" }));
                      }}
                    >
                      真人形象
                    </button>
                  </div>
                </div>
              </div>

              {curKind === "human" && presets.length > 0 && (
                <div className="wl-preset-grid">
                  {presets.map((pr) => (
                    <button
                      key={pr.id}
                      type="button"
                      className={`wl-preset ${curPreset === pr.id ? "on" : ""}`}
                      onClick={() => pickPreset(pr)}
                    >
                      <img src={rawUrl(`/api/soul/refs/front?kind=human&preset=${pr.id}`)} alt={pr.name} />
                      <div>
                        <b>{pr.name}</b>
                        <small>{pr.label}</small>
                      </div>
                    </button>
                  ))}
                  <button
                    type="button"
                    className={`wl-preset ${isCustomHuman ? "on" : ""}`}
                    onClick={pickCustom}
                  >
                    {customRefs.front ? (
                      <img src={rawUrl(`/api/soul/refs/front?kind=human&preset=custom&v=${refVer}`)} alt="自定义" />
                    ) : (
                      <div className="wl-preset-ph" aria-hidden="true">
                        <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round">
                          <path d="M8 3v10M3 8h10" />
                        </svg>
                      </div>
                    )}
                    <div>
                      <b>自定义</b>
                      <small>传照片或 AI 生成</small>
                    </div>
                  </button>
                </div>
              )}

              {isCustomHuman && (
                <div className="wl-custom-box">
                  <div className="wl-custom-refs">
                    {([["front", "正面"], ["full", "全身"], ["side", "侧面"]] as const).map(([slot, label]) => (
                      <label key={slot} className="wl-custom-ref" title={`点一下上传${label}照片`}>
                        {customRefs[slot] ? (
                          <img src={rawUrl(`/api/soul/refs/${slot}?kind=human&preset=custom&v=${refVer}`)} alt={label} />
                        ) : (
                          <span className="wl-custom-empty">
                            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round">
                              <path d="M8 3v10M3 8h10" />
                            </svg>
                            <small>{label}</small>
                          </span>
                        )}
                        <input
                          type="file"
                          accept="image/*"
                          style={{ display: "none" }}
                          onChange={(e) => {
                            const f = e.target.files?.[0];
                            if (f) void uploadCustomRef(slot, f);
                          }}
                        />
                      </label>
                    ))}
                  </div>
                  <div className="wl-custom-desc">
                    <textarea
                      className="input"
                      rows={2}
                      value={soul.appearance_desc || ""}
                      onChange={(e) => setSoul({ ...soul, appearance_desc: e.target.value })}
                      placeholder="描述你想要的形象、发型和穿搭（选填，也可直接传左侧照片）"
                    />
                    {drawReady && (
                      <button type="button" className="btn sm" disabled={!!busy} onClick={() => void generateCustomSet()}>
                        {busy === "gen" ? "正在生成…" : "按描述 AI 生成三视图"}
                      </button>
                    )}
                  </div>
                </div>
              )}

              <div className="grid2">
                <label className="field">
                  <span>叫它什么</span>
                  <input
                    className="input"
                    maxLength={8}
                    value={soul.name}
                    onChange={(e) => setSoul({ ...soul, name: e.target.value })}
                    placeholder="Yip"
                  />
                </label>
                <label className="field">
                  <span>它怎么称呼你</span>
                  <input
                    className="input"
                    maxLength={8}
                    value={soul.call_me}
                    onChange={(e) => setSoul({ ...soul, call_me: e.target.value })}
                    placeholder="不填就不刻意称呼"
                  />
                </label>
              </div>

              <div className="field" style={{ marginBottom: 0 }}>
                <span>说话性格</span>
                <div className="seg big" style={{ justifySelf: "start" }}>
                  {TONES.map(([v, label]) => (
                    <button key={v} type="button" className={soul.tone === v ? "on" : ""} onClick={() => setSoul({ ...soul, tone: v })}>
                      {label}
                    </button>
                  ))}
                </div>
                <small>{TONES.find((t) => t[0] === soul.tone)?.[2]}</small>
              </div>
            </div>
          )}

          {i === 1 && (
            <div className="wl-pane">
              {(w.caps_ready?.length || 0) > 0 && (
                <div className="wl-cap-pills">
                  {w.caps_ready!.map((c) => (
                    <span key={c.slot} className={`wl-cap-pill ${c.ok ? "ok" : ""}`}>
                      <i className={`dot ${c.ok ? "ok" : ""}`} />
                      <b>{c.title}</b>
                    </span>
                  ))}
                </div>
              )}

              <div className="wl-cards">
                {w.configured && <div className="note ok">大脑模型已就绪，可以直接点下一步；想补配语音、自拍或联网搜索可点下方配置</div>}
                {w.local.switchboard && (
                  <button type="button" className="wl-card" disabled={!!busy} onClick={() => void useLocal("switchboard")}>
                    <span className="wl-t"><b>Switchboard</b><small>本机已装，按难易自动挑模型</small></span>
                    <span className="btn sm p">{busy === "switchboard" ? "正在连…" : "用它"}</span>
                  </button>
                )}
                {w.local.ollama.length > 0 && (
                  <button type="button" className="wl-card" disabled={!!busy} onClick={() => void useLocal("ollama")}>
                    <span className="wl-t"><b>Ollama（本机）</b><small>已拉取 {w.local.ollama[0]}，离线免费</small></span>
                    <span className="btn sm p">{busy === "ollama" ? "正在连…" : "用它"}</span>
                  </button>
                )}
                <button type="button" className="wl-card" onClick={onOpenModel}>
                  <span className="wl-t">
                    <b>配置模型与多模态能力</b>
                    <small>DeepSeek、豆包、Kimi、通义、讯飞语音、联网搜索等一站配齐</small>
                  </span>
                  <span className="btn sm">去配置</span>
                </button>
              </div>
            </div>
          )}

          {i === 2 && (
            <div className="wl-pane">
              <div className="field">
                <span>工作文件夹（队员只在这里面读写）</span>
                <div className="wl-row">
                  <input className="input" value={ws} onChange={(e) => setWs(e.target.value)} />
                  <button type="button" className="btn" onClick={async () => { const d = await pickFolder(); if (d) setWs(d); }}>选…</button>
                </div>
              </div>

              <div className="field">
                <span>动手前要不要问</span>
                <div className="seg big" style={{ justifySelf: "start" }}>
                  {MODES.map(([v, label]) => (
                    <button key={v} type="button" className={mode === v ? "on" : ""} onClick={() => setMode(v)}>
                      {label}
                    </button>
                  ))}
                </div>
                <small>{MODES.find((m) => m[0] === mode)?.[2]}；发邮件任何模式都先问你</small>
              </div>

              <div className="wl-remote-box">
                <div className="wl-t">
                  <b>
                    <i className={`dot ${w.wechat_connected ? "ok" : ""}`} style={{ marginRight: 6 }} />
                    微信远程对话
                  </b>
                  <small>
                    {w.wechat_connected
                      ? "已连接手机微信，出门在外可直接发消息、收文件和批条子"
                      : "扫码绑定后，用手机微信就能随时遥控电脑上的 Yip 干活"}
                  </small>
                </div>
                {onOpenRemote && (
                  <button type="button" className="btn sm" onClick={onOpenRemote}>
                    {w.wechat_connected ? "管理" : "去扫码连手机"}
                  </button>
                )}
              </div>
            </div>
          )}

          {i === 3 && (
            <div className="wl-pane">
              <div className="wl-cards">
                <div className="note">内置队员（调研、写作、数据、代码、剪辑等）已经就位，下面勾选本机已装的外部工具</div>
                {w.externals.length === 0 && (
                  <div className="note">暂未检测到外部工具，之后随时可以在左侧「队员」页接入</div>
                )}
                {w.externals.map((e) => (
                  <label key={e.id} className={`wl-card ${on[e.id] ? "on" : ""}`}>
                    <img src={avatarOf(e.id)} alt="" />
                    <span className="wl-t"><b>{e.name}</b><small>{e.introduction}</small></span>
                    <input
                      type="checkbox"
                      checked={!!on[e.id]}
                      onChange={(x) => setOn({ ...on, [e.id]: x.target.checked })}
                    />
                  </label>
                ))}
              </div>
            </div>
          )}
        </div>

        <div className="sheet-foot acts">
          <span className="wl-brand">iML Studio 出品</span>
          {note.text && <span className={`note ${note.cls}`}>{note.text}</span>}
          <span className="sp" />
          {i > 0 && <button type="button" className="btn" onClick={() => setI(i - 1)}>上一步</button>}
          <button type="button" className="btn" onClick={() => void next(true)}>{last ? "先不配" : "跳过"}</button>
          <button type="button" className="btn p" disabled={!!busy} onClick={() => void next(false)}>{last ? "开始用" : "下一步"}</button>
        </div>
      </div>
    </div>
  );
}
