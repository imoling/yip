// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 右栏「流程」：一句话出片的 12 步（界面稿 docs/视觉对比/v19-一句话出片.html）。状态从后端按文件推出来，这里只画和发动作。
import { useCallback, useEffect, useRef, useState } from "react";
import { api, rawUrl } from "../api";
import type { PipelineAsset, PipelineIssue, PipelineStatus, PipelineStep, PipelineStyle, Worker } from "../types";
import { Avatar } from "./Avatar";
import { Icon } from "./Icon";

const DIMS = ["钩子", "闭环", "讲法", "事实", "画面", "声音", "节奏", "像不像 PPT", "守风格"];
const ASPECT: Record<string, string> = { "9:16": "竖屏 9:16", "16:9": "横屏 16:9" };
const GENRE: Record<string, string> = { launch: "发布片", demo: "演示片" };
const durLabel = (s: number) => (s % 60 === 0 ? `${s / 60} 分钟` : `${s} 秒`);
const fileName = (rel: string) => rel.split("/").pop() || rel;
const tSec = (t: string) => { const [m, s] = t.split(":").map(Number); return (m || 0) * 60 + (s || 0); };
const RUNNING: Record<string, string> = { brief: "正在写", research: "正在查", angles: "正在拆", script: "正在写",
  style: "正在画样帧", storyboard: "正在拆分镜", assets: "正在找", voice: "正在配音", scenes: "正在写镜头", review: "正在审" };

/** 出片流程的状态：打开项目、文件变了、后端推「pipeline」时重读；Studio 用它画页签上的小标，流程页用它画步骤 */
export function usePipeline(projectPath: string, enabled: boolean, fileTick: number) {
  const [st, setSt] = useState<PipelineStatus | null>(null);
  const timer = useRef(0);
  const load = useCallback(() => {
    if (!enabled || !projectPath) { setSt(null); return; }
    api<PipelineStatus>(`/api/pipeline?path=${encodeURIComponent(projectPath)}`)
      .then((r) => setSt(r && r.steps ? r : null))
      .catch(() => {});
  }, [projectPath, enabled]);
  useEffect(() => { load(); }, [load, fileTick]);
  useEffect(() => {
    const on = (e: Event) => {
      const d = (e as CustomEvent).detail || {};
      if (d.path && d.path !== projectPath) return;
      window.clearTimeout(timer.current);
      timer.current = window.setTimeout(load, 120);
    };
    window.addEventListener("yip:pipeline", on);
    return () => window.removeEventListener("yip:pipeline", on);
  }, [load, projectPath]);
  return [st, setSt] as const;
}

/** 页签上的小标：有不过的显示条数，等你看显示「等你看」 */
export function pipelineBadge(st: PipelineStatus | null): string {
  if (!st) return "";
  const bad = st.steps.find((s) => s.state === "bad");
  if (bad?.review) return String(bad.review.issues.length);
  if (st.steps.some((s) => s.state === "wait" || s.state === "stale" || s.state === "error")) return "等你看";
  return "";
}

