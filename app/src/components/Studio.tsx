// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 目录工作台（v10 定稿）：
// 左栏「项目切换 + 单色文件树」· 中间 C 位「小队调度与对话执行流」· 右栏「按需展开的多页签辅栏工作台（文件/终端/原型/上下文）」。
// 同时内置项目上下文自动抽取（/init）与执行后自演进沉淀（Self-Improving）。
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, rawUrl } from "../api";
import { pickFolder } from "../tauri";
import { useTaskStream } from "../store";
import type {
  Goal,
  AppState, Artifact, Job, ProfileCatalogItem, CodeChange, ProjectInfo, ProjectSummary, Task, TaskEvent, TreeNode, Worker,
} from "../types";
import { dayLabel, echoed, isLive, size } from "../util";
import { GoalLog, GoalPath } from "./GoalPane";
import { NewProject } from "./NewProject";
import { ContinueCard, KindIcon, Tile, TileNew, kindImg } from "./Tiles";
import { avatarOf } from "./Avatar";
import { Composer, type ComposerHandle } from "./Composer";
import { Icon } from "./Icon";
import { CopyBtn } from "./Copy";
import { MessageRow, Receipt, Say, type Ctx } from "./Messages";
// 终端（xterm）和富文本编辑器（Tiptap）只在用到时才加载，首屏不背这几百 KB
const StudioTerminal = lazy(() => import("./StudioTerminal").then((m) => ({ default: m.StudioTerminal })));
import { Tray } from "./Tray";
const RichMarkdownEditor = lazy(() => import("./RichMarkdownEditor").then((m) => ({ default: m.RichMarkdownEditor })));
import { AnnotationComposer, AnnotationPanel, EditorContextMenu, type DocAnnotation, type EditorMenuState } from "./AnnotationDrawer";
import { OfficeView } from "./OfficeView";
import { PdfView } from "./PdfView";
import { ReviewMode } from "./ReviewMode";

type AnnSel = { quote: string; anchor: string; before?: string; after?: string };

interface Props {
  workers: Worker[];
  defaultWorkspace: string;
  recentProjects: ProjectSummary[];
  connectors: number;
  fsTick: number;
  fileTick: number;
  initialPath?: string | null;
  onConsumeInitial?: () => void;
  onConnectors: () => void;
  onMemory: () => void;
  onAutomations: () => void;
  onGoalPage?: (on: boolean) => void; // 正在看目标文件夹：侧栏亮「目标」
  onError: (m: string) => void;
  onChanged: () => void;
}

type WbTab = "log" | "changes" | "file" | "proto" | "context";

const EMPTY_STATE: AppState = { jobs: [], messages: [], decisions: [], approvals: [], artifacts: [], workspace: "", connectors: 0 };
const home = (p: string) => p.replace(/^\/Users\/[^/]+/, "~");

const FALLBACK_PROFILES: ProfileCatalogItem[] = [
  { kind: "code", label: "代码工程", desc: "源码行号 + 终端验证，免多余 MD", placeholder: "例如：改完代码必须跑测试验证，不要生成多余的总结 MD 文件…", recommended_squad: ["developer", "tester"] },
  { kind: "writing", label: "写作与多物料", desc: "温润纸面 + 排版与配图预览", placeholder: "例如：直接场景开场，去 AI 腔，不用长破折号…", recommended_squad: ["content-writer", "copyeditor"] },
  { kind: "media", label: "音视频剪辑", desc: "审片播放器 + 同步字幕轨", placeholder: "例如：保留原始视频不动，剪辑输出另存新文件…", recommended_squad: ["video-editor", "content-writer"] },
  { kind: "solution", label: "图文标书与原型", desc: "搭原型/连系统 + 截图录屏合入方案", placeholder: "例如：功能章节先搭原型再实截高清配图；招标 ▲ 项留真机补拍清单…", recommended_squad: ["solution-architect", "developer"] },
  { kind: "slides", label: "课件与路演", desc: "16:9 画布预览 + 逐页口播讲稿", placeholder: "例如：备注写成口语化宣讲稿，同级项保持统一配色…", recommended_squad: ["ppt-designer", "intel-researcher"] },
  { kind: "data", label: "数据与尽调", desc: "数据网格 + 离线交互图表画布", placeholder: "例如：所有指标核对原始报表，图表输出离线 HTML…", recommended_squad: ["data-analyst", "report-writer"] },
  { kind: "proposal", label: "审校与合规", desc: "书稿/方案审阅 + 结构化批注", placeholder: "例如：按「位置 / 问题 / 改为 / 依据」输出结构化批注…", recommended_squad: ["copyeditor", "intel-researcher"] },
  { kind: "general", label: "资料包治理", desc: "批量重命名归档 + 文件台账", placeholder: "例如：改名前先列对照表确认，不删除原文件…", recommended_squad: ["file-keeper", "data-analyst"] },
];

