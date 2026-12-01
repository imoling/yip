// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 目标看板：和项目列表同一个版式（v15）：继续卡、一个目标一张卡（进行中 / 没定下来 / 暂停和完成），底下是定时任务。
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import type { Goal, ProjectSummary, StarterPack } from "../types";
import { openChatPage, openDirPage, when } from "../util";
import { Edit, type Auto } from "./Automations";
import { Art } from "./Art";
import { Icon } from "./Icon";
import { ContinueCard, KindIcon, QuickSheet, Tile, TileNew } from "./Tiles";

const home = (p: string) => p.replace(/^\/Users\/[^/]+/, "~");

/** 卡片和左栏共用：一句只写算得出来的进度。 */
export function goalHeadline(g: Goal): { text: string; behind: boolean } {
  const m = g.metric_view.find((x) => x.last != null);
  const stage = g.stage.index != null ? g.stage.title : "";
  if (!m) return { text: stage || g.last_note || g.target, behind: false };
  const val = m.mode === "quota" ? `${m.name} ${m.last_text} / ${m.plan_text}` : `${m.name} ${m.last_text}，计划 ${m.plan_text}`;
  return { text: stage ? `${stage} · ${val}` : val, behind: m.behind };
}

export function goalLeft(g: Goal): string {
  const l = g.stage.left;
  if (l == null) return g.kind === "maintain" ? "维持型" : "";
  return l >= 0 ? `还剩 ${l} 天` : `超期 ${-l} 天`;
}

export function Blocks({ list, big }: { list: string[]; big?: boolean }) {
  const cells: string[] = [...Array<string>(Math.max(0, 8 - list.length)).fill(""), ...list.slice(-8)];
  const tip: Record<string, string> = { none: "没动静", some: "有动静", notable: "值得看", miss: "没报数" };
  return (
    <div className={`gblocks ${big ? "big" : ""}`}>
      {cells.map((c, i) => <i key={i} className={c} title={tip[c] || ""} />)}
    </div>
  );
}

export function GoalProgress({ g }: { g: Goal }) {
  if (g.kind === "maintain") return <Blocks list={g.blocks} />;
  return (
    <div className="gsegs">
      {(g.stage.segs?.length ? g.stage.segs : [0]).map((f, i) => (
        <i key={i} style={{ background: f >= 1 ? "var(--accent)" : f > 0 ? `linear-gradient(to right, var(--accent) ${Math.round(f * 100)}%, color-mix(in srgb, var(--ink) 8%, transparent) ${Math.round(f * 100)}%)` : undefined }} />
      ))}
    </div>
  );
}

function GoalCard({ g }: { g: Goal }) {
  const h = goalHeadline(g);
  const late = g.metric_view.find((m) => m.behind && m.plan != null);
  return (
    <Tile icon={<KindIcon goal />} title={g.title}
      tag={late ? { text: `计划 ${late.plan_text}`, tone: "late" } : g.kind === "maintain" ? { text: "维持型" } : null}
      body={<GoalProgress g={g} />} line={h.text}
      footL={goalLeft(g) || `第 ${g.days} 天`} footR={g.when}
      onClick={() => openDirPage(g.project_path)} />
  );
}

