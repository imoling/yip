// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 目标页（挂了目标的目录工作台）：左栏的路径和指标，右栏的「记录」。
import { useEffect, useState } from "react";
import { api } from "../api";
import type { Goal, GoalCheckin } from "../types";
import { fmtNum } from "../util";
import { Blocks } from "./Goals";
import { Art } from "./Art";

export function GoalPath({ goal, onChanged }: { goal: Goal; onChanged: () => void }) {
  const cur = goal.stage.index;
  async function tick(si: number, ci: number, done: boolean) {
    await api(`/api/goals/${goal.id}/check`, { method: "PUT", body: { stage: si, check: ci, done } });
    onChanged();
  }
  async function resume() {
    await api(`/api/goals/${goal.id}/resume`, { body: {} });
    onChanged();
  }
  if (goal.status === "draft" && goal.path.length === 0) {
    return (
      <div className="gpath-empty">
        <Art name="target" size={40} />
        <b>路径还没定</b>
        {goal.missing && <span className="note">还差：{goal.missing}</span>}
        {!goal.draft?.live && <button className="btn sm p" onClick={resume}>接着定</button>}
      </div>
    );
  }
  return (
    <div className="gpath">
      {goal.kind === "maintain" || goal.path.length === 0 ? (
        <>
          {goal.when && <div className="gp-row"><span>{goal.when}</span></div>}
          <div className="gp-lbl">最近 8 次</div>
          <Blocks list={goal.blocks} big />
          {goal.rules.length > 0 && (
            <>
              <div className="gp-lbl">规矩</div>
              {goal.rules.map((r, i) => <div key={i} className="gp-rule">{r}</div>)}
            </>
          )}
        </>
      ) : (
        <div className="gstages">
          {goal.path.map((s, si) => {
            const st = cur == null ? "" : si < cur ? "done" : si === cur ? "now" : "";
            return (
              <div key={si} className={`gstg ${st}`}>
                <div className="t">
                  {s.title}
                  <small>{si === cur && goal.stage.left != null
                    ? `到 ${s.until.slice(5)} · ${goal.stage.left >= 0 ? `还剩 ${goal.stage.left} 天` : `超期 ${-goal.stage.left} 天`}`
                    : s.until.slice(5)}</small>
                </div>
                {st === "now" && s.checks.map((c, ci) => (
                  <button key={ci} className={`gck ${c.done ? "y" : ""}`} onClick={() => tick(si, ci, !c.done)}>{c.text}</button>
                ))}
              </div>
            );
          })}
        </div>
      )}
      {goal.metric_view.length > 0 && (
        <>
          <div className="gp-lbl">指标</div>
          {goal.metric_view.map((m) => (
            <div key={m.name} className="gp-metric">
              <span>{m.name}</span>
              <b>{m.last_text}{m.plan != null && <i className={m.behind ? "behind" : ""}>计划 {m.plan_text}</i>}</b>
            </div>
          ))}
        </>
      )}
    </div>
  );
}

function Spark({ series, plan }: { series: number[]; plan: number | null }) {
  const all = [...series, ...(plan != null ? [plan] : [])];
  if (series.length < 2) return null;
  const lo = Math.min(...all), hi = Math.max(...all);
  const y = (v: number) => 42 - ((v - lo) / Math.max(1e-9, hi - lo)) * 36;
  const pts = series.map((v, i) => `${(i / (series.length - 1)) * 300},${y(v)}`).join(" ");
  return (
    <svg className="gspark" viewBox="0 0 300 46" preserveAspectRatio="none">
      {plan != null && <line x1="0" x2="300" y1={y(plan)} y2={y(plan)} stroke="var(--faint)" strokeDasharray="3 3" />}
      <polyline fill="none" stroke="var(--accent)" strokeWidth="1.8" points={pts} />
    </svg>
  );
}

const day = (ms: number) => {
  const d = new Date(ms);
  return `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, "0")} 周${"日一二三四五六"[d.getDay()]}`;
};

export function GoalLog({ goal, tick }: { goal: Goal; tick: number }) {
  const [rows, setRows] = useState<GoalCheckin[]>([]);
  const [mi, setMi] = useState(0);
  useEffect(() => {
    api<GoalCheckin[]>(`/api/goals/${goal.id}/checkins`).then(setRows).catch(() => {});
  }, [goal.id, tick, goal.last_review_at]);
  const ms = goal.metric_view.filter((m) => m.mode === "cumulative" || m.series.length > 1);
  const m = ms[Math.min(mi, ms.length - 1)];
  const unit = (name: string) => goal.metric_view.find((x) => x.name === name)?.unit || "";
  return (
    <div className="glog">
      {goal.kind === "maintain" ? (
        <div className="glog-top"><Blocks list={goal.blocks} big /></div>
      ) : m && (
        <div className="glog-top">
          {ms.length > 1 && (
            <div className="glog-tabs">
              {ms.map((x, i) => <button key={x.name} className={i === mi ? "on" : ""} onClick={() => setMi(i)}>{x.name}</button>)}
            </div>
          )}
          <Spark series={m.series} plan={m.plan} />
        </div>
      )}
      {rows.length === 0 ? (
        <div className="st-blank-stage"><span className="note">到点复盘后，每次一条记在这里</span></div>
      ) : (
        <div className="glog-list">
          {rows.map((c) => (
            <div key={c.id} className={`glog-ci ${c.kind === "adjust" ? "adj" : ""} ${c.missed ? "miss" : ""}`}>
              <div className="d"><span>{day(c.created_at)}</span><span>{c.kind === "adjust" ? "改了路径" : c.stage != null ? goal.path[c.stage]?.title || "" : ""}</span></div>
              {Object.keys(c.vals || {}).length > 0 && (
                <div className="m">{Object.entries(c.vals).map(([k, v]) => `${k} ${fmtNum(v, unit(k))}`).join(" · ")}</div>
              )}
              {c.note && <div>{c.note}</div>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