function fmtTime(sec: number): string {
  const s = Math.max(0, Math.floor(sec || 0));
  const m = Math.floor(s / 60);
  const r = s % 60;
  return `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

interface SrtCue {
  start: number;
  label: string;
  text: string;
}

function parseSrt(raw: string): SrtCue[] {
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

interface DroppedItem {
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
async function extractDroppedFiles(dt: DataTransfer): Promise<DroppedItem[]> {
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

function parentDir(rel: string): string {
  const idx = rel.lastIndexOf("/");
  return idx > 0 ? rel.slice(0, idx) : "";
}

/** 14px 单色细线文件图标 */
function FileLineIcon({ kind, dir, open }: { kind?: string; dir?: boolean; open?: boolean }) {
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

export function Studio(p: Props) {
  // 点「项目」回到上一个普通项目；目标文件夹只从「目标」进
  const [curPath, setCurPath] = useState<string>("");  // 进来先到项目列表页；「继续」卡用 yip.studio.last
  const [project, setProject] = useState<ProjectInfo | null>(null);
  const [profiles, setProfiles] = useState<ProfileCatalogItem[]>(FALLBACK_PROFILES);
  const [tree, setTree] = useState<TreeNode[]>([]);
  const [flatFiles, setFlatFiles] = useState<string[]>([]);
  const [projState, setProjState] = useState<AppState>(EMPTY_STATE);
  const [openRel, setOpenRel] = useState<string>("");
  const [showSetup, setShowSetup] = useState<boolean>(false);
  const [openDirs, setOpenDirs] = useState<Record<string, boolean>>({});
  const [subs, setSubs] = useState<Record<string, TreeNode[]>>({}); // 展开时现拉的文件夹（扫描没覆盖到的）
  const openDirsRef = useRef(openDirs);
  openDirsRef.current = openDirs;
  const [sending, setSending] = useState(false);
  const [initing, setIniting] = useState(false);
  const [pending, setPending] = useState<string | null>(null);
  const [err, setErr] = useState("");
  const [leftW, setLeftW] = useState<number>(() => Number(localStorage.getItem("yip.studio.leftW")) || 226);
  const [rightW, setRightW] = useState<number>(() => Number(localStorage.getItem("yip.studio.rightW")) || 396);
  const [leftOpen, setLeftOpen] = useState(true);
  const [rightOpen, setRightOpen] = useState(true);
  const [wbTab, setWbTab] = useState<WbTab>("file");
  const [changeTask, setChangeTask] = useState<string>("");
  const [changeRel, setChangeRel] = useState<string>("");
  const [dirty, setDirty] = useState<CodeChange[]>([]);
  const [switcher, setSwitcher] = useState(false);
  const [ctxBump, setCtxBump] = useState(0);
  const [goals, setGoals] = useState<Goal[]>([]);
  const [leftMode, setLeftMode] = useState<"path" | "files">("path");
  const [goalMenu, setGoalMenu] = useState(false);
  const [sureDel, setSureDel] = useState(false);
  const [newProj, setNewProj] = useState(false);
  const [banner, setBanner] = useState<string | null>(null); // 第一次打开、自动认的类型：顶上一条横幅能改
  const [termOpen, setTermOpen] = useState(false); // 终端从右栏底部升起
  const [termSubDir, setTermSubDir] = useState(""); // 右键子文件夹「在终端中打开」时的目录
  const [prevTab, setPrevTab] = useState<WbTab>("file"); // 看上下文前在哪个页签
  const [dropTarget, setDropTarget] = useState<string | null>(null); // null 未拖；"" 根目录；其他为子文件夹 rel
  const [pasteDir, setPasteDir] = useState<string>(""); // 最近在目录树点选的目标目录（⌘V 粘贴落点）
  const [importing, setImporting] = useState(false);
  const [compacting, setCompacting] = useState(false);
  const [treeMenu, setTreeMenu] = useState<{ x: number; y: number; node: TreeNode | null } | null>(null);
  const [renaming, setRenaming] = useState<{ rel: string; val: string } | null>(null);
  const [creatingDir, setCreatingDir] = useState<{ parent: string; val: string } | null>(null);
  const treeRef = useRef<HTMLDivElement>(null);
  const pasteHandledRef = useRef(0);

  const loadGoals = useCallback(() => { api<Goal[]>("/api/goals").then(setGoals).catch(() => {}); }, []);
  useEffect(() => {
    loadGoals();
    const t = window.setInterval(loadGoals, 20000);
    return () => window.clearInterval(t);
  }, [loadGoals]);
  useEffect(() => { loadGoals(); }, [loadGoals, curPath, projState.messages.length]);
  const composer = useRef<ComposerHandle>(null);
  const chatBox = useRef<HTMLDivElement>(null);
  const stickRef = useRef(true);

  const loadState = useCallback(async (dirPath: string) => {
    if (!dirPath) return;
    const st = await api<AppState>(`/api/state?project_path=${encodeURIComponent(dirPath)}`);
    setProjState(st);
  }, []);

  // 话里提到的文件按这个找：完整相对路径，或者项目里只有一个同名文件时按文件名
  const fileIndex = useMemo(() => {
    const byRel = new Set<string>();
    const names = new Map<string, string[]>();
    const walk = (ns: TreeNode[]) => ns.forEach((n) => {
      if (n.dir) return walk((n.partial ? subs[n.rel] : n.children) || []);
      byRel.add(n.rel);
      names.set(n.name, [...(names.get(n.name) || []), n.rel]);
    });
    walk(tree);
    const byName = new Map<string, string>();
    names.forEach((rels, nm) => { if (rels.length === 1) byName.set(nm, rels[0]); });
    return { byRel, byName };
  }, [tree, subs]);
  const subsRef = useRef<{ path: string; rels: string[] }>({ path: "", rels: [] });
  const loadSub = useCallback((dirPath: string, rel: string) => {
    api<{ tree: TreeNode[] }>(`/api/projects/tree?path=${encodeURIComponent(dirPath)}&sub=${encodeURIComponent(rel)}`)
      .then((r) => setSubs((d) => ({ ...d, [rel]: r.tree })))
      .catch(() => {});
  }, []);
  useEffect(() => { subsRef.current.rels = Object.keys(subs); }, [subs]);

  const loadTree = useCallback(async (dirPath: string) => {
    if (!dirPath) return;
    const r = await api<{ tree: TreeNode[]; files: string[] }>(`/api/projects/tree?path=${encodeURIComponent(dirPath)}`);
    setTree(r.tree);
    setFlatFiles(r.files);
    // 现拉过的文件夹：换了项目全丢；开着的跟着刷新，关着的丢掉，下次展开再拉
    const same = subsRef.current.path === dirPath;
    subsRef.current.path = dirPath;
    const keep = same ? subsRef.current.rels.filter((rel) => openDirsRef.current[rel]) : [];
    setSubs((old) => Object.fromEntries(keep.filter((rel) => old[rel]).map((rel) => [rel, old[rel]])));
    keep.forEach((rel) => loadSub(dirPath, rel));
  }, [loadSub]);

  const refreshAfterImport = useCallback(async (dirPath: string, targetDir: string) => {
    if (targetDir) {
      // 展开目标目录及其每一级父目录，让新放入的文件直接可见
      const parts = targetDir.split("/").filter(Boolean);
      const expand: Record<string, boolean> = {};
      parts.forEach((_, i) => { expand[parts.slice(0, i + 1).join("/")] = true; });
      setOpenDirs((d) => ({ ...d, ...expand }));
      await loadTree(dirPath);
      loadSub(dirPath, targetDir);
    } else {
      await loadTree(dirPath);
    }
  }, [loadTree, loadSub]);

  const importEntries = useCallback(async (items: DroppedItem[], targetDir: string) => {
    if (!curPath || items.length === 0 || importing) return;
    setErr("");
    setImporting(true);
    try {
      const fd = new FormData();
      fd.append("path", curPath);
      fd.append("target_dir", targetDir);
      for (const it of items) {
        fd.append("files", it.file, it.file.name || "未命名文件");
        fd.append("rels", it.rel || it.file.name || "未命名文件");
      }
      await api("/api/projects/import", { method: "POST", body: fd });
      await refreshAfterImport(curPath, targetDir);
    } catch (e) {
      setErr(`放入文件失败：${(e as Error).message}`);
    } finally {
      setImporting(false);
    }
  }, [curPath, importing, refreshAfterImport]);

  const dropFilesInto = useCallback(async (targetDir: string, dt: DataTransfer) => {
    setDropTarget(null);
    const items = await extractDroppedFiles(dt);
    if (items.length === 0) return;
    await importEntries(items, targetDir);
  }, [importEntries]);

  const pasteIntoTree = useCallback(async (targetDir: string, dt?: DataTransfer | null) => {
    if (!curPath || importing) return;
    setErr("");
    setImporting(true);
    try {
      const res = await api<{ items: unknown[]; empty?: boolean }>("/api/projects/paste", {
        body: { path: curPath, target_dir: targetDir },
      });
      if (res.items && res.items.length > 0) {
        await refreshAfterImport(curPath, targetDir);
        return;
      }
      // 系统剪贴板里不是访达文件路径时，回退到网页剪贴板里的文件（例如截图）
      const files = dt ? Array.from(dt.files || []) : [];
      if (files.length > 0) {
        const fd = new FormData();
        fd.append("path", curPath);
        fd.append("target_dir", targetDir);
        for (const f of files) {
          const nm = f.name || "粘贴的图片.png";
          fd.append("files", f, nm);
          fd.append("rels", nm);
        }
        await api("/api/projects/import", { method: "POST", body: fd });
        await refreshAfterImport(curPath, targetDir);
      }
    } catch (e) {
      setErr(`复制文件失败：${(e as Error).message}`);
    } finally {
      setImporting(false);
    }
  }, [curPath, importing, refreshAfterImport]);

  /** 在右侧辅栏打开指定页签 */
  const openWorkbench = useCallback((tab: WbTab, fileRel?: string) => {
    if (fileRel !== undefined) setOpenRel(fileRel);
    setWbTab(tab);
    setRightOpen(true);
  }, []);

  /** 右栏「改动」：taskId 为空看全部没提交的改动，rel 指定先看哪个文件 */
  const openChanges = useCallback((taskId: string, rel?: string) => {
    setChangeTask(taskId);
    setChangeRel(rel || "");
    setWbTab("changes");
    setRightOpen(true);
  }, []);

  const openDir = useCallback(async (dirPath: string): Promise<ProjectInfo | null> => {
    if (!dirPath) return null;
    setErr("");
    try {
      const r = await api<{ project: ProjectInfo; profiles?: ProfileCatalogItem[]; tree: TreeNode[]; files: string[] }>(
        "/api/projects/open", { body: { path: dirPath } }
      );
      let proj = r.project;
      setBanner(null);
      if (!proj.configured) {  // 第一次打开：按自动识别的类型和推荐小队直接配好，不弹设定卡
        proj = await api<ProjectInfo>("/api/projects/configure", {
          body: { path: proj.path, kind: "auto", squad: proj.recommended_squad || [] },
        });
        setBanner(proj.label);
      }
      r.project = proj;
      setCurPath(r.project.path);
      if (!r.project.goal_owned) localStorage.setItem("yip.studio.last", r.project.path);
      setProject(r.project);
      if (r.profiles?.length) setProfiles(r.profiles);
      setTree(r.tree);
      setFlatFiles(r.files);
      setOpenRel(r.project.primary_file || "");
      setShowSetup(false);
      setChangeTask("");
      setChangeRel("");
      setSwitcher(false);
      setWbTab(defaultTab(r.project));
      await loadState(r.project.path);
      p.onChanged();
      return r.project;
    } catch (e) {
      setErr(`打不开项目：${(e as Error).message}`);
      return null;
    }
  }, [loadState, p]);

  /** 原生访达选文件夹（Tauri Dialog 优先，后端 osascript 兜底） */
  const pickNativeFolder = useCallback(async () => {
    const chosen = await pickFolder();
    if (chosen) {
      await openDir(chosen);
      return;
    }
    if (chosen === null) return;
    try {
      const r = await api<{ path: string | null }>("/api/projects/pick", { body: {} });
      if (r.path) await openDir(r.path);
    } catch (e) {
      setErr(`无法唤起文件夹选择器：${(e as Error).message}`);
    }
  }, [openDir]);

  /** 主动运行类 Claude Code `/init` 重新扫描提炼项目上下文 */
  const runInitContext = useCallback(async () => {
    if (!curPath || initing) return;
    setIniting(true);
    setErr("");
    try {
      const r = await api<{ project: ProjectInfo; summary: string }>("/api/projects/init", { body: { path: curPath } });
      setProject(r.project);
      setCtxBump((n) => n + 1);
      openWorkbench("context");
      p.onChanged();
    } catch (e) {
      setErr(`提炼项目上下文失败：${(e as Error).message}`);
    } finally {
      setIniting(false);
    }
  }, [curPath, initing, openWorkbench, p]);

  useEffect(() => {
    p.onGoalPage?.(!!project?.goal_owned);
  }, [project?.goal_owned]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => () => p.onGoalPage?.(false), []); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => {  // 点侧栏「项目」、⌘2、左上角「← 全部项目」：回项目列表页
    const home = () => {
      setProject(null);
      setCurPath("");
      setSwitcher(false);
      p.onChanged();
    };
    window.addEventListener("yip:studio-home", home);
    return () => window.removeEventListener("yip:studio-home", home);
  }, [project, openDir]); // eslint-disable-line react-hooks/exhaustive-deps
  const opening = useRef(false); // 正在打开别处传来的目录：别再按上次的目录打开一遍，免得后到的盖掉它
  useEffect(() => {
    if (p.initialPath) {
      opening.current = true;
      openDir(p.initialPath).finally(() => { opening.current = false; });
      p.onConsumeInitial?.();
    } else if (curPath && !project && !opening.current) {
      openDir(curPath).then((pr) => { if (pr?.goal_owned) { setProject(null); setCurPath(""); } });
    }
  }, [p.initialPath]); // eslint-disable-line react-hooks/exhaustive-deps

  // 全局快捷键：⌘O 打开文件夹，⌘J / ⌘` 开终端，⇧⌘F 开文件预览，⇧⌘B 开原型，⇧⌘M 开项目上下文
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey)) return;
      const k = e.key.toLowerCase();
      if (!e.shiftKey && k === "o") {
        e.preventDefault();
        pickNativeFolder();
      } else if (!e.shiftKey && k === "n") {
        e.preventDefault();
        setNewProj(true);
      } else if (!e.shiftKey && (k === "j" || e.key === "`")) {
        e.preventDefault();
        if (rightOpen && termOpen) setTermOpen(false);
        else { setRightOpen(true); setTermOpen(true); }
      } else if (e.shiftKey && k === "f") {
        e.preventDefault();
        openWorkbench("file", openRel || project?.primary_file || "");
      } else if (e.shiftKey && k === "b") {
        e.preventDefault();
        openWorkbench("proto");
      } else if (e.shiftKey && k === "m") {
        e.preventDefault();
        openWorkbench("context");
      } else if (!e.shiftKey && k === "v" && curPath && leftOpen) {
        const active = document.activeElement as HTMLElement | null;
        const inEditable = !!active && (
          active.tagName === "INPUT"
          || active.tagName === "TEXTAREA"
          || active.tagName === "SELECT"
          || active.isContentEditable
          || !!active.closest(".xterm")
        );
        if (!inEditable) {
          const stamp = Date.now();
          window.setTimeout(() => {
            if (pasteHandledRef.current >= stamp) return;
            pasteIntoTree(pasteDir);
          }, 50);
        }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pickNativeFolder, rightOpen, termOpen, wbTab, openWorkbench, openRel, project?.primary_file, curPath, leftOpen, pasteDir, pasteIntoTree]);

  useEffect(() => {
    setPasteDir("");
    setDropTarget(null);
    setTreeMenu(null);
    setRenaming(null);
    setCreatingDir(null);
    setTermSubDir("");
  }, [curPath]);

  const commitRename = useCallback(async () => {
    if (!renaming || !curPath) return;
    const { rel, val } = renaming;
    const next = val.trim();
    setRenaming(null);
    const oldName = rel.split("/").pop() || "";
    if (!next || next === oldName) return;
    setErr("");
    try {
      const r = await api<{ old_rel: string; rel: string }>("/api/projects/rename", {
        body: { path: curPath, rel, name: next },
      });
      if (openRel === r.old_rel) setOpenRel(r.rel);
      else if (openRel.startsWith(`${r.old_rel}/`)) setOpenRel(`${r.rel}${openRel.slice(r.old_rel.length)}`);
      await loadTree(curPath);
    } catch (e) {
      setErr(`重命名失败：${(e as Error).message}`);
    }
  }, [renaming, curPath, openRel, loadTree]);

  const commitCreateDir = useCallback(async () => {
    if (!creatingDir || !curPath) return;
    const { parent, val } = creatingDir;
    const next = val.trim();
    setCreatingDir(null);
    if (!next) return;
    setErr("");
    try {
      await api("/api/projects/mkdir", { body: { path: curPath, parent, name: next } });
      await refreshAfterImport(curPath, parent);
    } catch (e) {
      setErr(`新建文件夹失败：${(e as Error).message}`);
    }
  }, [creatingDir, curPath, refreshAfterImport]);

  const trashTreeNode = useCallback(async (node: TreeNode) => {
    if (!curPath) return;
    setErr("");
    try {
      await api("/api/projects/delete", { body: { path: curPath, rel: node.rel } });
      if (openRel === node.rel || openRel.startsWith(`${node.rel}/`)) setOpenRel("");
      await loadTree(curPath);
    } catch (e) {
      setErr(`移到废纸篓失败：${(e as Error).message}`);
    }
  }, [curPath, openRel, loadTree]);

  const openTerminalIn = useCallback((sub = "") => {
    setTermSubDir(sub);
    setRightOpen(true);
    setTermOpen(true);
  }, []);

  const compactResident = useCallback(async () => {
    if (!curPath || compacting) return;
    setErr("");
    setCompacting(true);
    try {
      const r = await api<{ ok?: boolean; reason?: string }>("/api/projects/compact", {
        body: { path: curPath, worker_id: project?.resident_worker || "" },
      });
      if (r && r.ok === false && r.reason) setErr(r.reason);
      await loadState(curPath);
    } catch (e) {
      setErr(`压缩失败：${(e as Error).message}`);
    } finally {
      setCompacting(false);
    }
  }, [curPath, compacting, project?.resident_worker, loadState]);

  // SSE 实时刷新文件树、对话状态与演进条数
  useEffect(() => {
    if (!curPath || p.fsTick === 0) return;
    const t = window.setTimeout(() => { loadState(curPath).catch(() => {}); }, 160);
    return () => window.clearTimeout(t);
  }, [p.fsTick, curPath, loadState]);
  // 文件真变了才重扫文件树、刷项目信息（以前任务每推一次进度都扫一遍）
  useEffect(() => {
    if (!curPath || p.fileTick === 0) return;
    const t = window.setTimeout(() => {
      loadTree(curPath).catch(() => {});
      api<{ project: ProjectInfo }>("/api/projects/open", { body: { path: curPath, refresh: true } })
        .then((r) => setProject(r.project))
        .catch(() => {});
    }, 300);
    return () => window.clearTimeout(t);
  }, [p.fileTick, curPath, loadTree]);

  const liveCount = projState.jobs.filter((j) => isLive(j)).length;
  // 代码工程：拉一次全部没提交的改动，左栏文件树给改过的文件标 M
  const isCode = project?.kind === "code";
  useEffect(() => {
    if (!curPath || !isCode) {
      setDirty([]);
      return;
    }
    const t = window.setTimeout(() => {
      api<{ files: CodeChange[] }>(`/api/projects/changes?path=${encodeURIComponent(curPath)}`)
        .then((r) => setDirty(r.files))
        .catch(() => setDirty([]));
    }, 600);
    return () => window.clearTimeout(t);
  }, [curPath, isCode, p.fileTick]);

  useEffect(() => {
    const el = chatBox.current;
    if (el && stickRef.current) el.scrollTop = el.scrollHeight;
  }, [projState.messages.length, pending, liveCount, p.fsTick]);

  function startDrag(kind: "left" | "right", startEvent: React.MouseEvent) {
    startEvent.preventDefault();
    const sx = startEvent.clientX;
    const base = kind === "left" ? leftW : rightW;
    const onMove = (e: MouseEvent) => {
      if (kind === "left") {
        const w = Math.max(180, Math.min(380, base + (e.clientX - sx)));
        setLeftW(w);
        localStorage.setItem("yip.studio.leftW", String(w));
      } else {
        const w = Math.max(300, Math.min(760, base - (e.clientX - sx)));
        setRightW(w);
        localStorage.setItem("yip.studio.rightW", String(w));
      }
    };
    const onUp = () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      document.body.style.cursor = "";
    };
    document.body.style.cursor = "col-resize";
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  }

  async function send(text: string, attachments: number[] = []): Promise<boolean> {
    if (!curPath) return false;
    setBanner(null);
    setSending(true);
    setErr("");
    setPending(text || "（附件）");
    try {
      const who = project?.resident_worker;
      const res = await api<{ kind?: string }>("/api/say", {
        body: { text, attachments, project_path: curPath, ...(who && who !== "yip" ? { resident: who } : {}) },
      });
      await loadState(curPath);
      if (res?.kind === "init") {
        setCtxBump((n) => n + 1);
        const r = await api<{ project: ProjectInfo }>("/api/projects/open", { body: { path: curPath } });
        setProject(r.project);
        openWorkbench("context");
      }
      return true;
    } catch (e) {
      setErr(`发送失败：${(e as Error).message}`);
      return false;
    } finally {
      setPending(null);
      setSending(false);
    }
  }

  async function applySetup(kind: string, squad: string[], ruleNote: string, traceMode: "detailed" | "compact") {
    if (!curPath) return;
    setErr("");
    try {
      const updated = await api<ProjectInfo>("/api/projects/configure", {
        body: { path: curPath, kind, squad, rule_note: ruleNote, trace_mode: traceMode },
      });
      setProject(updated);
      setShowSetup(false);
      setOpenRel(updated.primary_file || openRel || "");
      setWbTab(defaultTab(updated));
      setCtxBump((n) => n + 1);
      p.onChanged();
    } catch (e) {
      setErr(`保存项目设置失败：${(e as Error).message}`);
    }
  }

  const refSnippet = (snippet: string) => composer.current?.append(snippet);

  async function onCreated(path: string, text: string, go: boolean) {
    setNewProj(false);
    const proj = await openDir(path);
    setBanner(null);
    if (go) {
      setPending(text);
      try {  // 和平时在这个项目里说话一样：选了驻场队员就交给他
        const who = proj?.resident_worker;
        await api("/api/say", { body: { text, attachments: [], project_path: path, ...(who && who !== "yip" ? { resident: who } : {}) } });
        await loadState(path);
      } catch (e) {
        setErr((e as Error).message);
      }
      setPending(null);
    } else if (text) {
      window.setTimeout(() => composer.current?.fill(text), 50);
    }
  }
  const newSheet = newProj && (
    <NewProject profiles={profiles} workers={p.workers} onClose={() => setNewProj(false)} onCreated={onCreated} />
  );

  async function pickResidentModel(m: string) {
    if (!project) return;
    setProject({ ...project, resident_model: m });
    try {
      await api("/api/projects/resident", { method: "PUT", body: { path: project.path, model: m } });
    } catch (e) {
      setErr(`没换成：${(e as Error).message}`);
    }
  }

  async function pickResident(wid: string) {
    if (!project) return;
    setProject({ ...project, resident_worker: wid, ...(wid !== project.resident_worker ? { resident_model: "" } : {}) });
    try {
      await api("/api/projects/resident", { method: "PUT", body: { path: project.path, worker_id: wid } });
    } catch (e) {
      setErr(`没换成：${(e as Error).message}`);
    }
  }

  // 没打开项目：项目列表页（v15，和目标看板同一个版式）
  if (!project) {
    const lastPath = localStorage.getItem("yip.studio.last") || "";
    const cont = p.recentProjects.find((x) => x.path === lastPath) || null;
    const working = p.recentProjects.filter((x) => x.live && x !== cont);
    const recent = p.recentProjects.filter((x) => !x.live && x !== cont);
    const tile = (pr: ProjectSummary) => (
      <Tile key={pr.path} icon={<KindIcon kind={pr.kind} />} title={pr.name}
        tag={pr.live ? { text: "在干活", tone: "live" } : pr.has_goal ? { text: "目标" } : null}
        line={pr.last ? `${pr.last.who ? `${pr.last.who} · ` : ""}${pr.last.title}` : "—"}
        footL={pr.label} footR={dayLabel(pr.last?.at || pr.last_opened_at)}
        onClick={() => openDir(pr.path)} />
    );
    return (
      <section className="page projects-page">
        <div className="ph" data-tauri-drag-region>
          <h1>项目</h1>
          <span className="sp" data-tauri-drag-region />
          <button className="btn" onClick={pickNativeFolder}>打开文件夹… ⌘O</button>
          <button className="btn p" onClick={() => setNewProj(true)}><Icon name="plus" size={13} />新建项目</button>
        </div>
        <div className="pb">
          {p.recentProjects.length === 0 ? (
            <div className="gempty">
              <span className="gempty-ic"><Icon name="folder" size={18} /></span>
              <div className="gempty-tx">
                <b>还没有项目</b>
                <div className="gempty-pts">
                  <span><Icon name="chat" size={12} />说一句要做什么</span>
                  <span><Icon name="team" size={12} />队员在里面干活</span>
                  <span><Icon name="folder" size={12} />就是电脑上的一个文件夹</span>
                </div>
              </div>
              <div className="gempty-acts">
                <button className="btn p" onClick={() => setNewProj(true)}>新建项目 ⌘N</button>
                <button className="btn" onClick={pickNativeFolder}>打开文件夹…</button>
              </div>
            </div>
          ) : (
            <>
              {cont && (
                <ContinueCard icon={<KindIcon kind={cont.kind} size="lg" />} title={cont.name}
                  sub={cont.last ? `${cont.last.who ? `${cont.last.who} · ` : ""}${cont.last.title}${cont.live ? "，在做" : ""}` : cont.label}
                  onClick={() => openDir(cont.path)} />
              )}
              {working.length > 0 && (
                <div className="ggrp"><div className="ggrp-t">在干活 {working.length}</div><div className="tiles">{working.map(tile)}</div></div>
              )}
              <div className="ggrp">
                <div className="ggrp-t">最近</div>
                <div className="tiles">{recent.map(tile)}<TileNew label="新建项目" onClick={() => setNewProj(true)} /></div>
              </div>
            </>
          )}
          {err && <div className="note bad">{err}</div>}
        </div>
        {newSheet}
      </section>
    );
  }

  const live = projState.jobs.filter((j) => isLive(j));
  const lastMsg = projState.messages[projState.messages.length - 1];
  const chatThinking = !!lastMsg && lastMsg.role === "user" && lastMsg.task_id === null;
  const cols = [
    leftOpen ? `${leftW}px 4px` : "",
    "minmax(380px, 1fr)",
    rightOpen ? `4px ${rightW}px` : "",
  ].filter(Boolean).join(" ");

  const msgCtx: Ctx = {
    state: projState,
    workers: p.workers,
    fileRef: (ref) => {
      let r = ref.startsWith(project.path + "/") ? ref.slice(project.path.length + 1) : ref.replace(/^\.\//, "");
      if (r.startsWith("/") || r.startsWith("~")) return null;
      r = r.replace(/\/$/, "");
      const rel = fileIndex.byRel.has(r) ? r : (fileIndex.byName.get(r.split("/").pop() || "") || "");
      if (!rel) return null;
      return () => { setShowSetup(false); openWorkbench("file", rel); };
    },
    onOpenFile: (a: Artifact) => {
      if (a.path.startsWith(project.path + "/")) {
        setShowSetup(false);
        openWorkbench("file", a.path.slice(project.path.length + 1));
      } else {
        api(`/api/artifacts/${a.id}/reveal`, { body: { open: true } }).catch(() => {});
      }
    },
    onError: setErr,
    onChanged: () => { loadState(project.path).catch(() => {}); },
    onMemory: p.onMemory,
    onAutomations: p.onAutomations,
    onSay: (t: string) => { if (!sending) send(t, []); },  // 上一句还在路上就不再发，免得连点发出好几遍
    onOpenChange: isCode ? openChanges : undefined,
  };
  const jobMap = new Map(projState.jobs.map((j) => [j.id, j]));
  // 驻场对话：还没结束的那几段，各是哪个队员、聊了几轮；选中的队员在干活时发送键变停下
  const isResident = (j?: Job) => j?.kind === "resident";
  const talking: Record<string, number> = {};
  const openSessions = projState.jobs.filter((j) => isResident(j) && !(j as Job & { ended?: number }).ended);
  for (const j of openSessions) {
    if (j.worker_id && talking[j.worker_id] === undefined)
      talking[j.worker_id] = projState.messages.filter((m) => m.task_id === j.id && m.meta?.kind === "turn").length;
  }
  const pickJob = openSessions.find((j) => j.worker_id === project.resident_worker);
  // 执行过程接在这件事的第一条 Yip 消息（派活那句）后面，一条线顺下来；接力那句由过程里的交接行代替
  const anchorMsgForJob = new Map<string, number>();
  for (const m of projState.messages) {
    if (!m.task_id || m.role !== "assistant" || m.meta?.final || anchorMsgForJob.has(m.task_id)) continue;
    if (isResident(jobMap.get(m.task_id))) continue;
    anchorMsgForJob.set(m.task_id, m.id);
  }
  const renderedTraceJobs = new Set<string>();
  const receipts = (jb: Job) => {
    if (!isLive(jb)) return null;
    const decs = projState.decisions.filter((d) => d.task_id === jb.id).slice(-2);
    const said = (id: number) => [...projState.messages].reverse().find((x) => x.meta?.act === id)?.content;
    return decs.map((d, i) => (
      <Receipt key={d.id} dec={d} job={jb} said={said(d.id) || undefined} stale={i < decs.length - 1} ctx={msgCtx} />
    ));
  };
  const flow = (jb: Job) => (
    <div key={`tr-${jb.id}`} className="rjob">
      <FlowTrace job={jb} fsTick={p.fsTick} ctx={msgCtx} projectPath={project.path} />
      {receipts(jb)}
    </div>
  );

  const lastYou = Math.max(0, ...projState.messages.filter((m) => m.role === "user").map((m) => m.id));
  const rows: JSX.Element[] = [];
  let lastTs = 0;
  const msgs = projState.messages;
  for (let i = 0; i < msgs.length; i++) {
    const m = msgs[i];
    if (m.role === "decision" || m.meta?.kind === "relay") continue;
    if (m.created_at - lastTs > 30 * 60 * 1000) rows.push(<div className="day" key={`d${m.id}`}>{dayLabel(m.created_at)}</div>);
    lastTs = m.created_at;
    rows.push(<MessageRow key={m.id} m={m} ctx={msgCtx} stale={m.id < lastYou} />);
    const rj = m.task_id ? jobMap.get(m.task_id) : undefined;
    if (rj && isResident(rj) && m.role === "user" && !m.meta?.queued) {
      // 驻场：每句话后面接这一轮的过程，到队员回话为止
      const reply = msgs.slice(i + 1).find((x) => x.task_id === rj.id && x.meta?.kind === "turn");
      const kid = rj.children[0];
      if (kid) rows.push(
        <div key={`turn-${m.id}`} className="fl rturn">
          <KidFlow kid={kid} fsTick={p.fsTick} ctx={msgCtx} projectPath={project.path} jobId={rj.id}
            since={m.created_at} until={reply?.created_at} defaultOpen={false} />
        </div>
      );
      continue;
    }
    if (m.task_id && anchorMsgForJob.get(m.task_id) === m.id) {
      const jb = jobMap.get(m.task_id);
      if (jb && !renderedTraceJobs.has(jb.id)) {
        renderedTraceJobs.add(jb.id);
        rows.push(flow(jb));
      }
    }
  }
  const tailLiveJobs = live.filter((j) => !renderedTraceJobs.has(j.id) && !isResident(j));

  const others = p.recentProjects.filter((x) => x.path !== project.path).slice(0, 7);
  const marks = new Set(dirty.map((c) => c.path));
  const goal = goals.find((g) => g.project_path === project.path && g.status !== "done") || null;
  const otherGoals = goals.filter((g) => g !== goal && g.status !== "done" && g.status !== "draft" && g.project_path);
  const goalSide = !!project.goal_owned; // Yip 为目标建的文件夹：左上角回「全部目标」，下拉只列目标
  const goalAct = async (status: Goal["status"] | "delete" | "review") => {
    if (status === "delete" && !sureDel) { setSureDel(true); return; } // 删除点两次：第一次说清后果
    setGoalMenu(false);
    setSureDel(false);
    if (!goal) return;
    try {
      if (status === "review") await api(`/api/goals/${goal.id}/review`, { body: {} });
      else if (status === "delete") {
        const r = await api<{ trashed: string }>(`/api/goals/${goal.id}`, { method: "DELETE" });
        if (r.trashed) {  // 目录已经移到废纸篓：回目标看板
          localStorage.removeItem("yip.studio.last");
          p.onChanged();
          p.onAutomations();
          return;
        }
      }
      else await api(`/api/goals/${goal.id}`, { method: "PUT", body: { status } });
      loadGoals();
      loadState(project.path).catch(() => {});
    } catch (e) {
      setErr((e as Error).message);
    }
  };
  // 右栏只留两个主页签：这类项目最常看的那个 + 文件；终端、上下文是右边的图标
  const mainTab: [WbTab, string] | null = goal && goal.status !== "draft" ? ["log", "记录"]
    : isCode ? ["changes", "改动"] : project.kind === "solution" ? ["proto", "原型"] : null;
  const tabs: [WbTab, string][] = [...(mainTab ? [mainTab] : []), ["file", "文件"]];
  const toggleContext = () => {
    if (wbTab === "context") setWbTab(prevTab === "context" ? "file" : prevTab);
    else { setPrevTab(wbTab); setWbTab("context"); }
    setRightOpen(true);
  };

  return (
    <div className="studio" style={{ gridTemplateColumns: cols }}>
      {newSheet}
      {/* 1. 左栏：顶上是当前项目（点一下切换），下面只放当前项目的文件树 */}
      {leftOpen && (
        <aside className="st-left">
          <button className="st-back" onClick={() => (goalSide ? p.onAutomations() : window.dispatchEvent(new CustomEvent("yip:studio-home")))}>
            <Icon name="back" size={12} />{goalSide ? "全部目标" : "全部项目"}
          </button>
          <div className="st-head st-switch" data-tauri-drag-region>
            <button className={`st-cur ${switcher ? "on" : ""}`} onClick={() => setSwitcher((v) => !v)} title={project.path}>
              {goal ? <img className="st-cur-ic img" src={kindImg("goal")} alt="" />
                : <img className="st-cur-ic img" src={kindImg(project.kind)} alt="" />}
              <span className="st-cur-nm">
                <b>{goal ? goal.title : project.name}</b>
                <small className="mono">{home(project.path).split("/").slice(0, -1).join("/") || "~"}</small>
              </span>
              <Icon name="chev" size={13} />
            </button>
            {switcher && (
              <>
                <div className="st-switch-mask" onClick={() => setSwitcher(false)} />
                <div className="st-switch-menu">
                  {goalSide ? (
                    <>
                      {otherGoals.map((g) => (
                        <button key={g.id} onClick={() => openDir(g.project_path)} title={g.project_path}>
                          <Icon name="target" size={14} /><span className="nm">{g.title}</span>
                        </button>
                      ))}
                      {otherGoals.length > 0 && <hr />}
                      <button onClick={() => { setSwitcher(false); p.onAutomations(); }}>
                        <Icon name="plus" size={14} /><span className="nm">新建目标…</span>
                      </button>
                    </>
                  ) : (
                    <>
                      {others.map((pr) => (
                        <button key={pr.path} onClick={() => openDir(pr.path)} title={pr.path}>
                          <img className="st-cur-ic sm img" src={kindImg(pr.kind)} alt="" />
                          <span className="nm">{pr.name}</span>
                          <small>{pr.last_opened_at ? dayLabel(pr.last_opened_at) : ""}</small>
                        </button>
                      ))}
                      {others.length > 0 && <hr />}
                      <button onClick={() => { setSwitcher(false); setNewProj(true); }}>
                        <Icon name="plus" size={14} /><span className="nm">新建项目…</span><kbd>⌘N</kbd>
                      </button>
                      <button onClick={() => { setSwitcher(false); pickNativeFolder(); }}>
                        <Icon name="folder" size={14} /><span className="nm">打开文件夹…</span><kbd>⌘O</kbd>
                      </button>
                    </>
                  )}
                  <hr />
                  <button onClick={() => { setSwitcher(false); setShowSetup(true); }}>
                    <Icon name="gear" size={14} />
                    <span className="nm">项目设置</span>
                  </button>
                  <button onClick={() => { setSwitcher(false); api("/api/projects/reveal", { body: { path: project.path } }).catch(() => {}); }}>
                    <Icon name="external" size={14} />
                    <span className="nm">在访达中显示</span>
                  </button>
                </div>
              </>
            )}
          </div>

          {goal && (
            <div className="gside">
              <div className="gend">{[goal.target, goal.status === "draft" ? "" : `第 ${goal.days} 天`, goal.when, goal.status === "paused" ? "已暂停" : ""].filter(Boolean).join(" · ")}</div>
              <button className={`gacc ${leftMode === "path" ? "on" : ""}`} onClick={() => setLeftMode("path")}>
                <span>{goal.kind === "maintain" ? "节奏" : "路径"}</span><Icon name={leftMode === "path" ? "chev" : "right"} size={12} />
              </button>
              {leftMode === "path" && <div className="gside-body"><GoalPath goal={goal} onChanged={() => { loadGoals(); loadState(project.path).catch(() => {}); }} /></div>}
              <button className={`gacc ${leftMode === "files" ? "on" : ""}`} onClick={() => setLeftMode("files")}>
                <span>文件</span><Icon name={leftMode === "files" ? "chev" : "right"} size={12} />
              </button>
            </div>
          )}
          {(!goal || leftMode === "files") && (
            <div
              ref={treeRef}
              tabIndex={-1}
              className={`st-tree ${dropTarget === "" ? "drop-root" : ""}`}
              onMouseDown={(e) => {
                if (e.target === e.currentTarget) {
                  setPasteDir("");
                  treeRef.current?.focus();
                }
              }}
              onDragOver={(e) => {
                if (!e.dataTransfer.types.includes("Files")) return;
                e.preventDefault();
                e.dataTransfer.dropEffect = "copy";
                setDropTarget("");
              }}
              onDragLeave={(e) => {
                const next = e.relatedTarget as Node | null;
                if (!next || !treeRef.current?.contains(next)) setDropTarget(null);
              }}
              onDrop={(e) => {
                if (!e.dataTransfer.types.includes("Files")) return;
                e.preventDefault();
                e.stopPropagation();
                dropFilesInto("", e.dataTransfer);
              }}
              onPaste={(e) => {
                e.preventDefault();
                pasteHandledRef.current = Date.now();
                pasteIntoTree(pasteDir, e.clipboardData);
              }}
              onContextMenu={(e) => {
                e.preventDefault();
                setPasteDir("");
                setTreeMenu({ x: e.clientX, y: e.clientY, node: null });
              }}
            >
              <div className={`st-item st-ctx-item ${rightOpen && wbTab === "context" ? "on" : ""}`}>
                <button className="st-rowbtn" onClick={() => openWorkbench("context")}>
                  <Icon name="bookmark" size={13} />
                  <span className="nm">项目上下文</span>
                </button>
              </div>
              <div className="st-sep" />
              {importing && <div className="st-importing">正在放入文件…</div>}
              {creatingDir && creatingDir.parent === "" && (
                <div className="st-item st-inline-row" style={{ paddingLeft: 8 }}>
                  <Icon name="folder" size={13} />
                  <InlineNameInput
                    value={creatingDir.val}
                    placeholder="新文件夹名"
                    onChange={(v) => setCreatingDir((c) => (c ? { ...c, val: v } : null))}
                    onSubmit={commitCreateDir}
                    onCancel={() => setCreatingDir(null)}
                  />
                </div>
              )}
              {tree.length === 0 && !creatingDir ? (
                <div className="st-empty-tree">空文件夹</div>
              ) : (
                <TreeList
                  nodes={tree}
                  depth={0}
                  openRel={rightOpen && wbTab === "file" ? openRel : ""}
                  openDirs={openDirs}
                  subs={subs}
                  marks={marks}
                  dropTarget={dropTarget}
                  ctxRel={treeMenu?.node?.rel || ""}
                  renaming={renaming}
                  creatingDir={creatingDir}
                  onRenameChange={(v) => setRenaming((r) => (r ? { ...r, val: v } : null))}
                  onRenameCommit={commitRename}
                  onRenameCancel={() => setRenaming(null)}
                  onCreateChange={(v) => setCreatingDir((c) => (c ? { ...c, val: v } : null))}
                  onCreateCommit={commitCreateDir}
                  onCreateCancel={() => setCreatingDir(null)}
                  onDropTarget={setDropTarget}
                  onDropFiles={dropFilesInto}
                  onContextMenu={(e, node) => {
                    e.preventDefault();
                    e.stopPropagation();
                    setPasteDir(node.dir ? node.rel : parentDir(node.rel));
                    setTreeMenu({ x: e.clientX, y: e.clientY, node });
                  }}
                  onToggleDir={(rel, partial) => {
                    setPasteDir(rel);
                    if (partial && !openDirs[rel] && !subs[rel]) loadSub(curPath, rel);
                    setOpenDirs((d) => ({ ...d, [rel]: !d[rel] }));
                  }}
                  onSelect={(rel) => {
                    setPasteDir(parentDir(rel));
                    if (marks.has(rel)) openChanges("", rel);
                    else openWorkbench("file", rel);
                  }}
                  onRef={(rel) => refSnippet(`#${rel}`)}
                />
              )}
            </div>
          )}
        </aside>
      )}
      {leftOpen && <div className="st-resizer" onMouseDown={(e) => startDrag("left", e)} />}

      {/* 2. 中间：对话和执行过程 */}
      <section className="st-center">
        <div className="st-center-top" data-tauri-drag-region>
          {!leftOpen && (
            <button className="icon-btn" onClick={() => setLeftOpen(true)} title="展开项目栏">
              <Icon name="folder" size={15} />
            </button>
          )}
          <b className="st-title" onDoubleClick={() => setLeftOpen((v) => !v)}>{goal ? goal.title : project.name}</b>
          <span className="sp" data-tauri-drag-region />
          {goal && goal.status !== "draft" && (
            <>
              <button className="st-btn-lite" onClick={() => goalAct("review")}>现在复盘</button>
              <span className="gt-more">
                <button className="icon-btn" aria-label="目标操作" onClick={() => setGoalMenu((v) => !v)}><Icon name="more" size={15} /></button>
                {goalMenu && (
                  <>
                    <div className="st-switch-mask" onClick={() => { setGoalMenu(false); setSureDel(false); }} />
                    <div className="gmenu">
                      {goal.status === "active"
                        ? <button onClick={() => goalAct("paused")}>暂停</button>
                        : <button onClick={() => goalAct("active")}>继续</button>}
                      <button onClick={() => goalAct("done")}>标为完成</button>
                      <hr />
                      <button className="bad" onClick={() => goalAct("delete")}>
                        {sureDel ? (goal.owned ? "文件夹会移到废纸篓，再点一次" : "再点一次删除") : "删除目标"}
                      </button>
                    </div>
                  </>
                )}
              </span>
            </>
          )}
          <button className={`icon-btn ${rightOpen ? "on" : ""}`} onClick={() => setRightOpen((v) => !v)} title={rightOpen ? "收起右栏" : "展开右栏"}>
            <Icon name="rail" size={15} />
          </button>
        </div>

        {showSetup ? (
          <ProjectSetupCard
            project={project}
            profiles={profiles}
            workers={p.workers}
            onPickOther={pickNativeFolder}
            onSubmit={applySetup}
            onCancel={project.configured ? () => setShowSetup(false) : undefined}
          />
        ) : (
          <>
            <div
              className="st-stream"
              ref={chatBox}
              onScroll={(e) => {
                const el = e.currentTarget;
                stickRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 90;
              }}
            >
              <div className="st-stream-inner">
                {banner && (
                  <div className="st-banner">
                    <img className="st-cur-ic sm img" src={kindImg(project.kind)} alt="" />
                    按「{banner}」工作台配好了
                    <button className="lk" onClick={() => { setBanner(null); setShowSetup(true); }}>改</button>
                    <span className="sp" />
                    <button className="icon-btn" aria-label="收起" onClick={() => setBanner(null)}><Icon name="x" size={13} /></button>
                  </div>
                )}
                {rows.length > 0 || pending || live.length > 0 ? (
                  <div className="st-msgs">
                    {rows}
                    {pending && !echoed(projState.messages, pending) && <div className="you pend"><span>{pending}</span></div>}
                    {(pending || chatThinking) && live.length === 0 && (
                      <Say think>正在想<span className="dots"><i /><i /><i /></span></Say>
                    )}
                    {tailLiveJobs.map(flow)}
                  </div>
                ) : (
                  <div className="st-hero">
                    <div className="st-hero-card">
                      <div className="st-hero-top">
                        <div className="st-folder-badge"><Icon name="folder" size={19} /></div>
                        <div style={{ flex: 1, minWidth: 0 }}>
                          <div className="st-hero-nm">
                            <b>{project.name}</b>
                            <span className="note mono">{home(project.path)}</span>
                          </div>
                          <div className="note">{project.summary}</div>
                        </div>
                        <button className="st-btn-lite" onClick={() => setShowSetup(true)}>设置</button>
                      </div>
                      {project.suggestions.length > 0 && (
                        <div className="st-hero-pills">
                          {project.suggestions.map((s, i) => (
                            <div key={i} className="st-hero-pill">
                              <button className="st-hp-main" onClick={() => composer.current?.fill(s.prompt)} title={s.prompt}>
                                <b>{s.title}</b>
                                <small>{s.prompt}</small>
                              </button>
                              <button className="st-btn-lite accent" onClick={() => send(s.prompt, [])}>开工</button>
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  </div>
                )}
              </div>
            </div>

            <div className="st-composer-wrap">
              <Composer
                ref={composer}
                sending={sending}
                error={err}
                workspace={project.path}
                connectors={p.connectors}
                workers={p.workers}
                preferredWorkerIds={project.squad.length ? project.squad : project.recommended_squad}
                projectFiles={flatFiles}
                projectMode
                onSend={send}
                onFolderSettings={() => setShowSetup(true)}
                onFolderChanged={() => {}}
                onConnectors={p.onConnectors}
                tray={<Tray state={projState} workers={p.workers} onError={setErr} onChanged={() => { loadState(project.path).catch(() => {}); }} />}
                resident={{
                  value: project.resident_worker || "yip",
                  talking,
                  onChange: pickResident,
                  model: project.resident_model || "",
                  onModel: pickResidentModel,
                  ctx: projState.resident_ctx,
                  compacting,
                  onCompact: compactResident,
                }}
                running={!!pickJob && isLive(pickJob)}
                onStop={pickJob ? () => { api(`/api/tasks/${pickJob.id}/cancel`, { body: {} }).then(() => loadState(project.path)).catch(() => {}); } : undefined}
              />
            </div>
          </>
        )}
      </section>

      {rightOpen && <div className="st-resizer" onMouseDown={(e) => startDrag("right", e)} />}

      {/* 3. 右栏：改动 / 文件 / 终端 / 原型 / 上下文 */}
      {rightOpen && (
        <aside className="st-workbench">
          <div className="st-wb-top" data-tauri-drag-region>
            <div className="st-wb-tabs2">
              {tabs.map(([k, label]) => (
                <button key={k} className={wbTab === k ? "on" : ""}
                  onClick={() => (k === "changes" ? openChanges(changeTask, changeRel) : setWbTab(k))}>
                  {label}{k === "changes" && dirty.length > 0 && <i>{dirty.length}</i>}
                </button>
              ))}
            </div>
            <span className="sp" data-tauri-drag-region />
            <button className={`icon-btn ${termOpen ? "on" : ""}`} onClick={() => setTermOpen((v) => !v)} title="终端 ⌘J" aria-label="终端">
              <Icon name="terminal" size={15} />
            </button>
            <button className={`icon-btn ${wbTab === "context" ? "on" : ""}`} onClick={toggleContext} title="项目上下文 ⇧⌘M" aria-label="项目上下文">
              <Icon name="bookmark" size={15} />
            </button>
            <span className="st-wb-vsep" />
            <button className="icon-btn" onClick={() => setRightOpen(false)} title="收起右栏">
              <Icon name="x" size={14} />
            </button>
          </div>

          <div className="st-wb-body">
            {wbTab === "log" && goal ? (
              <GoalLog goal={goal} tick={projState.messages.length} />
            ) : wbTab === "changes" ? (
              <ChangesPane
                projectPath={project.path}
                taskId={changeTask}
                rel={changeRel}
                fsTick={p.fileTick}
                onScope={(t) => openChanges(t, "")}
                onPick={setChangeRel}
                onOpenFile={(rel) => openWorkbench("file", rel)}
                jobTitle={changeTask ? jobMap.get(changeTask)?.title || "这件事" : ""}
              />
            ) : wbTab === "proto" ? (
              <ProtoWorkbench
                project={project}
                fsTick={p.fileTick}
                onSelectFile={(rel) => openWorkbench("file", rel)}
                onRef={refSnippet}
                onError={setErr}
              />
            ) : wbTab === "context" ? (
              <div className="st-wb-file">
                <div className="st-wb-crumb">
                  <b className="mono">{project.context_rel}</b>
                  <span className="sp" />
                  <button className="st-btn-lite" onClick={() => setShowSetup(true)}>{project.label}</button>
                  <button className="st-btn-lite" disabled={initing} onClick={runInitContext}>{initing ? "正在提炼…" : "重新提炼"}</button>
                </div>
              <StageViewer
                key={`ctx-${ctxBump}`}
                project={project}
                rel={project.context_rel}
                flatFiles={flatFiles}
                fsTick={p.fileTick + ctxBump}
                onRef={refSnippet}
                onError={setErr}
              />
              </div>
            ) : !openRel ? (
              tree.length > 0 ? (
                <GeneralLedgerStage tree={tree} onSelect={(rel) => setOpenRel(rel)} onRef={refSnippet} />
              ) : (
                <div className="st-blank-stage"><span className="note">从左栏选一个文件</span></div>
              )
            ) : (
              <div className="st-wb-file">
                <div className="st-wb-crumb" title={openRel}>
                  <b className="mono">{openRel}</b>
                  <span className="sp" />
                  <button className="st-btn-lite" onClick={() => refSnippet(`#${openRel}`)}># 引用</button>
                  <button className="icon-btn" title="用系统应用打开" onClick={() => api("/api/projects/reveal", { body: { path: project.path, rel: openRel, open: true } })}>
                    <Icon name="external" size={14} />
                  </button>
                </div>
                <StageViewer
                  project={project}
                  rel={openRel}
                  flatFiles={flatFiles}
                  fsTick={p.fileTick}
                  sending={sending}
                  onRef={refSnippet}
                  onSendPrompt={(prompt) => send(prompt, [])}
                  onError={setErr}
                />
              </div>
            )}
          </div>
          {termOpen && (
            <div className="st-wb-term">
              <Suspense fallback={<div className="st-pad note">正在打开终端…</div>}>
                <StudioTerminal
                  projectPath={project.path}
                  subDir={termSubDir}
                  onRefOutput={(snippet) => composer.current?.append(snippet)}
                  onClose={() => setTermOpen(false)}
                />
              </Suspense>
            </div>
          )}
        </aside>
      )}
      {treeMenu && (
        <TreeContextMenu
          menu={treeMenu}
          projectPath={project.path}
          onClose={() => setTreeMenu(null)}
          onOpen={(rel) => openWorkbench("file", rel)}
          onRef={(rel) => refSnippet(`#${rel}`)}
          onNewFolder={(parent) => {
            if (parent) {
              setOpenDirs((d) => ({ ...d, [parent]: true }));
              if (!subs[parent]) loadSub(curPath, parent);
            }
            setCreatingDir({ parent, val: "" });
          }}
          onPaste={(dir) => pasteIntoTree(dir)}
          onReveal={(rel, open) => {
            api("/api/projects/reveal", { body: { path: project.path, rel, open } }).catch((e) => setErr((e as Error).message));
          }}
          onTerminal={openTerminalIn}
          onRename={(node) => setRenaming({ rel: node.rel, val: node.name })}
          onDelete={trashTreeNode}
          onError={setErr}
        />
      )}
    </div>
  );
}

function defaultTab(pr: ProjectInfo): WbTab {
  if (pr.goal && pr.goal.status !== "draft") return "log";
  if (pr.kind === "code") return "changes";
  if (pr.kind === "solution" && pr.solution?.proto_rel) return "proto";
  return "file";
}

/** 首次打开新目录 / 点齿轮重调的 4×2 八宫格「开工设定卡」 */
function ProjectSetupCard({ project, profiles, workers, onPickOther, onSubmit, onCancel }: {
  project: ProjectInfo;
  profiles: ProfileCatalogItem[];
  workers: Worker[];
  onPickOther: () => void;
  onSubmit: (kind: string, squad: string[], ruleNote: string, traceMode: "detailed" | "compact") => void;
  onCancel?: () => void;
}) {
  const [kind, setKind] = useState(project.kind);
  const [squad, setSquad] = useState<string[]>(project.squad);
  const [allShown, setAllShown] = useState(false);
  const [rule, setRule] = useState(project.rule_note || "");

  useEffect(() => {
    setKind(project.kind);
    setSquad(project.squad);
    setRule(project.rule_note || "");
  }, [project.path]); // eslint-disable-line react-hooks/exhaustive-deps

  function selectKind(nextKind: string) {
    setKind(nextKind);
    const prof = profiles.find((x) => x.kind === nextKind);
    if (prof) setSquad(prof.recommended_squad);
  }

  function toggleWorker(id: string) {
    setSquad((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  const curProf = profiles.find((x) => x.kind === kind) || profiles[0];
  const activeWorkers = workers.filter((w) => w.enabled);
  const orderedWorkers = [
    ...activeWorkers.filter((w) => squad.includes(w.id) || curProf?.recommended_squad.includes(w.id)),
    ...activeWorkers.filter((w) => !squad.includes(w.id) && !curProf?.recommended_squad.includes(w.id)),
  ];

  return (
    <div className="st-setup-bg">
      <div className="st-setup-card">
        <div className="st-setup-head">
          <div className="st-folder-badge"><Icon name="folder" size={20} /></div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <h1>{project.name}</h1>
            <div className="note">{home(project.path)} · {project.summary}</div>
          </div>
          <button className="st-btn-lite" onClick={onPickOther}>换个文件夹… ⌘O</button>
        </div>

        <div className="st-setup-sec">
          <div className="st-setup-lbl">
            <span>工作台</span>
            <small>已按文件特征自动识别，8 种工作面随时可换</small>
          </div>
          <div className="st-mode-grid">
            {profiles.map((prof) => {
              const on = prof.kind === kind;
              const isAuto = prof.kind === (project.auto_kind || project.kind);
              return (
                <button key={prof.kind} className={`st-mode-opt ${on ? "on" : ""}`} onClick={() => selectKind(prof.kind)}>
                  <div className="st-m-top">
                    <b>{prof.label}</b>
                    {isAuto && <span className="st-auto-tag">识别</span>}
                  </div>
                  <small>{prof.desc}</small>
                </button>
              );
            })}
          </div>
        </div>

        <div className="st-setup-sec">
          <div className="st-setup-lbl">
            <span>本项目驻场小队</span>
            <small className="muted">随类型自动配好，点一下可增减</small>
          </div>
          <div className="st-sq-picker">
            {(allShown ? orderedWorkers : orderedWorkers.slice(0, 12)).map((w) => {
              const on = squad.includes(w.id);
              return (
                <button key={w.id} className={`st-sq-chip ${on ? "on" : ""}`} onClick={() => toggleWorker(w.id)} title={w.introduction}>
                  <img src={avatarOf(w.id, workers)} alt="" />
                  <span>{w.name}</span>
                  <i>{on ? "✓" : "+"}</i>
                </button>
              );
            })}
            {!allShown && orderedWorkers.length > 12 && (
              <button className="st-sq-chip st-sq-more" onClick={() => setAllShown(true)}>
                还有 {orderedWorkers.length - 12} 位
              </button>
            )}
          </div>
        </div>

        <div className="st-setup-sec">
          <div className="st-setup-lbl">
            <span>补充约定（选填）</span>
            <small className="muted">项目架构与常用命令会自动抽取进 .yip/CONTEXT.md，并随执行持续演进</small>
          </div>
          <textarea
            className="st-rule-input"
            rows={2}
            value={rule}
            onChange={(e) => setRule(e.target.value)}
            placeholder={curProf?.placeholder || "写一句这个项目的特殊约束或偏好…"}
          />
        </div>

        <div className="st-setup-foot">
          <span className="note">进入后随时可在输入框运行 /init 重新扫描提炼上下文</span>
          <div style={{ display: "flex", gap: 8 }}>
            {onCancel && <button className="btn" onClick={onCancel}>返回</button>}
            <button className="btn p" onClick={() => onSubmit(kind, squad, rule, "detailed")}>进入工作台</button>
          </div>
        </div>
      </div>
    </div>
  );
}

/** 文件树行内输入框（重命名 / 新建文件夹） */
function InlineNameInput({ value, placeholder, selectBase, onChange, onSubmit, onCancel }: {
  value: string; placeholder?: string; selectBase?: boolean;
  onChange: (v: string) => void; onSubmit: () => void; onCancel: () => void;
}) {
  const ref = useRef<HTMLInputElement>(null);
  const doneRef = useRef(false);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.focus();
    if (selectBase) {
      const dot = value.lastIndexOf(".");
      el.setSelectionRange(0, dot > 0 ? dot : value.length);
    } else {
      el.select();
    }
  }, []); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <input
      ref={ref}
      className="st-inline-input"
      value={value}
      placeholder={placeholder}
      onClick={(e) => e.stopPropagation()}
      onChange={(e) => onChange(e.target.value)}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === "Enter") {
          e.preventDefault();
          doneRef.current = true;
          onSubmit();
        } else if (e.key === "Escape") {
          e.preventDefault();
          doneRef.current = true;
          onCancel();
        }
      }}
      onBlur={() => {
        if (!doneRef.current) onCancel();
      }}
    />
  );
}

/** 文件树右键上下文菜单（复用对话右键菜单 .msg-ctx 视觉，仅保留高频必要项） */
function TreeContextMenu({
  menu, projectPath, onClose, onOpen, onRef, onNewFolder, onPaste, onReveal, onTerminal, onRename, onDelete, onError,
}: {
  menu: { x: number; y: number; node: TreeNode | null };
  projectPath: string;
  onClose: () => void;
  onOpen: (rel: string) => void;
  onRef: (rel: string) => void;
  onNewFolder: (parent: string) => void;
  onPaste: (dir: string) => void;
  onReveal: (rel: string, open?: boolean) => void;
  onTerminal: (sub: string) => void;
  onRename: (node: TreeNode) => void;
  onDelete: (node: TreeNode) => void;
  onError: (m: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onClose, true);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onClose, true);
    };
  }, [onClose]);

  const node = menu.node;
  const isFile = !!node && !node.dir;
  const isDir = !!node && node.dir;
  const absPath = node ? `${projectPath.replace(/\/$/, "")}/${node.rel}` : projectPath;

  const vw = typeof window !== "undefined" ? window.innerWidth : 1200;
  const vh = typeof window !== "undefined" ? window.innerHeight : 800;
  const estH = node ? 340 : 160;
  const left = Math.max(8, Math.min(menu.x, vw - 196));
  const top = Math.max(8, Math.min(menu.y, vh - estH));

  async function copy(text: string) {
    onClose();
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      onError("复制路径失败");
    }
  }

  return (
    <div
      ref={ref}
      className="msg-ctx-menu"
      style={{ left, top }}
      role="menu"
      onContextMenu={(e) => e.preventDefault()}
    >
      {isFile && (
        <>
          <button type="button" role="menuitem" onClick={() => { onClose(); onOpen(node.rel); }}>
            <span>打开</span>
          </button>
          <button type="button" role="menuitem" onClick={() => { onClose(); onRef(node.rel); }}>
            <span>引用到对话</span>
          </button>
          <div className="msg-ctx-sep" />
          <button type="button" role="menuitem" onClick={() => { onClose(); onReveal(node.rel, false); }}>
            <span>在访达中显示</span>
          </button>
          <button type="button" role="menuitem" onClick={() => { onClose(); onReveal(node.rel, true); }}>
            <span>用默认应用打开</span>
          </button>
          <div className="msg-ctx-sep" />
          <button type="button" role="menuitem" onClick={() => void copy(node.rel)}>
            <span>复制相对路径</span>
          </button>
          <button type="button" role="menuitem" onClick={() => void copy(absPath)}>
            <span>复制绝对路径</span>
          </button>
          <div className="msg-ctx-sep" />
          <button type="button" role="menuitem" onClick={() => { onClose(); onRename(node); }}>
            <span>重命名…</span>
          </button>
          <button type="button" role="menuitem" className="danger" onClick={() => { onClose(); onDelete(node); }}>
            <span>移到废纸篓</span>
          </button>
        </>
      )}

      {isDir && (
        <>
          <button type="button" role="menuitem" onClick={() => { onClose(); onRef(node.rel); }}>
            <span>引用到对话</span>
          </button>
          <button type="button" role="menuitem" onClick={() => { onClose(); onNewFolder(node.rel); }}>
            <span>新建文件夹…</span>
          </button>
          <button type="button" role="menuitem" onClick={() => { onClose(); onPaste(node.rel); }}>
            <span>粘贴文件</span>
          </button>
          <div className="msg-ctx-sep" />
          <button type="button" role="menuitem" onClick={() => { onClose(); onReveal(node.rel, false); }}>
            <span>在访达中显示</span>
          </button>
          <button type="button" role="menuitem" onClick={() => { onClose(); onTerminal(node.rel); }}>
            <span>在终端中打开</span>
          </button>
          <div className="msg-ctx-sep" />
          <button type="button" role="menuitem" onClick={() => void copy(node.rel)}>
            <span>复制相对路径</span>
          </button>
          <button type="button" role="menuitem" onClick={() => void copy(absPath)}>
            <span>复制绝对路径</span>
          </button>
          <div className="msg-ctx-sep" />
          <button type="button" role="menuitem" onClick={() => { onClose(); onRename(node); }}>
            <span>重命名…</span>
          </button>
          <button type="button" role="menuitem" className="danger" onClick={() => { onClose(); onDelete(node); }}>
            <span>移到废纸篓</span>
          </button>
        </>
      )}

      {!node && (
        <>
          <button type="button" role="menuitem" onClick={() => { onClose(); onNewFolder(""); }}>
            <span>新建文件夹…</span>
          </button>
          <button type="button" role="menuitem" onClick={() => { onClose(); onPaste(""); }}>
            <span>粘贴文件</span>
          </button>
          <div className="msg-ctx-sep" />
          <button type="button" role="menuitem" onClick={() => { onClose(); onReveal("", false); }}>
            <span>在访达中显示</span>
          </button>
          <button type="button" role="menuitem" onClick={() => { onClose(); onTerminal(""); }}>
            <span>在终端中打开</span>
          </button>
        </>
      )}
    </div>
  );
}

