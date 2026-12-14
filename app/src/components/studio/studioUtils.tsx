// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 工作台共享工具、常量与文件图标组件（从 Studio.tsx 拆出以降低主组件复杂度）。
import { emit } from "../../bus";
import type { AppState, ProfileCatalogItem, ProjectInfo, TreeNode } from "../../types";
import { Icon } from "../Icon";

export type WbTab = "log" | "changes" | "file" | "proto" | "context" | "flow" | "web";

export const MAX_TERM_TABS = 4;

export interface TermTab {
  id: string;
  subDir: string;
  num: number;
  /** 服务的日志页签（会话 svc-…）带服务名；关掉页签不停服务，也不占 4 个终端的名额 */
  service?: string;
}

export interface ProjectTermState {
  tabs: TermTab[];
  activeId: string;
  open: boolean;
  nextNum: number;
}

const TERM_STORE = new Map<string, ProjectTermState>();

export function createTermTabId(): string {
  const ts = Date.now().toString(36);
  const rand = Math.random().toString(36).slice(2, 8);
  return `s_${ts}_${rand}`;
}

export function getSavedTermState(projectPath: string): ProjectTermState {
  const hit = TERM_STORE.get(projectPath);
  if (hit) return hit;
  return { tabs: [], activeId: "", open: false, nextNum: 1 };
}

export function saveTermState(projectPath: string, st: ProjectTermState): void {
  if (!projectPath) return;
  TERM_STORE.set(projectPath, st);
}

export function dropTermState(projectPath: string): void {
  if (!projectPath) return;
  TERM_STORE.delete(projectPath);
}

export interface ProjectViewSnapshot {
  project: ProjectInfo;
  tree: TreeNode[];
  files: string[];
  state: AppState;
}

const VIEW_CACHE = new Map<string, ProjectViewSnapshot>();
const MAX_VIEW_CACHE = 10;

export function getProjectViewCache(projectPath: string): ProjectViewSnapshot | null {
  return VIEW_CACHE.get(projectPath) || null;
}

export function setProjectViewCache(projectPath: string, snap: ProjectViewSnapshot): void {
  if (!projectPath) return;
  if (VIEW_CACHE.has(projectPath)) VIEW_CACHE.delete(projectPath);
  else if (VIEW_CACHE.size >= MAX_VIEW_CACHE) {
    const oldest = VIEW_CACHE.keys().next().value;
    if (oldest) VIEW_CACHE.delete(oldest);
  }
  VIEW_CACHE.set(projectPath, snap);
}

export function dropProjectViewCache(projectPath: string): void {
  if (!projectPath) return;
  VIEW_CACHE.delete(projectPath);
}

/** 从流程页、审片条目点进小样时要跳到的那一秒：小样打开后（或已经开着）读一次 */
let pendingSeek: { rel: string; sec: number } | null = null;

export function getPendingSeek(): { rel: string; sec: number } | null {
  return pendingSeek;
}

export function clearPendingSeek(): void {
  pendingSeek = null;
}

export function seekTo(rel: string, sec?: number): void {
  pendingSeek = sec !== undefined ? { rel, sec } : null;
  if (sec !== undefined) emit("yip:seek", { rel, sec });
}

export const EMPTY_STATE: AppState = {
  jobs: [],
  messages: [],
  decisions: [],
  approvals: [],
  artifacts: [],
  workspace: "",
  connectors: 0,
};

export const home = (p: string) => p.replace(/^\/Users\/[^/]+/, "~");

export const FALLBACK_PROFILES: ProfileCatalogItem[] = [
  { kind: "code", label: "代码工程", desc: "源码行号 + 终端验证，免多余 MD", placeholder: "例如：改完代码必须跑测试验证，不要生成多余的总结 MD 文件…", recommended_squad: ["developer", "tester"] },
  { kind: "writing", label: "写作与多物料", desc: "温润纸面 + 排版与配图预览", placeholder: "例如：直接场景开场，去 AI 腔，不用长破折号…", recommended_squad: ["content-writer", "copyeditor"] },
  { kind: "media", label: "音视频剪辑", desc: "审片播放器 + 同步字幕轨", placeholder: "例如：保留原始视频不动，剪辑输出另存新文件…", recommended_squad: ["video-editor", "content-writer"] },
  { kind: "solution", label: "图文标书与原型", desc: "搭原型/连系统 + 截图录屏合入方案", placeholder: "例如：功能章节先搭原型再实截高清配图；招标 ▲ 项留真机补拍清单…", recommended_squad: ["solution-architect", "developer"] },
  { kind: "slides", label: "课件与路演", desc: "16:9 画布预览 + 逐页口播讲稿", placeholder: "例如：备注写成口语化宣讲稿，同级项保持统一配色…", recommended_squad: ["ppt-designer", "intel-researcher"] },
  { kind: "data", label: "数据与尽调", desc: "数据网格 + 离线交互图表画布", placeholder: "例如：所有指标核对原始报表，图表输出离线 HTML…", recommended_squad: ["data-analyst", "report-writer"] },
  { kind: "proposal", label: "审校与合规", desc: "书稿/方案审阅 + 结构化批注", placeholder: "例如：按「位置 / 问题 / 改为 / 依据」输出结构化批注…", recommended_squad: ["copyeditor", "intel-researcher"] },
  { kind: "general", label: "资料包治理", desc: "批量重命名归档 + 文件台账", placeholder: "例如：改名前先列对照表确认，不删除原文件…", recommended_squad: ["file-keeper", "data-analyst"] },
];

