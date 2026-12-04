// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 全屏设置中心：Yip 形象、模型与能力、远程连接（微信扫码对话/飞书/邮箱）、干活与安全、外观与关于。全程即时保存或测通即存。
import { useCallback, useEffect, useRef, useState } from "react";
import { api, rawUrl } from "../api";
import { pickFolder } from "../tauri";
import type { FeishuConfig, MailConfig, Settings as S, Soul, WeChatConfig, YipSettings } from "../types";
import { MODES } from "./Composer";
import { Art, type ArtName } from "./Art";
import { Icon } from "./Icon";
import { MailLogo } from "./Logo";
import { AudioPlayer } from "./MediaPlayer";
import { ModelCaps } from "./ModelCaps";
import icon from "../assets/icon.webp";

export type SettingsTab = "soul" | "model" | "remote" | "work" | "about";
export type LegacySettingsTab = SettingsTab | "general" | "mail" | "feishu" | "wechat";

export function normalizeSettingsTab(t?: LegacySettingsTab | null): SettingsTab {
  if (!t) return "soul";
  if (t === "general") return "work";
  if (t === "mail" || t === "feishu" || t === "wechat") return "remote";
  return t;
}

export const TONES: [Soul["tone"], string, string][] = [
  ["steady", "干练", "话少、准、利落，该关心时说一句"],
  ["warm", "温和", "语气软一点，多一句体贴"],
  ["cheeky", "嘴欠心软", "熟了偶尔怼一句，下一句就软回来"],
];
const RELS: [Soul["relation"], string][] = [["assistant", "助理"], ["partner", "搭档"], ["friend", "朋友"]];
const EMOJI: [Soul["emoji"], string][] = [["few", "偶尔"], ["none", "不用"]];

const NAV: [SettingsTab, string, ArtName, string][] = [
  ["soul", "spark", "soul", "Yip 形象"],
  ["model", "cpu", "model", "模型与能力"],
  ["remote", "chat", "approval", "远程连接"],
  ["work", "folder", "team", "干活与安全"],
  ["about", "info", "info", "外观与关于"],
];