/** 单色细线文件树 */
function TreeList({
  nodes, depth, openRel, openDirs, subs, marks, dropTarget, ctxRel, renaming, creatingDir,
  onRenameChange, onRenameCommit, onRenameCancel, onCreateChange, onCreateCommit, onCreateCancel,
  onDropTarget, onDropFiles, onContextMenu, onToggleDir, onSelect, onRef,
}: {
  nodes: TreeNode[]; depth: number; openRel: string; openDirs: Record<string, boolean>; subs: Record<string, TreeNode[]>;
  marks: Set<string>;
  dropTarget: string | null;
  ctxRel: string;
  renaming: { rel: string; val: string } | null;
  creatingDir: { parent: string; val: string } | null;
  onRenameChange: (v: string) => void;
  onRenameCommit: () => void;
  onRenameCancel: () => void;
  onCreateChange: (v: string) => void;
  onCreateCommit: () => void;
  onCreateCancel: () => void;
  onDropTarget: (rel: string | null) => void;
  onDropFiles: (targetDir: string, dt: DataTransfer) => void;
  onContextMenu: (e: React.MouseEvent, node: TreeNode) => void;
  onToggleDir: (rel: string, partial: boolean) => void; onSelect: (rel: string) => void; onRef: (rel: string) => void;
}) {
  return (
    <>
      {nodes.map((n) => {
        const isOpen = !!openDirs[n.rel];
        const kids = n.partial ? subs[n.rel] : n.children;
        const isDropOver = n.dir && dropTarget === n.rel;
        const isCtx = ctxRel === n.rel;
        const isRenaming = renaming?.rel === n.rel;
        return (
          <div key={n.rel}>
            <div
              className={`st-item ${!n.dir && openRel === n.rel ? "on" : ""} ${!n.dir && marks.has(n.rel) ? "mod" : ""} ${isDropOver ? "drop-over" : ""} ${isCtx ? "ctx-on" : ""}`}
              style={{ paddingLeft: 8 + depth * 13 }}
              onContextMenu={(e) => onContextMenu(e, n)}
              onDragOver={n.dir ? (e) => {
                if (!e.dataTransfer.types.includes("Files")) return;
                e.preventDefault();
                e.stopPropagation();
                e.dataTransfer.dropEffect = "copy";
                onDropTarget(n.rel);
              } : undefined}
              onDrop={n.dir ? (e) => {
                if (!e.dataTransfer.types.includes("Files")) return;
                e.preventDefault();
                e.stopPropagation();
                onDropFiles(n.rel, e.dataTransfer);
              } : undefined}
            >
              {isRenaming ? (
                <div className="st-rowbtn">
                  <FileLineIcon dir={n.dir} open={isOpen} kind={n.kind} />
                  <InlineNameInput
                    value={renaming.val}
                    selectBase={!n.dir}
                    onChange={onRenameChange}
                    onSubmit={onRenameCommit}
                    onCancel={onRenameCancel}
                  />
                </div>
              ) : (
                <>
                  <button className="st-rowbtn" onClick={() => (n.dir ? onToggleDir(n.rel, !!n.partial) : onSelect(n.rel))} title={n.rel}>
                    <FileLineIcon dir={n.dir} open={isOpen} kind={n.kind} />
                    <span className="nm">{n.name}</span>
                    {n.active_worker && <span className="st-busy" title={`${n.active_worker}正在修改`} />}
                    {!n.dir && marks.has(n.rel) && <span className="st-mod mono">M</span>}
                  </button>
                  <button className="st-refbtn" title="引用到输入框" onClick={() => onRef(n.rel)}>#</button>
                </>
              )}
            </div>
            {n.dir && isOpen && creatingDir && creatingDir.parent === n.rel && (
              <div className="st-item st-inline-row" style={{ paddingLeft: 8 + (depth + 1) * 13 }}>
                <Icon name="folder" size={13} />
                <InlineNameInput
                  value={creatingDir.val}
                  placeholder="新文件夹名"
                  onChange={onCreateChange}
                  onSubmit={onCreateCommit}
                  onCancel={onCreateCancel}
                />
              </div>
            )}
            {n.dir && isOpen && kids && kids.length > 0 && (
              <TreeList
                nodes={kids} depth={depth + 1} openRel={openRel} openDirs={openDirs} subs={subs} marks={marks}
                dropTarget={dropTarget} ctxRel={ctxRel} renaming={renaming} creatingDir={creatingDir}
                onRenameChange={onRenameChange} onRenameCommit={onRenameCommit} onRenameCancel={onRenameCancel}
                onCreateChange={onCreateChange} onCreateCommit={onCreateCommit} onCreateCancel={onCreateCancel}
                onDropTarget={onDropTarget} onDropFiles={onDropFiles} onContextMenu={onContextMenu}
                onToggleDir={onToggleDir} onSelect={onSelect} onRef={onRef}
              />
            )}
          </div>
        );
      })}
    </>
  );
}

