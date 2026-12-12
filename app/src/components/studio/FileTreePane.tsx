// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 工作台左栏单色文件树、右键上下文菜单与行内重命名/新建输入框。
import { useEffect, useRef } from "react";
import type { TreeNode } from "../../types";
import { Icon } from "../Icon";
import { FileLineIcon } from "./studioUtils";

/** 文件树行内输入框（重命名 / 新建文件夹） */
export function InlineNameInput({ value, placeholder, selectBase, onChange, onSubmit, onCancel }: {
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
export function TreeContextMenu({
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
export function TreeList({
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
