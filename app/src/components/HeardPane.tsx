// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 记录 · 听到的：实时会议听写、导入音视频、崩溃草稿恢复、语义/关键词搜索、录音跳转播放与说话人纠错。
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

interface HeardSessionDetail extends HeardSessionSummary {
  cues: HeardCue[];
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

const fmtSec = (s: number) => `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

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

export function HeardPane() {
  const [q, setQ] = useState("");
  const [data, setData] = useState<HeardResp | null>(null);
  const [detail, setDetail] = useState<HeardSessionDetail | null>(null);
  const [playTime, setPlayTime] = useState(0);
  const [localOnly, setLocalOnly] = useState(false);
  const [onlineMode, setOnlineMode] = useState(false);
  const [titleIn, setTitleIn] = useState("");
  const [busy, setBusy] = useState("");
  const [note, setNote] = useState("");
  const [copiedWhat, setCopiedWhat] = useState<string>("");
  const [confirmDel, setConfirmDel] = useState(false);
  const [editSp, setEditSp] = useState<{ idx: number; val: string } | null>(null);
  const audioRef = useRef<HTMLAudioElement>(null);
  const recRef = useRef<{ mr: MediaRecorder; stream: MediaStream; sid: string; stop: boolean } | null>(null);
  const importRef = useRef<HTMLInputElement>(null);

  async function refresh(search = q) {
    const qs = search.trim() ? `?q=${encodeURIComponent(search.trim())}` : "";
    const r = await api<HeardResp>(`/api/heard${qs}`);
    setData(r);
  }

  useEffect(() => {
    const t = window.setTimeout(() => void refresh(q), q ? 220 : 0);
    return () => window.clearTimeout(t);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [q]);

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

  async function startListening() {
    if (!localStorage.getItem("yip.heard.notice")) {
      localStorage.setItem("yip.heard.notice", "1");
      setNote("提醒：录别人说话，记得先跟在场的人打声招呼");
    } else {
      setNote("");
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const sess = await api<HeardSessionDetail & { system_audio_note?: string }>("/api/heard/start", {
        body: { title: titleIn.trim(), mode: onlineMode ? "both" : "mic", local_only: localOnly },
      });
      if (sess.system_audio_note) setNote(sess.system_audio_note);
      setTitleIn("");
      setDetail(sess);

      const state = { mr: new MediaRecorder(stream), stream, sid: sess.id, stop: false };
      recRef.current = state;

      const recordSlice = () => {
        if (state.stop) return;
        const mr = new MediaRecorder(stream);
        state.mr = mr;
        const chunks: Blob[] = [];
        mr.ondataavailable = (ev) => { if (ev.data.size > 0) chunks.push(ev.data); };
        mr.onstop = async () => {
          if (chunks.length) {
            const blob = new Blob(chunks, { type: mr.mimeType || "audio/webm" });
            const fd = new FormData();
            fd.append("file", blob, "slice.webm");
            await api(`/api/heard/${state.sid}/chunk?channel=mic`, { method: "POST", body: fd }).catch(() => {});
            await openSession(state.sid).catch(() => {});
          }
          if (!state.stop) recordSlice();
        };
        mr.start();
        window.setTimeout(() => {
          if (mr.state === "recording") mr.stop();
        }, 4500);
      };
      recordSlice();
      await refresh();
    } catch (e) {
      setNote(`打不开麦克风：${(e as Error).message}`);
    }
  }

  async function stopListening() {
    const cur = recRef.current;
    const sid = cur?.sid || data?.active?.id;
    if (cur) {
      cur.stop = true;
      if (cur.mr.state === "recording") cur.mr.stop();
      cur.stream.getTracks().forEach((t) => t.stop());
      recRef.current = null;
    }
    if (!sid) return;
    setBusy("正在整理纪要…");
    try {
      const done = await api<HeardSessionDetail>(`/api/heard/${sid}/finish`, { body: { local_only: localOnly } });
      setDetail(done);
      await refresh();
    } finally {
      setBusy("");
    }
  }

  async function importFile(file: File) {
    setBusy("正在转写并整理…");
    setNote("");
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
      setNote(`导入失败：${(e as Error).message}`);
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

  const isListening = Boolean(recRef.current || data?.active);

  return (
    <div className="heard-wrap">
      <div className="heard-bar">
        <label className="rsearch" style={{ flex: 1 }}>
          <Icon name="search" />
          <input value={q} onChange={(e) => setQ(e.target.value)} placeholder="搜听过的会议、人名、数字，比如「老王 120 套」" />
        </label>
        <label className="heard-local-chk" title="开腾讯会议、飞书时同时听电脑里的声音">
          <input type="checkbox" checked={onlineMode} onChange={(e) => setOnlineMode(e.target.checked)} />
          <span>含电脑声音</span>
        </label>
        <label className="heard-local-chk" title="勾选后只用本机 Ollama 整理，文字不出电脑">
          <input type="checkbox" checked={localOnly} onChange={(e) => setLocalOnly(e.target.checked)} />
          <span>仅本机整理</span>
        </label>
        {isListening ? (
          <>
            <button type="button" className="btn sm" onClick={async () => {
              const sid = recRef.current?.sid || data?.active?.id;
              if (sid) {
                await api(`/api/heard/${sid}/mark`, { body: { note: "重点" } });
                await openSession(sid);
              }
            }}>这句记下来</button>
            <button type="button" className="btn sm p" style={{ background: "var(--danger)" }} onClick={() => void stopListening()}>
              ■ 散会整理
            </button>
          </>
        ) : (
          <>
            <input className="input heard-title-in" value={titleIn} onChange={(e) => setTitleIn(e.target.value)} placeholder="会议主题（可选）" />
            <button type="button" className="btn sm p" disabled={!!busy} onClick={() => void startListening()}>● 开始听</button>
            <button type="button" className="btn sm" disabled={!!busy} onClick={() => importRef.current?.click()}>导入录音</button>
            <input ref={importRef} type="file" accept="audio/*,video/*" hidden onChange={(e) => {
              const f = e.target.files?.[0];
              if (f) void importFile(f);
              e.target.value = "";
            }} />
          </>
        )}
      </div>

      {busy && <div className="note">{busy}</div>}
      {note && <div className="note">{note}</div>}

      {(data?.interrupted || []).map((it) => (
        <div key={it.id} className="cap-found">
          <span>上次「{it.title}」听到 {Math.max(1, Math.round(it.duration / 60))} 分钟中断了（已存 {it.cues_count} 句），接着整理吗</span>
          <span className="sp" />
          <button type="button" className="btn sm p" onClick={async () => {
            setBusy("正在恢复整理…");
            const d = await api<HeardSessionDetail>(`/api/heard/${it.id}/finish`, { body: { local_only: localOnly } });
            setDetail(d);
            setBusy("");
            await refresh();
          }}>接着整理</button>
        </div>
      ))}

      {q.trim() && (data?.hits || []).length > 0 && (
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
              <button type="button" className="btn sm" onClick={() => void copyFile("notes")}>
                {copiedWhat === "notes" ? "已复制" : "复制纪要"}
              </button>
              <button type="button" className="btn sm" onClick={() => void copyFile("transcript")}>
                {copiedWhat === "transcript" ? "已复制" : "复制逐字稿"}
              </button>
              {detail.audio_file && (
                <button type="button" className="btn sm" onClick={() => void copyFile("audio")}>
                  {copiedWhat === "audio" ? "已复制" : "复制录音"}
                </button>
              )}
              <button type="button" className="btn sm p" onClick={() => void copyFile("all")}>
                {copiedWhat === "all" ? "已复制" : "复制全部文件"}
              </button>
              <button
                type="button"
                className={`btn sm ${confirmDel ? "danger" : ""}`}
                onClick={async () => {
                  if (!confirmDel) {
                    setConfirmDel(true);
                    window.setTimeout(() => setConfirmDel(false), 4000);
                    return;
                  }
                  setConfirmDel(false);
                  try {
                    await api(`/api/heard/${detail.id}`, { method: "DELETE" });
                    setDetail(null);
                    setNote("已删除该场记录");
                    await refresh();
                  } catch (e) {
                    setNote(`删除失败：${(e as Error).message}`);
                  }
                }}
              >
                {confirmDel ? "确认删除" : "删除"}
              </button>
            </div>
          </div>
          {detail.audio_file && (
            <AudioPlayer
              src={rawUrl(`/api/heard/${detail.id}/audio`)}
              audioRef={audioRef}
              showRate
              fileHint={detail.folder || detail.audio_file}
              onTimeUpdate={setPlayTime}
              onReveal={() => {
                api(`/api/heard/${detail.id}/reveal`, { method: "POST" }).catch((e) => setNote((e as Error).message));
              }}
            />
          )}
          {detail.summary && (
            <div className="heard-card">
              <b>纪要</b>
              <p>{detail.summary}</p>
              {detail.decisions?.length > 0 && (
                <ul>{detail.decisions.map((d, i) => <li key={i}>决定：{d}</li>)}</ul>
              )}
              {detail.todos?.length > 0 && (
                <ul>{detail.todos.map((t, i) => <li key={i}>待办：{t.who ? `${t.who} ` : ""}{t.what}{t.when ? `（${t.when}）` : ""}</li>)}</ul>
              )}
            </div>
          )}
          <div className="heard-cues">
            {(detail.cues || []).map((c, idx) => {
              const nextStart = detail.cues[idx + 1]?.start ?? Number.POSITIVE_INFINITY;
              const isPlayingHere = Boolean(detail.audio_file) && playTime >= c.start && playTime < nextStart && playTime > 0;
              const jumpToCue = () => {
                if (!audioRef.current) return;
                audioRef.current.currentTime = c.start;
                setPlayTime(c.start);
                void audioRef.current.play().catch(() => {});
              };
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
            {(!detail.cues || detail.cues.length === 0) && (
              <div className="note">{isListening ? "正在听，说话后几秒出字幕…" : "暂无逐字稿"}</div>
            )}
          </div>
        </div>
      ) : (
        <div className="heard-list">
          {(data?.sessions || []).map((s) => (
            <button key={s.id} type="button" className="heard-row" onClick={() => void openSession(s.id)}>
              <div>
                <b>{s.title}</b>
                <small>{Math.max(1, Math.round(s.duration / 60))} 分钟 · {s.speakers_count || 1} 人</small>
              </div>
              <div className="heard-row-sum">{s.summary || (s.status === "recording" ? "正在听…" : "点一下查看逐字稿")}</div>
              <span className="note">{s.created_str}</span>
            </button>
          ))}
          {data && data.sessions.length === 0 && (
            <div className="hempty">点「开始听」记一场会，或「导入录音」转写整理；录音和逐字稿只留在本机</div>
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