/** 右侧辅栏「原型与浏览器预览」面板（支持 mock/index.html 或外部系统 URL + 一键截图入库 + 底部素材篮） */
function ProtoWorkbench({
  project, fsTick, onSelectFile, onRef, onError,
}: {
  project: ProjectInfo; fsTick: number;
  onSelectFile: (rel: string) => void; onRef: (s: string) => void; onError: (m: string) => void;
}) {
  const [protoTarget, setProtoTarget] = useState<string>(project.solution?.proto_rel || "");
  const [capturing, setCapturing] = useState(false);

  useEffect(() => {
    setProtoTarget(project.solution?.proto_rel || "");
  }, [project.path, project.solution?.proto_rel]);

  const isExternalUrl = /^https?:\/\//i.test(protoTarget.trim());
  const protoSrc = protoTarget.trim()
    ? (isExternalUrl
      ? protoTarget.trim()
      : rawUrl(`/api/projects/raw?path=${encodeURIComponent(project.path)}&rel=${encodeURIComponent(protoTarget.trim())}`))
    : "";

  async function captureShot() {
    if (!protoTarget.trim()) {
      onError("请先填入原型文件路径（如 mock/index.html）或系统网址");
      return;
    }
    setCapturing(true);
    try {
      const r = await api<{ rel: string; name: string }>("/api/projects/capture", {
        body: { path: project.path, target: protoTarget.trim() },
      });
      onRef(`#${r.rel}`);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setCapturing(false);
    }
  }

  const shots = project.solution?.shots || [];

  return (
    <div className="st-sol-wrap">
      <div className="st-proto-pane" style={{ flex: 1 }}>
        <div className="st-proto-bar">
          <input
            className="st-proto-url mono"
            value={protoTarget}
            onChange={(e) => setProtoTarget(e.target.value)}
            placeholder="输入 mock/index.html 或 http:// 系统地址…"
          />
          <button className="st-btn-lite accent" disabled={capturing} onClick={captureShot}>
            {capturing ? "正在截图…" : "截图入库"}
          </button>
        </div>
        {protoSrc ? (
          <iframe key={`${protoSrc}-${fsTick}`} className="fview" src={protoSrc} title="原型系统预览"
            sandbox="allow-scripts allow-same-origin allow-forms" />
        ) : (
          <div className="st-proto-empty">
            <span>还没有打开的页面或原型</span>
            <small>在中间对话流让小队在 mock/ 下生成可交互系统原型，或在上方地址栏填入本地/线上地址实时预览截图</small>
          </div>
        )}
      </div>

      <div className="st-shot-tray">
        <div className="st-shot-lbl">素材篮<br />{shots.length} 项</div>
        {shots.length === 0 ? (
          <div className="note">点「截图入库」或让队员截图录屏后，素材会排列在这里，点一下即可引用入文</div>
        ) : (
          shots.map((s) => (
            <button key={s.rel} className="st-shot-card" onClick={() => onRef(`#${s.rel}`)} onDoubleClick={() => onSelectFile(s.rel)} title="点一下引用到输入框，双击打开查看">
              <span className="st-shot-tag">{s.media === "video" ? "录屏" : "截图"}</span>
              <span className="st-shot-nm">{s.name}</span>
            </button>
          ))
        )}
      </div>
    </div>
  );
}

