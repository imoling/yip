// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 外部队员订阅额度的文案：队员页卡片和驻场输入框共用，同一个窗口在两处叫法一致。
import type { Quota, QuotaWindow } from "./types";

const KIND_LABEL: Record<string, string> = {
  five_hour: "5 小时",
  seven_day: "本周",
  seven_day_opus: "本周 Opus",
  seven_day_sonnet: "本周 Sonnet",
  overage: "超额",
};

function windowLabel(w: QuotaWindow): string {
  if (KIND_LABEL[w.kind]) return KIND_LABEL[w.kind];
  if (w.mins && w.mins % 60 === 0) return `${w.mins / 60} 小时`;
  return "额度";
}

export function resetLabel(ms: number | null, now: number): string {
  if (!ms) return "";
  const d = new Date(ms);
  const hm = `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
  if (d.toDateString() === new Date(now).toDateString()) return hm;
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日 ${hm}`;
}

/** 过了重置时间的窗口作废，不再显示旧数 */
function liveWindows(q: Quota, now: number): QuotaWindow[] {
  return q.windows.filter((w) => !(w.resets_at && w.resets_at <= now));
}

function windowText(w: QuotaWindow, now: number, withReset: boolean): string {
  const name = windowLabel(w);
  const used = w.used_pct != null ? `${name}用了 ${Math.round(w.used_pct)}%`
    : w.state === "warn" ? `${name}额度快到了` : "";
  if (!used) return "";
  const when = withReset ? resetLabel(w.resets_at, now) : "";
  return when ? `${used}，${when} 重置` : used;
}

/** 队员页卡片那一行：「5 小时用了 62%，15:40 重置；本周 30%」；用完时只说什么时候重置 */
export function quotaLine(q: Quota | null | undefined, now: number): string {
  if (!q) return "";
  const wins = liveWindows(q, now);
  const out = wins.find((w) => w.state === "out");
  if (out) {
    const when = resetLabel(out.resets_at, now);
    return when ? `额度用完了，${when} 重置` : "额度用完了";
  }
  return wins
    .map((w, i) => windowText(w, now, i === 0 || w.state !== "ok"))
    .filter(Boolean)
    .join("；");
}

/** 驻场输入框上方的提示：只在快到了或用完时出现 */
export function quotaHint(name: string, q: Quota | null | undefined, now: number): { level: "warm" | "high"; text: string } | null {
  if (!q) return null;
  const wins = liveWindows(q, now);
  const out = wins.find((w) => w.state === "out");
  if (out) {
    const when = resetLabel(out.resets_at, now);
    return { level: "high", text: `${name} 额度用完了${when ? `，${when} 重置` : ""}；先换个队员` };
  }
  const warn = wins.find((w) => w.state === "warn");
  if (!warn) return null;
  return { level: "warm", text: `${name} ${windowText(warn, now, true)}` };
}
