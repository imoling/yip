// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 记录 · 听到的：实时会议听写、双引擎麦克风采集、实时音量反馈、平滑异步散会整理、崩溃草稿恢复、语义/关键词搜索、录音跳转播放与说话人纠错。
import { useEffect, useRef, useState } from "react";
import { api, rawUrl } from "../api";
import { Icon } from "./Icon";
import { AudioPlayer } from "./MediaPlayer";
import { Markdown } from "./Markdown";
import { JumpToLatest, useStickToBottom } from "../stickToBottom";

interface HeardCue {
  start: number;
  end: number;
  speaker: string;
  text: string;
  marked?: boolean;
}

interface HeardSessionSummary {
  id: string;
  title: string;
  mode: string;
  status: string;
  created_str: string;
  duration: number;
  speakers_count: number;
  summary: string;
  todos_count: number;
  cues_count?: number;
  notes_count?: number;
  created_at?: number;
  folder: string;
}

interface HeardQa {
  id: string;
  q: string;
  a: string;
  at: number;
  status: "thinking" | "done" | "error";
}

interface HeardNote {
  id: string;
  at: number;
  text: string;
}

interface HeardSessionDetail extends HeardSessionSummary {
  cues: HeardCue[];
  notes?: HeardNote[];
  qa?: HeardQa[];
  transcribe?: boolean;
  /** 麦克风是谁在采：browser 时录音机在窗口里，刷新就没了 */
  mic_source?: "browser" | "backend" | "none";
  refining?: boolean;
  /** 转写关着时录下、还没补转写的片 */
  pending?: unknown[];
  decisions: string[];
  todos: { who?: string; what: string; when?: string }[];
  followups: string[];
  audio_file: string;
}

interface HeardHit {
  session_id: string;
  title: string;
  created_str: string;
  cue_index: number;
  start_sec: number;
  time_str: string;
  speaker: string;
  text: string;
}

interface HeardResp {
  active: HeardSessionDetail | null;
  interrupted: { id: string; title: string; duration: number; cues_count: number; created_str: string }[];
  sessions: HeardSessionSummary[];
  hits: HeardHit[];
  voiceprints: { name: string; samples: number; updated_at: string }[];
  root: string;
}

interface HeardErr {
  text: string;
  raw: string;
  needMicPerm?: boolean;
  needScreenPerm?: boolean;
}

type RecMode = "mic" | "system" | "both";

interface AudioDevice {
  id: string;
  name: string;
}

const MODE_LABEL: Record<RecMode, string> = {
  mic: "麦克风",
  system: "系统声音",
  both: "麦克风 + 系统声音",
};

function parseAudioSource(src: string): { mode: RecMode; micDevice: string } {
  if (src === "system") return { mode: "system", micDevice: "default" };
  if (src === "both") return { mode: "both", micDevice: "default" };
  if (src.startsWith("mic:")) return { mode: "mic", micDevice: src.slice(4) || "default" };
  return { mode: "mic", micDevice: "default" };
}

const fmtSec = (s: number) => {
  const t = Math.max(0, Math.floor(s));
  const mm = String(Math.floor((t % 3600) / 60)).padStart(2, "0");
  const ss = String(t % 60).padStart(2, "0");
  return t >= 3600 ? `${Math.floor(t / 3600)}:${mm}:${ss}` : `${mm}:${ss}`;
};

const TIME_REF = /\[(?:(\d{1,2}):)?(\d{1,3}):(\d{2})\]/g;
const refSec = (h: string | undefined, m: string, s: string) => Number(h || 0) * 3600 + Number(m) * 60 + Number(s);

/** 回答里的 [mm:ss] 换成 Markdown 链接 #t=秒，渲染时点一下跳到逐字稿那一句 */
const linkRefs = (text: string) => text.replace(TIME_REF, (_all, h, m, s) => {
  const sec = refSec(h, m, s);
  return `[${fmtSec(sec)}](#t=${sec})`;
});

function friendlyMicError(raw: string): HeardErr {
  const low = raw.toLowerCase();
  if (raw.includes("屏幕与系统音频") || raw.includes("系统声音") || raw.includes("内录") || low.includes("screencapturekit") || low.includes("screen")) {
    return {
      text: raw.includes("系统设置") ? raw : `无法采集系统声音：${raw}`,
      raw,
      needScreenPerm: true,
    };
  }
  if (
    low.includes("not allowed") ||
    low.includes("permission") ||
    low.includes("denied") ||
    low.includes("not authorized") ||
    raw.includes("未允许") ||
    raw.includes("麦克风权限")
  ) {
    return {
      text: "没拿到麦克风权限：请在系统设置「隐私与安全性 → 麦克风」里允许 Yip，然后重试。",
      raw,
      needMicPerm: true,
    };
  }
  if (low.includes("notfound") || low.includes("no device") || low.includes("requested device not found")) {
    return {
      text: "没检测到可用的麦克风设备，请检查麦克风是否已连接。",
      raw,
    };
  }
  return { text: raw, raw };
}

export function HeardPage() {
  return <HeardPane />;
}

const WAVE_LEN = 16;

type LiveRec = {
  mr?: MediaRecorder;
  stream?: MediaStream;
  audioCtx?: AudioContext;
  meterTimer?: number;
  sliceTimer?: number;
  sid: string;
  source: "browser" | "backend" | "system";
  mode: RecMode;
  startedAt: number;
  baseSec: number;
  stop: boolean;
};

// 录音放在模块里而不是组件里：切到别的页面会卸载 HeardPane，录音不能跟着停
const recRef: { current: LiveRec | null } = { current: null };

function emitHeard(type: string, data: Record<string, unknown>) {
  window.dispatchEvent(new CustomEvent("yip:heard", { detail: { type, data } }));
}

function releaseLive(): LiveRec | null {
  const cur = recRef.current;
  if (!cur) return null;
  cur.stop = true;
  if (cur.sliceTimer) window.clearTimeout(cur.sliceTimer);
  if (cur.meterTimer) window.clearInterval(cur.meterTimer);
  if (cur.mr && cur.mr.state === "recording") {
    try { cur.mr.stop(); } catch { /* 已停止 */ }
  }
  cur.stream?.getTracks().forEach((t) => t.stop());
  void cur.audioCtx?.close().catch(() => {});
  recRef.current = null;
  return cur;
}

function attachBrowserMeter(stream: MediaStream, sid: string): { audioCtx?: AudioContext; meterTimer?: number } {
  try {
    const Ctx = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
    const audioCtx = new Ctx();
    const source = audioCtx.createMediaStreamSource(stream);
    const analyser = audioCtx.createAnalyser();
    analyser.fftSize = 256;
    source.connect(analyser);
    const buf = new Uint8Array(analyser.fftSize);
    const meterTimer = window.setInterval(() => {
      analyser.getByteTimeDomainData(buf);
      let sum = 0;
      for (let i = 0; i < buf.length; i++) {
        const v = (buf[i] - 128) / 128;
        sum += v * v;
      }
      const rms = Math.sqrt(sum / buf.length);
      const db = 20 * Math.log10(Math.max(rms, 1e-5));
      const lv = Math.max(0, Math.min(1, (db + 52) / 46));
      emitHeard("heard_level", { id: sid, level: lv, source: "mic" });
    }, 120);
    return { audioCtx, meterTimer };
  } catch {
    return {};
  }
}