export function Goals({ inShell }: { inShell: boolean }) {
  const [goals, setGoals] = useState<Goal[]>([]);
  const [autos, setAutos] = useState<Auto[]>([]);
  const [edit, setEdit] = useState<Partial<Auto> | null>(null);
  const [creating, setCreating] = useState<{ text: string; from_auto?: number } | null>(null);
  const [menu, setMenu] = useState<number | null>(null);
  const [sure, setSure] = useState<string | null>(null);
  const [note, setNote] = useState("");
  const [packs, setPacks] = useState<StarterPack[]>([]);
  useEffect(() => {
    api<StarterPack[]>("/api/starters").then((r) => setPacks(r.filter((x) => x.mode === "schedule" && x.rule))).catch(() => {});
  }, []);
  async function applyPack(p: StarterPack) {
    await api("/api/automations", { body: { name: p.title, text: p.prompt, rule: p.rule, enabled: true } });
    setNote(`已添加：${p.title}`);
    load();
  }
  const load = () => {
    api<Goal[]>("/api/goals").then(setGoals).catch(() => {});
    api<Auto[]>("/api/automations").then(setAutos).catch(() => {});
  };
  useEffect(() => {
    load();
    const t = setInterval(load, 15000);
    return () => clearInterval(t);
  }, []);

  const active = goals.filter((g) => g.status === "active");
  const drafts = goals.filter((g) => g.status === "draft");
  const rest = goals.filter((g) => g.status === "paused" || g.status === "done");
  // 继续卡：下一次复盘最近的进行中目标
  const next = [...active].sort((a, b) => (a.next_review_at || Infinity) - (b.next_review_at || Infinity))[0] || null;

  async function resume(g: Goal) {
    const r = await api<{ scope: string }>(`/api/goals/${g.id}/resume`, { body: {} });
    if (r.scope) openDirPage(r.scope);
    else openChatPage();
  }
  async function toggle(a: Auto) {
    await api(`/api/automations/${a.id}`, { method: "PUT", body: { enabled: !a.enabled } });
    load();
  }
  async function run(a: Auto) {
    setMenu(null);
    await api(`/api/automations/${a.id}/run`, { method: "POST" });
    setNote(`已开跑：${a.name}`);
    load();
  }

  return (
    <section className="page goals-page">
      <div className="ph" data-tauri-drag-region>
        <h1>目标</h1>
        <span className="note ok">{note}</span>
        <span className="sp" data-tauri-drag-region />
        <button className="btn" onClick={() => setEdit({})}>新建定时</button>
        <button className="btn p" onClick={() => setCreating({ text: "" })}>新建目标</button>
      </div>
      <div className="pb">
        {goals.length === 0 ? (
          <div className="ggrp">
            <div className="ggrp-t">目标</div>
            <div className="gempty">
              <Art name="target" size={40} />
              <div className="gempty-tx">
                <b>还没有长期目标</b>
                <div className="gempty-pts">
                  <span><Icon name="chat" size={12} />说一句想达成什么</span>
                  <span><Icon name="clock" size={12} />到点复盘</span>
                  <span><Icon name="folder" size={12} />挂在一个项目上</span>
                </div>
              </div>
              <div className="gempty-acts">
                {["3 个月内减重 10 斤", "年底前考下 PMP", "每周盯三家竞品动态"].map((x) => (
                  <button key={x} className="chip" onClick={() => setCreating({ text: x })}>{x}</button>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <>
            {next && (
              <ContinueCard icon={<KindIcon goal size="lg" />} title={next.title}
                sub={[next.next_review_at ? `${when(next.next_review_at)}复盘` : "", goalHeadline(next).text].filter(Boolean).join(" · ")}
                onClick={() => openDirPage(next.project_path)} />
            )}
            <div className="ggrp">
              <div className="ggrp-t">进行中 {active.length}</div>
              <div className="tiles">
                {active.map((g) => <GoalCard key={g.id} g={g} />)}
                <TileNew label="新建目标" onClick={() => setCreating({ text: "" })} />
              </div>
            </div>
            {drafts.length > 0 && (
              <div className="ggrp">
                <div className="ggrp-t">没定下来 {drafts.length}</div>
                <div className="tiles">
                  {drafts.map((g) => (
                    <div key={g.id} className="tile draft">
                      <div className="tile-hd"><KindIcon goal /><b>{g.title}</b><span className="tile-tag">没定下来</span></div>
                      <div className="tile-line">{g.missing ? `还差：${g.missing}` : "—"}</div>
                      <div className="tile-ft">
                        <button className="lk" onClick={() => resume(g)}>接着定</button>
                        <button className="lk muted" onClick={async () => {
                          if (sure !== g.id) { setSure(g.id); return; }
                          setSure(null);
                          await api(`/api/goals/${g.id}`, { method: "DELETE" });
                          load();
                        }}>{sure === g.id ? (g.owned ? "文件夹会移到废纸篓，再点一次" : "再点一次删除") : "删掉"}</button>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )}
            {rest.length > 0 && (
              <div className="ggrp">
                <div className="ggrp-t">暂停和完成 {rest.length}</div>
                <div className="gchips">
                  {rest.map((g) => (
                    <button key={g.id} className="gchip" onClick={() => g.project_path && openDirPage(g.project_path)}>
                      {g.title}<small>{g.status === "done" ? `已完成 · 用了 ${g.days} 天` : "已暂停"}</small>
                    </button>
                  ))}
                </div>
              </div>
            )}
          </>
        )}

        <div className="ggrp">
          <div className="ggrp-t">定时 {autos.length}<span className="note">{inShell ? "" : " · 要按时跑，Yip 得开着"}</span></div>
          <div className="gtimers">
            {autos.length === 0 && (
              <button className="gtimer gt-empty" onClick={() => setEdit({})}><Icon name="timer" size={14} />新建一条，比如每个工作日 8 点整理昨天的邮件</button>
            )}
              {autos.map((a) => (
                <div key={a.id} className={`gtimer ${a.enabled ? "" : "off"}`}>
                  <span className="gt-when">{a.when}</span>
                  <span className="gt-tx" title={a.text}>{a.name || a.text}</span>
                  <span className="note">{a.last_at ? `上次 ${when(a.last_at)}` : ""}</span>
                  <button className={`tgl ${a.enabled ? "on" : ""}`} onClick={() => toggle(a)} aria-label={a.enabled ? "停用" : "启用"} title={a.enabled ? "停用" : "启用"} />
                  <span className="gt-more">
                    <button className="icon-btn" aria-label="更多" onClick={() => setMenu(menu === a.id ? null : a.id)}><Icon name="more" size={15} /></button>
                    {menu === a.id && (
                      <>
                        <div className="st-switch-mask" onClick={() => setMenu(null)} />
                        <div className="gmenu">
                          <button onClick={() => run(a)}>现在跑一次</button>
                          <button onClick={() => { setMenu(null); setEdit(a); }}>编辑</button>
                          <button onClick={() => { setMenu(null); setCreating({ text: a.text, from_auto: a.id }); }}>转成目标</button>
                          <hr />
                          <button className="bad" onClick={async () => { setMenu(null); await api(`/api/automations/${a.id}`, { method: "DELETE" }); load(); }}>删除</button>
                        </div>
                      </>
                    )}
                  </span>
                </div>
              ))}
            {packs.filter((p) => !autos.some((a) => a.name === p.title)).length > 0 && (
              <div className="gpacks">
                <span className="gt-when">加一条</span>
                {packs.filter((p) => !autos.some((a) => a.name === p.title)).map((p) => (
                  <button key={p.id} className="chip" onClick={() => applyPack(p)} title={`${p.when}：${p.prompt}`}><Icon name="plus" size={12} />{p.title}</button>
                ))}
              </div>
            )}
          </div>
        </div>
      </div>
      {edit && <Edit init={edit} onClose={() => setEdit(null)} onSaved={() => { setEdit(null); load(); }} />}
      {creating && <NewGoal init={creating} onClose={() => setCreating(null)} />}
    </section>
  );
}

function NewGoal({ init, onClose }: { init: { text: string; from_auto?: number }; onClose: () => void }) {
  const [text, setText] = useState(init.text);
  const [name, setName] = useState("");
  const [kind, setKind] = useState<"achieve" | "maintain">("achieve");
  const [guessed, setGuessed] = useState(true);
  const [parent, setParent] = useState("");
  const [dirs, setDirs] = useState<ProjectSummary[]>([]);
  const [dir, setDir] = useState("new");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const touched = useRef({ name: false, kind: false });
  useEffect(() => {
    Promise.all([api<ProjectSummary[]>("/api/projects"), api<Goal[]>("/api/goals")]).then(([ps, gs]) => {
      const taken = new Set(gs.filter((g) => g.status !== "done").map((g) => g.project_path));
      setDirs(ps.filter((p) => !taken.has(p.path)).slice(0, 6));
    }).catch(() => {});
  }, []);
  useEffect(() => {  // 停笔 0.5 秒按这句话猜名字和类型；主人改过的不再覆盖
    const t = window.setTimeout(() => {
      api<{ name: string; kind: "achieve" | "maintain"; parent: string }>("/api/goals/guess", { body: { text } })
        .then((g) => {
          setParent((p) => p || g.parent);
          if (!text.trim()) return;
          if (!touched.current.name) setName(g.name);
          if (!touched.current.kind) { setKind(g.kind); setGuessed(true); }
        })
        .catch(() => {});
    }, text.trim() ? 500 : 0);
    return () => window.clearTimeout(t);
  }, [text]);
  async function go() {
    if (!text.trim()) return;
    setBusy(true);
    try {
      const r = await api<{ path: string }>("/api/goals/start", { body: { text, dir, name, kind, from_auto: init.from_auto } });
      onClose();
      openDirPage(r.path);
    } catch (e) {
      setErr((e as Error).message);
    }
    setBusy(false);
  }
  const kindLabel = kind === "maintain" ? "维持型" : "达成型";
  const chosen = dirs.find((d) => d.path === dir);
  return (
    <QuickSheet
      title="新建目标" label="想达成什么" text={text} onText={setText} placeholder="年底前考下 PMP"
      onClose={onClose} onEnter={go}
      rows={[
        { label: "名字", value: name || <span className="note">—</span>,
          editor: <input className="input" autoFocus value={name} onChange={(e) => { touched.current.name = true; setName(e.target.value); }} /> },
        { label: "类型", value: <>{kindLabel}{guessed && text.trim() && <small className="note"> · 猜的</small>}</>,
          editor: (
            <span className="npkinds">
              {(["achieve", "maintain"] as const).map((k) => (
                <button key={k} className={kind === k ? "on" : ""} onClick={() => { touched.current.kind = true; setKind(k); setGuessed(false); }}>
                  {k === "achieve" ? "达成型" : "维持型"}
                </button>
              ))}
            </span>
          ) },
        { label: "项目", value: chosen ? <span className="mono" title={chosen.path}>{home(chosen.path)}</span>
            : <span className="mono" title={parent}>新建 {home(parent)}/{name.trim() || "…"}</span>,
          editor: (
            <span className="gwhere">
              <button className={dir === "new" ? "on" : ""} onClick={() => setDir("new")}>新建</button>
              {dirs.map((p) => (
                <button key={p.path} className={dir === p.path ? "on" : ""} onClick={() => setDir(p.path)} title={p.path}>{p.name}</button>
              ))}
            </span>
          ) },
      ]}
      foot={<>
        <span className="note bad">{err}</span><span className="sp" />
        <button className="btn p" disabled={!text.trim() || busy} onClick={go}>{busy ? "正在开始…" : "开始定"}</button>
      </>}
    />
  );
}
