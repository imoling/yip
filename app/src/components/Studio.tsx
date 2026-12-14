// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 目录工作台（v10 定稿）：
// 左栏「项目切换 + 单色文件树」· 中间 C 位「小队调度与对话执行流」· 右栏「按需展开的多页签辅栏工作台（文件/终端/原型/上下文）」。
// 同时内置项目上下文自动抽取（/init）与执行后自演进沉淀（Self-Improving）。
import { JumpToLatest, useStickToBottom } from "../stickToBottom";
import { Suspense, lazy, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { emit, on } from "../bus";
import { pickFolder } from "../tauri";
import type {
  AppState, Artifact, CodeChange, Goal, Job, ProfileCatalogItem, ProjectInfo, ProjectSummary, TreeNode, Worker,
} from "../types";
import { dayLabel, echoed, isLive } from "../util";
import { Composer, type ComposerHandle } from "./Composer";
import { GoalLog, GoalPath } from "./GoalPane";
import { Icon } from "./Icon";
import { MessageRow, Receipt, Say, type Ctx } from "./Messages";
import { NewProject } from "./NewProject";
import { PipelinePane, pipelineBadge, usePipeline } from "./PipelinePane";
import { RemoveProject } from "./RemoveProject";
import { ContinueCard, KindIcon, Tile, TileNew, kindImg } from "./Tiles";
import { Tray } from "./Tray";
import { ChangesPane } from "./studio/ChangesPane";
import { PlanPane, type PlanData } from "./studio/PlanPane";
import { ServicesPane, WebPane } from "./studio/ServicesPane";
import { LanButton } from "./studio/LanShare";
import { InlineNameInput, TreeContextMenu, TreeList } from "./studio/FileTreePane";
import { FlowTrace, KidFlow } from "./studio/FlowTrace";
import { defaultTab, ProjectSetupCard, ProtoWorkbench } from "./studio/SetupAndProto";
import { GeneralLedgerStage, StageViewer } from "./studio/StageViewer";
import {
  createTermTabId,
  dropProjectViewCache,
  dropTermState,
  EMPTY_STATE,
  extractDroppedFiles,
  FALLBACK_PROFILES,
  getProjectViewCache,
  getSavedTermState,
  home,
  MAX_TERM_TABS,
  parentDir,
  saveTermState,
  seekTo,
  setProjectViewCache,
  type DroppedItem,
  type TermTab,
  type WbTab,
} from "./studio/studioUtils";

const StudioTerminal = lazy(() => import("./StudioTerminal").then((m) => ({ default: m.StudioTerminal })));

interface Props {
  workers: Worker[];
  defaultWorkspace: string;
  recentProjects: ProjectSummary[];
  connectors: number;
  fsTick: number;
  fileTick: number;
  changedPath?: string;
  initialPath?: string | null;
  onConsumeInitial?: () => void;
  onConnectors: () => void;
  onMemory: () => void;
  onAutomations: () => void;
  onGoalPage?: (on: boolean) => void; // 正在看目标文件夹：侧栏亮「目标」
  onError: (m: string) => void;
  onChanged: () => void;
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
  const [leftW, setLeftW] = useState<number>(() => Number(localStorage.getItem("yip.studio.leftW")) || 248);
  const [rightW, setRightW] = useState<number>(() => Number(localStorage.getItem("yip.studio.rightW")) || 396);
  const [leftOpen, setLeftOpen] = useState(true);
  const [rightOpen, setRightOpen] = useState(true);
  const [wbTab, setWbTab] = useState<WbTab>("file");
  const [changeTask, setChangeTask] = useState<string>("");
  const [changeCommit, setChangeCommit] = useState<{ sha: string; title: string }>({ sha: "", title: "" });
  const [webPage, setWebPage] = useState<{ url: string; name: string; lan: string } | null>(null);
  const [webRound, setWebRound] = useState(0);
  const [fileTree, setFileTree] = useState(true);
  const [changeRel, setChangeRel] = useState<string>("");
  const [dirty, setDirty] = useState<CodeChange[]>([]);
  const [plan, setPlan] = useState<PlanData | null>(null);
  // 做完为止：点了先按点的样子亮，等服务端回话（开跑前可能要先 git 提交一次）期间不让再点
  const [arFlip, setArFlip] = useState<boolean | null>(null);
  const [switcher, setSwitcher] = useState(false);
  const [removing, setRemoving] = useState("");  // 正在确认删除的项目路径
  const [ctxBump, setCtxBump] = useState(0);
  const [goals, setGoals] = useState<Goal[]>([]);
  const [leftMode, setLeftMode] = useState<"path" | "files">("path");
  const [goalMenu, setGoalMenu] = useState(false);
  const [sureDel, setSureDel] = useState(false);
  const [newProj, setNewProj] = useState(false);
  const [banner, setBanner] = useState<string | null>(null); // 第一次打开、自动认的类型：顶上一条横幅能改
  const [termOpen, setTermOpen] = useState(false); // 终端面板是否展开可见（收起仅隐藏不卸载）
  const [termTabs, setTermTabs] = useState<TermTab[]>([]);
  const [activeTermId, setActiveTermId] = useState("");
  const termSeqRef = useRef(1);
  const termPathRef = useRef("");
  const openSeqRef = useRef(0);
  const [prevTab, setPrevTab] = useState<WbTab>("file"); // 看上下文前在哪个页签
  const [dropTarget, setDropTarget] = useState<string | null>(null); // null 未拖；"" 根目录；其他为子文件夹 rel
  const [pasteDir, setPasteDir] = useState<string>(""); // 最近在目录树点选的目标目录（⌘V 粘贴落点）
  const [importing, setImporting] = useState(false);
  const [compacting, setCompacting] = useState(false);
  const [treeMenu, setTreeMenu] = useState<{ x: number; y: number; node: TreeNode | null } | null>(null);
  const [renaming, setRenaming] = useState<{ rel: string; val: string } | null>(null);
  const [creatingDir, setCreatingDir] = useState<{ parent: string; val: string } | null>(null);
  const [aim, setAim] = useState<{ wid: string; label: string } | null>(null); // 「改一下」：下一句只交给这个人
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
  const chatStick = useStickToBottom(curPath, projState.messages.length);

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
    setChangeCommit({ sha: "", title: "" });
    setChangeRel(rel || "");
    setWbTab("changes");
    setRightOpen(true);
  }, []);

  const applyProjectTerm = useCallback((nextKey: string) => {
    const savedTerm = getSavedTermState(nextKey);
    termPathRef.current = nextKey;
    termSeqRef.current = savedTerm.nextNum;
    setTermTabs(savedTerm.tabs);
    setActiveTermId(savedTerm.activeId);
    setTermOpen(savedTerm.open);
    if (savedTerm.tabs.length > 0) return;
    api<{ sessions: { session_id: string; sub_dir: string }[] }>(
      `/api/projects/terminals?path=${encodeURIComponent(nextKey)}`,
    ).then((tr) => {
      if (termPathRef.current !== nextKey || !tr.sessions?.length) return;
      setTermTabs((cur) => {
        if (cur.length > 0) return cur;
        const restored = tr.sessions.map((s, idx) => ({ id: s.session_id, subDir: s.sub_dir || "", num: idx + 1 }));
        termSeqRef.current = restored.length + 1;
        setActiveTermId(restored[0].id);
        return restored;
      });
    }).catch(() => {});
  }, []);

  const openDir = useCallback(async (dirPath: string): Promise<ProjectInfo | null> => {
    if (!dirPath) return null;
    setErr("");
    setSwitcher(false);
    const reqSeq = ++openSeqRef.current;
    const cached = getProjectViewCache(dirPath);
    if (cached && cached.project.configured) {
      setBanner(null);
      applyProjectTerm(cached.project.path);
      setCurPath(cached.project.path);
      if (!cached.project.goal_owned) localStorage.setItem("yip.studio.last", cached.project.path);
      setProject(cached.project);
      setTree(cached.tree);
      setFlatFiles(cached.files);
      setProjState(cached.state);
      setOpenRel(cached.project.primary_file || "");
      setShowSetup(false);
      setChangeTask("");
      setChangeRel("");
      setWbTab(defaultTab(cached.project));
    }
    try {
      type Opened = { project: ProjectInfo; profiles?: ProfileCatalogItem[]; tree: TreeNode[]; files: string[] };
      const [opened0, st0] = await Promise.all([
        api<Opened>("/api/projects/open", { body: { path: dirPath } }),
        api<AppState>(`/api/state?project_path=${encodeURIComponent(dirPath)}`),
      ]);
      if (openSeqRef.current !== reqSeq) return opened0.project;
      let r = opened0;
      let proj = r.project;
      if (!cached) setBanner(null);
      if (!proj.configured) {  // 第一次打开：按自动识别的类型和推荐小队直接配好，不弹设定卡
        proj = await api<ProjectInfo>("/api/projects/configure", {
          body: { path: proj.path, kind: "auto", squad: proj.recommended_squad || [] },
        });
        if (openSeqRef.current !== reqSeq) return proj;
        setBanner(proj.label);
        if (proj.pipeline && !r.project.pipeline) {  // 刚搭上出片流程，多了文件：重读一遍树
          r = await api<Opened>("/api/projects/open", { body: { path: dirPath } });
          if (openSeqRef.current !== reqSeq) return proj;
          proj = { ...r.project, label: proj.label };
        }
      }
      r.project = proj;
      const nextKey = r.project.path;
      if (!cached || cached.project.path !== nextKey) {
        applyProjectTerm(nextKey);
        setOpenRel(r.project.primary_file || "");
        setShowSetup(false);
        setChangeTask("");
        setChangeRel("");
        setWbTab(defaultTab(r.project));
      }
      setCurPath(nextKey);
      if (!r.project.goal_owned) localStorage.setItem("yip.studio.last", r.project.path);
      setProject(r.project);
      if (r.profiles?.length) setProfiles(r.profiles);
      setTree(r.tree);
      setFlatFiles(r.files);
      const finalState = nextKey === dirPath ? st0 : await api<AppState>(`/api/state?project_path=${encodeURIComponent(nextKey)}`);
      if (openSeqRef.current !== reqSeq) return r.project;
      setProjState(finalState);
      setProjectViewCache(nextKey, { project: r.project, tree: r.tree, files: r.files, state: finalState });
      p.onChanged();
      return r.project;
    } catch (e) {
      if (openSeqRef.current === reqSeq) setErr(`打不开项目：${(e as Error).message}`);
      return null;
    }
  }, [applyProjectTerm, p]);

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
  useEffect(() => on("yip:studio-home", () => {  // 点侧栏「项目」、⌘2、左上角「← 全部项目」：回项目列表页
    setProject(null);
    setCurPath("");
    setSwitcher(false);
    p.onChanged();
  }), [project, openDir]); // eslint-disable-line react-hooks/exhaustive-deps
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

  const addTermTab = useCallback((sub: string) => {
    if (!curPath) return;
    if (termTabs.filter((t) => !t.service).length >= MAX_TERM_TABS) {
      setErr("每个项目最多开 4 个终端");
      setRightOpen(true);
      setTermOpen(true);
      return;
    }
    const num = termSeqRef.current;
    termSeqRef.current = num + 1;
    const id = createTermTabId();
    setTermTabs((prev) => [...prev, { id, subDir: sub, num }]);
    setActiveTermId(id);
    setRightOpen(true);
    setTermOpen(true);
  }, [curPath, termTabs.length]);

  const toggleTerminal = useCallback(() => {
    if (!curPath) return;
    if (rightOpen && termOpen) {
      setTermOpen(false);
      return;
    }
    if (termTabs.length === 0) {
      addTermTab("");
      return;
    }
    setRightOpen(true);
    setTermOpen(true);
  }, [curPath, rightOpen, termOpen, termTabs.length, addTermTab]);

  const openServiceLog = useCallback((session: string, name: string) => {
    setTermTabs((prev) => (prev.some((t) => t.id === session) ? prev : [...prev, { id: session, subDir: "", num: 0, service: name }]));
    setActiveTermId(session);
    setRightOpen(true);
    setTermOpen(true);
  }, []);

  const openTerminalIn = useCallback((sub: string) => {
    const hit = termTabs.find((t) => t.subDir === sub);
    if (hit) {
      setActiveTermId(hit.id);
      setRightOpen(true);
      setTermOpen(true);
      return;
    }
    addTermTab(sub);
  }, [termTabs, addTermTab]);

  const closeTermTab = useCallback((tabId: string) => {
    const idx = termTabs.findIndex((t) => t.id === tabId);
    if (idx < 0) return;
    const next = termTabs.filter((t) => t.id !== tabId);
    setTermTabs(next);
    if (next.length === 0) {
      setActiveTermId("");
      setTermOpen(false);
    } else if (activeTermId === tabId) {
      setActiveTermId(next[Math.min(idx, next.length - 1)].id);
    }
    if (curPath && !termTabs[idx].service) {  // 服务的日志页签只是关掉不看，服务照跑
      api("/api/projects/terminal/close", { body: { path: curPath, session_id: tabId } }).catch(() => {});
    }
  }, [termTabs, activeTermId, curPath]);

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
        toggleTerminal();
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
  }, [pickNativeFolder, toggleTerminal, wbTab, openWorkbench, openRel, project?.primary_file, curPath, leftOpen, pasteDir, pasteIntoTree]);

  useEffect(() => {
    setPasteDir("");
    setDropTarget(null);
    setTreeMenu(null);
    setRenaming(null);
    setCreatingDir(null);
  }, [curPath]);

  useEffect(() => {
    if (!curPath || termPathRef.current !== curPath) return;
    saveTermState(curPath, {
      tabs: termTabs,
      activeId: activeTermId,
      open: termOpen,
      nextNum: termSeqRef.current,
    });
  }, [curPath, termTabs, activeTermId, termOpen]);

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

  // 驻场队员的阶段计划：有才出「计划」页签；跟着 SSE 刷（读的是一个小 json）
  // 驻场队员停下后，输入框灰字给一句替你想的回复（按 Tab 填进去）；同一条消息只问一次
  const [suggestion, setSuggestion] = useState<{ msg: number; text: string }>({ msg: 0, text: "" });
  const lastMsgId = projState.messages.length ? projState.messages[projState.messages.length - 1].id : 0;
  const residentWid = project?.resident_worker || "yip";
  const residentBusy = projState.jobs.some((j) => j.kind === "resident" && j.worker_id === residentWid
    && !(j as Job & { ended?: number }).ended && isLive(j));
  const wantSuggest = !!curPath && residentWid !== "yip" && !residentBusy && !projState.autorun?.on;
  useEffect(() => {
    if (!wantSuggest || !lastMsgId) return;
    let gone = false;
    const t = window.setTimeout(() => {
      api<{ text: string }>(`/api/projects/suggest?path=${encodeURIComponent(curPath)}`)
        .then((d) => { if (!gone) setSuggestion({ msg: lastMsgId, text: d.text }); })
        .catch(() => {});
    }, 600);
    return () => { gone = true; window.clearTimeout(t); };
  }, [wantSuggest, lastMsgId, curPath]);

  const loadPlan = useCallback(() => {
    if (!curPath) return;
    api<PlanData>(`/api/projects/plan?path=${encodeURIComponent(curPath)}`)
      .then((d) => setPlan(d.stages.length ? d : null)).catch(() => setPlan(null));
  }, [curPath]);
  useEffect(() => {
    setPlan(null);
    loadPlan();
  }, [loadPlan]);
  useEffect(() => {
    if (p.fsTick === 0) return;
    const t = window.setTimeout(loadPlan, 300);
    return () => window.clearTimeout(t);
  }, [p.fsTick, loadPlan]);

  // SSE 实时刷新文件树、对话状态与演进条数
  useEffect(() => {
    if (!curPath || p.fsTick === 0) return;
    const t = window.setTimeout(() => { loadState(curPath).catch(() => {}); }, 160);
    return () => window.clearTimeout(t);
  }, [p.fsTick, curPath, loadState]);
  // 文件真变了才重扫文件树、刷项目信息（只响应当前打开的项目，避免别处文件变动误刷）
  useEffect(() => {
    if (!curPath || p.fileTick === 0) return;
    if (p.changedPath && p.changedPath !== curPath) return;
    const t = window.setTimeout(() => {
      loadTree(curPath).catch(() => {});
      api<{ project: ProjectInfo }>("/api/projects/open", { body: { path: curPath, refresh: true } })
        .then((r) => setProject(r.project))
        .catch(() => {});
    }, 300);
    return () => window.clearTimeout(t);
  }, [p.fileTick, p.changedPath, curPath, loadTree]);

  useEffect(() => {
    if (!project || project.path !== curPath) return;
    setProjectViewCache(curPath, { project, tree, files: flatFiles, state: projState });
  }, [curPath, project, tree, flatFiles, projState]);

  // 代码工程：右栏已开「全部没提交的改动」时由 ChangesPane 同步回填 dirty，避免重复请求同一接口
  const isCode = project?.kind === "code";
  const changesPaneHandlesDirty = rightOpen && wbTab === "changes" && !changeTask && !changeCommit.sha;
  const [pl, setPl] = usePipeline(curPath, !!project?.pipeline, p.fileTick);
  useEffect(() => {
    if (!curPath || !isCode) {
      setDirty([]);
      return;
    }
    if (changesPaneHandlesDirty) return;
    const t = window.setTimeout(() => {
      api<{ files: CodeChange[] }>(`/api/projects/changes?path=${encodeURIComponent(curPath)}`)
        .then((r) => setDirty(r.files))
        .catch(() => setDirty([]));
    }, 600);
    return () => window.clearTimeout(t);
  }, [curPath, isCode, p.fileTick, changesPaneHandlesDirty]);

  // 自己刚说了话：不管翻到哪儿都回到最新，看得到回话
  useEffect(() => {
    if (pending) chatStick.jump();
  }, [pending]); // eslint-disable-line react-hooks/exhaustive-deps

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
      const who = aim?.wid || project?.resident_worker;
      const res = await api<{ kind?: string }>("/api/say", {
        body: { text, attachments, project_path: curPath, ...(who && who !== "yip" ? { resident: who } : {}) },
      });
      setAim(null);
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
      if (updated.pipeline && !project?.pipeline) {  // 改成音视频、又没有素材：刚搭上出片流程，整个重开一遍
        setShowSetup(false);
        await openDir(curPath);
        p.onChanged();
        return;
      }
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
    if (go && proj?.pipeline) {  // 出片项目：建好就让内容主笔把 brief 补全
      try {
        await api("/api/pipeline/run", { body: { path, step: "brief", note: text } });
        await loadState(path);
      } catch (e) {
        setErr((e as Error).message);
      }
    } else if (go) {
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
    // 代码工程的「文件」里多一列文件列表，右栏至少留 540 宽
    rightOpen ? `4px ${project?.kind === "code" ? Math.max(rightW, 540) : rightW}px` : "",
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

  const projectPool = projState.projects && projState.projects.length > 0 ? projState.projects : p.recentProjects;
  const others = projectPool.filter((x) => x.path !== project.path).slice(0, 7);
  const runStatusLabel: Record<"working" | "confirm" | "done" | "serving", string> = {
    working: "在干活",
    confirm: "等你确认",
    done: "刚完成",
    serving: "服务在跑",
  };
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
    : project.pipeline ? ["flow", "流程"] : isCode ? ["changes", "改动"] : project.kind === "solution" ? ["proto", "原型"] : null;
  const tabs: [WbTab, string][] = [...(mainTab ? [mainTab] : []), ["file", "文件"],
    ...(webPage ? [["web", "网页"] as [WbTab, string]] : []),
    ...(wbTab === "context" ? [["context", "上下文"] as [WbTab, string]] : [])];
  const toggleContext = () => {
    if (wbTab === "context") setWbTab(prevTab === "context" ? "file" : prevTab);
    else { setPrevTab(wbTab); setWbTab("context"); }
    setRightOpen(true);
  };

  // 代码工程：左栏只放「现在怎么样」，文件列表挪到右栏「文件」里
  const treeRight = isCode;
  const openCommit = (sha: string, title: string) => {
    setChangeTask("");
    setChangeRel("");
    setChangeCommit({ sha, title });
    setWbTab("changes");
    setRightOpen(true);
  };
  const statusEl = (
    <div className={`st-status ${treeRight ? "fill" : ""}`}>
      {plan && (
        <PlanPane
          projectPath={project.path}
          data={plan}
          workerName={p.workers.find((w) => w.id === plan.worker_id)?.name || "队员"}
          onChanged={() => { loadPlan(); loadState(project.path).catch(() => {}); }}
          onError={setErr}
          onOpenCommit={openCommit}
        />
      )}
      {isCode && (
        <ServicesPane
          projectPath={project.path}
          onOpenLog={openServiceLog}
          onOpenUrl={(url, name, lan) => { setWebPage({ url, name, lan }); openWorkbench("web"); }}
          onTellWorker={(t) => { if (!sending) send(t, []); }}
          onError={setErr}
        />
      )}
      {isCode && dirty.length > 0 && (
        <div className="st-sec">
          <div className="st-sec-hd">
            <b>改动</b>
            <button className="lk" onClick={() => openChanges("", "")}>{dirty.length} 个文件没提交</button>
          </div>
          {dirty.slice(0, 4).map((c) => (
            <button key={c.path} className="st-sec-row" title={c.path} onClick={() => openChanges("", c.path)}>
              <span className="nm mono">{c.path.split("/").pop()}</span>
              <span className="r mono">{c.status === "A" || c.status === "?" ? "新建" : c.status === "D" ? "删除" : `+${c.add ?? 0} −${c.del ?? 0}`}</span>
            </button>
          ))}
          {dirty.length > 4 && <button className="st-sec-row more" onClick={() => openChanges("", "")}>还有 {dirty.length - 4} 个</button>}
        </div>
      )}
      <div className="st-sec">
        <button className={`st-sec-row ctx ${rightOpen && wbTab === "context" ? "on" : ""}`} onClick={toggleContext} title="项目上下文 ⇧⌘M">
          <Icon name="bookmark" size={13} /><span className="nm">项目上下文</span>
        </button>
      </div>
    </div>
  );
  const treeEl = (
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
  );
  const fileStage = !openRel ? (
  tree.length > 0 ? (
    <GeneralLedgerStage tree={tree} onSelect={(rel) => setOpenRel(rel)} onRef={refSnippet} />
  ) : (
    <div className="st-blank-stage"><span className="note">{treeRight ? "从文件列表选一个文件" : "从左栏选一个文件"}</span></div>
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
      drafts={pl?.drafts}
      onOpen={(rel, sec) => { seekTo(rel, sec); setOpenRel(rel); }}
      onRef={refSnippet}
      onSendPrompt={(prompt) => send(prompt, [])}
      onError={setErr}
    />
  </div>
);

  return (
    <div className="studio" style={{ gridTemplateColumns: cols }}>
      {newSheet}
      {/* 1. 左栏：顶上是当前项目（点一下切换），下面只放当前项目的文件树 */}
      {leftOpen && (
        <aside className="st-left">
          <button className="st-back" onClick={() => (goalSide ? p.onAutomations() : emit("yip:studio-home"))}>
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
                          {pr.run_status ? (
                            <span className={`st-proj-st s-${pr.run_status}`}>
                              <i className="st-proj-dot" />
                              {runStatusLabel[pr.run_status]}
                            </span>
                          ) : (
                            <small>{pr.last_opened_at ? dayLabel(pr.last_opened_at) : ""}</small>
                          )}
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
                  {project.kind === "media" && !project.pipeline && (
                    <button onClick={async () => {
                      setSwitcher(false);
                      try {
                        await api("/api/pipeline/scaffold", { body: { path: project.path, topic: "" } });
                        await openDir(project.path);
                      } catch (e) { setErr((e as Error).message); }
                    }}>
                      <Icon name="play" size={14} />
                      <span className="nm">按出片流程搭</span>
                    </button>
                  )}
                  <button onClick={() => { setSwitcher(false); api("/api/projects/reveal", { body: { path: project.path } }).catch(() => {}); }}>
                    <Icon name="external" size={14} />
                    <span className="nm">在访达中显示</span>
                  </button>
                  {!project.goal_owned && (
                    <button className="bad" onClick={() => { setSwitcher(false); setRemoving(project.path); }}>
                      <Icon name="trash" size={14} />
                      <span className="nm">删除项目…</span>
                    </button>
                  )}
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
            <>
              {statusEl}
              {!treeRight && treeEl}
            </>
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
            <div className="stick-wrap">
            <div className="st-stream" ref={chatStick.ref} onScroll={chatStick.onScroll}>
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
            <JumpToLatest away={chatStick.away} fresh={chatStick.fresh} unit="条" onJump={chatStick.jump} />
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
                aim={aim ? { label: aim.label, wid: aim.wid, onClear: () => setAim(null) } : undefined}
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
                  autorun: projState.autorun ? {
                    on: arFlip ?? projState.autorun.on,
                    rounds: projState.autorun.rounds,
                    busy: arFlip !== null,
                    onToggle: () => {
                      if (arFlip !== null) return;
                      const want = !projState.autorun?.on;
                      setArFlip(want);
                      api("/api/projects/resident", { method: "PUT", body: { path: project.path, autorun: want } })
                        .then(() => loadState(project.path)).catch((e) => setErr(`没切换成：${(e as Error).message}`))
                        .finally(() => setArFlip(null));
                    },
                  } : undefined,
                  compacting,
                  onCompact: compactResident,
                }}
                running={!!pickJob && isLive(pickJob)}
                suggest={wantSuggest && suggestion.msg === lastMsgId ? suggestion.text : ""}
                onStop={pickJob ? () => { api(`/api/tasks/${pickJob.id}/cancel`, { body: {} }).then(() => loadState(project.path)).catch(() => {}); } : undefined}
              />
            </div>
          </>
        )}
      </section>

      {rightOpen && <div className="st-resizer" onMouseDown={(e) => startDrag("right", e)} />}

      {/* 3. 右栏：改动 / 文件 / 终端 / 原型 / 上下文；收起右栏时仅保留终端挂载，其余内容照旧卸载 */}
      {(rightOpen || termTabs.length > 0) && (
        <aside className="st-workbench" style={rightOpen ? undefined : { display: "none" }}>
          {rightOpen && (
            <>
              <div className="st-wb-top" data-tauri-drag-region>
            <div className="st-wb-tabs2">
              {tabs.map(([k, label]) => (
                <button key={k} className={wbTab === k ? "on" : ""}
                  onClick={() => (k === "changes" ? openChanges(changeTask, changeRel) : setWbTab(k))}>
                  {label}{k === "changes" && dirty.length > 0 && <i>{dirty.length}</i>}
                  {k === "flow" && pipelineBadge(pl) && <i className={pipelineBadge(pl) === "等你看" ? "warn" : "bad"}>{pipelineBadge(pl)}</i>}
                </button>
              ))}
              <button className={`st-wb-termtab ${termOpen ? "on" : ""}`} onClick={toggleTerminal} title="终端 ⌘J">终端</button>
            </div>
            <span className="sp" data-tauri-drag-region />
            {wbTab === "web" && webPage && (
              <span className="st-wb-tools">
                <span className="mono st-wb-url" title={webPage.url}>{webPage.url.replace(/^https?:\/\//, "")}</span>
                {webPage.lan && <LanButton url={webPage.lan} className="icon-btn" />}
                <button className="icon-btn" title="刷新" onClick={() => setWebRound((n) => n + 1)}><Icon name="restart" size={13} /></button>
                <button className="icon-btn" title="在浏览器打开"
                  onClick={() => api("/api/browser/open_external", { body: { url: webPage.url } }).catch((e) => setErr(`没能打开浏览器：${(e as Error).message}`))}>
                  <Icon name="globe" size={14} />
                </button>
                <button className="icon-btn" title="关掉网页" onClick={() => { setWebPage(null); setWbTab("file"); }}><Icon name="x" size={13} /></button>
              </span>
            )}
            {wbTab === "file" && treeRight && (
              <button className={`icon-btn ${fileTree ? "on" : ""}`} title={fileTree ? "收起文件列表" : "展开文件列表"} onClick={() => setFileTree((v) => !v)}>
                <Icon name="rail" size={14} />
              </button>
            )}
            <span className="st-wb-vsep" />
            <button className="icon-btn" onClick={() => setRightOpen(false)} title="收起右栏">
              <Icon name="x" size={14} />
            </button>
          </div>

          <div className="st-wb-body">
            {wbTab === "log" && goal ? (
              <GoalLog goal={goal} tick={projState.messages.length} />
            ) : wbTab === "flow" && project.pipeline ? (
              <PipelinePane
                projectPath={project.path}
                st={pl}
                onSt={setPl}
                squad={project.squad.length ? project.squad : project.recommended_squad}
                workers={p.workers}
                onOpenFile={(rel) => openWorkbench("file", rel)}
                onPlay={(rel, sec) => { seekTo(rel, sec); openWorkbench("file", rel); }}
                onAim={(wid, label) => { setAim({ wid, label }); composer.current?.focus(); }}
                onError={setErr}
              />
            ) : wbTab === "web" && webPage ? (
              <WebPane url={webPage.url} round={webRound} />
            ) : wbTab === "changes" ? (
              <ChangesPane
                projectPath={project.path}
                taskId={changeTask}
                commit={changeCommit.sha}
                commitTitle={changeCommit.title}
                rel={changeRel}
                fsTick={p.fileTick}
                onScope={(t) => openChanges(t, "")}
                onPick={setChangeRel}
                onOpenFile={(rel) => openWorkbench("file", rel)}
                onDirtySync={setDirty}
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
            ) : treeRight ? (
              <div className="st-wb-split">
                {fileTree && <div className="st-wb-treecol">{treeEl}</div>}
                <div className="st-wb-filecol">{fileStage}</div>
              </div>
            ) : (
              fileStage
            )}
          </div>
            </>
          )}
          {termTabs.length > 0 && (
            <div className="st-wb-term" style={termOpen ? undefined : { display: "none" }}>
              <Suspense fallback={<div className="st-pad note">正在打开终端…</div>}>
                <StudioTerminal
                  projectPath={project.path}
                  tabs={termTabs}
                  activeId={activeTermId}
                  visible={rightOpen && termOpen}
                  onSelectTab={setActiveTermId}
                  onNewTab={() => addTermTab("")}
                  onCloseTab={closeTermTab}
                  onRefOutput={(snippet) => composer.current?.append(snippet)}
                  onHide={() => setTermOpen(false)}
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
      {removing && (
        <RemoveProject path={removing} onClose={() => setRemoving("")} onDone={() => {
          dropTermState(removing);
          dropProjectViewCache(removing);
          if (localStorage.getItem("yip.studio.last") === removing) localStorage.removeItem("yip.studio.last");
          setRemoving("");
          setProject(null);
          setCurPath("");
          p.onChanged();
        }} />
      )}
    </div>
  );
}