/** 打开浏览器麦克风；wantedName 是后端列出的设备名，按名字找浏览器里的同一个 */
async function openMicStream(wantedName: string): Promise<MediaStream> {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("这个窗口用不了浏览器麦克风");
  let browserDevId: string | undefined;
  if (wantedName && navigator.mediaDevices.enumerateDevices) {
    const list = await navigator.mediaDevices.enumerateDevices();
    const hit = list.find((d) => d.kind === "audioinput" && d.label && d.label.includes(wantedName));
    if (hit) browserDevId = hit.deviceId;
  }
  return navigator.mediaDevices.getUserMedia({
    audio: {
      ...(browserDevId ? { deviceId: { exact: browserDevId } } : {}),
      echoCancellation: true,
      noiseSuppression: true,
      autoGainControl: true,
    },
  });
}

/** 接上音量监测，按 4.5 秒一片录下来传给后端 */
function runBrowserRec(state: LiveRec, stream: MediaStream) {
  const meter = attachBrowserMeter(stream, state.sid);
  Object.assign(state, { stream, audioCtx: meter.audioCtx, meterTimer: meter.meterTimer });
  const recordSlice = () => {
    if (state.stop) return;
    const mr = new MediaRecorder(stream);
    state.mr = mr;
    const chunks: Blob[] = [];
    mr.ondataavailable = (ev) => { if (ev.data.size > 0) chunks.push(ev.data); };
    mr.onstop = () => {
      if (chunks.length) {
        const mime = mr.mimeType || "audio/webm";
        const blob = new Blob(chunks, { type: mime });
        const fd = new FormData();
        // 按浏览器实际给的格式起名：WKWebView 给的是 MP4，叫 .webm 会让人以为是别的格式
        fd.append("file", blob, /mp4|aac|m4a/i.test(mime) ? "slice.m4a" : /ogg/i.test(mime) ? "slice.ogg" : "slice.webm");
        // 新句子靠 SSE 的 heard_cue 刷新；这里不碰组件状态，因为发出时页面可能已经切走
        void api(`/api/heard/${state.sid}/chunk?channel=mic`, { method: "POST", body: fd })
          .catch((err) => {
            const msg = (err as Error).message || "";
            if (msg && !state.stop) emitHeard("heard_chunk_error", { id: state.sid, error: msg });
          });
      }
      if (!state.stop) recordSlice();
    };
    mr.start();
    state.sliceTimer = window.setTimeout(() => {
      if (mr.state === "recording") mr.stop();
    }, 4500);
  };
  recordSlice();
}

// 后端在别处结束了这场（比如开了新的一场），页面不在也要放掉麦克风
window.addEventListener("yip:heard", (ev) => {
  const msg = (ev as CustomEvent<{ type?: string; data?: { active?: boolean; id?: string } }>).detail || {};
  if (msg.type === "heard_state" && msg.data && !msg.data.active && msg.data.id === recRef.current?.sid) releaseLive();
});

/** 独立极轻量滚动波形组件：只重绘 16 根电平条，绝不触发整个 HeardPane 重渲染 */
function LiveWaveMeter({ onLevel }: { onLevel?: (lv: number) => void }) {
  const [bars, setBars] = useState<number[]>(() => Array.from({ length: WAVE_LEN }, () => 0));
  const onLevelRef = useRef(onLevel);
  onLevelRef.current = onLevel;

  useEffect(() => {
    const handler = (ev: Event) => {
      const lv = Number((ev as CustomEvent<number>).detail || 0);
      setBars((prev) => [...prev.slice(1), lv]);
      onLevelRef.current?.(lv);
    };
    window.addEventListener("yip:heard-wave", handler);
    return () => window.removeEventListener("yip:heard-wave", handler);
  }, []);

  return (
    <div className="heard-meter" aria-label="实时音量">
      {bars.map((lv, i) => {
        const h = Math.max(14, Math.min(100, Math.round(lv * 100)));
        return <i key={i} style={{ height: `${h}%` }} />;
      })}
    </div>
  );
}

