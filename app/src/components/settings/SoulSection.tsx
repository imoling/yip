// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 设置 · Yip 形象与性格（人设卡、声音试听、参考图与自拍开关）。
import { useCallback, useEffect, useRef, useState } from "react";
import { api, rawUrl } from "../../api";
import type { Soul, YipSettings } from "../../types";
import { Icon } from "../Icon";
import { AudioPlayer } from "../MediaPlayer";
import icon from "../../assets/icon.webp";

export const TONES: [Soul["tone"], string, string][] = [
  ["steady", "干练", "话少、准、利落，该关心时说一句"],
  ["warm", "温和", "语气软一点，多一句体贴"],
  ["cheeky", "嘴欠心软", "熟了偶尔怼一句，下一句就软回来"],
];
const RELS: [Soul["relation"], string][] = [["assistant", "助理"], ["partner", "搭档"], ["friend", "朋友"]];
const EMOJI: [Soul["emoji"], string][] = [["few", "偶尔"], ["none", "不用"]];


const DEFAULT_MASCOT_DESC = "绘本毛绒质感，一只奶茶色的草原犬鼠，圆脸大眼，头顶别一朵白色茉莉花；干活时戴一副墨绿色头戴耳机";
const DEFAULT_HUMAN_DESC = "真实自然人像摄影质感，24岁左右的清秀中国年轻女生，五官精致柔和、清透鹅蛋脸，清澈灵动的杏眼带温柔浅笑，蓬松柔顺的黑茶色微卷披肩长发，通透自然淡妆，真实细腻肌肤纹理，穿米白色软糯针织开衫内搭浅杏色圆领衫，温暖自然光，生活感真实抓拍，无网红滤镜塑料感";
const OLD_GENERIC_HUMAN = "自然写实人像，温和干练的年轻职场助手，干净日常穿搭，自然光";

/* ---------------- 1. Yip 形象与性格 ---------------- */
export function SoulSection({ y, onSaved, onFlash, onJumpModel }: {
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
