// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 计划：驻场队员定的阶段（.yip/plan.json）或 Yip 派活拆出的几块，一段一张卡。
// 在做的、卡住的默认展开；做完的收起成一行总结，点开看要点、验收、测试和这段的改动。替你定的事列在下面，点「改」排进下一轮。
import { useState } from "react";
import { api } from "../../api";
import { useTaskStream } from "../../store";
import { Icon } from "../Icon";

export type PlanStage = {
  id: string; title: string; accept: string;
  status: "todo" | "doing" | "done" | "stuck";
  commit?: string; checks?: { cmd: string; ok: boolean }[];
  rounds?: number; started_at?: number; done_at?: number;
  summary?: string; did?: string[]; tests?: string[];
  who?: string; kid?: string; sent_back?: number;
};
export type PlanData = {
  source: "resident" | "dispatch";
  title: string;
  stages: PlanStage[];
  decided: { q: string; a: string; at: number; revised: string }[];
  worker_id: string; kid: string; live: boolean; note: string;
};

function Mark({ s }: { s: PlanStage["status"] }) {
  if (s === "done") return <span className="pn-mark done"><Icon name="check" size={11} /></span>;
  if (s === "doing") return <span className="pn-mark"><span className="st-pulse-dot" /></span>;
  if (s === "stuck") return <span className="pn-mark stuck">!</span>;
  return <span className="pn-mark todo" />;
}

function minutes(a: number | undefined, b: number | undefined): string {
  if (!a || !b || b <= a) return "";
  const m = Math.round((b - a) / 60000);
  if (m < 1) return "不到 1 分钟";
  return m < 60 ? `${m} 分钟` : `${Math.floor(m / 60)} 小时 ${m % 60} 分`;
}

