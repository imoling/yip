// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 统一主题音视频播放器：完全跟随 Yip 色板（浅色/深色/暖土绘本），支持倍速、点字跳转高亮、一键在访达打开源文件。
import { useEffect, useRef, useState, type RefObject } from "react";
import { Icon } from "./Icon";

const fmtTime = (sec: number) => {
  if (!Number.isFinite(sec) || sec < 0) return "00:00";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60);
  return `${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
};

const RATES = [1, 1.25, 1.5, 2];

export function AudioPlayer({
  src,
  audioRef,
  compact,
  autoPlay,
  showRate,
  fileHint,
  onReveal,
  onTimeUpdate,
  marks,
}: {
  src: string;
  /** 进度条上标的位置（秒），点一下跳过去；听到的用来标笔记 */
  marks?: { at: number; title: string }[];
  audioRef?: RefObject<HTMLAudioElement>;
  compact?: boolean;
  autoPlay?: boolean;
  showRate?: boolean;
  fileHint?: string;
  onReveal?: () => void;
  onTimeUpdate?: (sec: number) => void;
}) {
  const innerRef = useRef<HTMLAudioElement>(null);
  const ref = audioRef || innerRef;
  const [playing, setPlaying] = useState(false);
  const [cur, setCur] = useState(0);
  const [dur, setDur] = useState(0);
  const [rateIdx, setRateIdx] = useState(0);

  useEffect(() => {
    setPlaying(false);
    setCur(0);
    setDur(0);
    if (autoPlay && ref.current) {
      ref.current.currentTime = 0;
      void ref.current.play().catch(() => {});
    }
  }, [src, autoPlay, ref]);

  function toggle() {
    const a = ref.current;
    if (!a) return;
    if (a.paused) {
      void a.play().catch(() => {});
    } else {
      a.pause();
    }
  }

  function seek(nextSec: number) {
    const a = ref.current;
    if (!a) return;
    a.currentTime = nextSec;
    setCur(nextSec);
    onTimeUpdate?.(nextSec);
  }

  function cycleRate() {
    const next = (rateIdx + 1) % RATES.length;
    setRateIdx(next);
    if (ref.current) ref.current.playbackRate = RATES[next];
  }

  const pct = dur > 0 ? Math.min(100, (cur / dur) * 100) : 0;

  return (
    <div className={`ymp-audio ${compact ? "compact" : ""}`}>
      <audio
        ref={ref}
        src={src}
        preload="metadata"
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => setPlaying(false)}
        onLoadedMetadata={(e) => setDur(e.currentTarget.duration || 0)}
        onDurationChange={(e) => setDur(e.currentTarget.duration || 0)}
        onTimeUpdate={(e) => {
          const t = e.currentTarget.currentTime || 0;
          setCur(t);
          onTimeUpdate?.(t);
        }}
      />
      <button type="button" className="ymp-play" onClick={toggle} aria-label={playing ? "暂停" : "播放"}>
        {playing ? (
          <svg width="11" height="11" viewBox="0 0 12 12" fill="currentColor"><rect x="2" y="1.5" width="3" height="9" rx="1" /><rect x="7" y="1.5" width="3" height="9" rx="1" /></svg>
        ) : (
          <svg width="11" height="11" viewBox="0 0 12 12" fill="currentColor" style={{ marginLeft: 1 }}><path d="M2.5 1.5l8 4.5-8 4.5z" /></svg>
        )}
      </button>

      <div className="ymp-track-wrap">
        <div className="ymp-track">
          <div className="ymp-fill" style={{ width: `${pct}%` }} />
          {dur > 0 && (marks || []).filter((m) => m.at <= dur).map((m, k) => (
            <button key={k} type="button" className="ymp-mark" style={{ left: `${(m.at / dur) * 100}%` }}
              title={m.title} aria-label={m.title} onClick={() => seek(m.at)} />
          ))}
          <input
            type="range"
            min={0}
            max={dur || 1}
            step={0.1}
            value={cur}
            onChange={(e) => seek(Number(e.target.value))}
            aria-label="播放进度"
          />
        </div>
      </div>

      <span className="ymp-time mono">
        {fmtTime(cur)} / {fmtTime(dur)}
      </span>

      {showRate && (
        <button type="button" className="ymp-chip" onClick={cycleRate} title="点一下切换倍速">
          {RATES[rateIdx]}×
        </button>
      )}

      {onReveal && (
        <button type="button" className="ymp-ic" onClick={onReveal} title={fileHint ? `在访达中显示：${fileHint}` : "在访达中显示音频文件"}>
          <Icon name="folder" size={14} />
        </button>
      )}
    </div>
  );
}

export function VideoPlayer({
  src,
  poster,
  fileHint,
  onReveal,
}: {
  src: string;
  poster?: string;
  fileHint?: string;
  onReveal?: () => void;
}) {
  const ref = useRef<HTMLVideoElement | null>(null);
  const wrapRef = useRef<HTMLDivElement | null>(null);
  const [playing, setPlaying] = useState(false);
  const [muted, setMuted] = useState(false);
  const [cur, setCur] = useState(0);
  const [dur, setDur] = useState(0);

  function toggle() {
    const v = ref.current;
    if (!v) return;
    if (v.paused) {
      void v.play().catch(() => {});
    } else {
      v.pause();
    }
  }

  function toggleMute() {
    const v = ref.current;
    if (!v) return;
    v.muted = !v.muted;
    setMuted(v.muted);
  }

  function toggleFullscreen() {
    const el = wrapRef.current || ref.current;
    if (!el) return;
    if (document.fullscreenElement) {
      void document.exitFullscreen().catch(() => {});
    } else {
      void el.requestFullscreen?.().catch(() => {});
    }
  }

  const pct = dur > 0 ? Math.min(100, (cur / dur) * 100) : 0;

  return (
    <div ref={wrapRef} className={`ymp-vid ${playing ? "playing" : "paused"}`}>
      <video
        ref={ref}
        src={src}
        poster={poster}
        playsInline
        preload="metadata"
        onClick={toggle}
        onPlay={() => setPlaying(true)}
        onPause={() => setPlaying(false)}
        onEnded={() => setPlaying(false)}
        onLoadedMetadata={(e) => setDur(e.currentTarget.duration || 0)}
        onTimeUpdate={(e) => setCur(e.currentTarget.currentTime || 0)}
      />

      {!playing && (
        <button type="button" className="ymp-vid-center" onClick={toggle} aria-label="播放视频">
          <svg width="20" height="20" viewBox="0 0 16 16" fill="currentColor" style={{ marginLeft: 2 }}>
            <path d="M4 2.5l9.5 5.5L4 13.5z" />
          </svg>
        </button>
      )}

      {onReveal && (
        <button
          type="button"
          className="ymp-vid-reveal"
          onClick={(e) => { e.stopPropagation(); onReveal(); }}
          title={fileHint ? `在访达中显示：${fileHint}` : "在访达中显示视频文件"}
        >
          <Icon name="folder" size={13} />
          <span>访达</span>
        </button>
      )}

      <div className="ymp-vid-bar" onClick={(e) => e.stopPropagation()}>
        <button type="button" className="ymp-vb-btn" onClick={toggle} aria-label={playing ? "暂停" : "播放"}>
          {playing ? (
            <svg width="11" height="11" viewBox="0 0 12 12" fill="currentColor"><rect x="2" y="1.5" width="3" height="9" rx="1" /><rect x="7" y="1.5" width="3" height="9" rx="1" /></svg>
          ) : (
            <svg width="11" height="11" viewBox="0 0 12 12" fill="currentColor" style={{ marginLeft: 1 }}><path d="M2.5 1.5l8 4.5-8 4.5z" /></svg>
          )}
        </button>
        <div className="ymp-track">
          <div className="ymp-fill" style={{ width: `${pct}%` }} />
          <input
            type="range"
            min={0}
            max={dur || 1}
            step={0.05}
            value={cur}
            onChange={(e) => {
              const t = Number(e.target.value);
              if (ref.current) ref.current.currentTime = t;
              setCur(t);
            }}
            aria-label="视频进度"
          />
        </div>
        <span className="ymp-vb-time mono">{fmtTime(cur)} / {fmtTime(dur)}</span>
        <button type="button" className="ymp-vb-btn" onClick={toggleMute} title={muted ? "取消静音" : "静音"} aria-label={muted ? "取消静音" : "静音"}>
          {muted ? (
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
              <path d="M2.5 6v4h3l3.5 3V3L5.5 6h-3z" />
              <path d="M11.5 6l3 4M14.5 6l-3 4" />
            </svg>
          ) : (
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round">
              <path d="M2.5 6v4h3l3.5 3V3L5.5 6h-3z" />
              <path d="M11.5 5.5a3.5 3.5 0 0 1 0 5M13.5 3.5a6.5 6.5 0 0 1 0 9" />
            </svg>
          )}
        </button>
        <button type="button" className="ymp-vb-btn" onClick={toggleFullscreen} title="全屏" aria-label="全屏">
          <svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round">
            <path d="M1.5 4.5V1.5h3M10.5 4.5V1.5h-3M1.5 7.5v3h3M10.5 7.5v3h-3" />
          </svg>
        </button>
      </div>
    </div>
  );
}