export function fmtTime(sec: number): string {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

export interface SrtCue {
  start: number;
  label: string;
  text: string;
}

export function parseSrt(raw: string): SrtCue[] {
  const cues: SrtCue[] = [];
  const blocks = raw.replace(/\r\n/g, "\n").split(/\n\s*\n/);
  for (const b of blocks) {
    const lines = b.trim().split("\n");
    const tmLine = lines.find((l) => l.includes("-->"));
    if (!tmLine) continue;
    const m = /(\d{1,2}):(\d{2}):(\d{2})[,.](\d{1,3})/.exec(tmLine);
    if (!m) continue;
    const sec = Number(m[1]) * 3600 + Number(m[2]) * 60 + Number(m[3]) + Number(m[4]) / 1000;
    const idx = lines.indexOf(tmLine);
    const txt = lines.slice(idx + 1).join(" ").replace(/<[^>]+>/g, "").trim();
    if (txt) cues.push({ start: sec, label: fmtTime(sec), text: txt });
  }
  return cues;
}

export interface DroppedItem {
  file: File;
  rel: string;
}

interface FsEntryLike {
  isFile?: boolean;
  isDirectory?: boolean;
  name: string;
  file?: (ok: (f: File) => void, err?: (e: unknown) => void) => void;
  createReader?: () => { readEntries: (ok: (entries: FsEntryLike[]) => void, err?: (e: unknown) => void) => void };
}

/** 从 DataTransfer 递归提取拖入的文件与文件夹（保留目录层级） */
export async function extractDroppedFiles(dt: DataTransfer): Promise<DroppedItem[]> {
  const out: DroppedItem[] = [];
  const walk = async (entry: FsEntryLike, prefix: string): Promise<void> => {
    const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
    if (entry.isFile && entry.file) {
      const f = await new Promise<File | null>((res) => entry.file!((file) => res(file), () => res(null)));
      if (f) out.push({ file: f, rel });
      return;
    }
    if (entry.isDirectory && entry.createReader) {
      const reader = entry.createReader();
      while (true) {
        const batch = await new Promise<FsEntryLike[]>((res) => reader.readEntries((list) => res(list), () => res([])));
        if (!batch.length) break;
        for (const child of batch) await walk(child, rel);
      }
    }
  };

  const items = Array.from(dt.items || []);
  const entries: FsEntryLike[] = [];
  for (const it of items) {
    const raw = (it as unknown as { webkitGetAsEntry?: () => FsEntryLike | null }).webkitGetAsEntry?.();
    if (raw) entries.push(raw);
  }
  if (entries.length > 0) {
    for (const entry of entries) await walk(entry, "");
  }
  if (out.length === 0 && dt.files.length > 0) {
    for (const file of Array.from(dt.files)) {
      const rel = (file as File & { webkitRelativePath?: string }).webkitRelativePath || file.name;
      out.push({ file, rel });
    }
  }
  return out;
}

export function parentDir(rel: string): string {
  const idx = rel.lastIndexOf("/");
  return idx > 0 ? rel.slice(0, idx) : "";
}

/** 14px 单色细线文件图标 */
export function FileLineIcon({ kind, dir, open }: { kind?: string; dir?: boolean; open?: boolean }) {
  if (dir) {
    return <Icon name={open ? "chev" : "right"} size={13} />;
  }
  if (kind === "media") {
    return <svg className="ic st-fic" viewBox="0 0 24 24"><polygon points="8 5 19 12 8 19" /></svg>;
  }
  if (kind === "code") {
    return <svg className="ic st-fic" viewBox="0 0 24 24"><polyline points="16 18 21 12 16 6" /><polyline points="8 6 3 12 8 18" /></svg>;
  }
  if (kind === "image") {
    return <svg className="ic st-fic" viewBox="0 0 24 24"><rect x="4" y="5" width="16" height="14" rx="2" /><circle cx="9" cy="10" r="1.5" /><path d="M20 16l-4.5-4.5L8 19" /></svg>;
  }
  if (kind === "sheet") {
    return <svg className="ic st-fic" viewBox="0 0 24 24"><rect x="4" y="4" width="16" height="16" rx="2" /><path d="M4 10h16M10 4v16" /></svg>;
  }
  if (kind === "slides") {
    return <svg className="ic st-fic" viewBox="0 0 24 24"><rect x="3" y="4" width="18" height="13" rx="2" /><path d="M12 17v4M8 21h8" /></svg>;
  }
  return <Icon name="doc" size={14} />;
}