export function PipelinePane({ projectPath, st, onSt, squad, workers, onOpenFile, onPlay, onAim, onError }: {
  projectPath: string;
  st: PipelineStatus | null;
  onSt: (st: PipelineStatus) => void;
  squad: string[];
  workers: Worker[];
  onOpenFile: (rel: string) => void;
  /** 打开一版小样，sec 给了就跳到那一秒 */
  onPlay: (rel: string, sec?: number) => void;
  /** 「改一下」：下一句话直接交给这个人 */
  onAim: (wid: string, label: string) => void;
  onError: (msg: string) => void;
}) {
  const [busy, setBusy] = useState("");
  const [menu, setMenu] = useState<string>("");  // 正在换人的那一步
  const [allDone, setAllDone] = useState(false); // 做完的那几步展开看
  const [lib, setLib] = useState<PipelineStyle[] | null>(null); // 风格库浮层
  const [drop, setDrop] = useState("");  // 正拖着图悬在哪一格上（rel，或「+」）
  const raw = (rel: string) => rawUrl(`/api/projects/raw?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`);

  async function openLib() {
    if (lib) { setLib(null); return; }
    try { setLib(await api<PipelineStyle[]>("/api/styles")); } catch (e) { onError((e as Error).message); }
  }

  /** 把主人拖进来的图放进 assets/：落在某一格上就顶替那一张（同名），落在「+」上就新加 */
  async function putAsset(e: React.DragEvent, replace?: PipelineAsset) {
    e.preventDefault();
    setDrop("");
    const f = Array.from(e.dataTransfer.files).find((x) => /^(image|video)\//.test(x.type));
    if (!f) return;
    setBusy("asset:assets");
    try {
      const name = replace ? fileName(replace.rel).replace(/\.[^.]+$/, "") + (f.name.match(/\.[^.]+$/)?.[0] || "") : f.name;
      if (replace) await api("/api/projects/delete", { body: { path: projectPath, rel: replace.rel } });
      const fd = new FormData();
      fd.append("path", projectPath);
      fd.append("target_dir", "assets");
      fd.append("rels", replace ? `${(replace.rel.split("/").slice(1, -1).join("/") + "/").replace(/^\//, "")}${name}` : f.name);
      fd.append("files", f, name);
      const r = await api<{ items: { rel: string }[] }>("/api/projects/import", { method: "POST", body: fd });
      for (const it of r.items || []) await api("/api/pipeline/asset_mine", { body: { path: projectPath, rel: it.rel } });
      const s2 = await api<PipelineStatus>(`/api/pipeline?path=${encodeURIComponent(projectPath)}`);
      if (s2?.steps) onSt(s2);
    } catch (err) {
      onError((err as Error).message);
    } finally {
      setBusy("");
    }
  }

  async function act(action: string, step: string, extra: Record<string, unknown> = {}) {
    setBusy(`${action}:${step}`);
    try {
      const r = await api<{ pipeline: PipelineStatus }>(`/api/pipeline/${action}`, { body: { path: projectPath, step, ...extra } });
      if (r?.pipeline) onSt(r.pipeline);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setBusy("");
    }
  }

  if (!st) return <div className="st-blank-stage"><span className="note">正在读流程…</span></div>;

  const steps = st.steps;
  const firstOpen = steps.findIndex((s) => s.state !== "done");
  // 当前之前做完的超过 4 步，并成一行
  const fold = !allDone && firstOpen > 4;
  const firstTodo = steps.find((s) => s.state === "todo");
  const active = steps.some((s) => ["running", "wait", "stale", "bad", "error"].includes(s.state));
  const lastDraft = st.drafts[st.drafts.length - 1];

  function ownerBtn(s: PipelineStep, verb = "") {
    return (
      <span className="pl-who-wrap">
        <button className={`pl-who ${menu === s.id ? "on" : ""}`} onClick={() => setMenu(menu === s.id ? "" : s.id)}
          title="换人">
          <Avatar id={s.owner} workers={workers} size={18} />
          <span>{s.owner_name}{verb ? ` ${verb}` : ""}</span>
          <Icon name="chev" size={11} />
        </button>
        {menu === s.id && (
          <>
            <div className="pl-mask" onClick={() => setMenu("")} />
            <div className="pl-pop">
              {squad.length > 0 && <div className="h">小队</div>}
              {squad.map((id) => workers.find((w) => w.id === id)).filter(Boolean).map((w) => (
                <button key={w!.id} className={w!.id === s.owner ? "on" : ""}
                  onClick={() => { setMenu(""); if (w!.id !== s.owner) act("owner", s.id, { worker_id: w!.id }); }}>
                  <Avatar id={w!.id} workers={workers} size={18} /><span>{w!.name}</span>
                  {w!.id === s.owner && <Icon name="check" size={13} />}
                </button>
              ))}
              {squad.length > 0 && <hr />}
              <div className="pl-pop-more">
                {workers.filter((w) => w.enabled !== false && !squad.includes(w.id)).map((w) => (
                  <button key={w.id} className={w.id === s.owner ? "on" : ""}
                    onClick={() => { setMenu(""); if (w.id !== s.owner) act("owner", s.id, { worker_id: w.id }); }}>
                    <Avatar id={w.id} workers={workers} size={18} /><span>{w.name}</span>
                    {w.source === "external" && <small>外部</small>}
                  </button>
                ))}
              </div>
            </div>
          </>
        )}
      </span>
    );
  }

  function files(s: PipelineStep) {
    if (!s.files.length) return null;
    return (
      <div className="pl-files">
        {s.files.slice(0, 4).map((f) => (
          <button key={f} className="pl-file" onClick={() => (/\.(mp4|mov)$/.test(f) ? onPlay(f) : onOpenFile(f))}>
            <Icon name={/\.(mp4|mov)$/.test(f) ? "play" : "doc"} size={13} /><span>{fileName(f)}</span>
          </button>
        ))}
        {s.id === "storyboard" && s.scenes ? <small>{s.scenes} 镜</small> : null}
        {s.id === "scenes" && s.count ? <small>{s.count} 个</small> : null}
      </div>
    );
  }

  function issueRow(it: PipelineIssue, i: number) {
    return (
      <button key={i} className="pl-issue" onClick={() => lastDraft && onPlay(lastDraft.rel, tSec(it.t))}>
        <code>{it.t}</code>
        <span>{it.text}</span>
        <small>{it.file}</small>
      </button>
    );
  }

  function card(s: PipelineStep) {
    const b = (a: string) => busy === `${a}:${s.id}`;
    const r = s.render;
    return (
      <div key={s.id} className={`pl-card ${s.state}`}>
        <div className="pl-hd">
          <span className="pl-n">{s.n}</span>
          <b>{s.title}</b>
          <span className="sp" />
          {s.state === "running" && r
            ? <span className="pl-note">{r.tier === "final" ? "正在出 1080P" : r.tier === "frame" ? "正在截样帧" : "正在出 720P"}</span>
            : s.id === "draft" || s.id === "final" ? null
              : ownerBtn(s, s.state === "running" ? RUNNING[s.id] || "正在做" : s.state === "bad" && s.review ? `· ${s.review.issues.length} 条不过` : "")}
        </div>
        {s.state === "running" && r && (
          <>
            {r.scenes.length > 0 && (
              <div className="pl-scenes" style={{ gridTemplateColumns: `repeat(${Math.min(12, r.scenes.length)}, 1fr)` }}>
                {r.scenes.map((x, i) => <span key={i} className={x}>{String(i + 1).padStart(2, "0")}</span>)}
              </div>
            )}
            <div className="pl-bar"><i style={{ width: `${r.total ? Math.round((r.done / r.total) * 100) : 0}%` }} /></div>
            <div className="pl-prog">
              <span>{r.total ? `${r.done} / ${r.total} 帧` : "正在拼接和混音"}</span>
              <span>{r.eta > 0 ? `还要约 ${r.eta >= 60 ? `${Math.ceil(r.eta / 60)} 分钟` : `${r.eta} 秒`}` : ""}</span>
            </div>
          </>
        )}
        {s.id === "style" && s.state === "wait" && !s.chosen && s.candidates && s.candidates.length > 0 && (
          <div className="pl-frames">
            {s.candidates.map((c, i) => (
              <button key={c.id} className="pl-frame" disabled={!!busy} title={c.essence}
                onClick={() => act("style", "style", { style: c.id })}>
                {c.frame ? <img src={raw(c.frame)} alt={c.name} /> : <span className="ph" />}
                <b>{c.name}{i === 0 && <i>推荐</i>}</b>
                {c.why && <small>{c.why}</small>}
              </button>
            ))}
          </div>
        )}
        {s.id === "assets" && s.assets && s.assets.length > 0 && s.state !== "running" && (
          <div className="pl-assets">
            {s.assets.slice(0, 24).map((a) => (
              <button key={a.rel} className={`pl-asset ${drop === a.rel ? "drop" : ""}`} title={`${a.rel}${a.license ? ` · ${a.license}` : ""}`}
                onClick={() => onOpenFile(a.rel)}
                onDragOver={(e) => { e.preventDefault(); setDrop(a.rel); }} onDragLeave={() => setDrop("")}
                onDrop={(e) => putAsset(e, a)}>
                {a.video ? <video src={raw(a.rel)} muted preload="metadata" /> : <img src={raw(a.rel)} alt="" loading="lazy" />}
                {a.shot && <code>{a.shot}</code>}
                {(a.ai || a.check) && <em className={a.check ? "warn" : ""}>{a.check ? "待确认" : "AI"}</em>}
              </button>
            ))}
            <span className={`pl-asset add ${drop === "+" ? "drop" : ""}`} title="拖图进来"
              onDragOver={(e) => { e.preventDefault(); setDrop("+"); }} onDragLeave={() => setDrop("")}
              onDrop={(e) => putAsset(e)}><Icon name="plus" size={16} /></span>
          </div>
        )}
        {s.state !== "running" && s.state !== "bad" && !(s.id === "style" && s.candidates?.length && !s.chosen) && !(s.id === "assets" && s.assets?.length) && files(s)}
        {s.state === "stale" && <div className="pl-warn">上游改过</div>}
        {s.state === "error" && <div className="pl-err">{s.error}</div>}
        {s.state === "bad" && s.review && (
          <>
            <div className="pl-score">
              {DIMS.map((d) => <span key={d} className={s.review!.scores[d] === false || s.review!.issues.some((x) => x.dim === d) ? "x" : ""}>{d}</span>)}
            </div>
            <div className="pl-issues">{s.review.issues.map(issueRow)}</div>
          </>
        )}
        <div className="pl-acts">
          {s.state === "wait" && !(s.id === "style" && !s.chosen) && <>
            <button className="btn p sm" disabled={!!busy} onClick={() => act("approve", s.id)}>{b("approve") ? "正在…" : "就按这个"}</button>
            <button className="btn sm" onClick={() => onAim(s.owner, `改${s.title} · ${s.owner_name}`)}>改一下</button>
          </>}
          {s.id === "style" && s.state !== "running" && (
            <span className="pl-lib-wrap">
              {s.state === "wait" && !s.chosen && (
                <button className="btn sm" onClick={() => onAim(s.owner, `改样帧 · ${s.owner_name}`)}>改一下</button>
              )}
              <button className={`btn sm ${lib ? "on" : ""}`} onClick={openLib}>风格库</button>
              {lib && (
                <>
                  <div className="pl-mask" onClick={() => setLib(null)} />
                  <div className="pl-pop pl-lib">
                    {lib.map((x) => (
                      <button key={x.id} className={x.id === s.chosen ? "on" : ""} disabled={!!busy}
                        onClick={() => { setLib(null); act("style", "style", { style: x.id }); }}>
                        {x.has_frame ? <img src={rawUrl(`/api/styles/${encodeURIComponent(x.id)}/frame`)} alt="" /> : <span className="ph" />}
                        <span><b>{x.name}</b><small>{x.essence}</small></span>
                      </button>
                    ))}
                  </div>
                </>
              )}
            </span>
          )}
          {s.state === "stale" && <>
            <button className="btn p sm" disabled={!!busy} onClick={() => act("run", s.id)}>重做这一步</button>
            <button className="btn sm" disabled={!!busy} onClick={() => act("approve", s.id)}>就按这个</button>
          </>}
          {s.state === "bad" && <>
            <button className="btn p sm" disabled={!!busy} onClick={() => act("rework", s.id)}>{b("rework") ? "正在派…" : "交给队员改"}</button>
            <button className="btn sm" disabled={!!busy} onClick={() => act("approve", s.id)}>我拍板放行</button>
            <span className="sp" />
            {s.review?.rel && <button className="btn sm" onClick={() => onOpenFile(s.review!.rel)}>审片单</button>}
          </>}
          {s.state === "error" && <>
            <button className="btn p sm" disabled={!!busy} onClick={() => act("fix", s.id)}>交给{s.owner_name}</button>
            <button className="btn sm" disabled={!!busy} onClick={() => act("run", s.id)}>再试一次</button>
          </>}
          {s.state === "todo" && (
            <button className="btn p sm" disabled={!!busy} onClick={() => act("run", s.id)}>
              {b("run") ? "正在…" : s.id === "draft" ? "出小样" : s.id === "final" ? "出成片" : s.id === "review" ? "审片" : "做这一步"}
            </button>
          )}
        </div>
      </div>
    );
  }

  function row(s: PipelineStep) {
    // 没开始的步骤：第一个（前面没有在做和等你看的）展开成卡片，其余一行淡色
    if (s.state === "todo" && s === firstTodo && !active) return card(s);
    if (s.state !== "done" && s.state !== "todo") return card(s);
    const done = s.state === "done";
    return (
      <div key={s.id} className={`pl-row ${done ? "done" : "todo"}`}>
        <span className="pl-n">{done ? <Icon name="check" size={11} /> : s.n}</span>
        <span>{s.title}</span>
        {done && s.files[0] && (
          <button className="pl-f" onClick={() => (/\.(mp4|mov)$/.test(s.files[0]) ? onPlay(s.files[0]) : onOpenFile(s.files[0]))}>
            {s.id === "storyboard" && s.scenes ? `${s.scenes} 镜` : s.id === "scenes" && s.count ? `scenes/ ${s.count} 个`
              : s.id === "style" && s.chosen_name ? s.chosen_name : s.id === "assets" && s.assets?.length ? `assets/ ${s.assets.length} 个` : fileName(s.files[0])}
          </button>
        )}
        {done && s.id === "final" && <button className="btn sm pl-again" disabled={!!busy} onClick={() => act("run", "final")}>再出一版</button>}
      </div>
    );
  }

  return (
    <div className="pl">
      <div className="pl-meta">
        {st.genre && st.genre !== "explain" && <><b>{GENRE[st.genre] || st.genre}</b><span>·</span></>}
        <b>{ASPECT[st.aspect] || st.aspect}</b><span>·</span><b>{durLabel(st.duration)}</b>
      </div>
      <div className="pl-steps">
        {fold && (
          <button className="pl-row done pl-fold" onClick={() => setAllDone(true)}>
            <span className="pl-n"><Icon name="check" size={11} /></span>
            <span>{steps[0].title} … {steps[firstOpen - 1].title}</span>
            <span className="pl-f">{firstOpen} 步</span>
          </button>
        )}
        {steps.map((s, i) => (fold && i < firstOpen ? null : row(s)))}
      </div>
      {st.drafts.length > 0 && (
        <div className="pl-vers">
          <span className="lbl">小样</span>
          {st.drafts.map((d) => (
            <button key={d.v} className={`pl-v ${d === lastDraft ? "on" : ""}`} onClick={() => onPlay(d.rel)} title={d.rel}>
              v{d.v}
              {d.review && (d.review.pass ? <Icon name="check" size={11} /> : <i>{d.review.fails}</i>)}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
