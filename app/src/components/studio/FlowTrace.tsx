// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 工作台对话流内联的多队员执行步骤树与耗时/工具聚合（同一件事共享增量事件流）。
import { useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { useTaskStream } from "../../store";
import type { Artifact, Job, Task, TaskEvent } from "../../types";
import { isLive } from "../../util";
import { avatarOf } from "../Avatar";
import { Icon } from "../Icon";
import type { Ctx } from "../Messages";

const SKIP_TRACE_EV = new Set(["created", "planned", "dispatched", "summarized", "memorized", "queued", "constraint_added", "done", "reopened", "todos"]);
const hmTime = (ms: number) => new Date(ms).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", second: "2-digit" });

function fmtDur(ms: number): string {
  const sec = Math.max(1, Math.round(ms / 1000));
  if (sec < 60) return `${sec} 秒`;
  const m = Math.floor(sec / 60);
  return sec % 60 ? `${m} 分 ${sec % 60} 秒` : `${m} 分`;
}

// 只读的工具：连着几次合成一行「看了 6 个文件，搜了 2 次」
const READ_TOOLS: Record<string, string> = {
  read_file: "file", list_dir: "dir", grep: "search", glob: "search", web_search: "search", web_fetch: "web", load_skill: "skill",
  browser_open: "web", browser_snapshot: "web", browser_screenshot: "web", browser_scroll: "web", browser_back: "web",
  check_page: "web", mail_search: "mail", mail_read: "mail", computer_look: "screen",
};
const WRITE_TOOLS = new Set(["write_file", "edit_file"]);
const ACP_READ: Record<string, string> = { read: "file", search: "search", fetch: "web" }; // 外部队员报上来的工具类别

type FlowLine =
  | { k: "think"; id: number; text: string; at: number }
  | { k: "read"; id: number; items: { text: string; kind: string; at: number }[] }
  | { k: "edit"; id: number; rel: string; art?: Artifact; at: number }
  | { k: "run"; id: number; cmd: string; code: number | null; output: string; at: number }
  | { k: "note"; id: number; text: string; tone: string; at: number; problems?: string[] };

function stepsSummary(lines: FlowLine[]): string {
  const reads = lines.filter((l) => l.k === "read").reduce((n, l) => n + (l.k === "read" ? l.items.length : 0), 0);
  const edits = new Set(lines.filter((l) => l.k === "edit").map((l) => (l.k === "edit" ? l.rel : ""))).size;
  const runs = lines.filter((l) => l.k === "run").length;
  const parts = [reads && `看了 ${reads} 处`, edits && `写了 ${edits} 个文件`, runs && `跑了 ${runs} 条命令`].filter(Boolean);
  return parts.length ? parts.join("，") : `${lines.length} 步`;
}

function readSummary(items: { kind: string }[]): string {
  const n = (k: string) => items.filter((x) => x.kind === k).length;
  const parts = [
    n("file") && `看了 ${n("file")} 个文件`,
    n("dir") && `翻了 ${n("dir")} 次文件夹`,
    n("search") && `搜了 ${n("search")} 次`,
    n("web") && `看了 ${n("web")} 次网页`,
    n("skill") && `读了 ${n("skill")} 个技能`,
    n("mail") && `看了 ${n("mail")} 次邮件`,
    n("screen") && `看了 ${n("screen")} 次屏幕`,
  ].filter(Boolean);
  return parts.join("，") || `看了 ${items.length} 处`;
}

function toLines(evs: TaskEvent[], arts: Artifact[], root: string): FlowLine[] {
  const out: FlowLine[] = [];
  for (const e of evs) {
    if (SKIP_TRACE_EV.has(e.type)) continue;
    const pl = e.payload || {};
    const text = String(pl.text || "").trim();
    if (e.type === "thought") {
      if (text) out.push({ k: "think", id: e.id, text, at: e.created_at });
      continue;
    }
    if (e.type === "artifact") {
      const art = pl.artifact_id ? arts.find((a) => a.id === pl.artifact_id) : undefined;
      const rel = art && art.path.startsWith(root + "/") ? art.path.slice(root.length + 1) : (art?.name || text.replace(/^写入\s*/, ""));
      const prev = out[out.length - 1];
      if (prev && prev.k === "edit" && prev.rel === rel) continue;
      out.push({ k: "edit", id: e.id, rel, art, at: e.created_at });
      continue;
    }
    if (e.type === "step" && pl.tool) {
      if (WRITE_TOOLS.has(pl.tool) || pl.acp_kind === "edit") continue; // 写文件看 artifact 那条，带路径
      const kind = READ_TOOLS[pl.tool] || ACP_READ[pl.acp_kind || ""];
      if (kind) {
        const prev = out[out.length - 1];
        const item = { text, kind, at: e.created_at };
        if (prev && prev.k === "read") prev.items.push(item);
        else out.push({ k: "read", id: e.id, items: [item] });
        continue;
      }
      if (pl.tool === "run_shell") {
        const m = /^退出码 (-?\d+)/.exec(pl.output || "");
        out.push({ k: "run", id: e.id, cmd: text.replace(/^执行\s*/, ""), code: m ? Number(m[1]) : null,
          output: (pl.output || "").replace(/^退出码 -?\d+\n?/, ""), at: e.created_at });
        continue;
      }
    }
    if (!text) continue;
    // 某一步没成是常事（队员会自己换办法），用提醒色；整件事出错、验收没过才用红色
    const tone = e.type === "error" || e.type === "verify_failed" ? "bad"
      : e.type === "tool_error" || e.type === "rework" || e.type === "approval" || e.type === "denied" ? "warn"
      : e.type === "verified" ? "ok" : "";
    out.push({ k: "note", id: e.id, text, tone, at: e.created_at, problems: pl.problems });
  }
  return out;
}

// ---------- 按主任务合并请求并按 since 游标增量拉取事件 ----------

interface JobEventSlot {
  events: TaskEvent[] | null;
  maxId: number;
  inflight: boolean;
  queued: boolean;
  timer: number | null;
  listeners: Set<() => void>;
}

const JOB_SLOTS = new Map<string, JobEventSlot>();
const MAX_CACHED_JOBS = 60;

function getOrCreateSlot(jobId: string): JobEventSlot {
  const hit = JOB_SLOTS.get(jobId);
  if (hit) return hit;
  if (JOB_SLOTS.size >= MAX_CACHED_JOBS) {
    for (const [oldId, oldSlot] of JOB_SLOTS) {
      if (oldSlot.listeners.size === 0 && !oldSlot.inflight) {
        JOB_SLOTS.delete(oldId);
        break;
      }
    }
  }
  const created: JobEventSlot = {
    events: null,
    maxId: 0,
    inflight: false,
    queued: false,
    timer: null,
    listeners: new Set(),
  };
  JOB_SLOTS.set(jobId, created);
  return created;
}

function mergeEvents(existing: TaskEvent[] | null, incoming: TaskEvent[]): { list: TaskEvent[]; maxId: number } {
  const byId = new Map<number, TaskEvent>();
  for (const e of existing || []) byId.set(e.id, e);
  for (const e of incoming) byId.set(e.id, e);
  const list = Array.from(byId.values()).sort((a, b) => a.id - b.id);
  const maxId = list.length > 0 ? list[list.length - 1].id : 0;
  return { list, maxId };
}

function notifySlot(slot: JobEventSlot): void {
  slot.listeners.forEach((fn) => fn());
}

function runSlotFetch(jobId: string, slot: JobEventSlot): void {
  if (slot.inflight) {
    slot.queued = true;
    return;
  }
  slot.inflight = true;
  const url = slot.maxId > 0 ? `/api/tasks/${jobId}?since=${slot.maxId}` : `/api/tasks/${jobId}`;
  api<{ events: TaskEvent[] }>(url)
    .then((r) => {
      const incoming = r.events || [];
      if (slot.events === null || incoming.length > 0) {
        const merged = mergeEvents(slot.events, incoming);
        slot.events = merged.list;
        slot.maxId = merged.maxId;
        notifySlot(slot);
      }
    })
    .catch(() => {})
    .finally(() => {
      slot.inflight = false;
      if (slot.queued) {
        slot.queued = false;
        scheduleSlotFetch(jobId, 250);
      }
    });
}

function scheduleSlotFetch(jobId: string, delayMs: number): void {
  const slot = getOrCreateSlot(jobId);
  if (delayMs <= 0 && slot.events === null) {
    runSlotFetch(jobId, slot);
    return;
  }
  if (slot.timer !== null) return;
  slot.timer = window.setTimeout(() => {
    slot.timer = null;
    runSlotFetch(jobId, slot);
  }, delayMs);
}

function useSharedJobEvents(
  jobId: string,
  kid: Task,
  live: boolean,
  frozen: boolean,
  fsTick: number,
): TaskEvent[] | null {
  const [, bump] = useState(0);
  const prevStatusRef = useRef(kid.status);
  const slot = getOrCreateSlot(jobId);

  useEffect(() => {
    const fn = () => bump((n) => n + 1);
    slot.listeners.add(fn);
    return () => {
      slot.listeners.delete(fn);
    };
  }, [jobId, slot]);

  const recent = kid.recent_events;
  const lastEv = recent && recent.length > 0 ? recent[recent.length - 1].id : 0;

  useEffect(() => {
    const statusChanged = prevStatusRef.current !== kid.status;
    prevStatusRef.current = kid.status;
    if (kid.status === "waiting" || frozen) return;
    if (slot.events === null) {
      scheduleSlotFetch(jobId, 0);
      return;
    }
    // /api/state 已带回子任务最新事件 id：仅当出现新事件、状态切换、或未携带 recent_events 时才增量拉取
    const hasNewHint = recent === undefined ? live : lastEv > slot.maxId;
    if (hasNewHint || statusChanged) {
      scheduleSlotFetch(jobId, 250);
    }
  }, [jobId, kid.id, kid.status, kid.updated_at, lastEv, live ? fsTick : 0, frozen, recent, live, slot]);

  if (slot.events === null) return null;
  return slot.events.filter((e) => e.task_id === kid.id);
}

/** 一个队员在这件事里的过程：名字一行，下面一条细线串起他的每一步 */
export function KidFlow({ kid, fsTick, ctx, projectPath, jobId, since, until, defaultOpen = true }: {
  kid: Task; fsTick: number; ctx: Ctx; projectPath: string; jobId: string;
  /** 驻场模式按轮显示：只看 since 到 until 之间的步骤；until 为空是正在做的这一轮 */
  since?: number; until?: number; defaultOpen?: boolean;
}) {
  const [openId, setOpenId] = useState<number | null>(null);
  const liveSay = useTaskStream(kid.id);
  const ranged = since !== undefined;
  const live = ranged ? until === undefined && isLive(kid) : isLive(kid);
  const [open, setOpen] = useState(defaultOpen || live);
  // 跑的时候展开看过程；驻场这一轮做完就收成一行，只留结论（点一下再展开）
  const wasLive = useRef(live);
  useEffect(() => {
    if (live) setOpen(true);
    else if (wasLive.current && ranged) setOpen(false);
    wasLive.current = live;
  }, [live, ranged]);

  const hasLoaded = (JOB_SLOTS.get(jobId)?.events ?? null) !== null;
  const frozen = ranged && !live && hasLoaded; // 做完的那几轮步骤不会再变，不用再拉
  const allEvs = useSharedJobEvents(jobId, kid, live, frozen, fsTick);
  const evs = allEvs && ranged ? allEvs.filter((e) => e.created_at >= since! - 500 && (until === undefined || e.created_at <= until)) : allEvs;

  const w = ctx.workers.find((x) => x.id === kid.worker_id);
  const name = w?.name || kid.worker_id || "队员";
  const lines = toLines(evs || [], ctx.state.artifacts, projectPath);
  const start = ranged ? since! : evs?.[0]?.created_at || kid.created_at;
  // 在跑时显示的是 note，不显示耗时，所以不用每秒刷新；这里只给做完的算一次
  const end = ranged ? until ?? Date.now() : live ? Date.now() : kid.updated_at;
  const sub = ranged ? (live ? kid.note || "正在做" : fmtDur(end - start))
    : kid.status === "waiting" ? "排队中"
    : live ? (kid.note || "正在做")
    : kid.status === "done" ? fmtDur(end - start)
    : kid.status === "failed" ? (kid.note || "没做成")
    : "已取消";

  const openEdit = (l: Extract<FlowLine, { k: "edit" }>) => {
    if (ctx.onOpenChange) ctx.onOpenChange(jobId, l.rel);
    else if (l.art) ctx.onOpenFile(l.art);
  };

  // 驻场的一轮做完：步骤收成一行，点一下展开；队员的结论接在下面
  const showSteps = !ranged || live || open;
  return (
    <div className={`fl-kid ${ranged ? "turn" : kid.status}`}>
      <div className="fl-who">
        <img src={avatarOf(kid.worker_id, ctx.workers)} alt="" />
        <b>{name}</b>
        {!ranged && <span className="fl-task">{kid.title}</span>}
        <span className="fl-sub">{live && kid.status !== "waiting" && <span className="st-pulse-dot" />}{sub}</span>
      </div>
      {ranged && !live && evs && lines.length > 0 && (
        <button className="fl-steps-fold" onClick={() => setOpen((v) => !v)}>
          <Icon name={open ? "chev" : "right"} size={11} />{stepsSummary(lines)}
        </button>
      )}
      {kid.status !== "waiting" && showSteps && (
        <div className="fl-steps">
          {!evs && <div className="fl-l muted">…</div>}
          {lines.map((l) => {
            const tip = hmTime(l.k === "read" ? l.items[0].at : l.at);
            if (l.k === "think") return <div key={l.id} className="fl-l think" title={tip}>{l.text}</div>;
            if (l.k === "read") {
              const isOpen = openId === l.id;
              return (
                <div key={l.id} className="fl-l" title={tip}>
                  <button className="fl-fold-l" onClick={() => setOpenId(isOpen ? null : l.id)}>
                    <Icon name={isOpen ? "chev" : "right"} size={11} />{readSummary(l.items)}
                  </button>
                  {isOpen && <div className="fl-sub-list">{l.items.map((x, i) => <div key={i} className="mono">{x.text}</div>)}</div>}
                </div>
              );
            }
            if (l.k === "edit")
              return (
                <button key={l.id} className="fl-l act" title={tip} onClick={() => openEdit(l)}>
                  <span className="fl-k">写</span><span className="mono">{l.rel}</span>
                </button>
              );
            if (l.k === "run") {
              const isOpen = openId === l.id;
              return (
                <div key={l.id} className="fl-l" title={tip}>
                  <button className="fl-fold-l run" onClick={() => setOpenId(isOpen ? null : l.id)}>
                    <span className="fl-k">跑</span>
                    <span className="mono cmd">{l.cmd}</span>
                    {l.code === 0 ? <span className="ok">✓</span> : l.code != null ? <span className="bad">✗ 退出码 {l.code}</span> : null}
                  </button>
                  {isOpen && l.output && <pre className="fl-out sel">{l.output}</pre>}
                </div>
              );
            }
            return (
              <div key={l.id} className={`fl-l note ${l.tone}`} title={tip}>
                {l.text}
                {l.problems?.length ? <ul>{l.problems.slice(0, 4).map((x) => <li key={x}>{x}</li>)}</ul> : null}
              </div>
            );
          })}
          {live && liveSay && <div className="fl-l think">{liveSay.slice(-240)}</div>}
          {!ranged && kid.status === "done" && kid.result && lines.length === 0 && <div className="fl-l think">{kid.result.slice(0, 300)}</div>}
        </div>
      )}
    </div>
  );
}

/** 执行过程：一条线顺下来，换人用一行名字隔开；做完收成一行，点一下再展开 */
export function FlowTrace({ job, fsTick, ctx, projectPath }: {
  job: Job; fsTick: number; ctx: Ctx; projectPath: string;
}) {
  const live = isLive(job);
  const [open, setOpen] = useState<boolean>(live);
  const [sure, setSure] = useState(false);
  useEffect(() => { setOpen(live); }, [live]);

  const kids = [...job.children].sort((a, b) => a.created_at - b.created_at);
  const nameOf = (k: Task) => ctx.workers.find((x) => x.id === k.worker_id)?.name || k.worker_id || "队员";
  const names = Array.from(new Set(kids.map(nameOf)));
  const asks = ctx.state.approvals.filter((a) => a.main_id === job.id);

  async function stop() {
    if (!sure) {
      setSure(true);
      window.setTimeout(() => setSure(false), 4000);
      return;
    }
    setSure(false);
    try {
      await api(`/api/tasks/${job.id}/cancel`, { body: {} });
      ctx.onChanged();
    } catch (e) {
      ctx.onError(`没停下：${(e as Error).message}`);
    }
  }
  async function answer(id: number, decision: "allow" | "deny") {
    try {
      await api(`/api/approvals/${id}`, { body: { decision } });
      ctx.onChanged();
    } catch (e) {
      ctx.onError(`没回成：${(e as Error).message}`);
    }
  }

  const word = job.status === "done" ? "做了" : job.status === "failed" ? "做到一半停了，用了" : "取消前做了";
  if (!open)
    return (
      <button className="fl-fold" onClick={() => setOpen(true)}>
        <Icon name="right" size={12} />
        {names.join("、") || "队员"} {word} {fmtDur(job.updated_at - job.created_at)}
      </button>
    );

  const byId = new Map(kids.map((k) => [k.id, k]));
  return (
    <div className="fl">
      {!live && (
        <button className="fl-fold on" onClick={() => setOpen(false)}>
          <Icon name="chev" size={12} />收起过程
        </button>
      )}
      {kids.length === 0 && live && <div className="fl-plan"><span className="st-pulse-dot" />正在拆活</div>}
      {kids.map((k) => {
        const pre = ((k as Task & { prereqs?: string[] }).prereqs || []).map((id) => byId.get(id)).filter((x): x is Task => !!x);
        const from = Array.from(new Set(pre.map(nameOf))).join("、");
        return (
          <div key={k.id}>
            {from && k.status !== "waiting" && <div className="fl-hand">{from}交给{nameOf(k)}</div>}
            <KidFlow kid={k} fsTick={fsTick} ctx={ctx} projectPath={projectPath} jobId={job.id} />
          </div>
        );
      })}
      {live && kids.length > 0 && kids.every((k) => !isLive(k)) && <div className="fl-plan"><span className="st-pulse-dot" />正在核对结果</div>}
      {asks.map((a) => (
        <div key={a.id} className="jask">
          <span>{ctx.workers.find((w) => w.id === a.worker_id)?.name || "队员"}要执行</span>
          <code title={a.summary}>{a.summary}</code>
          <button className="btn sm" onClick={() => answer(a.id, "deny")}>拒绝</button>
          <button className="btn sm p" onClick={() => answer(a.id, "allow")}>允许</button>
        </div>
      ))}
      {live && (
        <div className="fl-ctl">
          <button className={`lk stop ${sure ? "sure" : ""}`} onClick={stop}>{sure ? "确定停下？" : "停下"}</button>
        </div>
      )}
    </div>
  );
}
