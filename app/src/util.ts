// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
import type { Intent, Job, Task } from "./types";

export const pct = (p: number | null | undefined) => `${Math.round((p || 0) * 100)}%`;
export const hm = (ms: number) => {
  const d = new Date(ms);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};
export function when(ms: number): string {
  const d = new Date(ms);
  const now = new Date();
  const day = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const diff = Math.round((day(now) - day(d)) / 86400000);
  if (diff === 0) return hm(ms);
  if (diff === 1) return "昨天";
  if (diff < 7) return ["周日", "周一", "周二", "周三", "周四", "周五", "周六"][d.getDay()];
  return `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
}
export function dayLabel(ms: number): string {
  const w = when(ms);
  return w.includes(":") ? `今天 ${hm(ms)}` : `${w} ${hm(ms)}`;
}
export function size(n: number): string {
  if (n >= 1048576) return `${(n / 1048576).toFixed(1)} MB`;
  if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${n} 字节`;
}
export const CN: Record<Intent, string> = { augment: "补充", append: "追加", overturn: "推翻" };
export const INTENTS: Intent[] = ["augment", "append", "overturn"];
export const TERMINAL = ["done", "failed", "cancelled"];
export const isLive = (t: { status: string } | null | undefined) => !!t && !TERMINAL.includes(t.status);

export function statusText(t: Task): string {
  return (
    { running: "进行中", waiting: "排队", pending: "准备中", done: "已完成", failed: "中断了", cancelled: "已取消" }[
      t.status
    ] || t.status
  );
}

export function jobOf(jobs: Job[], taskId: string | null | undefined): Job | undefined {
  if (!taskId) return undefined;
  return jobs.find((j) => j.id === taskId || j.children.some((k) => k.id === taskId));
}

export function taskOf(jobs: Job[], taskId: string | null | undefined): Task | undefined {
  if (!taskId) return undefined;
  for (const j of jobs) {
    if (j.id === taskId) return j;
    const k = j.children.find((c) => c.id === taskId);
    if (k) return k;
  }
  return undefined;
}

export const KIND_LABEL: Record<string, string> = { doc: "MD", sheet: "表", slides: "PPT", media: "媒体", code: "代码", other: "文件" };
const TONE: [RegExp, string][] = [
  [/\.(docx?|wps|rtf|odt)$/i, "word"], [/\.(xlsx?|xlsm|csv|tsv|ods)$/i, "excel"], [/\.(pptx?|key|odp)$/i, "ppt"],
  [/\.pdf$/i, "pdf"], [/\.(md|txt|markdown|srt|ass)$/i, "text"], [/\.html?$/i, "web"],
  [/\.(py|js|mjs|ts|tsx|jsx|rs|go|sh|css|json|ya?ml|sql)$/i, "code"],
  [/\.(png|jpe?g|gif|webp|svg|bmp|heic)$/i, "img"],
  [/\.(mp4|mov|mkv|webm|m4v|mp3|m4a|wav|flac|aac)$/i, "ppt"],
];
/** 文件图标的颜色按扩展名：Word 蓝、Excel 绿、PPT 橙红、PDF 红…… */
export function fileTone(name: string, kind?: string): string {
  const hit = TONE.find(([re]) => re.test(name));
  return hit ? hit[1] : kind === "doc" ? "text" : "other";
}

export function fileBadge(name: string, kind: string): string {
  const ext = name.split(".").pop()?.toUpperCase() || "";
  return ext && ext.length <= 4 ? ext : KIND_LABEL[kind] || "文件";
}

/** 队员的工作笔记：「整理成果-报告撰写员.md」（末尾是队员名）或老的「A-整理成果.md」，交付时不单独列 */
export function isNote(name: string, workers: { name: string }[]): boolean {
  if (/^[A-Z]-/.test(name)) return true;
  const stem = name.replace(/\.[^.]+$/, "");
  const i = stem.lastIndexOf("-");
  if (i < 0) return false;
  const tail = stem.slice(i + 1);
  return workers.some((w) => w.name.replace(/ /g, "") === tail);
}

/** 跳到某个目录的工作台（目标页就是它挂的目录的工作台）。 */
export const openDirPage = (path: string) => window.dispatchEvent(new CustomEvent("yip:open-dir", { detail: path }));
/** 回主对话。 */
export const openChatPage = () => window.dispatchEvent(new CustomEvent("yip:open-chat"));
/** 指标数字：整数不带小数，% 紧跟，其他单位空一格。 */
export const fmtNum = (v: number | null | undefined, unit = "") => {
  if (v == null) return "—";
  const s = Math.abs(v - Math.round(v)) < 0.05 || Math.abs(v) >= 100 ? String(Math.round(v)) : v.toFixed(1);
  return !unit ? s : unit === "%" ? `${s}%` : `${s} ${unit}`;
};

/** 正在发的那句话后台已经收下、出现在对话里了：占位的灰气泡不用再显示 */
export function echoed(msgs: { role: string; content: string }[], pending: string): boolean {
  for (let i = msgs.length - 1; i >= 0 && i >= msgs.length - 6; i--) {
    if (msgs[i].role === "user") return msgs[i].content === pending;
  }
  return false;
}