export function SettingsPage({ settings, initial = "soul", onClose, onSaved }: {
  settings: S;
  initial?: LegacySettingsTab;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [tab, setTab] = useState<SettingsTab>(() => normalizeSettingsTab(initial));
  const [savedToast, setSavedToast] = useState("");
  const toastTimer = useRef<number>(0);

  useEffect(() => {
    setTab(normalizeSettingsTab(initial));
  }, [initial]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented && !e.isComposing) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const flashSaved = useCallback((msg = "已自动保存") => {
    window.clearTimeout(toastTimer.current);
    setSavedToast(msg);
    toastTimer.current = window.setTimeout(() => setSavedToast(""), 2000);
  }, []);

  const wxOnline = Boolean(settings.wechat?.connected);
  const fsOnline = Boolean(settings.feishu?.connected);
  const remoteActive = wxOnline || fsOnline || Boolean(settings.mail?.address);
  const brainOk = settings.status?.state === "ok" || settings.configured;
  const shortWs = (settings.yip?.workspace || "~/Documents/Yip").replace(/^\/Users\/[^/]+/, "~");
  const curMode = MODES.find(([m]) => m === settings.yip?.approval)?.[1] || "自动";

  return (
    <section className="page stg-page">
      <div className="ph stg-head" data-tauri-drag-region>
        <h1>设置</h1>
        <div className="stg-pills">
          <button type="button" className="stg-pill" onClick={() => setTab("model")}>
            <i className={`dot ${brainOk ? "ok" : "warn"}`} />
            <span>大脑 · {settings.model_name || "还没接"}</span>
          </button>
          <button type="button" className="stg-pill" onClick={() => setTab("remote")}>
            <i className={`dot ${wxOnline ? "ok" : ""}`} />
            <span>微信 · {wxOnline ? "在线" : settings.wechat?.paired ? "待重连" : "未连"}</span>
          </button>
          <button type="button" className="stg-pill" onClick={() => setTab("work")}>
            <span>{shortWs} · {curMode}</span>
          </button>
        </div>
        <span className="sp" data-tauri-drag-region />
        {savedToast && <span className="stg-toast">✓ {savedToast}</span>}
        <button type="button" className="btn sm" onClick={onClose} title="Esc">返回对话</button>
      </div>

      <div className="stg-shell">
        <nav className="stg-nav">
          {NAV.map(([t, ic, art, label]) => (
            <button key={t} type="button" className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
              <Icon name={ic} />
              <Art name={art} size={20} />
              <span>{label}</span>
              {t === "remote" && remoteActive && <i className={`stg-nav-dot ${wxOnline || fsOnline ? "ok" : ""}`} />}
            </button>
          ))}
        </nav>

        <div className="stg-body">
          {tab === "soul" && (
            <SoulSection
              y={settings.yip}
              onSaved={onSaved}
              onFlash={flashSaved}
              onJumpModel={() => setTab("model")}
            />
          )}
          {tab === "model" && (
            <ModelCaps s={settings} onSaved={onSaved} onFlashSaved={flashSaved} />
          )}
          {tab === "remote" && (
            <RemoteSection
              wechatCfg={settings.wechat || {}}
              feishuCfg={settings.feishu || {}}
              mailCfg={settings.mail || {}}
              onSaved={onSaved}
              onFlash={flashSaved}
            />
          )}
          {tab === "work" && (
            <WorkSection
              y={settings.yip}
              sdkWhy={settings.sdk_why || ""}
              onSaved={onSaved}
              onFlash={flashSaved}
            />
          )}
          {tab === "about" && (
            <AboutSection y={settings.yip} onSaved={onSaved} onFlash={flashSaved} />
          )}
        </div>
      </div>
    </section>
  );
}

const DEFAULT_MASCOT_DESC = "绘本毛绒质感，一只奶茶色的草原犬鼠，圆脸大眼，头顶别一朵白色茉莉花；干活时戴一副墨绿色头戴耳机";
const DEFAULT_HUMAN_DESC = "真实自然人像摄影质感，24岁左右的清秀中国年轻女生，五官精致柔和、清透鹅蛋脸，清澈灵动的杏眼带温柔浅笑，蓬松柔顺的黑茶色微卷披肩长发，通透自然淡妆，真实细腻肌肤纹理，穿米白色软糯针织开衫内搭浅杏色圆领衫，温暖自然光，生活感真实抓拍，无网红滤镜塑料感";
const OLD_GENERIC_HUMAN = "自然写实人像，温和干练的年轻职场助手，干净日常穿搭，自然光";

/* ---------------- 1. Yip 形象与性格 ---------------- */
function SoulSection({ y, onSaved, onFlash, onJumpModel }: {
  y: YipSettings;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
  onJumpModel: () => void;
}) {
  const makeInit = (ys: YipSettings): Soul => {
    const merged: Soul = {
      name: "", call_me: "", tone: "steady", relation: "assistant", emoji: "few", intro: "", proactive: false,
      appearance_kind: "mascot",
      appearance_desc: DEFAULT_MASCOT_DESC,
      selfie_on_ask: true, selfie_proactive: false, selfie_on_deliver: false, voice_proactive: false,
      ...ys.soul,
    };
    if (merged.appearance_kind === "human" && (!merged.appearance_desc || merged.appearance_desc === OLD_GENERIC_HUMAN)) {
      merged.appearance_desc = DEFAULT_HUMAN_DESC;
    }
    return merged;
  };

  const [f, setF] = useState<Soul>(() => makeInit(y));
  const [ globalNote, setGlobalNote ] = useState(y.note || "");
  const [avVer, setAvVer] = useState(0);
  const [refVer, setRefVer] = useState(0);
  const [tryingSelfie, setTryingSelfie] = useState(false);
  const [generatingHuman, setGeneratingHuman] = useState(false);
  const [tryingVoice, setTryingVoice] = useState(false);
  const [voiceAudioUrl, setVoiceAudioUrl] = useState("");
  const [statusMsg, setStatusMsg] = useState<{ cls: string; text: string }>({ cls: "", text: "" });
  const [info, setInfo] = useState<{
    examples: Record<string, [string, string[]][]>;
    rules: string[];
    rule_items?: { id: number; content: string }[];
    speak_who: string;
    speak_ref?: string;
    speak_state?: string;
    xfyun_ready?: boolean;
    xfyun_voices?: ({ id: string; label: string; note: string; gender?: "female" | "male" } | [string, string, string])[];
    xfyun_speed?: number;
    human_presets?: { id: "gentle" | "smart" | "sweet" | "steady_m" | "warm_m" | "bright_m"; name: string; gender?: "female" | "male"; label: string; sub: string; tone: Soul["tone"]; voice: string; desc: string }[];
    has_custom_avatar?: { mascot?: boolean; human?: boolean };
    custom_refs: Record<string, any>;
    recent_selfies?: string[];
  } | null>(null);

  const debounceRef = useRef<number>(0);
  const curKind = (f.appearance_kind || "mascot") as "mascot" | "human";
  const curPreset = (f.human_preset || "gentle") as "gentle" | "smart" | "sweet" | "steady_m" | "warm_m" | "bright_m" | "custom";
  const isBuiltinHuman = curKind === "human" && curPreset !== "custom";
  const isCustomHuman = curKind === "human" && curPreset === "custom";
  const hasCustomAv = Boolean(info?.has_custom_avatar?.[curKind]);
  const hasCustomFront = Boolean(info?.custom_refs?.human_by_preset?.custom?.front);
  const activePresetObj = info?.human_presets?.find((x) => x.id === curPreset);
  const [voiceGender, setVoiceGender] = useState<"all" | "female" | "male">("all");

  useEffect(() => {
    if (curKind === "human" && activePresetObj?.gender) {
      setVoiceGender(activePresetObj.gender);
    } else if (curKind !== "human" || curPreset === "custom") {
      setVoiceGender("all");
    }
  }, [curKind, curPreset, activePresetObj?.gender]);

  const loadInfo = useCallback((kind = curKind, preset = curPreset) => {
    api<typeof info>(`/api/soul/examples?kind=${encodeURIComponent(kind)}&preset=${encodeURIComponent(preset)}`)
      .then(setInfo)
      .catch(() => {});
  }, [curKind, curPreset]);

  useEffect(() => {
    loadInfo(curKind, curPreset);
  }, [refVer, avVer, curKind, curPreset, loadInfo]);

  // 后台静默预热预置角色的三视图与自拍预览图，切换角色零延迟不卡顿
  const preloadedRef = useRef(false);
  useEffect(() => {
    if (preloadedRef.current || !info?.human_presets?.length) return;
    preloadedRef.current = true;
    const urls: string[] = [];
    for (const pr of info.human_presets) {
      urls.push(
        rawUrl(`/api/soul/refs/front?kind=human&preset=${pr.id}`),
        rawUrl(`/api/soul/refs/full?kind=human&preset=${pr.id}`),
        rawUrl(`/api/soul/refs/side?kind=human&preset=${pr.id}`),
        rawUrl(`/api/soul/selfie-sample/${pr.id}/1`),
        rawUrl(`/api/soul/selfie-sample/${pr.id}/2`),
        rawUrl(`/api/soul/selfie-sample/${pr.id}/3`),
        rawUrl(`/api/soul/selfie-sample/${pr.id}/4`),
      );
    }
    const timer = window.setTimeout(() => {
      for (const u of urls) {
        const img = new Image();
        img.decoding = "async";
        img.src = u;
      }
    }, 300);
    return () => window.clearTimeout(timer);
  }, [info?.human_presets]);

  async function persistSoul(nextSoul: Soul, nextNote?: string) {
    const body: any = { yip: { soul: nextSoul } };
    if (nextNote !== undefined) body.yip.note = nextNote;
    await api("/api/settings", { method: "PUT", body });
    onSaved();
    onFlash();
  }

  function updateImmediate<K extends keyof Soul>(k: K, v: Soul[K]) {
    const next = { ...f, [k]: v };
    setF(next);
    void persistSoul(next);
  }

  function updateDebounced<K extends keyof Soul>(k: K, v: Soul[K]) {
    const next = { ...f, [k]: v };
    setF(next);
    window.clearTimeout(debounceRef.current);
    debounceRef.current = window.setTimeout(() => void persistSoul(next), 500);
  }

  function updateNoteDebounced(v: string) {
    setGlobalNote(v);
    window.clearTimeout(debounceRef.current);
    debounceRef.current = window.setTimeout(() => void persistSoul(f, v), 500);
  }

  async function pickAvatar(file: File) {
    const fd = new FormData();
    fd.append("file", file, file.name || "avatar.png");
    const r = await api<{ ok: boolean; human_preset?: string }>(`/api/soul/avatar?kind=${curKind}&preset=${curKind === "human" ? "custom" : curPreset}`, { method: "POST", body: fd });
    if (curKind === "human" && r.human_preset === "custom" && curPreset !== "custom") {
      setF((prev) => ({ ...prev, human_preset: "custom" }));
    }
    setAvVer((v) => v + 1);
    onSaved();
    onFlash("头像已换好");
  }

  async function resetAvatar() {
    await api(`/api/soul/avatar?kind=${curKind}&preset=${curPreset}`, { method: "DELETE" });
    setAvVer((v) => v + 1);
    onSaved();
    onFlash("已恢复默认头像");
  }

  async function pickRef(slot: "front" | "full" | "side", file: File) {
    const fd = new FormData();
    fd.append("file", file, file.name || `${slot}.png`);
    const targetPreset = curKind === "human" ? "custom" : curPreset;
    await api(`/api/soul/refs/${slot}?kind=${curKind}&preset=${targetPreset}`, { method: "POST", body: fd });
    if (curKind === "human" && curPreset !== "custom") {
      setF((prev) => ({ ...prev, human_preset: "custom" }));
    }
    setRefVer((v) => v + 1);
    setAvVer((v) => v + 1);
    onSaved();
    onFlash("参考图已更新");
  }

  async function resetRef(slot: "front" | "full" | "side") {
    await api(`/api/soul/refs/${slot}?kind=${curKind}&preset=${curPreset}`, { method: "DELETE" });
    setRefVer((v) => v + 1);
    setAvVer((v) => v + 1);
    onSaved();
    onFlash(isCustomHuman ? "已移除该参考图" : "已恢复默认参考图");
  }

  async function generateNewHumanSet() {
    setGeneratingHuman(true);
    setStatusMsg({ cls: "", text: "正在按描述生成自定义角色的三角度写真（约 30 秒）…" });
    try {
      const r = await api<{ ok: boolean; error?: string }>("/api/soul/human/generate", {
        method: "POST",
        body: { human_preset: "custom", appearance_desc: f.appearance_desc || DEFAULT_HUMAN_DESC },
      });
      if (r.ok) {
        setF((prev) => ({ ...prev, appearance_kind: "human", human_preset: "custom" }));
        setRefVer((v) => v + 1);
        setAvVer((v) => v + 1);
        onSaved();
        onFlash("自定义角色三视图已生成");
        setStatusMsg({ cls: "ok", text: "自定义角色的三视图与头像已更新" });
      } else {
        setStatusMsg({ cls: "bad", text: r.error || "生成失败" });
      }
    } finally {
      setGeneratingHuman(false);
    }
  }

  async function pickCustomHuman() {
    const presetNames = new Set((info?.human_presets || []).map((x) => x.name));
    const next: Soul = {
      ...f,
      name: presetNames.has((f.name || "").trim()) ? "" : f.name,
      appearance_kind: "human",
      human_preset: "custom",
      appearance_desc: f.appearance_desc || DEFAULT_HUMAN_DESC,
    };
    setF(next);
    await persistSoul(next);
    setRefVer((v) => v + 1);
    setAvVer((v) => v + 1);
    loadInfo("human", "custom");
    onFlash("已切换为自定义角色");
  }

  async function pickHumanCharacter(pr: NonNullable<typeof info>["human_presets"] extends (infer T)[] | undefined ? T : never) {
    const presetNames = new Set(["", "Yip", ...(info?.human_presets || []).map((x) => x.name)]);
    const nextName = presetNames.has((f.name || "").trim()) ? pr.name : f.name;
    const next: Soul = {
      ...f,
      name: nextName,
      tone: pr.tone || f.tone,
      appearance_kind: "human",
      human_preset: pr.id,
      appearance_desc: pr.desc,
    };
    setF(next);
    // 立即乐观切到该角色的 4 张自拍预览图，无需等待网络保存完再换图
    setInfo((prev) => prev ? {
      ...prev,
      recent_selfies: [1, 2, 3, 4].map((i) => `/api/soul/selfie-sample/${pr.id}/${i}`),
    } : prev);
    onFlash(`已切换为「${pr.name}」`);

    const tasks: Promise<unknown>[] = [persistSoul(next)];
    if (info?.xfyun_ready && pr.voice) {
      tasks.push(
        api("/api/caps/services/xfyun-tts/secrets", { method: "PUT", body: { secrets: { default_vcn: pr.voice } } })
          .then(() => api("/api/caps/slots", { method: "PUT", body: { speak: `xfyun-tts:${pr.voice}` } }))
      );
    }
    await Promise.all(tasks);
    loadInfo("human", pr.id);
    onSaved();
  }

  async function previewVoice() {
    setTryingVoice(true);
    try {
      const r = await api<{ ok: boolean; error?: string; preview?: { url?: string } }>("/api/caps/try", { body: { target: "speak" } });
      if (r.ok && r.preview?.url) {
        setVoiceAudioUrl(r.preview.url);
        const a = new Audio(rawUrl(r.preview.url));
        void a.play();
      } else {
        setStatusMsg({ cls: "bad", text: r.error || "语音暂不可用" });
      }
    } finally {
      setTryingVoice(false);
    }
  }

  async function switchXfyunVoice(vcn: string) {
    await api("/api/caps/services/xfyun-tts/secrets", { method: "PUT", body: { secrets: { default_vcn: vcn } } });
    await api("/api/caps/slots", { method: "PUT", body: { speak: `xfyun-tts:${vcn}` } });
    loadInfo();
    onSaved();
    onFlash("音色已切换");
  }

  async function switchXfyunSpeed(sp: number) {
    await api("/api/caps/services/xfyun-tts/secrets", { method: "PUT", body: { secrets: { speed: String(sp) } } });
    loadInfo();
    onFlash("语速已更新");
  }

  async function removeRule(id: number) {
    await api(`/api/memories/${id}`, { method: "DELETE" });
    loadInfo();
    onFlash("已移除该规矩");
  }

  const examples = info?.examples?.[f.tone] || [];
  const curVcn = (info?.speak_ref || "").startsWith("xfyun-tts:") ? info!.speak_ref!.split(":")[1] : "";
  const relLabel = RELS.find((r) => r[0] === f.relation)?.[1] || "助理";
  const toneLabel = TONES.find((t) => t[0] === f.tone)?.[1] || "干练";

  return (
    <div className="stg-soul-grid">
      {/* 左侧固定名片预览卡 */}
      <aside className="stg-id-card">
        <div className="stg-av-wrap">
          <img
            src={
              isBuiltinHuman
                ? rawUrl(`/api/soul/avatar?kind=human&preset=${curPreset}`)
                : ((curKind === "human" && (hasCustomAv || hasCustomFront)) || (curKind === "mascot" && hasCustomAv))
                  ? rawUrl(`/api/soul/avatar?kind=${curKind}&preset=${curPreset}&v=${avVer}-${refVer}`)
                  : icon
            }
            alt=""
            className="stg-av"
          />
          {!isBuiltinHuman && (
            <div className="stg-av-acts">
              <label className="btn sm">
                换头像
                <input type="file" accept="image/*" style={{ display: "none" }} onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) void pickAvatar(file);
                }} />
              </label>
              {hasCustomAv && <button type="button" className="lk" onClick={() => void resetAvatar()}>恢复默认</button>}
            </div>
          )}
        </div>

        <div className="stg-id-title">
          <b>{f.name || "Yip"}</b>
          <span>{relLabel} · {toneLabel}</span>
        </div>

        <div className="stg-id-box">
          <div className="stg-id-lbl">当前声音</div>
          <div className="stg-id-row">
            <span className="ellipsis">{info?.speak_who || "还没接服务"}</span>
            {info?.speak_state === "ok" ? (
              <button type="button" className="btn sm" disabled={tryingVoice} onClick={() => void previewVoice()}>
                {tryingVoice ? "合成中…" : "试听"}
              </button>
            ) : (
              <button type="button" className="lk" onClick={onJumpModel}>去接服务 ›</button>
            )}
          </div>
          {voiceAudioUrl && (
            <div style={{ marginTop: 6 }}>
              <AudioPlayer compact src={rawUrl(voiceAudioUrl)} />
            </div>
          )}
        </div>

        <div className="stg-id-box">
          <div className="stg-id-row">
            <span className="stg-id-lbl" style={{ margin: 0 }}>自拍预览</span>
            <button type="button" className="btn sm" disabled={tryingSelfie} onClick={async () => {
              setTryingSelfie(true);
              setStatusMsg({ cls: "", text: "正在试拍…" });
              try {
                const r = await api<{ ok: boolean; url?: string; error?: string }>("/api/soul/selfie/try", { method: "POST" });
                setStatusMsg(r.ok ? { cls: "ok", text: "拍好啦" } : { cls: "bad", text: r.error || "没拍成" });
                if (r.ok) setRefVer((v) => v + 1);
              } finally {
                setTryingSelfie(false);
              }
            }}>{tryingSelfie ? "正在拍…" : "试拍一张"}</button>
          </div>
          {(info?.recent_selfies?.length || 0) > 0 ? (
            <div className="stg-selfie-grid">
              {info!.recent_selfies!.slice(0, 4).map((u, i) => (
                <a key={`${curKind}-${curPreset}-${i}-${u}`} href={rawUrl(u)} target="_blank" rel="noreferrer" title="点一下看大图">
                  <img src={rawUrl(u)} alt="" />
                </a>
              ))}
            </div>
          ) : (
            <small className="note">{isCustomHuman ? "上传参考图或生成三视图后，点「试拍一张」看效果" : "点「试拍一张」看看当前形象效果"}</small>
          )}
          {statusMsg.text && <small className={`note ${statusMsg.cls}`}>{statusMsg.text}</small>}
        </div>
      </aside>

      {/* 右侧详情区：4 张干净分区卡，全部自动保存 */}
      <div className="stg-main-col">
        <div className="stg-card">
          <div className="stg-card-hd"><b>称呼与语气</b></div>
          <div className="grid2">
            <label className="field">
              <span>它的名字</span>
              <input className="input" maxLength={8} value={f.name} onChange={(e) => updateDebounced("name", e.target.value)} placeholder="Yip" />
            </label>
            <label className="field">
              <span>它怎么称呼你</span>
              <input className="input" maxLength={8} value={f.call_me} onChange={(e) => updateDebounced("call_me", e.target.value)} placeholder="不填就不刻意称呼" />
            </label>
          </div>
          <div className="grid2">
            <div className="field">
              <span>你们的关系</span>
              <div className="seg" style={{ justifySelf: "start" }}>
                {RELS.map(([v, label]) => (
                  <button key={v} type="button" className={f.relation === v ? "on" : ""} onClick={() => updateImmediate("relation", v)}>{label}</button>
                ))}
              </div>
            </div>
            <div className="field">
              <span>表情符号</span>
              <div className="seg" style={{ justifySelf: "start" }}>
                {EMOJI.map(([v, label]) => (
                  <button key={v} type="button" className={f.emoji === v ? "on" : ""} onClick={() => updateImmediate("emoji", v)}>{label}</button>
                ))}
              </div>
            </div>
          </div>
          <div className="field">
            <span>说话性格</span>
            <div className="seg big" style={{ justifySelf: "start" }}>
              {TONES.map(([v, label]) => (
                <button key={v} type="button" className={f.tone === v ? "on" : ""} onClick={() => updateImmediate("tone", v)}>{label}</button>
              ))}
            </div>
            <small>{TONES.find((t) => t[0] === f.tone)?.[2]}</small>
          </div>
          {examples.length > 0 && (
            <div className="soul-exs">
              {examples.map(([q, ans], i) => (
                <div key={i} className="soul-ex">
                  <div className="q">你：{q}</div>
                  {ans.map((a, j) => <div key={j} className="a">{a}</div>)}
                </div>
              ))}
            </div>
          )}
          <label className="field" style={{ marginTop: 12, marginBottom: 0 }}>
            <span>别人问起时的对外自我介绍</span>
            <textarea className="input" rows={2} value={f.intro} onChange={(e) => updateDebounced("intro", e.target.value)}
              placeholder="不填就简单说名字和能帮着干的活" />
          </label>
        </div>

        <div className="stg-card">
          <div className="stg-card-hd">
            <b>长相与自拍参考</b>
            {isCustomHuman && (
              <>
                <span className="sp" />
                <button
                  type="button"
                  className="btn sm p"
                  disabled={generatingHuman}
                  onClick={() => void generateNewHumanSet()}
                >
                  {generatingHuman ? "正在生成三视图…" : "按描述 AI 生成三视图"}
                </button>
              </>
            )}
          </div>
          <div className="field">
            <span>形象类型</span>
            <div className="seg big" style={{ justifySelf: "start" }}>
              <button type="button" className={curKind === "mascot" ? "on" : ""} onClick={() => {
                const presetNames = new Set((info?.human_presets || []).map((x) => x.name));
                const next: Soul = {
                  ...f,
                  name: presetNames.has((f.name || "").trim()) ? "" : f.name,
                  appearance_kind: "mascot",
                  appearance_desc: DEFAULT_MASCOT_DESC,
                };
                setF(next);
                void persistSoul(next);
                loadInfo("mascot", curPreset);
              }}>吉祥物（茉莉）</button>
              <button type="button" className={curKind === "human" ? "on" : ""} onClick={() => {
                if (curPreset === "custom") {
                  void pickCustomHuman();
                  return;
                }
                const prObj = (info?.human_presets || []).find((x) => x.id === curPreset) || info?.human_presets?.[0];
                if (prObj) {
                  void pickHumanCharacter(prObj);
                } else {
                  void pickCustomHuman();
                }
              }}>真人形象</button>
            </div>
          </div>
          {curKind === "human" && (info?.human_presets?.length || 0) > 0 && (
            <div className="field">
              <span>选择真人角色（预置角色保持原样，要传自己照片或 AI 定制请选「自定义」）</span>
              <div className="stg-role-cards">
                {info!.human_presets!.map((pr) => (
                  <button
                    key={pr.id}
                    type="button"
                    className={`stg-role-card ${curPreset === pr.id ? "on" : ""}`}
                    onClick={() => void pickHumanCharacter(pr)}
                  >
                    <img src={rawUrl(`/api/soul/refs/front?kind=human&preset=${pr.id}`)} alt={pr.name} />
                    <div>
                      <b>{pr.name}</b>
                      <span>{pr.label}</span>
                      <small>{pr.sub}</small>
                    </div>
                  </button>
                ))}
                <button
                  type="button"
                  className={`stg-role-card ${isCustomHuman ? "on" : ""}`}
                  onClick={() => void pickCustomHuman()}
                >
                  {hasCustomFront ? (
                    <img src={rawUrl(`/api/soul/refs/front?kind=human&preset=custom&v=${refVer}`)} alt="自定义" />
                  ) : (
                    <div className="stg-role-custom-ph" aria-hidden="true">
                      <svg width="18" height="18" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round">
                        <path d="M8 3v10M3 8h10" />
                      </svg>
                    </div>
                  )}
                  <div>
                    <b>自定义</b>
                    <span>上传照片或 AI 生成</span>
                    <small>独立槽位 · 不改预置角色</small>
                  </div>
                </button>
              </div>
            </div>
          )}
          <div className="field">
            <span>
              {isBuiltinHuman
                ? "三角度参考图（预置角色只读，每次自拍自动锁脸）"
                : "三角度参考图（点一下上传或更换照片，每次自拍自动带上锁脸）"}
            </span>
            <div className="soul-refs">
              {([["front", "正面"], ["full", "全身"], ["side", "侧面"]] as const).map(([slot, label]) => {
                const isCustomSlot = curKind === "human"
                  ? Boolean(info?.custom_refs?.human_by_preset?.[curPreset]?.[slot])
                  : Boolean(info?.custom_refs?.mascot?.[slot]);
                const hasImg = !isCustomHuman || isCustomSlot;
                return (
                  <div key={slot} className="soul-ref">
                    {isBuiltinHuman ? (
                      <div className="soul-ref-ro">
                        <img src={rawUrl(`/api/soul/refs/${slot}?kind=human&preset=${curPreset}`)} alt={label} />
                      </div>
                    ) : (
                      <label title={`点一下${hasImg ? "更换" : "上传"}${label}参考图`}>
                        {hasImg ? (
                          <img src={rawUrl(`/api/soul/refs/${slot}?kind=${curKind}&preset=${curPreset}&v=${refVer}`)} alt={label} />
                        ) : (
                          <span className="soul-ref-empty">
                            <svg width="18" height="18" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round">
                              <path d="M8 3v10M3 8h10" />
                            </svg>
                            <small>上传{label}</small>
                          </span>
                        )}
                        <input type="file" accept="image/*" style={{ display: "none" }} onChange={(e) => {
                          const file = e.target.files?.[0];
                          if (file) void pickRef(slot, file);
                        }} />
                      </label>
                    )}
                    <span>{label}</span>
                    {!isBuiltinHuman && isCustomSlot && (
                      <button type="button" className="lk" onClick={() => void resetRef(slot)}>
                        {isCustomHuman ? "清除" : "恢复默认"}
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          </div>
          <label className="field" style={{ marginBottom: 0 }}>
            <span>固定外貌与画风描述{isBuiltinHuman ? "（预置只读）" : ""}</span>
            <textarea
              className="input"
              rows={3}
              readOnly={isBuiltinHuman}
              value={f.appearance_desc || ""}
              onChange={(e) => {
                if (!isBuiltinHuman) updateDebounced("appearance_desc", e.target.value);
              }}
            />
          </label>
        </div>

        <div className="stg-card">
          <div className="stg-card-hd">
            <b>声音</b>
            <span className="sp" />
            {info?.xfyun_ready && (
              <div className="seg" style={{ marginRight: 8 }}>
                {([["female", "女声"], ["male", "男声"], ["all", "全部"]] as const).map(([g, label]) => (
                  <button
                    key={g}
                    type="button"
                    className={voiceGender === g ? "on" : ""}
                    onClick={() => setVoiceGender(g)}
                  >
                    {label}
                  </button>
                ))}
              </div>
            )}
            <button type="button" className="lk" onClick={onJumpModel}>管理语音服务 ›</button>
          </div>
          {info?.xfyun_ready && (info.xfyun_voices?.length || 0) > 0 ? (
            <>
              <div className="field">
                <span>音色角色（已按当前形象性别同步，点一下即换）</span>
                <div className="mchips">
                  {info.xfyun_voices!
                    .map((raw) => (Array.isArray(raw) ? { id: raw[0], label: raw[1], note: raw[2], gender: (raw[1].includes("男") || raw[2].includes("男")) ? "male" : "female" } : raw))
                    .filter((v) => voiceGender === "all" || (v.gender || "female") === voiceGender)
                    .map((v) => (
                      <button
                        key={v.id}
                        type="button"
                        className={curVcn === v.id ? "on" : ""}
                        onClick={() => void switchXfyunVoice(v.id)}
                      >
                        {v.label} · {v.note}
                      </button>
                    ))}
                </div>
              </div>
              <div className="field" style={{ marginBottom: 0 }}>
                <span>语速</span>
                <div className="seg" style={{ justifySelf: "start" }}>
                  {([{ value: 44, label: "稍慢" }, { value: 52, label: "标准" }, { value: 58, label: "稍快" }, { value: 66, label: "快" }]).map((sp) => (
                    <button
                      key={sp.value}
                      type="button"
                      className={Number(info.xfyun_speed || 58) === sp.value ? "on" : ""}
                      onClick={() => void switchXfyunSpeed(sp.value)}
                    >
                      {sp.label}
                    </button>
                  ))}
                </div>
              </div>
            </>
          ) : (
            <div className="note">
              当前语音：{info?.speak_who || "还没接语音合成服务"}。点右上角「管理语音服务」接上讯飞超拟人即可在这里随时换音色。
            </div>
          )}
        </div>

        <div className="stg-card">
          <div className="stg-card-hd"><b>相处习惯与长期规矩</b></div>
          <div className="stg-toggles">
            <label className="stg-switch-row">
              <div>
                <b>问在干嘛时带自拍</b>
                <small>画面对得上此刻正在做的事与钟点光线</small>
              </div>
              <input type="checkbox" checked={f.selfie_on_ask !== false} onChange={(e) => updateImmediate("selfie_on_ask", e.target.checked)} />
            </label>
            <label className="stg-switch-row">
              <div>
                <b>工作日白天偶尔主动找我</b>
                <small>一天最多两次，周末与下班后不打扰</small>
              </div>
              <input type="checkbox" checked={Boolean(f.proactive)} onChange={(e) => updateImmediate("proactive", e.target.checked)} />
            </label>
            <label className="stg-switch-row">
              <div>
                <b>主动找你时也带自拍</b>
                <small>一天最多两张</small>
              </div>
              <input type="checkbox" checked={Boolean(f.selfie_proactive)} onChange={(e) => updateImmediate("selfie_proactive", e.target.checked)} />
            </label>
            <label className="stg-switch-row">
              <div>
                <b>早晚问候主动发语音</b>
                <small>早安晚安或你说累了的时候，深夜静音</small>
              </div>
              <input type="checkbox" checked={Boolean(f.voice_proactive)} onChange={(e) => updateImmediate("voice_proactive", e.target.checked)} />
            </label>
          </div>

          <label className="field" style={{ marginTop: 14 }}>
            <span>给 Yip 的长期交代（拆活、汇总、聊天都会遵守）</span>
            <textarea className="input" rows={2} value={globalNote} onChange={(e) => updateNoteDebounced(e.target.value)}
              placeholder="比如：先结论后论据；数据标来源；给领导看的材料不写营销词" />
          </label>

          {(info?.rule_items?.length || 0) > 0 && (
            <div className="field" style={{ marginBottom: 0 }}>
              <span>你在对话里纠正过的规矩</span>
              <div className="stg-rule-list">
                {info!.rule_items!.map((it) => (
                  <div key={it.id} className="stg-rule-it">
                    <span>{it.content}</span>
                    <button type="button" className="icon-btn" title="删除这条规矩" onClick={() => void removeRule(it.id)}>
                      <Icon name="x" size={13} />
                    </button>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

/* ---------------- 3. 远程连接（微信扫码对话 + 飞书审批 + 邮箱） ---------------- */
interface MailPreset { id: string; name: string; imap: [string, number]; smtp: [string, number]; help: string }

function RemoteSection({ wechatCfg, feishuCfg, mailCfg, onSaved, onFlash }: {
  wechatCfg: WeChatConfig;
  feishuCfg: FeishuConfig;
  mailCfg: MailConfig;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  return (
    <div className="stg-stack">
      <WeChatCard cfg={wechatCfg} onSaved={onSaved} onFlash={onFlash} />
      <FeishuCard cfg={feishuCfg} onSaved={onSaved} onFlash={onFlash} />
      <MailCard cfg={mailCfg} onSaved={onSaved} onFlash={onFlash} />
    </div>
  );
}

function WeChatCard({ cfg, onSaved, onFlash }: {
  cfg: WeChatConfig;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const [st, setSt] = useState<WeChatConfig>(cfg);
  const [note, setNote] = useState<{ cls: string; text: string }>({ cls: "", text: "" });
  const [busyTest, setBusyTest] = useState(false);

  useEffect(() => {
    setSt(cfg);
  }, [cfg]);

  // 扫码期间自动轮询二维码状态，确认后立刻刷新全局状态
  const qrStatus = st.qr?.status || "idle";
  useEffect(() => {
    if (qrStatus !== "loading" && qrStatus !== "wait" && qrStatus !== "scanned") return;
    const id = window.setInterval(async () => {
      try {
        const next = await api<WeChatConfig>("/api/settings/wechat/status");
        setSt(next);
        if (next.qr?.status === "confirmed" || (next.paired && !cfg.paired)) {
          onSaved();
          onFlash("微信已连上");
        }
      } catch {
        // ignore transient poll error
      }
    }, 1400);
    return () => window.clearInterval(id);
  }, [qrStatus, cfg.paired, onSaved, onFlash]);

  async function startQr() {
    setNote({ cls: "", text: "" });
    const r = await api<WeChatConfig>("/api/settings/wechat/qr/start", { method: "POST" });
    setSt(r);
  }

  async function patchWx(patch: Partial<WeChatConfig>) {
    const next = { ...st, ...patch };
    setSt(next);
    const res = await api<S>("/api/settings", { method: "PUT", body: { wechat: patch } });
    if (res.wechat) setSt(res.wechat);
    onSaved();
    onFlash();
  }

  async function sendTest() {
    setBusyTest(true);
    setNote({ cls: "", text: "正在往微信发消息…" });
    try {
      const r = await api<{ ok: boolean; text?: string; error?: string }>("/api/settings/wechat/test", { method: "POST" });
      setNote(r.ok ? { cls: "ok", text: r.text || "已发到微信，手机上看看" } : { cls: "bad", text: r.error || "没发出去" });
    } finally {
      setBusyTest(false);
    }
  }

  async function disconnect() {
    try {
      const r = await api<WeChatConfig>("/api/settings/wechat", { method: "DELETE" });
      setSt(r);
      setNote({ cls: "", text: "已解除绑定，要再连扫码即可" });
      onSaved();
    } catch (e) {
      setNote({ cls: "bad", text: `解除绑定失败：${(e as Error).message}` });
    }
  }

  const showQrBox = qrStatus === "loading" || qrStatus === "wait" || qrStatus === "scanned" || qrStatus === "expired" || qrStatus === "error";

  return (
    <div className="stg-card stg-wx-card">
      <div className="stg-card-hd">
        <span className="stg-chan-badge wx">微信</span>
        <div>
          <b>微信远程对话</b>
          <small className="note" style={{ display: "block" }}>出门在外用手机微信直接跟 Yip 说话、派活、批条子、收做好的文件和自拍（免公网 IP）</small>
        </div>
        <span className="sp" />
        <span className={`cap-st ${st.connected ? "ok" : st.paired ? "warn" : "off"}`}>
          <i />
          <span>{st.connected ? "在线监听中" : st.paired ? (st.enabled === false ? "已暂停" : "重连中") : "未连接"}</span>
        </span>
      </div>

      {st.paired && !showQrBox ? (
        <>
          <div className="stg-toggles">
            <label className="stg-switch-row">
              <div>
                <b>启用微信远程对话</b>
                <small>账号标识：{st.account_id?.slice(0, 18) || "已绑定"}{st.owner_id ? ` · 主人已绑定` : " · 在微信发第一句话即绑定你本人"}</small>
              </div>
              <input type="checkbox" checked={st.enabled !== false} onChange={(e) => void patchWx({ enabled: e.target.checked })} />
            </label>
            <label className="stg-switch-row">
              <div>
                <b>做完的文件和自拍自动推回微信</b>
                <small>任务收尾产物（≤25 MB）、自拍图与小视频同步发到你手机上</small>
              </div>
              <input type="checkbox" checked={st.push_deliveries !== false} onChange={(e) => void patchWx({ push_deliveries: e.target.checked })} />
            </label>
            <label className="stg-switch-row">
              <div>
                <b>待确认审批同步发到微信</b>
                <small>直接回「允许」「本次都允许」或「不行」就能远程放行</small>
              </div>
              <input type="checkbox" checked={st.push_approvals !== false} onChange={(e) => void patchWx({ push_approvals: e.target.checked })} />
            </label>
          </div>
          {st.error && <div className="note bad" style={{ marginTop: 8 }}>{st.error}</div>}
          <div className="acts" style={{ marginTop: 12 }}>
            <button type="button" className="btn sm p" disabled={busyTest} onClick={() => void sendTest()}>
              {busyTest ? "发送中…" : "发条测试消息"}
            </button>
            <button type="button" className="btn sm" onClick={() => void startQr()}>换号重扫</button>
            <button type="button" className="btn sm" style={{ color: "var(--danger)" }} onClick={() => void disconnect()}>断开绑定</button>
            {note.text && <span className={`note ${note.cls}`}>{note.text}</span>}
          </div>
        </>
      ) : (
        <div className="stg-wx-connect">
          {showQrBox ? (
            <div className="stg-qr-box">
              {st.qr?.qr_image ? (
                <img src={st.qr.qr_image} alt="微信扫码" className="stg-qr-img" />
              ) : (
                <div className="stg-qr-placeholder">{qrStatus === "loading" ? "正在取码…" : "二维码未生成"}</div>
              )}
              <div className="stg-qr-info">
                <b>
                  {qrStatus === "scanned"
                    ? "✓ 已扫码，请在手机微信上点确认"
                    : qrStatus === "expired"
                      ? "二维码已过期"
                      : qrStatus === "error"
                        ? "获取二维码出错"
                        : "请打开手机微信扫一扫"}
                </b>
                <p className="note">
                  {st.qr?.error || "扫完在手机上点一下确认连接，连上后给它发第一句话即可随时远程对话和收文件。"}
                </p>
                <div className="acts">
                  <button type="button" className="btn sm p" onClick={() => void startQr()}>刷新二维码</button>
                  {st.qr?.qr_url && (
                    <a className="lk" href={st.qr.qr_url} target="_blank" rel="noreferrer">打不开码？点此打开链接</a>
                  )}
                </div>
              </div>
            </div>
          ) : (
            <div className="acts">
              <button type="button" className="btn p" onClick={() => void startQr()}>扫码连接微信</button>
              <span className="note">使用腾讯官方机器人通道，不用填密钥，扫一下就通</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function FeishuCard({ cfg, onSaved, onFlash }: {
  cfg: FeishuConfig;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const [f, setF] = useState<FeishuConfig>({ enabled: false, receive_id_type: "open_id", ...cfg });
  const [open, setOpen] = useState<boolean>(Boolean(cfg.enabled || cfg.app_id));
  const [note, setNote] = useState<{ cls: string; text: string }>({ cls: "", text: "" });
  const [busy, setBusy] = useState(false);

  const set = <K extends keyof FeishuConfig>(k: K, v: FeishuConfig[K]) => setF({ ...f, [k]: v });

  async function testAndSave() {
    setBusy(true);
    setNote({ cls: "", text: "正在保存并发测试卡片…" });
    try {
      const next = { ...f, enabled: true };
      setF(next);
      await api("/api/settings", { method: "PUT", body: { feishu: next } });
      const r = await api<{ ok: boolean; error?: string }>("/api/settings/feishu/test", { body: next });
      setNote(r.ok ? { cls: "ok", text: "已保存并发到飞书，去手机看看" } : { cls: "bad", text: `已保存配置，但发送未通：${r.error || "请检查凭证"}` });
      onSaved();
      if (r.ok) onFlash("飞书审批已启用");
    } catch (e) {
      setNote({ cls: "bad", text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function toggleEnabled(en: boolean) {
    const next = { ...f, enabled: en };
    setF(next);
    await api("/api/settings", { method: "PUT", body: { feishu: next } });
    onSaved();
    onFlash();
  }

  return (
    <div className="stg-card">
      <div className="stg-card-hd" style={{ cursor: "pointer" }} onClick={() => setOpen(!open)}>
        <span className="stg-chan-badge fs">飞书</span>
        <div>
          <b>飞书互动卡片审批</b>
          <small className="note" style={{ display: "block" }}>推送带按钮的审批卡片到飞书，免公网 IP 长连接</small>
        </div>
        <span className="sp" />
        <span className={`cap-st ${cfg.connected ? "ok" : cfg.enabled ? "warn" : "off"}`}>
          <i />
          <span>{cfg.connected ? "长连接在线" : cfg.error || (cfg.enabled ? "待连接" : "未启用")}</span>
        </span>
        <button type="button" className="lk">{open ? "收起" : "配置 ›"}</button>
      </div>

      {open && (
        <div style={{ marginTop: 12 }}>
          <label className="stg-switch-row" style={{ marginBottom: 12 }}>
            <div><b>启用飞书长连接审批</b></div>
            <input type="checkbox" checked={Boolean(f.enabled)} onChange={(e) => void toggleEnabled(e.target.checked)} />
          </label>
          <div className="grid2">
            <label className="field">
              <span>App ID</span>
              <input className="input" value={f.app_id || ""} onChange={(e) => set("app_id", e.target.value)} placeholder="cli_xxxxxxxx" />
            </label>
            <label className="field">
              <span>App Secret</span>
              <input className="input" type="password" autoComplete="off" value={f.app_secret || ""} onChange={(e) => set("app_secret", e.target.value)} />
            </label>
          </div>
          <div className="grid2">
            <label className="field">
              <span>接收类型</span>
              <select className="input" value={f.receive_id_type || "open_id"} onChange={(e) => set("receive_id_type", e.target.value as "open_id" | "chat_id")}>
                <option value="open_id">个人（open_id）</option>
                <option value="chat_id">群聊（chat_id）</option>
              </select>
            </label>
            <label className="field">
              <span>接收人 / 群 ID</span>
              <input className="input" value={f.receive_id || ""} onChange={(e) => set("receive_id", e.target.value)} placeholder="ou_xxx 或 oc_xxx" />
            </label>
          </div>
          <div className="acts">
            <button type="button" className="btn sm p" disabled={busy} onClick={() => void testAndSave()}>
              {busy ? "测试中…" : "发测试卡片并启用"}
            </button>
            <span className={`note ${note.cls}`}>{note.text}</span>
          </div>
        </div>
      )}
    </div>
  );
}

function MailCard({ cfg, onSaved, onFlash }: {
  cfg: MailConfig;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const [presets, setPresets] = useState<MailPreset[]>([]);
  const [f, setF] = useState<MailConfig>({ provider: "qq", imap_port: 993, smtp_port: 465, ...cfg });
  const [open, setOpen] = useState<boolean>(Boolean(cfg.address));
  const [more, setMore] = useState(f.provider === "custom");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ cls: string; text: string }>({ cls: "", text: "" });

  useEffect(() => { api<MailPreset[]>("/api/mail/presets").then(setPresets).catch(() => {}); }, []);

  const preset = presets.find((p) => p.id === f.provider);
  function pick(id: string) {
    const p = presets.find((x) => x.id === id);
    setF({ ...f, provider: id, imap_host: p?.imap[0] || "", imap_port: p?.imap[1] || 993, smtp_host: p?.smtp[0] || "", smtp_port: p?.smtp[1] || 465 });
    setMore(id === "custom");
  }
  const set = (k: keyof MailConfig) => (e: { target: { value: string } }) => setF({ ...f, [k]: k.endsWith("port") ? Number(e.target.value) : e.target.value });

  async function testAndSave() {
    setBusy(true);
    setNote({ cls: "", text: "正在测试连接…" });
    try {
      const r = await api<{ ok: boolean; text?: string; error?: string }>("/api/mail/test", { body: f });
      if (r.ok) {
        await api("/api/settings", { method: "PUT", body: { mail: f } });
        setNote({ cls: "ok", text: `${r.text || "连接成功"} · 已自动保存` });
        onSaved();
        onFlash("邮箱已连上");
      } else {
        setNote({ cls: "bad", text: r.error || "连不上，请检查授权码" });
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stg-card">
      <div className="stg-card-hd" style={{ cursor: "pointer" }} onClick={() => setOpen(!open)}>
        <span className="stg-chan-badge mail">邮箱</span>
        <div>
          <b>工作邮箱</b>
          <small className="note" style={{ display: "block" }}>队员可搜信、读信、起草邮件；真正发信前每封必先问你</small>
        </div>
        <span className="sp" />
        <span className={`cap-st ${cfg.address ? "ok" : "off"}`}>
          <i />
          <span>{cfg.address || "未接"}</span>
        </span>
        <button type="button" className="lk">{open ? "收起" : "配置 ›"}</button>
      </div>

      {open && (
        <div style={{ marginTop: 12 }}>
          <div className="pwall">
            {presets.map((p) => (
              <button key={p.id} type="button" className={`pcard ${f.provider === p.id ? "on" : ""}`} onClick={() => pick(p.id)}>
                <MailLogo id={p.id} />
                <span><b>{p.name}</b></span>
              </button>
            ))}
          </div>
          {preset?.help && <div className="note" style={{ marginBottom: 10 }}>{preset.help}</div>}
          <div className="grid2">
            <label className="field"><span>邮箱地址</span><input className="input" value={f.address || ""} onChange={set("address")} placeholder="name@qq.com" /></label>
            <label className="field"><span>授权码</span><input className="input" type="password" autoComplete="off" value={f.password || ""} onChange={set("password")} />
              <small>邮箱设置里生成的客户端授权码</small></label>
          </div>
          <label className="field"><span>发信署名</span><input className="input" value={f.name || ""} onChange={set("name")} placeholder="收件人看到的名字，可不填" /></label>
          {more ? (
            <div className="grid2">
              <label className="field"><span>收信服务器（IMAP）</span><input className="input" value={f.imap_host || ""} onChange={set("imap_host")} /></label>
              <label className="field"><span>端口</span><input className="input" type="number" value={f.imap_port || 993} onChange={set("imap_port")} /></label>
              <label className="field"><span>发信服务器（SMTP）</span><input className="input" value={f.smtp_host || ""} onChange={set("smtp_host")} /></label>
              <label className="field"><span>端口</span><input className="input" type="number" value={f.smtp_port || 465} onChange={set("smtp_port")} /></label>
            </div>
          ) : (
            <button type="button" className="lk" style={{ marginBottom: 12 }} onClick={() => setMore(true)}>自定义服务器地址 ›</button>
          )}
          <div className="acts">
            <button type="button" className="btn sm p" disabled={busy} onClick={() => void testAndSave()}>
              {busy ? "连接中…" : "测试并保存"}
            </button>
            <span className={`note ${note.cls}`}>{note.text}</span>
          </div>
        </div>
      )}
    </div>
  );
}

/* ---------------- 4. 干活与安全 ---------------- */
function WorkSection({ y, sdkWhy, onSaved, onFlash }: {
  y: YipSettings;
  sdkWhy: string;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const [f, setF] = useState<YipSettings>(y);
  const debounceRef = useRef<number>(0);

  useEffect(() => { setF(y); }, [y]);

  async function savePatch(next: YipSettings) {
    await api("/api/settings", { method: "PUT", body: { yip: next } });
    window.dispatchEvent(new Event("yip:settings"));
    onSaved();
    onFlash();
  }

  function setImmediate<K extends keyof YipSettings>(k: K, v: YipSettings[K]) {
    const next = { ...f, [k]: v };
    setF(next);
    void savePatch(next);
  }

  function setDebounced<K extends keyof YipSettings>(k: K, v: YipSettings[K]) {
    const next = { ...f, [k]: v };
    setF(next);
    window.clearTimeout(debounceRef.current);
    debounceRef.current = window.setTimeout(() => void savePatch(next), 450);
  }

  async function chooseFolder() {
    const picked = await pickFolder();
    if (picked) setImmediate("workspace", picked);
  }

  return (
    <div className="stg-stack">
      <div className="stg-card">
        <div className="stg-card-hd"><b>工作文件夹</b></div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <input className="input" style={{ flex: 1 }} value={f.workspace} onChange={(e) => setDebounced("workspace", e.target.value)} />
          <button type="button" className="btn sm" onClick={() => void chooseFolder()}>选择文件夹…</button>
          {f.workspace !== "~/Documents/Yip" && (
            <button type="button" className="btn sm" onClick={() => setImmediate("workspace", "~/Documents/Yip")}>恢复默认</button>
          )}
        </div>
        <small className="note" style={{ marginTop: 6, display: "block" }}>队员默认只在这个目录里读写文件，交出来的产物也存放在这里。</small>
      </div>

      <div className="stg-card">
        <div className="stg-card-hd"><b>动手前要不要先问你（放行模式）</b></div>
        <div className="stg-mode-grid">
          {MODES.map(([v, label, desc]) => (
            <button
              key={v}
              type="button"
              className={`stg-mode-card ${f.approval === v ? "on" : ""}`}
              onClick={() => setImmediate("approval", v)}
            >
              <div className="stg-mode-top">
                <b>{label}</b>
                {f.approval === v && <span className="cap-badge ok">当前</span>}
              </div>
              <small>{desc}</small>
            </button>
          ))}
        </div>
        <small className="note" style={{ marginTop: 8, display: "block" }}>对外发邮件等不可逆动作，在任何模式下都会先经过你点头。</small>
      </div>

      <div className="stg-card">
        <div className="stg-card-hd"><b>干活引擎与安全阀微调</b></div>
        <div className="field">
          <span>队员干活引擎</span>
          <div className="seg big" style={{ justifySelf: "start" }}>
            {([["classic", "标准"], ["deep", "Deep Agents（试验）"], ["sdk", "Agent SDK（试验）"]] as const).map(([v, label]) => (
              <button
                key={v}
                type="button"
                className={(f.engine || "classic") === v ? "on" : ""}
                disabled={v === "sdk" && !!sdkWhy && f.engine !== "sdk"}
                title={v === "sdk" && sdkWhy ? sdkWhy : undefined}
                onClick={() => setImmediate("engine", v)}
              >
                {label}
              </button>
            ))}
          </div>
          <small>
            {(f.engine || "classic") === "sdk"
              ? (sdkWhy || "队员用 Claude Code 的工具链干活，从下一件事生效")
              : (f.engine || "classic") === "deep"
                ? "先列计划、长任务自动压缩上下文，从下一件事生效"
                : sdkWhy ? `标准工具循环（Agent SDK：${sdkWhy}）` : "标准工具调用循环，响应最快"}
          </small>
        </div>

        <div className="grid3">
          <label className="field">
            <span>同时干活的队员上限</span>
            <input className="input" type="number" min={1} max={50} value={f.max_parallel}
              onChange={(e) => setDebounced("max_parallel", Number(e.target.value))} />
          </label>
          <label className="field">
            <span>每块子任务最多几轮</span>
            <input className="input" type="number" min={1} max={50} value={f.max_rounds}
              onChange={(e) => setDebounced("max_rounds", Number(e.target.value))} />
          </label>
          <label className="field">
            <span>单任务 Token 安全阀</span>
            <input className="input" type="number" min={0} max={2000000} step={10000} value={f.max_task_tokens ?? 300000}
              onChange={(e) => setDebounced("max_task_tokens", Math.max(0, Number(e.target.value) || 0))} />
            <small>0 表示不限</small>
          </label>
        </div>

        <details className="smore">
          <summary>插话与推翻判断阈值</summary>
          <div className="grid3" style={{ marginTop: 8 }}>
            <label className="field">
              <span>推翻需确认的进度（%）</span>
              <input className="input" type="number" min={0} max={100} step={5} value={Math.round(f.overturn_confirm * 100)}
                onChange={(e) => setDebounced("overturn_confirm", Number(e.target.value) / 100)} />
            </label>
            <label className="field">
              <span>判断插话超时（秒）</span>
              <input className="input" type="number" min={0.5} max={30} step={0.5} value={f.classify_timeout}
                onChange={(e) => setDebounced("classify_timeout", Number(e.target.value))} />
            </label>
            <label className="field">
              <span>低把握排队门槛</span>
              <input className="input" type="number" min={0} max={1} step={0.05} value={f.low_confidence}
                onChange={(e) => setDebounced("low_confidence", Number(e.target.value))} />
            </label>
          </div>
        </details>
      </div>
    </div>
  );
}

/* ---------------- 5. 外观与关于 ---------------- */
function AboutSection({ y, onSaved, onFlash }: {
  y: YipSettings;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const curIcons = y.icons || "simple";

  async function pickTheme(icons: "simple" | "plush") {
    await api("/api/settings", { method: "PUT", body: { yip: { ...y, icons } } });
    document.documentElement.dataset.icons = icons;
    onSaved();
    onFlash("界面风格已切换");
  }

  return (
    <div className="stg-stack">
      <div className="stg-card">
        <div className="stg-card-hd"><b>界面风格</b></div>
        <div className="stg-theme-grid">
          <button
            type="button"
            className={`stg-theme-card ${curIcons === "simple" ? "on" : ""}`}
            onClick={() => void pickTheme("simple")}
          >
            <div className="stg-theme-preview simple">
              <i /><span />
            </div>
            <div>
              <b>简洁线条</b>
              <small>清爽克制的现代工具感，专注高密度阅读与办公</small>
            </div>
          </button>
          <button
            type="button"
            className={`stg-theme-card ${curIcons === "plush" ? "on" : ""}`}
            onClick={() => void pickTheme("plush")}
          >
            <div className="stg-theme-preview plush">
              <i /><span />
            </div>
            <div>
              <b>毛绒绘本</b>
              <small>暖土色纸张质感配手绘毛绒图标，温润柔和</small>
            </div>
          </button>
        </div>
      </div>

      <div className="stg-card about">
        <img src={icon} alt="" />
        <h3>Yip</h3>
        <p>{__APP_VERSION__}</p>
        <p>yip 是草原犬鼠站岗时提醒同伴的那一声</p>
        <p>iML Studio 出品 · Apache-2.0 许可</p>
        <button type="button" className="btn sm" onClick={() => window.dispatchEvent(new Event("yip:welcome"))}>再走一遍欢迎引导</button>
      </div>
    </div>
  );
}

// 兼容旧引用名
export const SettingsSheet = SettingsPage;