function when(s: PlanStage, now: number): string {
  const parts: string[] = [];
  if (s.who) parts.push(s.who);
  if (s.rounds && s.rounds > 1) parts.push(`${s.rounds} 轮`);
  if (s.sent_back) parts.push(`退回 ${s.sent_back} 次`);
  if (s.status === "done") {
    const d = minutes(s.started_at, s.done_at);
    if (d) parts.push(d);
    else if (s.done_at) parts.push(new Date(s.done_at).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" }));
  }
  if (s.status === "doing" && s.started_at) parts.push(`已 ${minutes(s.started_at, now) || "不到 1 分钟"}`);
  return parts.join(" · ");
}

function StageCard({ s, live, liveSay, onOpenCommit }: {
  s: PlanStage; live: boolean; liveSay: string;
  onOpenCommit: (sha: string, title: string) => void;
}) {
  const [open, setOpen] = useState(s.status === "doing" || s.status === "stuck");
  const now = Date.now();
  // 左栏窄：收起时只有在做的那段带一行它此刻在干什么，其余一段一行
  const line = s.status === "doing" && live && liveSay ? liveSay.replace(/\s+/g, " ") : "";
  const tests = [
    ...(s.tests || []).map((t) => ({ t, ok: true })),
    ...(s.checks || []).map((c) => ({ t: `${c.cmd} ${c.ok ? "通过" : "没过"}`, ok: c.ok })),
  ];
  const hasBody = !!(s.summary || s.did?.length || s.accept || tests.length || s.commit);
  return (
    <li className={`pn-stage ${s.status} ${open ? "open" : ""}`}>
      <button className="pn-top" onClick={() => hasBody && setOpen(!open)}>
        <Mark s={s.status} />
        <span className="pn-title">{s.title}</span>
        <span className="pn-chev">{hasBody && <Icon name="right" size={11} />}</span>
        {line && <span className={`pn-line ${s.status === "doing" ? "live" : ""}`}>{line}</span>}
      </button>
      {open && hasBody && (
        <div className="pn-body">
          {when(s, now) && <div className="pn-meta">{when(s, now)}</div>}
          {s.status === "done" && s.summary && <div className="pn-sum">{s.summary}</div>}
          {s.did && s.did.length > 0 && (
            <ul className="pn-did">{s.did.map((d) => <li key={d}>{d}</li>)}</ul>
          )}
          {s.accept && <div className="pn-kv"><span>验收</span><span>{s.accept}</span></div>}
          {tests.length > 0 && (
            <div className="pn-kv"><span>测试</span>
              <span className="pn-tests">
                {tests.map((x) => <span key={x.t} className={x.ok ? "" : "bad"}>{x.ok ? "✓" : "✗"} {x.t}</span>)}
              </span>
            </div>
          )}
          {s.commit && (
            <div className="pn-acts">
              <button className="btn sm" onClick={() => onOpenCommit(s.commit!, s.title)}>看这段改动</button>
              <span className="mono">{s.commit}</span>
            </div>
          )}
        </div>
      )}
    </li>
  );
}

export function PlanPane({ projectPath, data, workerName, onChanged, onError, onOpenCommit }: {
  projectPath: string; data: PlanData; workerName: string;
  onChanged: () => void; onError: (msg: string) => void;
  onOpenCommit: (sha: string, title: string) => void;
}) {
  const liveSay = useTaskStream(data.live && data.source === "resident" ? data.kid : "");
  const [editing, setEditing] = useState<number | null>(null);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [showDecided, setShowDecided] = useState(false);
  const done = data.stages.filter((s) => s.status === "done").length;

  async function revise(index: number) {
    if (!text.trim()) return;
    setBusy(true);
    try {
      await api("/api/projects/plan/revise", { body: { path: projectPath, index, text: text.trim() } });
      setEditing(null);
      setText("");
      onChanged();
    } catch (e) {
      onError(`没改成：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="st-sec pn-pane">
      <div className="st-sec-hd">
        <b>计划</b>
        <span className="note">{data.source === "resident" ? `${workerName} · ` : ""}{done === data.stages.length ? "全部做完" : `做完 ${done}/${data.stages.length}`}</span>
      </div>
      <div className="pn-bar"><span style={{ width: `${data.stages.length ? Math.round((done / data.stages.length) * 100) : 0}%` }} /></div>
      {data.source === "dispatch" && data.title && <div className="pn-sub">{data.title}</div>}
      <ol className="pn-list">
        {data.stages.map((s) => (
          <StageCard key={s.id} s={s} live={data.live} liveSay={(s.status === "doing" && (liveSay || data.note)) || ""}
            onOpenCommit={onOpenCommit} />
        ))}
      </ol>
      {data.decided.length > 0 && (
        <>
          <button className={`pn-sub b pn-toggle ${showDecided ? "open" : ""}`} onClick={() => setShowDecided(!showDecided)}>
            替你定的事 · {data.decided.length} 条
            <Icon name="right" size={11} />
          </button>
          {showDecided && <ul className="pn-decided">
            {data.decided.map((d, i) => (
              <li key={i}>
                <div className="pn-q">{d.q}</div>
                <div className="pn-a">
                  {d.revised ? <>已改成：{d.revised}</> : d.a ? <>选了：{d.a}</> : null}
                  {!d.revised && editing !== i && data.source === "resident" && (
                    <button className="lk" onClick={() => { setEditing(i); setText(""); }}>改</button>
                  )}
                </div>
                {editing === i && (
                  <div className="pn-edit">
                    <input className="input" autoFocus value={text} placeholder="改成什么" disabled={busy}
                      onChange={(e) => setText(e.target.value)}
                      onKeyDown={(e) => {
                        if (e.key === "Enter" && !e.nativeEvent.isComposing) revise(i);
                        if (e.key === "Escape") setEditing(null);
                      }} />
                    <button className="btn sm p" disabled={busy || !text.trim()} onClick={() => revise(i)}>交给队员</button>
                  </div>
                )}
              </li>
            ))}
          </ul>}
        </>
      )}
    </div>
  );
}
