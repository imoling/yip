// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 记录 · 听到的：实时会议听写、双引擎麦克风采集、实时音量反馈、平滑异步散会整理、崩溃草稿恢复、语义/关键词搜索、录音跳转播放与说话人纠错。
import { useEffect, useRef, useState } from "react";
import { api, rawUrl } from "../api";
import { Icon } from "./Icon";
import { AudioPlayer } from "./MediaPlayer";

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
  folder: string;
}

interface HeardNote {
  id: string;
  at: number;
  text: string;
}

interface HeardSessionDetail extends HeardSessionSummary {
  cues: HeardCue[];
  notes?: HeardNote[];
  transcribe?: boolean;
  /** 转写关着时录下、还没补转写的片 */
  pending?: unknown[];
  decisions: string[];
  todos: { who?: string; what: string; when?: string }[];
  followups: string[];
  audio_file: string;
  created_at?: number;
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

const fmtSec = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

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
  return (
    <section className="page">
      <div className="ph" data-tauri-drag-region>
        <h1>听到的</h1>
        <span className="sp" data-tauri-drag-region />
      </div>
      <div className="pb">
        <HeardPane />
      </div>
    </section>
  );
}

const WAVE_LEN = 16;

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
  const [noteIn, setNoteIn] = useState("");
  const [editNote, setEditNote] = useState<{ id: string; val: string } | null>(null);

  const audioRef = useRef<HTMLAudioElement>(null);
  const recRef = useRef<{
    mr?: MediaRecorder;
    stream?: MediaStream;
    audioCtx?: AudioContext;
    meterTimer?: number;
    sliceTimer?: number;
    sid: string;
    source: "browser" | "backend" | "system";
    stop: boolean;
  } | null>(null);
  const importRef = useRef<HTMLInputElement>(null);
  const detailIdRef = useRef<string>("");
  const cancelNoteRef = useRef(false);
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
    if (r.active && !recRef.current && !listeningIdRef.current) {
      setListeningId(r.active.id);
      setLiveTranscribe(r.active.transcribe !== false);
      const m = r.active.mode;
      setListeningMode(m === "system" || m === "both" ? m : "mic");
      setListeningStartedAt(r.active.created_at || Date.now());
    }
    return r;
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
      if (t === "heard_level" && d.id === listeningIdRef.current) {
        const lv = Number(d.level || 0);
        updateLevel(d.source === "system" ? "system" : "mic", lv);
      } else if (t === "heard_cue") {
        const sid = String(d.id || "");
        if (sid && (sid === detailIdRef.current || sid === listeningIdRef.current)) {
          void openSession(sid).catch(() => {});
        }
      } else if (t === "heard_note" || t === "heard_backfill" || t === "heard_transcribe") {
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

  // 组件卸载时释放本地音频资源
  useEffect(() => {
    return () => {
      const cur = recRef.current;
      if (cur) {
        cur.stop = true;
        if (cur.sliceTimer) window.clearTimeout(cur.sliceTimer);
        if (cur.meterTimer) window.clearInterval(cur.meterTimer);
        if (cur.mr && cur.mr.state === "recording") cur.mr.stop();
        cur.stream?.getTracks().forEach((t) => t.stop());
        void cur.audioCtx?.close().catch(() => {});
      }
    };
  }, []);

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

  function attachBrowserMeter(stream: MediaStream): { audioCtx?: AudioContext; meterTimer?: number } {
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
        updateLevel("mic", lv);
      }, 120);
      return { audioCtx, meterTimer };
    } catch {
      return {};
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
      setListeningBaseSec(Math.max(0, Math.round(Number(sess.duration || 0))));
      setListeningStartedAt(Date.now());
      if (source !== "browser") {
        recRef.current = { sid: sess.id, source, stop: false };
      }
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
    if (navigator.mediaDevices?.getUserMedia) {
      try {
        let browserDevId: string | undefined;
        if (micDevice !== "default" && navigator.mediaDevices.enumerateDevices) {
          const wantedName = audioDevices.find((d) => d.id === micDevice)?.name || "";
          if (wantedName) {
            const list = await navigator.mediaDevices.enumerateDevices();
            const hit = list.find((d) => d.kind === "audioinput" && d.label && d.label.includes(wantedName));
            if (hit) browserDevId = hit.deviceId;
          }
        }
        stream = await navigator.mediaDevices.getUserMedia({
          audio: {
            ...(browserDevId ? { deviceId: { exact: browserDevId } } : {}),
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
          },
        });
      } catch (e) {
        browserErr = (e as Error).message || String(e);
      }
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

      const meter = attachBrowserMeter(stream);
      const state: NonNullable<typeof recRef.current> = {
        stream,
        audioCtx: meter.audioCtx,
        meterTimer: meter.meterTimer,
        sid: sess.id,
        source: "browser",
        stop: false,
      };
      recRef.current = state;

      const recordSlice = () => {
        if (state.stop) return;
        const mr = new MediaRecorder(stream!);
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
            void api(`/api/heard/${state.sid}/chunk?channel=mic`, { method: "POST", body: fd })
              .then(() => {
                if (detailIdRef.current === state.sid) return openSession(state.sid);
              })
              .catch((err) => {
                const msg = (err as Error).message || "";
                if (msg && !state.stop) {
                  setErrInfo({ text: `本机转写出错：${msg}`, raw: msg });
                }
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
      await refresh();
    } catch (e) {
      stream.getTracks().forEach((t) => t.stop());
      setErrInfo(friendlyMicError((e as Error).message || String(e)));
    } finally {
      setStarting(false);
    }
  }

  async function stopListening() {
    const cur = recRef.current;
    const sid = cur?.sid || listeningId || data?.active?.id;
    // 1. 立即切出录音态与释放本地硬件，做到毫秒响应、绝不卡顿
    setListeningId("");
    setSilentHint(false);
    micLvRef.current = 0;
    sysLvRef.current = 0;
    if (cur) {
      cur.stop = true;
      if (cur.sliceTimer) window.clearTimeout(cur.sliceTimer);
      if (cur.meterTimer) window.clearInterval(cur.meterTimer);
      if (cur.mr && cur.mr.state === "recording") {
        try { cur.mr.stop(); } catch { /* 忽略已停止 */ }
      }
      cur.stream?.getTracks().forEach((t) => t.stop());
      void cur.audioCtx?.close().catch(() => {});
      recRef.current = null;
    }
    if (!sid) return;

    // 2. 仅停止录音并后台合并音频，不强行整理纪要（可随时点「继续录音」或「整理纪要」）
    setErrInfo(null);
    setNote("已停止录音，你可以继续录音，或点「整理纪要」生成总结");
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

  const renderModeSeg = () => (
    <select
      className="input heard-src-sel"
      aria-label="音频输入来源"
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
      <option value="system">系统声音（网课、线上会议里电脑放出来的声音）</option>
      <option value="both">麦克风 + 系统声音（线上会议，同时录自己和对方）</option>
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

  const jumpTo = (sec: number) => {
    if (!audioRef.current) return;
    audioRef.current.currentTime = sec;
    setPlayTime(sec);
    void audioRef.current.play().catch(() => {});
  };

  async function addNote(sid: string, at: number) {
    const text = noteIn.trim();
    if (!text) return;
    setNoteIn("");
    try {
      await api(`/api/heard/${sid}/notes`, { body: { text, at } });
      await openSession(sid);
    } catch (e) {
      setNoteIn(text);
      setErrInfo({ text: `笔记没存上：${(e as Error).message}`, raw: String(e) });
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

  const renderTranscribeChk = () => (
    <label className="heard-local-chk" title="不勾也照常录音，停了以后再转写">
      <input type="checkbox" checked={transcribeOn} onChange={(e) => {
        setTranscribeOn(e.target.checked);
        localStorage.setItem("yip.heard.transcribe", e.target.checked ? "1" : "0");
      }} />
      <span>边录边转写</span>
    </label>
  );

  const renderLiveDeck = (showJump?: boolean) => (
    <div className="heard-deck live">
      <div className="heard-deck-main">
        <span className="heard-live-dot" />
        <b className="heard-live-lbl">正在录音</b>
        <span className="heard-live-time mono">{fmtSec(elapsedSec)}</span>
        <LiveWaveMeter />
        <span className="heard-live-meta">
          {MODE_LABEL[listeningMode]}
          {!liveTranscribe ? " · 转写已暂停" : detail?.cues?.length && isListeningHere ? ` · 已出 ${detail.cues.length} 句` : ""}
          {silentHint
            ? (listeningMode === "system"
              ? " · 暂未听到电脑声音，确认正在播放音频"
              : listeningMode === "both"
                ? " · 暂未听到声音，检查麦克风或播放音量"
                : " · 暂未听到声音，检查一下麦克风")
            : ""}
        </span>
      </div>
      <div className="heard-deck-acts">
        {showJump && listeningId && (
          <button type="button" className="btn sm" onClick={() => void openSession(listeningId)}>查看当前录音</button>
        )}
        <button type="button" className="btn sm" onClick={() => void toggleTranscribe()}
          title={liveTranscribe ? "录音照常，停了以后自动补转写" : "把暂停期间的录音补转出来"}>
          {liveTranscribe ? "暂停转写" : "继续转写"}
        </button>
        <button type="button" className="btn sm p" style={{ background: "var(--danger)" }} onClick={() => void stopListening()}>
          ■ 停止录音
        </button>
      </div>
    </div>
  );

  return (
    <div className="heard-wrap">
      {/* 隐藏的导入文件 input，列表页和详情页共用 */}
      <input ref={importRef} type="file" accept="audio/*,video/*" hidden onChange={(e) => {
        const f = e.target.files?.[0];
        if (f) void importFile(f);
        e.target.value = "";
      }} />

      {/* 列表视图顶部：搜索 + 统一录音控制台 */}
      {!detail && (
        <>
          <div className="heard-bar">
            <label className="rsearch" style={{ flex: 1 }}>
              <Icon name="search" />
              <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="搜听过的会议、人名、数字，比如「老王 120 套」" />
            </label>
            <button type="button" className="btn sm" disabled={!!busy || starting || isListening} onClick={() => importRef.current?.click()}>
              导入录音
            </button>
          </div>

          {isListening ? renderLiveDeck(true) : (
            <div className="heard-deck">
              <div className="heard-deck-main">
                <input
                  className="input heard-title-in"
                  value={titleIn}
                  onChange={(e) => setTitleIn(e.target.value)}
                  placeholder="会议主题（可选）"
                />
                {renderModeSeg()}
                {renderTranscribeChk()}
              </div>
              <div className="heard-deck-acts">
                <button type="button" className="btn sm p" disabled={!!busy || starting} onClick={() => void startListening()}>
                  {starting ? (curParsedMode === "system" ? "正在连接系统声音…" : "正在打开麦克风…") : "● 开始录音"}
                </button>
              </div>
            </div>
          )}
        </>
      )}

      {/* 结构化错误条：提供「打开系统设置」与一键「交给 Yip 修复」 */}
      {errInfo && (
        <div className="heard-err">
          <div className="heard-err-tx">{errInfo.text}</div>
          <div className="heard-err-acts">
            {errInfo.needMicPerm && (
              <button type="button" className="btn sm" onClick={() => void openPrivacySettings("microphone")}>
                打开系统设置
              </button>
            )}
            {errInfo.needScreenPerm && (
              <button type="button" className="btn sm" onClick={() => void openPrivacySettings("screen")}>
                打开系统设置
              </button>
            )}
            <button type="button" className="btn sm p" onClick={() => askYipFix(errInfo)}>
              交给 Yip 修复
            </button>
            <button type="button" className="lk" onClick={() => setErrInfo(null)}>✕</button>
          </div>
        </div>
      )}

      {busy && <div className="note">{busy}</div>}
      {note && <div className="note">{note}</div>}

      {!detail && (data?.interrupted || []).map((it) => (
        <div key={it.id} className="cap-found">
          <span>上次「{it.title}」录到 {Math.max(1, Math.round(it.duration / 60))} 分钟中断了（已存 {it.cues_count} 句）</span>
          <span className="sp" />
          <button type="button" className="btn sm" disabled={isListening || starting} onClick={() => void startListening(it.id)}>
            ● 继续录音
          </button>
          <button type="button" className="btn sm p" disabled={!!summarizingId} onClick={() => void summarizeSession(it.id)}>
            整理纪要
          </button>
          <button
            type="button"
            className={`btn sm ${confirmDelId === it.id ? "danger" : ""}`}
            onClick={() => void deleteSessionById(it.id)}
          >
            {confirmDelId === it.id ? "确认删除" : "删除"}
          </button>
        </div>
      ))}

      {!detail && q.trim() && (data?.hits || []).length > 0 && (
        <div className="heard-hits">
          {data!.hits.map((h, i) => (
            <button key={i} type="button" className="heard-ans" onClick={() => void openSession(h.session_id, h.start_sec)}>
              <b>{h.title} · {h.time_str} · {h.speaker}</b>
              <span>「{h.text}」</span>
              <small>点一下从这里放录音</small>
            </button>
          ))}
        </div>
      )}

      {detail ? (
        <div className="heard-detail">
          {/* 详情页头部：返回 + 标题信息 + 精简文件与删除操作 */}
          <div className="cap-dh heard-dhead">
            <button type="button" className="lk" onClick={() => setDetail(null)}>← 全部听到的</button>
            <b>{detail.title}</b>
            <span className="note">{detail.created_str} · {Math.max(1, Math.round(detail.duration / 60))} 分钟</span>
            <span className="sp" />
            <div className="heard-acts">
              <button
                type="button"
                className="btn sm"
                title={detail.folder ? `打开本地文件夹：${detail.folder}` : "在访达中打开"}
                onClick={() => {
                  api(`/api/heard/${detail.id}/reveal`, { method: "POST" }).catch((e) => setNote((e as Error).message));
                }}
              >
                <Icon name="folder" size={13} /> 访达打开
              </button>
              <button type="button" className="btn sm" onClick={() => void copyFile("all")}>
                {copiedWhat === "all" ? "已复制" : "复制全部文件"}
              </button>
              <button
                type="button"
                className={`btn sm ${confirmDelId === detail.id ? "danger" : ""}`}
                disabled={isListeningHere}
                title={isListeningHere ? "请先停止录音再删除" : "删除这场记录"}
                onClick={() => void deleteSessionById(detail.id)}
              >
                {confirmDelId === detail.id ? "确认删除" : "删除"}
              </button>
            </div>
          </div>

          {/* 本场统一录音控制台：录音来源选择 + 继续录音 / 停止录音 */}
          {isListeningHere ? renderLiveDeck(false) : (
            <div className="heard-deck">
              <div className="heard-deck-main">
                <span className="heard-deck-lbl">录音</span>
                {renderModeSeg()}
                {renderTranscribeChk()}
              </div>
              <div className="heard-deck-acts">
                {detail.audio_file && (
                  <button type="button" className="btn sm" onClick={() => void copyFile("audio")}>
                    {copiedWhat === "audio" ? "已复制" : "复制录音"}
                  </button>
                )}
                <button
                  type="button"
                  className="btn sm p"
                  disabled={starting || !!busy || isListening}
                  title="接着这场记录继续录，时间轴和逐字稿自动续接"
                  onClick={() => void startListening(detail.id)}
                >
                  {starting ? (curParsedMode === "system" ? "正在连接系统声音…" : "正在打开麦克风…") : "● 继续录音"}
                </button>
              </div>
            </div>
          )}

          {detail.audio_file && (
            <AudioPlayer
              src={rawUrl(`/api/heard/${detail.id}/audio?v=${audioVer}`)}
              audioRef={audioRef}
              showRate
              fileHint={detail.folder || detail.audio_file}
              onTimeUpdate={setPlayTime}
              onReveal={() => {
                api(`/api/heard/${detail.id}/reveal`, { method: "POST" }).catch((e) => setNote((e as Error).message));
              }}
            />
          )}

          {/* 会议纪要专属卡片：把「仅本机整理」「整理纪要」「复制纪要」全部归拢在一起 */}
          <div className="heard-card">
            <div className="heard-card-hd">
              <b>会议纪要</b>
              <span className="sp" />
              <label className="heard-local-chk" title="勾选后只用本机 Ollama 整理，文字不出电脑">
                <input type="checkbox" checked={localOnly} onChange={(e) => setLocalOnly(e.target.checked)} />
                <span>仅本机整理</span>
              </label>
              <button
                type="button"
                className="btn sm p"
                disabled={isListeningHere || summarizingId === detail.id || !(detail.cues?.length || detail.notes?.length || detail.pending?.length)}
                title={detail.summary ? "根据最新逐字稿重新生成纪要与待办" : "用模型把逐字稿整理成纪要、决定与待办"}
                onClick={() => void summarizeSession(detail.id)}
              >
                {summarizingId === detail.id ? "整理中…" : (detail.summary ? "重新整理纪要" : "整理纪要")}
              </button>
              {detail.summary && (
                <button type="button" className="btn sm" onClick={() => void copyFile("notes")}>
                  {copiedWhat === "notes" ? "已复制" : "复制纪要"}
                </button>
              )}
            </div>
            {summarizingId === detail.id ? (
              <div className="heard-finishing" style={{ padding: "6px 10px" }}>
                <span className="heard-spin" />
                <span>正在后台整理纪要、决定与待办…（可先看下方逐字稿）</span>
              </div>
            ) : detail.summary ? (
              <>
                <p>{detail.summary}</p>
                {detail.decisions?.length > 0 && (
                  <ul>{detail.decisions.map((d, i) => <li key={i}>决定：{d}</li>)}</ul>
                )}
                {detail.todos?.length > 0 && (
                  <ul>{detail.todos.map((t, i) => <li key={i}>待办：{t.who ? `${t.who} ` : ""}{t.what}{t.when ? `（${t.when}）` : ""}</li>)}</ul>
                )}
              </>
            ) : (
              <div className="note">
                {isListeningHere
                  ? "停止录音后，可在这里点「整理纪要」提取概要、决定与待办"
                  : (detail.cues?.length ? "尚未整理纪要，点右上角「整理纪要」生成概要、决定与待办" : "录到人声内容后，可在这里整理会议纪要")}
              </div>
            )}
          </div>

          <div className="heard-body">
          <div className="heard-cues">
            <div className="heard-card-hd">
              <b>逐字稿{detail.cues?.length ? `（${detail.cues.length} 句）` : ""}</b>
              <span className="sp" />
              {detail.cues?.length > 0 && (
                <button type="button" className="btn sm" onClick={() => void copyFile("transcript")}>
                  {copiedWhat === "transcript" ? "已复制" : "复制逐字稿"}
                </button>
              )}
            </div>
            {(detail.cues || []).map((c, idx) => {
              const nextStart = detail.cues[idx + 1]?.start ?? Number.POSITIVE_INFINITY;
              const isPlayingHere = Boolean(detail.audio_file) && playTime >= c.start && playTime < nextStart && playTime > 0;
              const jumpToCue = () => jumpTo(c.start);
              return (
                <div key={idx} className={`heard-cue ${c.marked ? "mark" : ""} ${isPlayingHere ? "active" : ""}`}>
                  <button type="button" className="lk mono" onClick={jumpToCue} title="点一下从这里回听">{fmtSec(c.start)}</button>
                  <div className="heard-cue-body">
                    {editSp?.idx === idx ? (
                      <span className="heard-sp-edit">
                        <input className="input" value={editSp.val} onChange={(e) => setEditSp({ idx, val: e.target.value })}
                          placeholder="输入真实姓名" style={{ width: 110, padding: "2px 6px" }} />
                        <button type="button" className="btn sm p" onClick={() => void rename("session")}>这场都改</button>
                        <button type="button" className="btn sm" onClick={() => void rename("single")}>只改这句</button>
                        <button type="button" className="lk" onClick={() => setEditSp(null)}>取消</button>
                      </span>
                    ) : (
                      <button type="button" className="heard-sp" title="点一下修改说话人" onClick={() => setEditSp({ idx, val: c.speaker })}>
                        {c.speaker}
                      </button>
                    )}
                    <button
                      type="button"
                      className="heard-cue-tx"
                      onClick={jumpToCue}
                      title={detail.audio_file ? "点一下从这句开始回听录音" : undefined}
                    >
                      {c.text}
                    </button>
                  </div>
                </div>
              );
            })}
            {(detail.pending?.length ?? 0) > 0 && !(isListeningHere && !liveTranscribe) && (
              <div className="heard-finishing"><span className="heard-spin" /><span>正在补转写，还有 {detail.pending!.length} 段</span></div>
            )}
            {isListeningHere && !liveTranscribe ? (
              <div className="note">转写已暂停；录音照常，继续转写或停止后补上</div>
            ) : (!detail.cues || detail.cues.length === 0) && !(detail.pending?.length) && (
              <div className="note">{isListeningHere ? "正在听，说话后几秒出字幕…" : "暂无逐字稿"}</div>
            )}
          </div>

          <div className="heard-card heard-notes">
            <div className="heard-card-hd">
              <b>笔记{detail.notes?.length ? `（${detail.notes.length}）` : ""}</b>
            </div>
            <textarea
              className="input heard-note-in"
              rows={2}
              value={noteIn}
              placeholder={isListeningHere ? `记一笔，回车保存（${fmtSec(elapsedSec)}）` : "记一笔，回车保存"}
              onChange={(e) => setNoteIn(e.target.value)}
              onKeyDown={(e) => {
                if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
                e.preventDefault();
                const at = isListeningHere ? elapsedSec : (playTime > 0 ? playTime : detail.duration);
                void addNote(detail.id, at);
              }}
            />
            {(detail.notes || []).map((n) => (
              <div key={n.id} className="heard-note">
                <button type="button" className="lk mono" disabled={!detail.audio_file}
                  title={detail.audio_file ? "点一下从这里回听" : undefined} onClick={() => jumpTo(n.at)}>{fmtSec(n.at)}</button>
                {editNote?.id === n.id ? (
                  <textarea
                    className="input heard-note-in"
                    rows={2}
                    autoFocus
                    onFocus={(e) => e.currentTarget.setSelectionRange(e.currentTarget.value.length, e.currentTarget.value.length)}
                    value={editNote.val}
                    onChange={(e) => setEditNote({ id: n.id, val: e.target.value })}
                    onBlur={() => {
                      // 回车和 Esc 都靠失焦收尾，保存只在这一处，不会存两次
                      if (cancelNoteRef.current) { cancelNoteRef.current = false; setEditNote(null); return; }
                      void saveNote(detail.id, n.id, editNote.val);
                    }}
                    onKeyDown={(e) => {
                      if (e.key === "Escape") { e.preventDefault(); cancelNoteRef.current = true; e.currentTarget.blur(); return; }
                      if (e.key !== "Enter" || e.shiftKey || e.nativeEvent.isComposing) return;
                      e.preventDefault();
                      e.currentTarget.blur();
                    }}
                  />
                ) : (
                  <button type="button" className="heard-note-tx" title="点一下修改，清空就是删掉"
                    onClick={() => setEditNote({ id: n.id, val: n.text })}>{n.text}</button>
                )}
              </div>
            ))}
          </div>
          </div>
        </div>
      ) : (
        <div className="heard-list">
          {(data?.sessions || []).map((s) => {
            const isRowActive = isListening && (listeningId === s.id || recRef.current?.sid === s.id);
            return (
              <div key={s.id} className="heard-row-wrap">
                <button type="button" className="heard-row" onClick={() => void openSession(s.id)}>
                  <div>
                    <b>{s.title}</b>
                    <small>{Math.max(1, Math.round(s.duration / 60))} 分钟 · {s.speakers_count || 1} 人</small>
                  </div>
                  <div className="heard-row-sum">
                    {s.summary || (isRowActive ? "正在录音…" : (s.status === "stopped" ? "已停止录音 · 点一下继续录或整理纪要" : "点一下查看逐字稿"))}
                  </div>
                  <span className="note">{s.created_str}</span>
                </button>
                <button
                  type="button"
                  className={`btn sm heard-row-del ${confirmDelId === s.id ? "danger" : ""}`}
                  disabled={isRowActive}
                  title={isRowActive ? "正在录音中，请先停止再删除" : "删除这场记录"}
                  onClick={() => void deleteSessionById(s.id)}
                >
                  {confirmDelId === s.id ? "确认删除" : "删除"}
                </button>
              </div>
            );
          })}
          {data && data.sessions.length === 0 && (
            <div className="hempty">点「开始录音」记一场会，或「导入录音」转写；录音和逐字稿只留在本机</div>
          )}
          {(data?.voiceprints || []).length > 0 && (
            <details className="smore" style={{ marginTop: 10 }}>
              <summary>已记住的声音（{data!.voiceprints.length} 人）</summary>
              <div className="mchips">
                {data!.voiceprints.map((v) => (
                  <button key={v.name} type="button" title="点一下忘记这个人的声音" onClick={async () => {
                    await api(`/api/heard/voiceprints/${encodeURIComponent(v.name)}`, { method: "DELETE" });
                    await refresh();
                  }}>{v.name} ✕</button>
                ))}
              </div>
            </details>
          )}
        </div>
      )}
    </div>
  );
}
