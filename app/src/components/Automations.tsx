// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 定时任务的编辑弹窗；看板在 Goals.tsx。
import { useState } from "react";
import { api } from "../api";
import { Sheet } from "./Sheet";

type Rule =
  | { type: "daily" | "weekdays"; time: string }
  | { type: "weekly"; time: string; days: number[] }
  | { type: "monthly"; time: string; day: number }
  | { type: "interval"; hours: number }
  | { type: "once"; at: string };

export interface Auto {
  id: number;
  name: string;
  rule: Rule;
  text: string;
  enabled: number;
  when: string;
  next_at: number | null;
  last_at: number | null;
  last_status: string | null;
  last_title: string | null;
}

const WEEK = "一二三四五六日";

export function Edit({ init, onClose, onSaved }: { init: Partial<Auto>; onClose: () => void; onSaved: () => void }) {
  const [say, setSay] = useState("");
  const [name, setName] = useState(init.name || "");
  const [text, setText] = useState(init.text || "");
  const [rule, setRule] = useState<Rule>(init.rule || { type: "weekdays", time: "08:00" });
  const [note, setNote] = useState({ cls: "", text: "" });
  const [busy, setBusy] = useState(false);

  async function parse() {
    setBusy(true);
    setNote({ cls: "", text: "正在听…" });
    try {
      const r = await api<{ name: string; rule: Rule; text: string; when: string }>("/api/automations/parse", { body: { text: say } });
      setName(r.name);
      setText(r.text);
      setRule(r.rule);
      setNote({ cls: "ok", text: `听成了：${r.when}，看看下面对不对` });
    } catch (e) {
      setNote({ cls: "bad", text: (e as Error).message });
    }
    setBusy(false);
  }
  async function save() {
    try {
      const body = { name, text, rule, enabled: true };
      if (init.id) await api(`/api/automations/${init.id}`, { method: "PUT", body });
      else await api("/api/automations", { body });
      onSaved();
    } catch (e) {
      setNote({ cls: "bad", text: (e as Error).message });
    }
  }
  const t = "time" in rule ? rule.time : "09:00";
  const kinds: [Rule["type"], string][] = [["daily", "每天"], ["weekdays", "工作日"], ["weekly", "每周"], ["monthly", "每月"], ["interval", "每隔"], ["once", "只一次"]];
  function setType(k: Rule["type"]) {
    if (k === "weekly") setRule({ type: k, time: t, days: [1] });
    else if (k === "monthly") setRule({ type: k, time: t, day: 1 });
    else if (k === "interval") setRule({ type: k, hours: 1 });
    else if (k === "once") {
      const d = new Date(Date.now() + 3600000);
      const p = (n: number) => String(n).padStart(2, "0");
      setRule({ type: k, at: `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}:00` });
    } else setRule({ type: k, time: t });
  }
  return (
    <Sheet title={init.id ? "编辑定时" : "新建定时"} wide onClose={onClose} foot={<>
      <span className={`note ${note.cls}`}>{note.text}</span><span className="sp" />
      <button className="btn p" disabled={!text.trim()} onClick={save}>保存</button>
    </>}>
      {!init.id && (
        <div className="field">
          <span>一句话说</span>
          <div style={{ display: "flex", gap: 8 }}>
            <input className="input" value={say} onChange={(e) => setSay(e.target.value)} autoFocus placeholder="每个工作日早上 8 点整理昨天的邮件，告诉我哪些要处理"
              onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing && say.trim()) parse(); }} />
            <button className="btn" disabled={busy || !say.trim()} onClick={parse}>拆开</button>
          </div>
        </div>
      )}
      <div className="field">
        <span>什么时候</span>
        <div className="seg big" style={{ width: "fit-content" }}>
          {kinds.map(([k, label]) => <button key={k} className={rule.type === k ? "on" : ""} onClick={() => setType(k)}>{label}</button>)}
        </div>
      </div>
      <div className="acts" style={{ marginBottom: 14 }}>
        {rule.type === "weekly" && WEEK.split("").map((c, i) => (
          <button key={c} className={`chip ${rule.days.includes(i + 1) ? "on" : ""}`}
            onClick={() => setRule({ ...rule, days: rule.days.includes(i + 1) ? rule.days.filter((d) => d !== i + 1) : [...rule.days, i + 1].sort() })}>周{c}</button>
        ))}
        {rule.type === "monthly" && (
          <label className="note" style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <input className="input" type="number" min={1} max={31} style={{ width: 70 }} value={rule.day} onChange={(e) => setRule({ ...rule, day: Number(e.target.value) })} />号
          </label>
        )}
        {rule.type === "interval" && (
          <label className="note" style={{ display: "flex", gap: 6, alignItems: "center" }}>
            <input className="input" type="number" min={0.1} step={0.5} style={{ width: 80 }} value={rule.hours} onChange={(e) => setRule({ ...rule, hours: Number(e.target.value) })} />小时
          </label>
        )}
        {rule.type === "once" ? (
          <input className="input" type="datetime-local" style={{ width: 220 }} value={rule.at.replace(" ", "T")} onChange={(e) => setRule({ type: "once", at: e.target.value.replace("T", " ") })} />
        ) : rule.type !== "interval" && (
          <input className="input" type="time" style={{ width: 120 }} value={t} onChange={(e) => setRule({ ...rule, time: e.target.value } as Rule)} />
        )}
      </div>
      <label className="field">
        <span>到点做什么</span>
        <textarea className="input" value={text} onChange={(e) => setText(e.target.value)} placeholder="和在对话里跟 Yip 说的一样，比如：整理昨天的邮件，告诉我哪些要我处理" />
      </label>
      <label className="field"><span>名字</span><input className="input" value={name} onChange={(e) => setName(e.target.value)} placeholder="不填就用上面那句话的开头" /></label>
    </Sheet>
  );
}