export function HeardPane() {
  const [q, setQ] = useState("");
  const [data, setData] = useState<HeardResp | null>(null);
  const [detail, setDetail] = useState<HeardSessionDetail | null>(null);
  const [playTime, setPlayTime] = useState(0);
  const [localOnly, setLocalOnly] = useState(false);
  const [audioSource, setAudioSource] = useState<string>(() => {
    const saved = localStorage.getItem("yip.heard.source");
    if (saved) return saved;
    const legacy = localStorage.getItem("yip.heard.mode");
    if (legacy === "system" || legacy === "both") return legacy;
    return "mic:default";
  });
  const [audioDevices, setAudioDevices] = useState<AudioDevice[]>([]);
  const [defaultMicName, setDefaultMicName] = useState("");
  const [titleIn, setTitleIn] = useState("");
  const [starting, setStarting] = useState(false);
  const [listeningId, setListeningId] = useState("");
  const [listeningMode, setListeningMode] = useState<RecMode>("mic");
  const [listeningStartedAt, setListeningStartedAt] = useState(0);
  const [listeningBaseSec, setListeningBaseSec] = useState(0);
  const [elapsedSec, setElapsedSec] = useState(0);
  const [silentHint, setSilentHint] = useState(false);
  const [summarizingId, setSummarizingId] = useState("");
  const [audioVer, setAudioVer] = useState(0);
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [errInfo, setErrInfo] = useState<HeardErr | null>(null);
  const [copiedWhat, setCopiedWhat] = useState<string>("");
  const [confirmDelId, setConfirmDelId] = useState("");
  const [editSp, setEditSp] = useState<{ idx: number; val: string } | null>(null);
  const [transcribeOn, setTranscribeOn] = useState(() => localStorage.getItem("yip.heard.transcribe") !== "0");
  const [liveTranscribe, setLiveTranscribe] = useState(true);
  const [editNote, setEditNote] = useState<{ id: string; val: string } | null>(null);
  const [tab, setTab] = useState<"summary" | "transcript">("transcript");
  const [focusCue, setFocusCue] = useState(-1);
  const [startPop, setStartPop] = useState<{ resume: string } | null>(null);
  const [menuOpen, setMenuOpen] = useState(false);
  const [rowMenu, setRowMenu] = useState<{ id: string; x: number; y: number } | null>(null);
  const [handMode, setHandMode] = useState<"note" | "ask">("note");
  const [handIn, setHandIn] = useState("");

  const audioRef = useRef<HTMLAudioElement>(null);
  const importRef = useRef<HTMLInputElement>(null);
  const detailIdRef = useRef<string>("");
  const cancelNoteRef = useRef(false);
  const reattachingRef = useRef(false);
  const listeningIdRef = useRef<string>("");
  const summarizingIdRef = useRef<string>("");
  const micLvRef = useRef(0);
  const sysLvRef = useRef(0);
  const silentSecRef = useRef(0);

  detailIdRef.current = detail?.id || "";
  listeningIdRef.current = listeningId;
  summarizingIdRef.current = summarizingId;

  function selectAudioSource(val: string) {
    setAudioSource(val);
    localStorage.setItem("yip.heard.source", val);
  }

  useEffect(() => {
    api<{ devices: AudioDevice[]; default_name?: string }>("/api/heard/devices")
      .then((r) => {
        setAudioDevices(r.devices || []);
        setDefaultMicName(r.default_name || r.devices?.[0]?.name || "");
      })
      .catch(() => {});
  }, []);

  function updateLevel(src: "mic" | "system", lv: number) {
    if (src === "system") sysLvRef.current = lv;
    else micLvRef.current = lv;
    const merged = Math.max(micLvRef.current, sysLvRef.current);
    if (merged > 0.06) {
      silentSecRef.current = 0;
      setSilentHint((cur) => (cur ? false : cur));
    }
    window.dispatchEvent(new CustomEvent("yip:heard-wave", { detail: merged }));
  }

  async function refresh(search = q) {
    const qs = search.trim() ? `?q=${encodeURIComponent(search.trim())}` : "";
    const r = await api<HeardResp>(`/api/heard${qs}`);
    setData(r);
    if (r.active && !listeningIdRef.current) {
      const live = recRef.current?.sid === r.active.id ? recRef.current : null;
      const m = r.active.mode;
      listeningIdRef.current = r.active.id;
      setListeningId(r.active.id);
      setLiveTranscribe(r.active.transcribe !== false);
      setListeningMode(live ? live.mode : m === "system" || m === "both" ? m : "mic");
      setListeningBaseSec(live ? live.baseSec : 0);
      setListeningStartedAt(live ? live.startedAt : r.active.created_at || Date.now());
    }
    if (r.active?.mic_source === "browser" && !recRef.current) void reattachMic(r.active);
    return r;
  }

  // 窗口刷新过：后端还在录这场，浏览器里的录音机却没了，重新打开麦克风接着录
  async function reattachMic(sess: HeardSessionDetail) {
    if (reattachingRef.current) return;
    reattachingRef.current = true;
    const { micDevice } = parseAudioSource(audioSource);
    try {
      const stream = await openMicStream(micDevice === "default" ? "" : audioDevices.find((d) => d.id === micDevice)?.name || "");
      if (recRef.current) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      const m = sess.mode;
      const state: LiveRec = {
        sid: sess.id,
        source: "browser",
        mode: m === "system" || m === "both" ? m : "mic",
        startedAt: Date.now(),
        baseSec: Math.max(0, Math.round(Number(sess.duration || 0))),
        stop: false,
      };
      recRef.current = state;
      runBrowserRec(state, stream);
      setListeningBaseSec(state.baseSec);
      setListeningStartedAt(state.startedAt);
      setNote("录音断过，已接着录；断开那段没录上");
    } catch (e) {
      const fe = friendlyMicError((e as Error).message || String(e));
      setErrInfo({ ...fe, text: `录音断了，没接上：${fe.text}` });
    } finally {
      reattachingRef.current = false;
    }
  }

  useEffect(() => {
    const t = window.setTimeout(() => void refresh(q), q ? 220 : 0);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q]);

  // 复用 store.ts 全局唯一 SSE 转发过来的 heard_* 事件，避免重复建连与触发全局重拉
  useEffect(() => {
    const onHeard = (ev: Event) => {
      const msg = (ev as CustomEvent<{ type?: string; data?: Record<string, unknown> }>).detail || {};
      const t = msg.type;
      const d = msg.data || {};
      if (t === "heard_mic_silent" && d.id === listeningIdRef.current) {
        setErrInfo({
          text: "麦克风只录到空白：系统没允许 Yip 用麦克风，在「隐私与安全性 → 麦克风」里打开后停止再继续录音",
          raw: "后端原生麦克风连续 3 秒采样全为 0",
          needMicPerm: true,
        });
      } else if (t === "heard_chunk_error" && d.id === listeningIdRef.current) {
        const msg = String(d.error || "");
        setErrInfo({ text: `本机转写出错：${msg}`, raw: msg });
      } else if (t === "heard_level" && d.id === listeningIdRef.current) {
        const lv = Number(d.level || 0);
        updateLevel(d.source === "system" ? "system" : "mic", lv);
      } else if (t === "heard_cue") {
        const sid = String(d.id || "");
        if (sid && (sid === detailIdRef.current || sid === listeningIdRef.current)) {
          void openSession(sid).catch(() => {});
        }
      } else if (t === "heard_refine") {
        const sid = String(d.id || "");
        if (d.state === "error" && d.error) setErrInfo({ text: "整理逐字稿失败：本机转写出错", raw: String(d.error) });
        if (sid && sid === detailIdRef.current) void openSession(sid).catch(() => {});
        if (d.state !== "running") void refresh();
      } else if (t === "heard_note" || t === "heard_qa" || t === "heard_backfill" || t === "heard_transcribe") {
        const sid = String(d.id || "");
        if (t === "heard_transcribe" && sid === listeningIdRef.current) setLiveTranscribe(Boolean(d.on));
        if (sid && sid === detailIdRef.current) void openSession(sid).catch(() => {});
      } else if (t === "heard_stopped") {
        const sid = String(d.id || "");
        setAudioVer((v) => v + 1);
        if (sid && sid === detailIdRef.current) {
          void openSession(sid).catch(() => {});
        }
        void refresh();
      } else if (t === "heard_summarized" || t === "heard_finished") {
        const sid = String(d.id || "");
        if (sid === summarizingIdRef.current) {
          setSummarizingId("");
        }
        if (d.status === "error" && d.error) {
          setErrInfo({ text: `整理纪要失败：${String(d.error)}`, raw: String(d.error) });
        } else if (sid) {
          setNote("纪要已整理完成");
          if (sid === detailIdRef.current || !detailIdRef.current) {
            void openSession(sid).catch(() => {});
          }
        }
        void refresh();
      }
    };
    window.addEventListener("yip:heard", onHeard);
    return () => window.removeEventListener("yip:heard", onHeard);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // 录音计时器（支持续录累计时长） + 无声提醒
  useEffect(() => {
    if (!listeningId) {
      setElapsedSec(0);
      silentSecRef.current = 0;
      setSilentHint(false);
      return;
    }
    const base = listeningStartedAt || Date.now();
    const calc = () => listeningBaseSec + Math.max(0, Math.floor((Date.now() - base) / 1000));
    setElapsedSec(calc());
    const timer = window.setInterval(() => {
      setElapsedSec(calc());
      silentSecRef.current += 1;
      if (silentSecRef.current >= 8) {
        setSilentHint((cur) => (cur ? cur : true));
      }
    }, 1000);
    return () => window.clearInterval(timer);
  }, [listeningId, listeningStartedAt, listeningBaseSec]);

  // 后台整理纪要轻轮询兜底（防止 SSE 偶发断开）
  useEffect(() => {
    if (!summarizingId) return;
    const timer = window.setInterval(async () => {
      try {
        const d = await api<HeardSessionDetail & { summarizing?: boolean }>(`/api/heard/${summarizingId}`);
        if (!d.summarizing && d.status === "done") {
          setSummarizingId("");
          if (detailIdRef.current === summarizingId || !detailIdRef.current) setDetail(d);
          setNote("纪要已整理完成");
          await refresh();
        }
      } catch {
        // 忽略瞬时错误
      }
    }, 2200);
    return () => window.clearInterval(timer);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [summarizingId]);

  async function openSession(sid: string, seekSec?: number) {
    const d = await api<HeardSessionDetail>(`/api/heard/${sid}`);
    setDetail(d);
    if (seekSec != null) {
      window.setTimeout(() => {
        if (audioRef.current) {
          audioRef.current.currentTime = seekSec;
          void audioRef.current.play();
        }
      }, 150);
    }
  }

  function askYipFix(err: HeardErr) {
    const parts = [
      "「听到的」功能出了点问题，帮我在这台电脑上排查并修好。",
      `界面提示：${err.text}`,
    ];
    if (err.raw && err.raw !== err.text) parts.push(`原始报错：${err.raw}`);
    if (err.needMicPerm) parts.push("可能是 macOS 麦克风权限或打包版 WebView 录音上下文问题，请帮我检查权限、ffmpeg 和本机语音转写运行时（node / sherpa-onnx）。");
    window.dispatchEvent(new CustomEvent("yip:ask", { detail: parts.join("\n") }));
  }

  async function openPrivacySettings(kind: "microphone" | "screen") {
    try {
      await api("/api/system/open-privacy", { method: "POST", body: { kind } });
    } catch (e) {
      setNote(`无法打开系统设置：${(e as Error).message}`);
    }
  }

  async function startListening(resumeSid?: string) {
    if (starting || listeningId) return;
    setStarting(true);
    setErrInfo(null);
    micLvRef.current = 0;
    sysLvRef.current = 0;
    if (!resumeSid && !localStorage.getItem("yip.heard.notice")) {
      localStorage.setItem("yip.heard.notice", "1");
      setNote("提醒：录别人说话，记得先跟在场的人打声招呼");
    } else {
      setNote("");
    }

    const { mode, micDevice } = parseAudioSource(audioSource);
    const endpoint = resumeSid ? `/api/heard/${resumeSid}/resume` : "/api/heard/start";
    const baseBody = resumeSid
      ? { mode, mic_device: micDevice, local_only: localOnly, transcribe: transcribeOn }
      : { title: titleIn.trim(), mode, mic_device: micDevice, local_only: localOnly, transcribe: transcribeOn };

    const applyStarted = (sess: HeardSessionDetail & { system_audio_note?: string }, source: "browser" | "backend" | "system") => {
      if (sess.system_audio_note) setErrInfo(friendlyMicError(sess.system_audio_note));
      if (!resumeSid) setTitleIn("");
      setDetail(sess);
      setListeningId(sess.id);
      setListeningMode(mode);
      setLiveTranscribe(transcribeOn);
      const baseSec = Math.max(0, Math.round(Number(sess.duration || 0)));
      const startedAt = Date.now();
      setListeningBaseSec(baseSec);
      setListeningStartedAt(startedAt);
      recRef.current = { sid: sess.id, source, mode, startedAt, baseSec, stop: false };
    };

    // 模式 1：系统声音（不申请麦克风，直接启动 ScreenCaptureKit 采集系统声音）
    if (mode === "system") {
      try {
        const sess = await api<HeardSessionDetail & { system_audio_note?: string }>(endpoint, { body: baseBody });
        applyStarted(sess, "system");
        await refresh();
      } catch (e) {
        setErrInfo(friendlyMicError((e as Error).message || "无法采集系统声音"));
      } finally {
        setStarting(false);
      }
      return;
    }

    // 模式 2 & 3：麦克风 / 麦克风 + 系统声音
    let stream: MediaStream | null = null;
    let browserErr = "";
    try {
      stream = await openMicStream(micDevice === "default" ? "" : audioDevices.find((d) => d.id === micDevice)?.name || "");
    } catch (e) {
      browserErr = (e as Error).message || String(e);
    }

    // 若 WebView 拒绝 getUserMedia（常见于打包版 macOS），自动无感切后端原生麦克风采集
    if (!stream) {
      try {
        const sess = await api<HeardSessionDetail & { system_audio_note?: string }>(endpoint, {
          body: { ...baseBody, mic_backend: true },
        });
        applyStarted(sess, "backend");
        await refresh();
      } catch (e) {
        const backendErr = (e as Error).message || String(e);
        setErrInfo(friendlyMicError(backendErr || browserErr || "打不开麦克风"));
      } finally {
        setStarting(false);
      }
      return;
    }

    // 浏览器麦克风已拿到，启动/续录会话并开启实时音量监测 + 分片上传
    try {
      const sess = await api<HeardSessionDetail & { system_audio_note?: string }>(endpoint, { body: baseBody });
      applyStarted(sess, "browser");

      runBrowserRec(recRef.current!, stream);
      await refresh();
    } catch (e) {
      stream.getTracks().forEach((t) => t.stop());
      setErrInfo(friendlyMicError((e as Error).message || String(e)));
    } finally {
      setStarting(false);
    }
  }

  async function stopListening() {
    const sid = recRef.current?.sid || listeningId || data?.active?.id;
    // 1. 立即切出录音态与释放本地硬件，做到毫秒响应、绝不卡顿
    setListeningId("");
    setSilentHint(false);
    micLvRef.current = 0;
    sysLvRef.current = 0;
    releaseLive();
    if (!sid) return;

    // 2. 仅停止录音并后台合并音频，不强行整理纪要（可随时点「继续录音」或「整理纪要」）
    setErrInfo(null);
    setNote("");
    try {
      const resp = await api<HeardSessionDetail>(`/api/heard/${sid}/stop`, { method: "POST" });
      setDetail((prev) => (prev && prev.id === sid ? { ...prev, status: resp.status } : resp));
      await refresh();
    } catch (e) {
      setErrInfo({ text: `停止录音失败：${(e as Error).message}`, raw: (e as Error).message });
    }
  }

  async function summarizeSession(sid: string) {
    if (!sid || summarizingId) return;
    setSummarizingId(sid);
    setErrInfo(null);
    setNote("");
    try {
      await api(`/api/heard/${sid}/summarize`, {
        method: "POST",
        body: { local_only: localOnly },
      });
    } catch (e) {
      setSummarizingId("");
      setErrInfo({ text: `整理纪要失败：${(e as Error).message}`, raw: (e as Error).message });
    }
  }

  async function importFile(file: File) {
    setBusy("正在转写并整理…");
    setNote("");
    setErrInfo(null);
    try {
      const fd = new FormData();
      fd.append("file", file, file.name);
      const done = await api<HeardSessionDetail>(
        `/api/heard/import?local_only=${localOnly ? "true" : "false"}`,
        { method: "POST", body: fd }
      );
      setDetail(done);
      await refresh();
    } catch (e) {
      const msg = (e as Error).message || String(e);
      setErrInfo({ text: `导入失败：${msg}`, raw: msg });
    } finally {
      setBusy("");
    }
  }

  async function copyFile(what: "notes" | "transcript" | "audio" | "all") {
    if (!detail) return;
    setNote("");
    try {
      const r = await api<{ ok: boolean; count: number; files: string[] }>(`/api/heard/${detail.id}/copy`, {
        method: "POST",
        body: { what },
      });
      setCopiedWhat(what);
      window.setTimeout(() => setCopiedWhat((cur) => (cur === what ? "" : cur)), 1800);
      setNote(
        r.count > 1
          ? `已复制 ${r.count} 个文件（${r.files.join("、")}），直接 ⌘V 粘贴即可`
          : `已复制 ${r.files[0]}，直接 ⌘V 粘贴即可`
      );
    } catch (e) {
      setNote(`复制失败：${(e as Error).message}`);
    }
  }

  async function rename(scope: "single" | "session") {
    if (!detail || !editSp || !editSp.val.trim()) return;
    const updated = await api<HeardSessionDetail>(`/api/heard/${detail.id}/speaker`, {
      method: "PUT",
      body: { cue_index: editSp.idx, name: editSp.val.trim(), scope },
    });
    setDetail(updated);
    setEditSp(null);
    await refresh();
  }

  async function deleteSessionById(sid: string) {
    if (confirmDelId !== sid) {
      setConfirmDelId(sid);
      window.setTimeout(() => setConfirmDelId((cur) => (cur === sid ? "" : cur)), 4000);
      return;
    }
    setConfirmDelId("");
    setErrInfo(null);
    try {
      await api(`/api/heard/${sid}`, { method: "DELETE" });
      if (detail?.id === sid) setDetail(null);
      setNote("已删除该场记录");
      await refresh();
    } catch (e) {
      const msg = (e as Error).message || String(e);
      setErrInfo({ text: `删除失败：${msg}`, raw: msg });
    }
  }

  const isListening = Boolean(listeningId || recRef.current);
  const isListeningHere = Boolean(detail && isListening && (listeningId === detail.id || recRef.current?.sid === detail.id));

  const curParsedMode = parseAudioSource(audioSource).mode;

  const renderSourceSel = () => (
    <select
      className="input heard-src-sel"
      aria-label="录音来源"
      value={audioSource}
      disabled={isListening || starting}
      onChange={(e) => selectAudioSource(e.target.value)}
    >
      <option value="mic:default">
        {defaultMicName ? `跟随系统（现在是 ${defaultMicName}）` : "跟随系统默认麦克风"}
      </option>
      {audioDevices.map((d) => (
        <option key={d.id} value={`mic:${d.id}`}>{d.name}</option>
      ))}
      <option value="system">系统声音（线上会议、网课）</option>
      <option value="both">麦克风 + 系统声音（线上会议录双方）</option>
    </select>
  );

  const liveSid = () => recRef.current?.sid || listeningId || data?.active?.id || "";

  async function toggleTranscribe() {
    const sid = liveSid();
    if (!sid) return;
    const next = !liveTranscribe;
    setLiveTranscribe(next);
    try {
      await api(`/api/heard/${sid}/transcribe`, { body: { on: next } });
    } catch (e) {
      setLiveTranscribe(!next);
      setErrInfo({ text: `切换转写失败：${(e as Error).message}`, raw: String(e) });
    }
  }

  const seekTo = (sec: number, play: boolean) => {
    if (!audioRef.current) return;
    audioRef.current.currentTime = sec;
    setPlayTime(sec);
    if (play) void audioRef.current.play().catch(() => {});
  };

  /** 点手记或纪要里的时间点：切到逐字稿、高亮那一句并滚过去，有录音就把进度挪过去 */
  function gotoTime(sec: number) {
    const cues = detail?.cues || [];
    let idx = -1;
    for (let i = 0; i < cues.length; i++) {
      if (cues[i].start <= sec + 0.5) idx = i;
      else break;
    }
    setTab("transcript");
    setFocusCue(idx);
    seekTo(sec, false);
    window.setTimeout(() => document.getElementById(`heard-cue-${idx}`)?.scrollIntoView({ block: "center", behavior: "smooth" }), 60);
  }

  // 会中按录音计时；会后笔记记在正在回听的位置，问题排在整场之后
  const nowAt = (mode: "note" | "ask") => {
    if (detail && isListeningHere) return elapsedSec;
    if (mode === "note" && playTime > 0) return playTime;
    return detail?.duration || 0;
  };

  async function submitHand(mode: "note" | "ask") {
    if (!detail) return;
    const text = handIn.trim();
    if (!text) return;
    setHandIn("");
    try {
      if (mode === "note") {
        await api(`/api/heard/${detail.id}/notes`, { body: { text, at: nowAt("note") } });
      } else {
        await api(`/api/heard/${detail.id}/ask`, { body: { question: text, at: nowAt("ask") } });
      }
      feedStick.jump();
      await openSession(detail.id);
    } catch (e) {
      setHandIn(text);
      const what = mode === "note" ? "笔记没存上" : "没问出去";
      setErrInfo({ text: `${what}：${(e as Error).message}`, raw: String(e) });
    }
  }

  async function saveNote(sid: string, id: string, text: string) {
    setEditNote(null);
    try {
      if (text.trim()) {
        await api(`/api/heard/${sid}/notes/${id}`, { method: "PUT", body: { text } });
      } else {
        await api(`/api/heard/${sid}/notes/${id}`, { method: "DELETE" });
      }
      await openSession(sid);
    } catch (e) {
      setErrInfo({ text: `笔记没改成：${(e as Error).message}`, raw: String(e) });
    }
  }

  async function deleteQa(sid: string, qid: string) {
    try {
      await api(`/api/heard/${sid}/qa/${qid}`, { method: "DELETE" });
      await openSession(sid);
    } catch (e) {
      setErrInfo({ text: `删除失败：${(e as Error).message}`, raw: String(e) });
    }
  }

  const cuesStick = useStickToBottom(`${detail?.id || ""}:${tab}`, detail?.cues?.length || 0);
  const feedStick = useStickToBottom(detail?.id || "", (detail?.notes?.length || 0) + (detail?.qa?.length || 0));

  // 换一场、或者这场停了：会中看逐字稿，会后先看纪要
  const tabKey = `${detail?.id || ""}:${isListeningHere ? "live" : "done"}`;
  useEffect(() => {
    if (!detail) return;
    setTab(isListeningHere ? "transcript" : "summary");
    setFocusCue(-1);
    setMenuOpen(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tabKey]);

  useEffect(() => {
    if (!startPop && !menuOpen && !rowMenu) return;
    const close = (e: Event) => {
      if (e instanceof KeyboardEvent && e.key !== "Escape") return;
      if (e instanceof MouseEvent && (e.target as HTMLElement).closest(".heard-pop")) return;
      setStartPop(null);
      setMenuOpen(false);
      setRowMenu(null);
    };
    window.addEventListener("mousedown", close);
    window.addEventListener("keydown", close);
    return () => {
      window.removeEventListener("mousedown", close);
      window.removeEventListener("keydown", close);
    };
  }, [startPop, menuOpen, rowMenu]);

  const renderStartPop = (resumeSid: string) => (
    <div className="heard-pop heard-start-pop">
      <b>{resumeSid ? "继续录音" : "开始录音"}</b>
      {!resumeSid && (
        <input
          className="input"
          autoFocus
          value={titleIn}
          onChange={(e) => setTitleIn(e.target.value)}
          placeholder="会议主题（可不填）"
          onKeyDown={(e) => {
            if (e.key !== "Enter" || e.nativeEvent.isComposing) return;
            e.preventDefault();
            setStartPop(null);
            void startListening();
          }}
        />
      )}
      {renderSourceSel()}
      <label className="heard-chk" title="不勾也照常录音，停了以后再转写">
        <input type="checkbox" checked={transcribeOn} onChange={(e) => {
          setTranscribeOn(e.target.checked);
          localStorage.setItem("yip.heard.transcribe", e.target.checked ? "1" : "0");
        }} />
        <span>边录边转写</span>
      </label>
      <button type="button" className="btn p" disabled={starting} onClick={() => {
        setStartPop(null);
        void startListening(resumeSid || undefined);
      }}>● {resumeSid ? "继续录音" : "开始"}</button>
    </div>
  );

  const renderLiveStrip = (inList: boolean) => (
    <div className="heard-live">
      <span className="heard-live-dot" />
      {inList && <b>{data?.active?.title || detail?.title || "正在录音"}</b>}
      <span className="heard-live-time mono">{fmtSec(elapsedSec)}</span>
      <LiveWaveMeter />
      <span className="heard-live-meta">
        {MODE_LABEL[listeningMode]}
        {!liveTranscribe ? " · 转写已暂停" : ""}
        {silentHint ? (listeningMode === "system" ? " · 没听到电脑的声音" : " · 没听到声音，看看麦克风") : ""}
      </span>
      <span className="sp" />
      {inList ? (
        <button type="button" className="btn sm" onClick={() => void openSession(liveSid())}>回到会议</button>
      ) : (
        <button type="button" className="btn sm" onClick={() => void toggleTranscribe()}
          title={liveTranscribe ? "录音照常，停了以后补转写" : "补上暂停那段"}>
          {liveTranscribe ? "暂停转写" : "继续转写"}
        </button>
      )}
      <button type="button" className="btn sm heard-stop" onClick={() => void stopListening()}>■ 停止</button>
    </div>
  );

  const renderBanners = () => (
    <>
      {errInfo && (
        <div className="heard-err">
          <div className="heard-err-tx">{errInfo.text}</div>
          <div className="heard-err-acts">
            {errInfo.needMicPerm && (
              <button type="button" className="btn sm" onClick={() => void openPrivacySettings("microphone")}>打开系统设置</button>
            )}
            {errInfo.needScreenPerm && (
              <button type="button" className="btn sm" onClick={() => void openPrivacySettings("screen")}>打开系统设置</button>
            )}
            <button type="button" className="btn sm p" onClick={() => askYipFix(errInfo)}>交给 Yip 修复</button>
            <button type="button" className="lk" aria-label="关掉" onClick={() => setErrInfo(null)}>✕</button>
          </div>
        </div>
      )}
      {busy && <div className="note">{busy}</div>}
      {note && <div className="note">{note}</div>}
    </>
  );

  // ---------- 列表 ----------
  const groupOf = (ms: number) => {
    const d = new Date(ms);
    const now = new Date();
    const today = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
    if (ms >= today) return "今天";
    if (ms >= today - 6 * 86400000) return "本周";
    return d.getFullYear() === now.getFullYear() ? "更早" : `${d.getFullYear()} 年`;
  };

  const rowLine = (s: HeardSessionSummary, live: boolean) => {
    if (!live && s.summary) return s.summary;
    const bits = [];
    if (s.notes_count) bits.push(`${s.notes_count} 条笔记`);
    if (s.cues_count) bits.push(`逐字稿 ${s.cues_count} 句`);
    return bits.join("，") || (live ? "刚开始" : "没有录到内容");
  };

  const rowTime = (s: HeardSessionSummary) => {
    const d = new Date(s.created_at || 0);
    const hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
    return groupOf(s.created_at || 0) === "今天" ? hm : `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, "0")}`;
  };

  const fmtDur = (sec: number) => {
    const m = Math.max(1, Math.round(sec / 60));
    return m >= 60 ? `${Math.floor(m / 60)} 小时 ${m % 60} 分` : `${m} 分钟`;
  };

  const renderList = () => {
    const sessions = data?.sessions || [];
    const groups: [string, HeardSessionSummary[]][] = [];
    for (const s of sessions) {
      const g = groupOf(s.created_at || 0);
      const last = groups[groups.length - 1];
      if (last && last[0] === g) last[1].push(s);
      else groups.push([g, [s]]);
    }
    return (
      <>
        {isListening && renderLiveStrip(true)}
        {renderBanners()}
        {(data?.interrupted || []).map((it) => (
          <div key={it.id} className="heard-interrupted">
            <span>「{it.title}」录到 {fmtDur(it.duration)} 中断了</span>
            <span className="sp" />
            <button type="button" className="btn sm" disabled={isListening || starting} onClick={() => void startListening(it.id)}>● 继续录音</button>
            <button type="button" className="btn sm" onClick={() => void openSession(it.id)}>打开</button>
          </div>
        ))}
        {q.trim() ? (
          <div className="heard-hits">
            {(data?.hits || []).map((h, i) => (
              <button key={i} type="button" className="heard-hit" onClick={() => void openSession(h.session_id, h.start_sec)}>
                <span className="heard-hit-h">{h.title} · {h.time_str} · {h.speaker}</span>
                <span>{h.text}</span>
              </button>
            ))}
            {data && data.hits.length === 0 && <div className="hempty">没搜到</div>}
          </div>
        ) : (
          <div className="heard-list">
            {groups.map(([g, rows]) => (
              <div key={g} className="heard-grp">
                <div className="heard-grp-h">{g}</div>
                {rows.map((s) => {
                  const live = isListening && (listeningId === s.id || recRef.current?.sid === s.id);
                  return (
                    <button key={s.id} type="button" className="heard-row" onClick={() => void openSession(s.id)}
                      onContextMenu={(e) => { e.preventDefault(); setRowMenu({ id: s.id, x: e.clientX, y: e.clientY }); }}>
                      <span className="heard-row-main">
                        <b>
                          {s.title}
                          {live && <span className="heard-tag live">录音中</span>}
                          {!live && !s.summary && (s.cues_count || s.notes_count) ? <span className="heard-tag wait">未整理</span> : null}
                          {s.todos_count > 0 && <span className="heard-tag todo">{s.todos_count} 件待办</span>}
                        </b>
                        <span className="heard-row-sum">{rowLine(s, live)}</span>
                      </span>
                      <span className="heard-row-m">{fmtDur(s.duration)}{s.speakers_count > 1 ? ` · ${s.speakers_count} 人` : ""}</span>
                      <span className="heard-row-m">{rowTime(s)}</span>
                    </button>
                  );
                })}
              </div>
            ))}
            {data && sessions.length === 0 && (
              <div className="heard-empty">
                <Icon name="mic" size={26} />
                <b>还没有听过的会</b>
                <span>录音和逐字稿只存在本机</span>
                <div className="heard-empty-acts">
                  <button type="button" className="btn p" onClick={() => setStartPop({ resume: "" })}>● 开始录音</button>
                  <button type="button" className="btn" onClick={() => importRef.current?.click()}>导入录音</button>
                </div>
              </div>
            )}
            {(data?.voiceprints || []).length > 0 && (
              <details className="smore heard-voices">
                <summary>记住的声音（{data!.voiceprints.length} 人）</summary>
                <div className="mchips">
                  {data!.voiceprints.map((v) => (
                    <button key={v.name} type="button" title="点一下忘掉这个人的声音" onClick={async () => {
                      await api(`/api/heard/voiceprints/${encodeURIComponent(v.name)}`, { method: "DELETE" });
                      await refresh();
                    }}>{v.name} ✕</button>
                  ))}
                </div>
              </details>
            )}
          </div>
        )}
        {rowMenu && (
          <div className="heard-pop heard-menu" style={{ left: rowMenu.x, top: rowMenu.y, position: "fixed" }}>
            <button type="button" onClick={() => { setRowMenu(null); void openSession(rowMenu.id); }}>打开</button>
            <button type="button" className="d"
              disabled={isListening && (listeningId === rowMenu.id || recRef.current?.sid === rowMenu.id)}
              onClick={() => void deleteSessionById(rowMenu.id)}>
              {confirmDelId === rowMenu.id ? "再点一下确认删除" : "删除这场"}
            </button>
          </div>
        )}
      </>
    );
  };

  // ---------- 详情 ----------
  const renderAnswer = (text: string) => {
    const parts = text.split(/(\[(?:\d{1,2}:)?\d{1,3}:\d{2}\])/);
    return parts.map((p, i) => {
      const m = p.match(/^\[(?:(\d{1,2}):)?(\d{1,3}):(\d{2})\]$/);
      if (!m) return <span key={i}>{p}</span>;
      const sec = Number(m[1] || 0) * 3600 + Number(m[2]) * 60 + Number(m[3]);
      return <button key={i} type="button" className="heard-ref mono" onClick={() => gotoTime(sec)}>{fmtSec(sec)}</button>;
    });
  };

  const renderHand = (d: HeardSessionDetail) => {
    const items = [
      ...(d.notes || []).map((n) => ({ kind: "note" as const, at: n.at, key: `n${n.id}`, n })),
      ...(d.qa || []).map((x) => ({ kind: "qa" as const, at: x.at, key: `q${x.id}`, x })),
    ].sort((a, b) => a.at - b.at);
    return (
      <div className="heard-card heard-hand">
        <div className="heard-card-hd"><b>手记</b>{items.length > 0 && <span className="heard-count">{items.length}</span>}</div>
        <div className="stick-wrap">
        <div className="heard-feed" ref={feedStick.ref} onScroll={feedStick.onScroll}>
          {items.length === 0 && (
            <div className="heard-feed-empty">{isListeningHere ? "想到什么记一笔，听不清的问助手" : "记笔记，或者问这场会"}</div>
          )}
          {items.map((it) => it.kind === "note" ? (
            <div key={it.key} className="heard-it">
              <button type="button" className="heard-it-t mono" onClick={() => gotoTime(it.n.at)}>{fmtSec(it.n.at)}</button>
              {editNote?.id === it.n.id ? (
                <textarea
                  className="input heard-note-in"
                  rows={2}
                  autoFocus
                  onFocus={(e) => e.currentTarget.setSelectionRange(e.currentTarget.value.length, e.currentTarget.value.length)}
                  value={editNote.val}
                  onChange={(e) => setEditNote({ id: it.n.id, val: e.target.value })}
                  onBlur={() => {
                    // 回车和 Esc 都靠失焦收尾，保存只在这一处，不会存两次
                    if (cancelNoteRef.current) { cancelNoteRef.current = false; setEditNote(null); return; }
                    void saveNote(d.id, it.n.id, editNote.val);
                  }}
                  onKeyDown={(e) => {
                    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); cancelNoteRef.current = true; e.currentTarget.blur(); return; }
                    if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
                    e.preventDefault();
                    e.currentTarget.blur();
                  }}
                />
              ) : (
                <button type="button" className="heard-note-tx" title="点一下修改，清空就是删掉"
                  onClick={() => setEditNote({ id: it.n.id, val: it.n.text })}>{it.n.text}</button>
              )}
            </div>
          ) : (
            <div key={it.key} className={`heard-it qa ${it.x.status}`}>
              <button type="button" className="heard-it-t mono" onClick={() => gotoTime(it.x.at)}>{fmtSec(it.x.at)}</button>
              <div className="heard-qa">
                <div className="heard-qa-q">{it.x.q}</div>
                <div className="heard-qa-a">
                  {it.x.status === "thinking" ? <span className="heard-thinking">正在想…</span> : (
                    <Markdown text={linkRefs(it.x.a)} fileRef={(ref) => {
                      const m = ref.match(/^#t=(\d+)$/);
                      return m ? () => gotoTime(Number(m[1])) : null;
                    }} />
                  )}
                </div>
                {it.x.status !== "thinking" && (
                  <button type="button" className="heard-qa-del" aria-label="删掉这条问答" title="删掉这条问答" onClick={() => void deleteQa(d.id, it.x.id)}>✕</button>
                )}
              </div>
            </div>
          ))}
        </div>
        <JumpToLatest away={feedStick.away} fresh={feedStick.fresh} unit="条" onJump={feedStick.jump} />
        </div>
        <div className="heard-hand-in">
          <div className="heard-seg" role="tablist">
            <button type="button" role="tab" aria-selected={handMode === "note"} className={handMode === "note" ? "on" : ""} onClick={() => setHandMode("note")}>记一笔</button>
            <button type="button" role="tab" aria-selected={handMode === "ask"} className={handMode === "ask" ? "on" : ""} onClick={() => setHandMode("ask")}>问助手</button>
            <span className="sp" />
            <span className="heard-kbd">{handMode === "note" ? "⏎ 记一笔　⌘⏎ 问助手" : "⏎ 发送"}</span>
          </div>
          <textarea
            className="heard-hand-ta"
            rows={2}
            value={handIn}
            placeholder={handMode === "note"
              ? (isListeningHere ? `想到什么写下来（${fmtSec(elapsedSec)}）` : "想到什么写下来")
              : (isListeningHere ? "问刚才说的，比如「预算定了多少」" : "问这场会")}
            onChange={(e) => setHandIn(e.target.value)}
            onKeyDown={(e) => {
              if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
              e.preventDefault();
              void submitHand(e.metaKey || e.ctrlKey ? "ask" : handMode);
            }}
          />
        </div>
      </div>
    );
  };

  const renderSummary = (d: HeardSessionDetail) => {
    if (summarizingId === d.id) {
      return <div className="heard-finishing"><span className="heard-spin" /><span>正在整理纪要</span></div>;
    }
    if (d.summary) {
      return (
        <div className="heard-sum">
          <p>{d.summary}</p>
          {d.decisions?.length > 0 && (<><h4>决定</h4><ul>{d.decisions.map((x, i) => <li key={i}>{renderAnswer(x)}</li>)}</ul></>)}
          {d.todos?.length > 0 && (
            <><h4>待办</h4><ul>{d.todos.map((t, i) => <li key={i}>{t.who ? <b>{t.who}：</b> : null}{t.what}{t.when ? `（${t.when}）` : ""}</li>)}</ul></>
          )}
          {d.followups?.length > 0 && (<><h4>待跟进</h4><ul>{d.followups.map((x, i) => <li key={i}>{x}</li>)}</ul></>)}
        </div>
      );
    }
    if (isListeningHere) return <div className="heard-feed-empty">停止录音后整理</div>;
    const has = Boolean(d.cues?.length || d.notes?.length || d.pending?.length);
    return (
      <div className="heard-empty small">
        <Icon name="spark" size={22} />
        <b>{has ? "还没整理" : "没有录到内容"}</b>
        {has && <span>概要、决定和待办，笔记当重点</span>}
        {has && <button type="button" className="btn p" onClick={() => void summarizeSession(d.id)}>整理纪要</button>}
      </div>
    );
  };

  const renderTranscript = (d: HeardSessionDetail) => (
    <div className="stick-wrap">
    <div className="heard-cues" ref={cuesStick.ref} onScroll={cuesStick.onScroll}>
      {(d.cues || []).map((c, idx) => {
        const nextStart = d.cues[idx + 1]?.start ?? Number.POSITIVE_INFINITY;
        const playing = Boolean(d.audio_file) && playTime > 0 && playTime >= c.start && playTime < nextStart;
        return (
          <div key={idx} id={`heard-cue-${idx}`} className={`heard-cue ${c.marked ? "mark" : ""} ${playing ? "active" : ""} ${focusCue === idx ? "focus" : ""}`}>
            <button type="button" className="heard-it-t mono" onClick={() => seekTo(c.start, true)} disabled={!d.audio_file}>{fmtSec(c.start)}</button>
            <div className="heard-cue-body">
              {editSp?.idx === idx ? (
                <span className="heard-sp-edit">
                  <input className="input" autoFocus value={editSp.val} onChange={(e) => setEditSp({ idx, val: e.target.value })} placeholder="真实姓名" />
                  <button type="button" className="btn sm p" onClick={() => void rename("session")}>这场都改</button>
                  <button type="button" className="btn sm" onClick={() => void rename("single")}>只改这句</button>
                  <button type="button" className="lk" onClick={() => setEditSp(null)}>取消</button>
                </span>
              ) : (
                <button type="button" className="heard-sp" title="点一下改说话人" onClick={() => setEditSp({ idx, val: c.speaker })}>{c.speaker}</button>
              )}
              <span className="heard-cue-tx">{c.text}</span>
            </div>
          </div>
        );
      })}
      {d.refining && !isListeningHere && (
        <div className="heard-finishing"><span className="heard-spin" /><span>正在整理逐字稿：重新断句、分说话人</span></div>
      )}
      {!d.refining && (d.pending?.length ?? 0) > 0 && !(isListeningHere && !liveTranscribe) && (
        <div className="heard-finishing"><span className="heard-spin" /><span>正在补转写，还有 {d.pending!.length} 段</span></div>
      )}
      {isListeningHere && !liveTranscribe ? (
        <div className="heard-feed-empty">转写已暂停，录音照常</div>
      ) : (!d.cues || d.cues.length === 0) && !(d.pending?.length) && (
        <div className="heard-feed-empty">{isListeningHere ? "正在听，说话后几秒出字幕" : "没有逐字稿"}</div>
      )}
    </div>
    <JumpToLatest away={cuesStick.away} fresh={cuesStick.fresh} unit="句" onJump={() => { setFocusCue(-1); cuesStick.jump(); }} />
    </div>
  );

  const renderDetail = (d: HeardSessionDetail) => {
    return (
      <div className="heard-detail">
        {isListeningHere && renderLiveStrip(false)}
        {renderBanners()}
        <div className="heard-body">
          <div className="heard-card heard-left">
            <div className="heard-tabs" role="tablist">
              <button type="button" role="tab" aria-selected={tab === "summary"} className={tab === "summary" ? "on" : ""} onClick={() => setTab("summary")}>纪要</button>
              <button type="button" role="tab" aria-selected={tab === "transcript"} className={tab === "transcript" ? "on" : ""} onClick={() => setTab("transcript")}>
                逐字稿{d.cues?.length ? <span className="heard-count">{d.cues.length}</span> : null}
              </button>
            </div>
            <div className="heard-left-body">
              {tab === "summary" ? renderSummary(d) : renderTranscript(d)}
            </div>
            {d.audio_file && !isListeningHere && (
              <AudioPlayer
                src={rawUrl(`/api/heard/${d.id}/audio?v=${audioVer}`)}
                audioRef={audioRef}
                showRate
                onTimeUpdate={setPlayTime}
                marks={(d.notes || []).map((n) => ({ at: n.at, title: `${fmtSec(n.at)} ${n.text}` }))}
              />
            )}
          </div>
          {renderHand(d)}
        </div>
      </div>
    );
  };

  const renderDetailHead = (d: HeardSessionDetail) => {
    const primary = isListeningHere ? null : summarizingId === d.id ? (
      <button type="button" className="btn sm" disabled>正在整理…</button>
    ) : d.summary ? (
      <button type="button" className="btn sm" onClick={() => void copyFile("notes")}>{copiedWhat === "notes" ? "已复制" : "复制纪要"}</button>
    ) : tab === "summary" ? null : (
      <button type="button" className="btn sm p" disabled={!(d.cues?.length || d.notes?.length || d.pending?.length)}
        onClick={() => void summarizeSession(d.id)}>整理纪要</button>
    );
    const copy = (what: "all" | "audio" | "transcript" | "notes") => { setMenuOpen(false); void copyFile(what); };
    const speakers = new Set((d.cues || []).map((c) => c.speaker)).size;
    return (
      <>
        <button type="button" className="lk heard-back" onClick={() => setDetail(null)}>← 听到的</button>
        <h1 className="heard-title">{d.title}</h1>
        <span className="heard-meta">{d.created_str} · {fmtDur(d.duration)}{speakers > 1 ? ` · ${speakers} 人` : ""}</span>
        <span className="sp" data-tauri-drag-region />
        {primary}
        <div className="heard-pop-anchor">
          <button type="button" className="btn sm ghost" aria-label="更多" onClick={() => setMenuOpen((v) => !v)}>…</button>
          {menuOpen && (
            <div className="heard-pop heard-menu">
              <button type="button" onClick={() => { setMenuOpen(false); api(`/api/heard/${d.id}/reveal`, { method: "POST" }).catch((e) => setNote((e as Error).message)); }}>在访达中显示</button>
              <button type="button" onClick={() => copy("all")}>复制全部文件</button>
              {d.audio_file && <button type="button" onClick={() => copy("audio")}>复制录音</button>}
              {d.cues?.length > 0 && <button type="button" onClick={() => copy("transcript")}>复制逐字稿</button>}
              <hr />
              {!isListening && <button type="button" onClick={() => { setMenuOpen(false); setStartPop({ resume: d.id }); }}>继续录音…</button>}
              {!isListeningHere && (d.audio_file || d.cues?.length > 0) && (
                <button type="button" disabled={!!d.refining} onClick={() => {
                  setMenuOpen(false);
                  setDetail({ ...d, refining: true });
                  api(`/api/heard/${d.id}/refine`, { method: "POST" }).catch((e) => {
                    setDetail({ ...d, refining: false });
                    setErrInfo(friendlyMicError((e as Error).message));
                  });
                }}>重新整理逐字稿</button>
              )}
              {d.summary && !isListeningHere && <button type="button" disabled={!!summarizingId} onClick={() => { setMenuOpen(false); void summarizeSession(d.id); }}>重新整理纪要</button>}
              <button type="button" onClick={() => setLocalOnly((v) => !v)}>只在本机整理{localOnly ? " ✓" : ""}</button>
              <hr />
              <button type="button" className="d" disabled={isListeningHere} onClick={() => void deleteSessionById(d.id)}>
                {confirmDelId === d.id ? "再点一下确认删除" : "删除这场"}
              </button>
            </div>
          )}
          {startPop?.resume === d.id && renderStartPop(d.id)}
        </div>
      </>
    );
  };

  return (
    <section className="page heard-page">
      <input ref={importRef} type="file" accept="audio/*,video/*" hidden onChange={(e) => {
        const f = e.target.files?.[0];
        if (f) void importFile(f);
        e.target.value = "";
      }} />
      <div className="ph heard-ph" data-tauri-drag-region>
        {detail ? renderDetailHead(detail) : (
          <>
            <h1>听到的</h1>
            <label className="rsearch heard-search">
              <Icon name="search" />
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="搜会议、人名、数字" />
            </label>
            <span className="sp" data-tauri-drag-region />
            <button type="button" className="btn sm ghost" disabled={!!busy || starting || isListening} onClick={() => importRef.current?.click()}>导入</button>
            <div className="heard-pop-anchor">
              <button type="button" className="btn sm p" disabled={!!busy || starting || isListening} onClick={() => setStartPop(startPop ? null : { resume: "" })}>
                {starting ? (curParsedMode === "system" ? "正在连接…" : "正在打开麦克风…") : "● 开始录音"}
              </button>
              {startPop?.resume === "" && renderStartPop("")}
            </div>
          </>
        )}
      </div>
      <div className="pb heard-pb">
        {detail ? renderDetail(detail) : renderList()}
      </div>
    </section>
  );
}
