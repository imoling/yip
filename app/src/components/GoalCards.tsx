// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 对话里长期目标的几种卡片：追问（选项）、路径草案、建好了、复盘分隔线、复盘建议卡、主对话里的提醒。
import { useState } from "react";
import { api } from "../api";
import type { Message } from "../types";
import { openDirPage } from "../util";
import { Icon } from "./Icon";
import type { Ctx } from "./Messages";

const WEEK = "一二三四五六日";

export function ruleText(r?: Record<string, unknown>): string {
  if (!r) return "";
  const t = String(r.time || "");
  switch (r.type) {
    case "daily": return `每天 ${t}`;
    case "weekdays": return `工作日 ${t}`;
    case "weekly": return `每周${((r.days as number[]) || []).map((d) => WEEK[d - 1]).join("、")} ${t}`;
    case "monthly": return `每月 ${r.day} 号 ${t}`;
    case "interval": return `每隔 ${r.hours} 小时`;
    default: return "";
  }
}

/** 同一个目标后面又出了卡片：前面的按钮不再能点。 */
function superseded(m: Message, ctx: Ctx): boolean {
  return ctx.state.messages.some((x) => x.id > m.id && x.meta?.goal_id === m.meta?.goal_id
    && ["goal_ask", "goal_draft", "goal_card", "goal_review_card"].includes(x.meta?.kind || ""));
}

function GoalAsk({ m, ctx }: { m: Message; ctx: Ctx }) {
  const opts = m.meta?.options || [];
  const done = superseded(m, ctx) || ctx.state.messages.some((x) => x.id > m.id && x.role === "user");
  const answer = done ? ctx.state.messages.find((x) => x.id > m.id && x.role === "user")?.content : "";
  if (done && answer) return <div className="gask done">{m.content}：<b>{answer}</b></div>;
  return (
    <div className="gask">
      <div className="q">{m.content}</div>
      {opts.map((o, i) => (
        <button key={i} className="o" disabled={done} onClick={() => ctx.onSay?.(o)}><b>{i + 1}</b>{o}</button>
      ))}
    </div>
  );
}

function GoalDraft({ m, ctx }: { m: Message; ctx: Ctx }) {
  const p = m.meta?.proposal || {};
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const off = superseded(m, ctx);
  const assumed = new Set(p.assumed || []);
  const stages = (p.stages || []).map((s) => `${s.title} ${String(s.until || "").slice(5)}`).join(" → ");
  const metrics = (p.metrics || []).map((x) => `${x.name}（${x.source === "yip" ? "Yip 查" : "你报"}）`).join("、");
  async function go() {
    setBusy(true);
    try {
      await api(`/api/goals/${m.meta?.goal_id}/confirm`, { body: {} });
      ctx.onChanged();
    } catch (e) {
      setErr((e as Error).message);
    }
    setBusy(false);
  }
  const row = (k: string, label: string, v?: string) => v ? (
    <><span>{label}</span><span className={assumed.has(k) ? "assume" : ""}>{v}{assumed.has(k) ? " · 默认" : ""}</span></>
  ) : null;
  return (
    <div className={`gdraft ${off ? "off" : ""}`}>
      <div className="hd"><b>{p.title || m.content}</b><small>{p.kind === "maintain" ? "维持型" : "达成型"}</small></div>
      <div className="kv">
        {row("end", "终点", p.end && p.deadline && !p.end.includes(p.deadline.slice(0, 4)) ? `${p.end} · ${p.deadline} 前` : p.end || (p.deadline ? `${p.deadline} 前` : ""))}
        {row("stages", "路径", stages)}
        {row("metrics", "指标", metrics)}
        {row("rule", "复盘", ruleText(p.rule))}
        {row("dir", "项目", m.meta?.dir)}
        {row("first_step", "第一步", p.first_step)}
      </div>
      {!off && (
        <div className="acts">
          <button className="fchip primary" disabled={busy} onClick={go}><Icon name="check" />{busy ? "正在建…" : "就按这个"}</button>
          {err && <span className="note bad">{err}</span>}
        </div>
      )}
    </div>
  );
}

function ReviewCard({ m, ctx }: { m: Message; ctx: Ctx }) {
  const [done, setDone] = useState("");
  const ticks = m.meta?.ticks || [];
  const adjust = m.meta?.adjust || [];
  async function apply(mode: string) {
    try {
      await api(`/api/goals/${m.meta?.goal_id}/apply`, { body: { checkin: m.meta?.checkin, mode } });
      setDone(mode);
      ctx.onChanged();
    } catch (e) {
      ctx.onError((e as Error).message);
    }
  }
  const has = ticks.length > 0 || adjust.length > 0;
  return (
    <div className={`gdraft review ${has ? "" : "plain"}`}>
      <div className="hd"><b>{m.content}</b></div>
      {(has || m.meta?.focus) && (
        <div className="kv">
          {ticks.length > 0 && <><span>可以勾了</span><span>{ticks.map((t) => t.text).join("；")}</span></>}
          {adjust.length > 0 && <><span>调路径</span><span>{adjust.map((a) => a.text || `截止改到 ${a.until}`).join("；")}</span></>}
          {m.meta?.focus && <><span>这周</span><span>{m.meta.focus}</span></>}
        </div>
      )}
      {has && (done ? <div className="note">{{ adjust: "已调", tick: "已勾", skip: "先不动" }[done]}</div> : (
        <div className="acts">
          {adjust.length > 0 && <button className="fchip primary" onClick={() => apply("adjust")}>就这么调</button>}
          {ticks.length > 0 && <button className="fchip" onClick={() => apply("tick")}>{adjust.length ? "只勾，不调" : "勾上"}</button>}
          <button className="fchip" onClick={() => apply("skip")}>先不动</button>
        </div>
      ))}
    </div>
  );
}

/** 返回 null 表示不是目标卡片。 */
export function GoalMessage({ m, ctx }: { m: Message; ctx: Ctx }) {
  const k = m.meta?.kind;
  if (k === "goal_ask") {
    return <GoalAsk m={m} ctx={ctx} />;
  }
  if (k === "goal_draft") return <GoalDraft m={m} ctx={ctx} />;
  if (k === "goal_review") return <div className="gdivider">{m.content}</div>;
  if (k === "goal_review_card") return <ReviewCard m={m} ctx={ctx} />;
  if (k === "goal_card" || k === "goal_ping") {
    const dir = m.meta?.dir || "";
    return (
      <button className={k === "goal_card" ? "glink" : "gping"} onClick={() => dir && openDirPage(dir)}>
        <span className="ic"><Icon name="target" size={15} /></span>
        <span className="tx">{m.content}</span>
        <span className="gl-go">{k === "goal_card" ? "去目标页" : "去看看"}</span>
      </button>
    );
  }
  return null;
}