/** 文件台账列表视图 */
function GeneralLedgerStage({ tree, onSelect, onRef }: { tree: TreeNode[]; onSelect: (rel: string) => void; onRef: (s: string) => void }) {
  const rows: TreeNode[] = [];
  const collect = (ns: TreeNode[]) => {
    for (const n of ns) {
      if (n.dir) collect(n.children || []);
      else rows.push(n);
    }
  };
  collect(tree);
  return (
    <div className="st-ledger">
      <table className="st-table">
        <thead>
          <tr><th>文件路径</th><th>大小</th><th>操作</th></tr>
        </thead>
        <tbody>
          {rows.slice(0, 100).map((f) => (
            <tr key={f.rel}>
              <td><button className="lk" onClick={() => onSelect(f.rel)}>{f.rel}</button></td>
              <td>{size(f.size || 0)}</td>
              <td><button className="st-btn-lite" onClick={() => onRef(`#${f.rel}`)}># 引用</button></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 文件检视器：支持音视频 + 同步 SRT 字幕条、代码带行号与选区气泡、Markdown 所见即所得双写编辑与批注、Office 划词批注 */
function StageViewer({ project, rel, flatFiles, fsTick, sending = false, onRef, onSendPrompt, onError }: {
  project: ProjectInfo; rel: string; flatFiles: string[]; fsTick: number; sending?: boolean;
  onRef: (snippet: string) => void; onSendPrompt?: (prompt: string) => Promise<boolean>; onError: (m: string) => void;
}) {
  const projectPath = project.path;
  const lower = rel.toLowerCase();
  const isVideo = /\.(mp4|mov|mkv|webm|m4v)$/.test(lower);
  const isAudio = /\.(mp3|m4a|wav|flac|aac)$/.test(lower);
  const isImg = /\.(png|jpe?g|gif|webp|bmp|svg)$/.test(lower);
  const isPdf = lower.endsWith(".pdf");
  const isWeb = /\.(html|htm)$/.test(lower);
  const isOffice = /\.(docx|xlsx|xlsm|pptx)$/.test(lower);
  const isMd = /\.(md|markdown)$/.test(lower);
  const isPaperMode = isMd && (project.kind === "writing" || project.kind === "proposal" || project.kind === "solution");
  const supportsAnn = isMd || isOffice || lower.endsWith(".pdf");

  const [text, setText] = useState<string>("");
  const [mtime, setMtime] = useState<number | null>(null);
  const [fsize, setFsize] = useState(0);
  const [dirty, setDirty] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [mode, setMode] = useState<"view" | "edit">(isMd ? "view" : "edit");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loadErr, setLoadErr] = useState("");
  const [selRange, setSelRange] = useState<{ a: number; b: number } | null>(null);
  const [rate, setRate] = useState(1);
  const [curTime, setCurTime] = useState(0);
  const [cues, setCues] = useState<SrtCue[]>([]);
  const [anns, setAnns] = useState<DocAnnotation[]>([]);
  const [annOpen, setAnnOpen] = useState(false);
  const [focusAnn, setFocusAnn] = useState<string | null>(null);
  const [wordCount, setWordCount] = useState(0);
  const [docSel, setDocSel] = useState<AnnSel | null>(null);
  const [addingAnn, setAddingAnn] = useState<AnnSel | null>(null);
  const [editorMenu, setEditorMenu] = useState<EditorMenuState | null>(null);
  const [reviewing, setReviewing] = useState(false);  // 审阅模式：铺满主窗口

  const taRef = useRef<HTMLTextAreaElement>(null);
  const mediaRef = useRef<HTMLMediaElement>(null);

  const loadAnns = useCallback(() => {
    if (!supportsAnn || !rel) { setAnns([]); return; }
    api<{ items: DocAnnotation[] }>(`/api/projects/annotations?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`)
      .then((r) => setAnns(r.items || []))
      .catch(() => {});
  }, [projectPath, rel, supportsAnn]);

  useEffect(() => {
    setDocSel(null);
    setAddingAnn(null);
    setFocusAnn(null);
    setReviewing(false);
    loadAnns();
  }, [loadAnns]);

  // Word 里别人用 Word / WPS 写的批注：数一下还有几条没收进批注栏
  const loadWordCount = useCallback(() => {
    if (!lower.endsWith(".docx")) { setWordCount(0); return; }
    api<{ items: { word_id: string }[] }>(`/api/projects/office/comments?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`)
      .then((r) => {
        const have = new Set(anns.map((a) => a.word_id).filter(Boolean));
        setWordCount(r.items.filter((x) => !have.has(x.word_id)).length);
      })
      .catch(() => setWordCount(0));
  }, [projectPath, rel, lower, anns]);
  useEffect(() => { loadWordCount(); }, [loadWordCount, fsTick]);

  async function importWord() {
    try {
      const r = await api<{ count: number }>("/api/projects/office/comments/import", { body: { path: projectPath, rel } });
      loadAnns();
      if (!r.count) onError("Word 里的批注都已经在这了");
    } catch (e) {
      onError(`收批注失败：${(e as Error).message}`);
    }
  }

  async function exportWord() {
    try {
      const r = await api<{ count: number; failed: { comment: string; error: string }[] }>(
        "/api/projects/office/comments/export", { body: { path: projectPath, rel } },
      );
      loadAnns();
      if (r.failed.length) onError(`写进 Word ${r.count} 条，${r.failed.length} 条对不上原文：${r.failed[0].error}`);
    } catch (e) {
      onError(`写进 Word 失败：${(e as Error).message}`);
    }
  }

  useEffect(() => {
    setMode(isMd ? "view" : "edit");
    setSelRange(null);
    setConflict(false);
    setLoadErr("");
  }, [rel, isMd]);

  useEffect(() => {
    setCues([]);
    if (!isVideo && !isAudio) return;
    const stem = rel.replace(/\.[^.]+$/, "").toLowerCase();
    const srtRel = flatFiles.find((f) => f.toLowerCase() === `${stem}.srt`);
    if (!srtRel) return;
    api<{ content: string }>(`/api/projects/file?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(srtRel)}`)
      .then((r) => setCues(parseSrt(r.content)))
      .catch(() => {});
  }, [projectPath, rel, isVideo, isAudio, flatFiles, fsTick]);

  const loadText = useCallback(async (silent = false) => {
    if (isVideo || isAudio || isImg || isWeb || isOffice || isPdf) return;
    if (!silent) setLoading(true);
    try {
      const r = await api<{ content: string; mtime: number; size: number }>(
        `/api/projects/file?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`
      );
      if (silent && dirty) {
        if (mtime !== null && Math.abs(r.mtime - mtime) > 50) setConflict(true);
        return;
      }
      setText(r.content);
      setMtime(r.mtime);
      setFsize(r.size);
      setDirty(false);
      setConflict(false);
      setLoadErr("");
    } catch (e) {
      if (!silent) setLoadErr((e as Error).message);
    } finally {
      if (!silent) setLoading(false);
    }
  }, [projectPath, rel, isVideo, isAudio, isImg, isWeb, isOffice, isPdf, dirty, mtime]);

  useEffect(() => { loadText(false); }, [projectPath, rel]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (fsTick > 0) loadText(true); }, [fsTick]); // eslint-disable-line react-hooks/exhaustive-deps

  async function save(force = false) {
    setSaving(true);
    try {
      const r = await api<{ mtime: number; size: number }>("/api/projects/file", {
        method: "PUT",
        body: { path: projectPath, rel, content: text, expected_mtime: force ? null : mtime },
      });
      setMtime(r.mtime);
      setFsize(r.size);
      setDirty(false);
      setConflict(false);
    } catch (e) {
      const msg = (e as Error).message;
      if (msg.includes("更新")) setConflict(true);
      onError(`保存失败：${msg}`);
    } finally {
      setSaving(false);
    }
  }

  function updateSel() {
    const el = taRef.current;
    if (!el || el.selectionStart === el.selectionEnd) {
      setSelRange(null);
      return;
    }
    const a = text.slice(0, el.selectionStart).split("\n").length;
    const b = text.slice(0, el.selectionEnd).split("\n").length;
    setSelRange({ a, b });
  }

  const lineCount = Math.max(1, text.split("\n").length);
  // hook 要在所有提前 return 之前。行号栏只在行数变了时重建：以前每敲一个字都重建最多 2000 个 div
  const gutter = useMemo(
    () => Array.from({ length: Math.min(lineCount, 2000) }, (_, i) => <div key={i}>{i + 1}</div>),
    [lineCount],
  );
  const rawSrc = rawUrl(`/api/projects/raw?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`);

  if (isVideo || isAudio) {
    let activeCueIdx = -1;
    for (let i = 0; i < cues.length; i++) {
      if (cues[i].start <= curTime + 0.2) activeCueIdx = i;
      else break;
    }
    return (
      <div className="st-media">
        {isVideo ? (
          <video
            ref={mediaRef as React.RefObject<HTMLVideoElement>}
            src={rawSrc}
            controls
            className="st-video"
            onTimeUpdate={(e) => setCurTime(e.currentTarget.currentTime)}
          />
        ) : (
          <div className="st-audio-box">
            <Icon name="play" size={28} />
            <b>{rel}</b>
            <audio
              ref={mediaRef as React.RefObject<HTMLAudioElement>}
              src={rawSrc}
              controls
              onTimeUpdate={(e) => setCurTime(e.currentTarget.currentTime)}
            />
          </div>
        )}
        {cues.length > 0 && (
          <div className="st-srt-strip">
            {cues.map((c, idx) => (
              <button
                key={idx}
                className={`st-srt-line ${idx === activeCueIdx ? "cur" : ""}`}
                onClick={() => {
                  if (mediaRef.current) {
                    mediaRef.current.currentTime = c.start;
                    mediaRef.current.play().catch(() => {});
                  }
                }}
                onDoubleClick={() => onRef(`#${rel}@${c.label}`)}
                title="点一下跳转播放进度，双击引用该时间点"
              >
                <code>{c.label}</code>
                <span>{c.text}</span>
              </button>
            ))}
          </div>
        )}
        <div className="st-mbar">
          <span>倍速</span>
          {[1, 1.25, 1.5, 2].map((v) => (
            <button key={v} className={`chip ${rate === v ? "on" : ""}`} onClick={() => {
              setRate(v);
              if (mediaRef.current) mediaRef.current.playbackRate = v;
            }}>{v}x</button>
          ))}
          <span className="sp" />
          <button className="st-btn-lite accent" onClick={() => {
            const tm = fmtTime(mediaRef.current?.currentTime || 0);
            onRef(`#${rel}@${tm}`);
          }}>+ 标记 {fmtTime(curTime)}</button>
        </div>
      </div>
    );
  }

  if (isImg) {
    return <div className="fbody fimg"><img src={`${rawSrc}&t=${fsTick}`} alt={rel} /></div>;
  }
  if (isWeb) {
    return <iframe className="fview" src={rawSrc} title={rel} sandbox="allow-scripts allow-same-origin allow-forms" />;
  }
  const openAnnCount = anns.filter((x) => x.status === "open").length;
  const fallbackSend = async (prompt: string) => {
    if (onSendPrompt) return onSendPrompt(prompt);
    onRef(prompt);
    return true;
  };

  function openEditorMenu(e: React.MouseEvent) {
    e.preventDefault();
    e.stopPropagation();
    const target = e.target as HTMLElement | null;
    let quote = "";
    let hasSelection = false;
    let anchor = docSel?.anchor || "";
    if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) {
      const s = target.selectionStart ?? 0;
      const en = target.selectionEnd ?? 0;
      if (en > s) {
        quote = target.value.slice(s, en).trim();
        hasSelection = true;
      } else if (target.value.trim()) {
        quote = target.value.trim().slice(0, 200);
      }
    } else {
      const ws = window.getSelection?.()?.toString().trim() || "";
      if (ws) {
        quote = ws;
        hasSelection = true;
      }
    }
    if (!quote && docSel?.quote) quote = docSel.quote;
    setEditorMenu({
      x: e.clientX,
      y: e.clientY,
      quote: quote.slice(0, 400),
      anchor,
      hasSelection,
      targetEl: target,
    });
  }

  function refFromMenu(sel: { quote: string; anchor: string }) {
    const loc = sel.anchor ? `（${sel.anchor}）` : "";
    const q = sel.quote ? `「${sel.quote.replace(/\s+/g, " ").slice(0, 100)}」` : "";
    onRef(`#${rel}${loc}${q ? ` ${q}` : ""}`);
  }

  const reviewEl = reviewing ? (
    <ReviewMode
      projectPath={projectPath}
      rel={rel}
      fsTick={fsTick}
      sending={sending}
      onSendPrompt={async (prompt) => { const ok = await fallbackSend(prompt); if (ok) setReviewing(false); return ok; }}
      onClose={() => { setReviewing(false); loadAnns(); }}
      onError={onError}
      onChanged={() => {}}
    />
  ) : null;
  const reviewBtn = (
    <button type="button" className="st-btn-lite accent" title="铺满窗口审阅，批注贴在原文旁边" onClick={() => setReviewing(true)}>
      <Icon name="edit" size={13} /> 审阅
    </button>
  );

  if (isPdf) {
    return (
      <div className="st-doc">
        <div className="st-dbar">
          <span className="note">划选加批注</span>
          <span className="sp" />
          {docSel && (
            <button type="button" className="st-ask-pill" onClick={() => { setAddingAnn(docSel); setAnnOpen(true); }}>
              + 批注{docSel.anchor ? `（${docSel.anchor}）` : ""}
            </button>
          )}
          <button type="button" className={`st-btn-lite ${openAnnCount > 0 ? "accent" : ""}`} onClick={() => setAnnOpen((v) => !v)}>
            批注{anns.length > 0 ? ` (${anns.length})` : ""}
          </button>
          {reviewBtn}
        </div>
        {addingAnn && (
          <AnnotationComposer
            projectPath={projectPath}
            rel={rel}
            selection={addingAnn}
            onAdded={() => { setAddingAnn(null); setDocSel(null); window.getSelection()?.removeAllRanges(); loadAnns(); setAnnOpen(true); }}
            onCancel={() => setAddingAnn(null)}
            onError={onError}
          />
        )}
        {reviewing ? <div className="st-pad note">正在审阅…</div>
          : <PdfView url={`/api/projects/office/raw?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`} fsTick={fsTick} onSelect={setDocSel} />}
        {annOpen && !reviewing && (
          <AnnotationPanel
            projectPath={projectPath}
            rel={rel}
            items={anns}
            sending={sending}
            focusId={focusAnn}
            onFocus={setFocusAnn}
            onChanged={loadAnns}
            onSendPrompt={fallbackSend}
            onError={onError}
          />
        )}
        {reviewEl}
      </div>
    );
  }

  if (isOffice) {
    const isWord = lower.endsWith(".docx");
    const unexported = anns.filter((x) => x.status !== "resolved" && !x.word_id).length;
    return (
      <div className="st-doc" onContextMenu={openEditorMenu}>
        <div className="st-dbar">
          <span className="note">双击改字，划选加批注</span>
          <span className="sp" />
          {docSel && (
            <button type="button" className="st-ask-pill" onClick={() => { setAddingAnn(docSel); setAnnOpen(true); }}>
              + 批注{docSel.anchor ? `（${docSel.anchor}）` : ""}
            </button>
          )}
          <button
            type="button"
            className={`st-btn-lite ${openAnnCount > 0 ? "accent" : ""}`}
            onClick={() => setAnnOpen((v) => !v)}
          >
            批注{anns.length > 0 ? ` (${anns.length})` : ""}
          </button>
          {reviewBtn}
          <button
            type="button"
            className="st-btn-lite"
            title="用 Word、WPS、PowerPoint 或 Excel 打开；那边保存后这里自动刷新"
            onClick={() => api("/api/projects/reveal", { body: { path: projectPath, rel, open: true } }).catch((e) => onError((e as Error).message))}
          >
            用本机应用打开
          </button>
        </div>
        {addingAnn && (
          <AnnotationComposer
            projectPath={projectPath}
            rel={rel}
            selection={addingAnn}
            onAdded={() => { setAddingAnn(null); setDocSel(null); window.getSelection()?.removeAllRanges(); loadAnns(); setAnnOpen(true); }}
            onCancel={() => setAddingAnn(null)}
            onError={onError}
          />
        )}
        {reviewing ? <div className="st-pad note">正在审阅…</div> : <OfficeView
          projectPath={projectPath}
          rel={rel}
          fsTick={fsTick}
          annQuotes={anns}
          focusAnn={focusAnn}
          onSelect={setDocSel}
          onEdited={() => {}}
          onError={onError}
          onOpenAnn={(id) => { setAnnOpen(true); setFocusAnn(id); }}
        />}
        {annOpen && !reviewing && (
          <AnnotationPanel
            projectPath={projectPath}
            rel={rel}
            items={anns}
            sending={sending}
            focusId={focusAnn}
            onFocus={setFocusAnn}
            wordImport={isWord ? wordCount : 0}
            onImportWord={isWord ? importWord : undefined}
            onExportWord={isWord && unexported > 0 ? exportWord : undefined}
            onChanged={loadAnns}
            onSendPrompt={fallbackSend}
            onError={onError}
          />
        )}
        {editorMenu && (
          <EditorContextMenu
            menu={editorMenu}
            supportsAnn
            annCount={anns.length}
            dirty={false}
            onClose={() => setEditorMenu(null)}
            onAddAnn={(sel) => { setAddingAnn({ ...(docSel || {}), ...sel }); setAnnOpen(true); }}
            onToggleAnn={() => setAnnOpen((v) => !v)}
            onRefToChat={refFromMenu}
            onError={onError}
          />
        )}
        {reviewEl}
      </div>
    );
  }

  // 富文本双写时隐藏顶栏内部标记注释，保存时自动拼回原标记
  const markerMatch = /^<!--\s*yip-project-context:[^>]+-->\s*\n?/.exec(text);
  const markerPrefix = markerMatch ? markerMatch[0] : "";
  const cleanMd = markerPrefix ? text.slice(markerPrefix.length) : text;

  return (
    <div className="st-doc" onContextMenu={openEditorMenu}>
      <div className="st-dbar">
        {isMd && (
          <div className="st-seg">
            <button className={mode === "view" ? "on" : ""} onClick={() => setMode("view")}>双写</button>
            <button className={mode === "edit" ? "on" : ""} onClick={() => setMode("edit")}>源码</button>
          </div>
        )}
        <span className="note">{size(fsize)}{dirty ? " · 未保存" : ""}</span>
        <span className="sp" />
        {isMd && docSel && mode === "view" && (
          <button type="button" className="st-ask-pill" onClick={() => { setAddingAnn(docSel); setAnnOpen(true); }}>
            + 批注{docSel.anchor ? `（${docSel.anchor}）` : ""}
          </button>
        )}
        {selRange && mode === "edit" && (
          <button className="st-ask-pill" onClick={() => {
            if (isMd) {
              const lines = text.split("\n").slice(selRange.a - 1, selRange.b).join("\n").trim();
              setAddingAnn({ quote: lines.slice(0, 400), anchor: `第 ${selRange.a}–${selRange.b} 行` });
              setAnnOpen(true);
            } else {
              onRef(`#${rel}:L${selRange.a}-L${selRange.b}`);
            }
            setSelRange(null);
          }}>{isMd ? `+ 批注第 ${selRange.a}–${selRange.b} 行` : `交给队员改第 ${selRange.a}–${selRange.b} 行 ↗`}</button>
        )}
        {isMd && (
          <button
            type="button"
            className={`st-btn-lite ${openAnnCount > 0 ? "accent" : ""}`}
            onClick={() => setAnnOpen((v) => !v)}
          >
            批注{anns.length > 0 ? ` (${anns.length})` : ""}
          </button>
        )}
        {isMd && reviewBtn}
        {!loading && !loadErr && text && <CopyBtn text={isMd ? cleanMd : text} label="复制全文" className="st-copy" />}
        {(mode === "edit" || (isMd && dirty)) && (
          <button className="st-btn-lite" disabled={!dirty || saving} onClick={() => save(false)}>
            {saving ? "正在保存…" : "保存 ⌘S"}
          </button>
        )}
      </div>
      {conflict && (
        <div className="st-conflict">
          <span>队员刚更新了这个文件</span>
          <span className="sp" />
          <button className="btn sm" onClick={() => loadText(false)}>载入新版</button>
          <button className="btn sm p" onClick={() => save(true)}>保留我的</button>
        </div>
      )}
      {addingAnn && (
        <AnnotationComposer
          projectPath={projectPath}
          rel={rel}
          selection={addingAnn}
          onAdded={() => { setAddingAnn(null); setDocSel(null); loadAnns(); setAnnOpen(true); }}
          onCancel={() => setAddingAnn(null)}
          onError={onError}
        />
      )}
      {loadErr ? (
        <div className="st-pad note bad">{loadErr}</div>
      ) : loading ? (
        <div className="st-pad note">正在打开…</div>
      ) : mode === "view" && isMd ? (
        <Suspense fallback={<div className="st-pad note">正在打开…</div>}>
          <RichMarkdownEditor
            value={cleanMd}
            paper={isPaperMode}
            onChange={(nextMd) => {
              setText(markerPrefix + nextMd);
              setDirty(true);
            }}
            onSave={() => { if (dirty) save(false); }}
            onSelectQuote={setDocSel}
          />
        </Suspense>
      ) : (
        <div className="st-code-wrap">
          {!isMd && (
            <div className="st-gutter mono" aria-hidden="true">
              {gutter}
            </div>
          )}
          <textarea
            ref={taRef}
            className="st-editor mono sel"
            value={text}
            spellCheck={false}
            onChange={(e) => { setText(e.target.value); setDirty(true); }}
            onSelect={updateSel}
            onKeyUp={updateSel}
            onKeyDown={(e) => {
              if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
                e.preventDefault();
                if (dirty) save(false);
              }
            }}
          />
        </div>
      )}
      {isMd && annOpen && (
        <AnnotationPanel
          projectPath={projectPath}
          rel={rel}
          items={anns}
          sending={sending}
          onChanged={loadAnns}
          onSendPrompt={fallbackSend}
          onError={onError}
        />
      )}
      {reviewEl}
      {editorMenu && (
        <EditorContextMenu
          menu={editorMenu}
          supportsAnn={isMd}
          annCount={anns.length}
          dirty={dirty}
          onClose={() => setEditorMenu(null)}
          onAddAnn={(sel) => { setAddingAnn(sel); setAnnOpen(true); }}
          onToggleAnn={() => setAnnOpen((v) => !v)}
          onRefToChat={refFromMenu}
          onSave={() => { if (dirty) void save(false); }}
          onError={onError}
        />
      )}
    </div>
  );
}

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

/** 一个队员在这件事里的过程：名字一行，下面一条细线串起他的每一步 */
function KidFlow({ kid, fsTick, ctx, projectPath, jobId, since, until, defaultOpen = true }: {
  kid: Task; fsTick: number; ctx: Ctx; projectPath: string; jobId: string;
  /** 驻场模式按轮显示：只看 since 到 until 之间的步骤；until 为空是正在做的这一轮 */
  since?: number; until?: number; defaultOpen?: boolean;
}) {
  const [allEvs, setEvs] = useState<TaskEvent[] | null>(null);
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
  const lastEv = kid.recent_events?.[kid.recent_events.length - 1]?.id || 0;
  const frozen = ranged && !live && allEvs !== null; // 做完的那几轮步骤不会再变，不用再拉
  const evs = allEvs && ranged ? allEvs.filter((e) => e.created_at >= since! - 500 && (until === undefined || e.created_at <= until)) : allEvs;

  useEffect(() => {
    if (kid.status === "waiting" || frozen) return;
    let cancelled = false;
    const t = window.setTimeout(() => {
      api<{ events: TaskEvent[] }>(`/api/tasks/${kid.id}`)
        .then((r) => { if (!cancelled) setEvs(r.events.filter((e) => e.task_id === kid.id).sort((a, b) => a.id - b.id)); })
        .catch(() => {});
    }, allEvs ? 250 : 0);
    return () => { cancelled = true; window.clearTimeout(t); };
  }, [kid.id, kid.status, kid.updated_at, lastEv, live ? fsTick : 0, frozen]); // eslint-disable-line react-hooks/exhaustive-deps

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
              const open = openId === l.id;
              return (
                <div key={l.id} className="fl-l" title={tip}>
                  <button className="fl-fold-l" onClick={() => setOpenId(open ? null : l.id)}>
                    <Icon name={open ? "chev" : "right"} size={11} />{readSummary(l.items)}
                  </button>
                  {open && <div className="fl-sub-list">{l.items.map((x, i) => <div key={i} className="mono">{x.text}</div>)}</div>}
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
              const open = openId === l.id;
              return (
                <div key={l.id} className="fl-l" title={tip}>
                  <button className="fl-fold-l run" onClick={() => setOpenId(open ? null : l.id)}>
                    <span className="fl-k">跑</span>
                    <span className="mono cmd">{l.cmd}</span>
                    {l.code === 0 ? <span className="ok">✓</span> : l.code != null ? <span className="bad">✗ 退出码 {l.code}</span> : null}
                  </button>
                  {open && l.output && <pre className="fl-out sel">{l.output}</pre>}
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
function FlowTrace({ job, fsTick, ctx, projectPath }: {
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

/** 右栏「改动」：改了哪些文件 + 选中文件的 diff。taskId 为空时看全部没提交的 */
/** 串行加载：同一时间只跑一个；跑的期间再叫就记下最后一次，跑完补一次。key 变了的旧结果不落地。 */
function useSerialLoad() {
  type Job = { key: string; run: (fresh: () => boolean) => Promise<unknown> };
  const st = useRef<{ busy: boolean; next: Job | null; key: string }>({ busy: false, next: null, key: "" });
  return useCallback((key: string, run: Job["run"]) => {
    const s = st.current;
    s.key = key;
    if (s.busy) { s.next = { key, run }; return; }
    const go = (job: Job) => {
      s.busy = true;
      job.run(() => st.current.key === job.key && !st.current.next).finally(() => {
        s.busy = false;
        const n = s.next;
        s.next = null;
        if (n) go(n);
      });
    };
    go({ key, run });
  }, []);
}

function ChangesPane({ projectPath, taskId, rel, fsTick, jobTitle, onScope, onPick, onOpenFile }: {
  projectPath: string; taskId: string; rel: string; fsTick: number; jobTitle: string;
  onScope: (taskId: string) => void; onPick: (rel: string) => void; onOpenFile: (rel: string) => void;
}) {
  const [files, setFiles] = useState<CodeChange[] | null>(null);
  const [repo, setRepo] = useState(true);
  const [diff, setDiff] = useState<string | null>(null);
  const q = `path=${encodeURIComponent(projectPath)}&task=${encodeURIComponent(taskId)}`;

  // 队员写文件时 fsTick 一直在跳：同一时间只发一个请求，跳的期间攒着，回来后补一次
  const listLoad = useSerialLoad();
  useEffect(() => {
    const t = window.setTimeout(() => listLoad(q, (fresh) =>
      api<{ files: CodeChange[]; repo: boolean }>(`/api/projects/changes?${q}`)
        .then((r) => { if (fresh()) { setFiles(r.files); setRepo(r.repo); } })
        .catch(() => { if (fresh()) setFiles([]); })), 400);
    return () => window.clearTimeout(t);
  }, [q, fsTick, listLoad]);

  const cur = files?.some((f) => f.path === rel) ? rel : files?.[0]?.path || "";
  const diffLoad = useSerialLoad();
  useEffect(() => {
    if (!cur) { setDiff(null); return; }
    const key = `${q}|${cur}`;
    diffLoad(key, (fresh) => api<{ diff: string }>(`/api/projects/diff?${q}&rel=${encodeURIComponent(cur)}`)
      .then((r) => { if (fresh()) setDiff(r.diff); })
      .catch(() => { if (fresh()) setDiff(""); }));
  }, [cur, q, fsTick, diffLoad]);

  return (
    <div className="chg-pane">
      <div className="chg-scope">
        <span>{taskId ? `「${jobTitle}」的改动` : "没提交的改动"}</span>
        <span className="sp" />
        {taskId && <button className="lk" onClick={() => onScope("")}>看全部没提交的</button>}
      </div>
      {!files ? (
        <div className="st-blank-stage"><span className="note">…</span></div>
      ) : !repo ? (
        <div className="st-blank-stage"><span className="note">这个项目不是 git 仓库，看不了改动</span></div>
      ) : files.length === 0 ? (
        <div className="st-blank-stage"><span className="note">没有改动</span></div>
      ) : (
        <>
          <div className="chg-list">
            {files.map((f) => (
              <button key={f.path} className={`chg-row ${f.path === cur ? "on" : ""}`} onClick={() => onPick(f.path)} title={f.path}>
                <span className="mono p">{f.path}</span>
                <span className="mono n">
                  {f.status === "A" && <em>新建</em>}
                  {f.status === "D" && <em>删除</em>}
                  {f.add != null && f.add > 0 && <span className="a">+{f.add}</span>}
                  {f.del != null && f.del > 0 && <span className="r">−{f.del}</span>}
                </span>
              </button>
            ))}
          </div>
          <div className="chg-diff">
            <div className="chg-diff-hd">
              <span className="mono">{cur}</span>
              <span className="sp" />
              {files.find((f) => f.path === cur)?.status !== "D" && <button className="lk" onClick={() => onOpenFile(cur)}>打开文件</button>}
            </div>
            <DiffView text={diff} />
          </div>
        </>
      )}
    </div>
  );
}

function DiffView({ text }: { text: string | null }) {
  if (text === null) return <div className="note" style={{ padding: 12 }}>…</div>;
  if (!text.trim()) return <div className="note" style={{ padding: 12 }}>二进制文件或没有文字改动</div>;
  const rows: JSX.Element[] = [];
  let oldNo = 0;
  let newNo = 0;
  let started = false;
  text.split("\n").forEach((ln, i) => {
    const h = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/.exec(ln);
    if (h) {
      started = true;
      oldNo = Number(h[1]);
      newNo = Number(h[2]);
      rows.push(<div key={i} className="df-l hunk"><i /><span>{h[3].trim() || "…"}</span></div>);
      return;
    }
    if (!started || ln.startsWith("\\")) return;
    if (ln.startsWith("+")) rows.push(<div key={i} className="df-l a"><i>{newNo++}</i><span>{ln.slice(1)}</span></div>);
    else if (ln.startsWith("-")) rows.push(<div key={i} className="df-l r"><i>{oldNo++}</i><span>{ln.slice(1)}</span></div>);
    else if (i < text.length) {
      rows.push(<div key={i} className="df-l"><i>{newNo}</i><span>{ln.slice(1)}</span></div>);
      oldNo++;
      newNo++;
    }
  });
  return <div className="diff-view mono sel">{rows}</div>;
}
