// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 人机双写批注栏：划词添加批注、管理待处理/已交办/已核销批注、一键打包发给队员定向修改。
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { Icon } from "./Icon";

export interface DocAnnotation {
  id: string;
  rel: string;
  quote: string;
  anchor: string;
  comment: string;
  status: "open" | "sent" | "resolved";
  created_at: number;
  updated_at: number;
  before?: string;
  after?: string;
  author?: string;
  word_id?: string;
  from_word?: boolean;
}

export function AnnotationComposer({
  projectPath,
  rel,
  selection,
  onAdded,
  onCancel,
  onError,
}: {
  projectPath: string;
  rel: string;
  selection: { quote: string; anchor: string; before?: string; after?: string };
  onAdded: () => void;
  onCancel: () => void;
  onError: (m: string) => void;
}) {
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit() {
    const c = comment.trim();
    if (!c || busy) return;
    setBusy(true);
    try {
      await api("/api/projects/annotations", {
        body: {
          path: projectPath, rel, quote: selection.quote, anchor: selection.anchor, comment: c,
          before: selection.before || "", after: selection.after || "",
        },
      });
      setComment("");
      onAdded();
    } catch (e) {
      onError(`添加批注失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="ann-add">
      <div className="ann-add-q">
        {selection.anchor && <span className="ann-loc">{selection.anchor}</span>}
        <span className="ann-quote">「{selection.quote.replace(/\s+/g, " ").slice(0, 90)}」</span>
        <span className="sp" />
        <button type="button" className="icon-btn" aria-label="取消" onClick={onCancel}><Icon name="x" size={12} /></button>
      </div>
      <div className="ann-add-row">
        <input
          className="input"
          autoFocus
          value={comment}
          placeholder="这里要怎么改"
          onChange={(e) => setComment(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
              e.preventDefault();
              void submit();
            } else if (e.key === "Escape") {
              e.preventDefault();
              onCancel();
            }
          }}
        />
        <button type="button" className="btn sm p" disabled={busy || !comment.trim()} onClick={() => void submit()}>
          {busy ? "正在保存…" : "记下"}
        </button>
      </div>
    </div>
  );
}

export function AnnotationPanel({
  projectPath,
  rel,
  items,
  sending,
  focusId,
  onFocus,
  wordImport = 0,
  onImportWord,
  onExportWord,
  onChanged,
  onSendPrompt,
  onError,
}: {
  projectPath: string;
  rel: string;
  items: DocAnnotation[];
  sending: boolean;
  focusId?: string | null;
  onFocus?: (id: string) => void;
  wordImport?: number;
  onImportWord?: () => void;
  onExportWord?: () => void;
  onChanged: () => void;
  onSendPrompt: (prompt: string) => Promise<boolean>;
  onError: (m: string) => void;
}) {
  const [busy, setBusy] = useState(false);
  const listRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!focusId) return;
    listRef.current?.querySelector(`[data-id="${focusId}"]`)?.scrollIntoView({ block: "nearest" });
  }, [focusId]);
  const openItems = items.filter((x) => x.status === "open");
  const sentItems = items.filter((x) => x.status === "sent");
  const resolvedItems = items.filter((x) => x.status === "resolved");

  async function handoff() {
    if (!openItems.length || busy || sending) return;
    setBusy(true);
    try {
      const r = await api<{ count: number; prompt: string }>("/api/projects/annotations/handoff", {
        body: { path: projectPath, rel, ids: openItems.map((x) => x.id) },
      });
      await onSendPrompt(r.prompt);
      onChanged();
    } catch (e) {
      onError(`提交批注失败：${(e as Error).message}`);
    } finally {
      setBusy(false);
    }
  }

  async function toggleStatus(it: DocAnnotation) {
    const next = it.status === "resolved" ? "open" : "resolved";
    try {
      await api(`/api/projects/annotations/${it.id}`, {
        method: "PATCH",
        body: { path: projectPath, rel, status: next },
      });
      onChanged();
    } catch (e) {
      onError((e as Error).message);
    }
  }

  async function remove(id: string) {
    try {
      await api(`/api/projects/annotations/${id}?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`, {
        method: "DELETE",
      });
      onChanged();
    } catch (e) {
      onError((e as Error).message);
    }
  }

  async function clear(mode: "sent" | "resolved") {
    try {
      await api("/api/projects/annotations/clear", { body: { path: projectPath, rel, mode } });
      onChanged();
    } catch (e) {
      onError((e as Error).message);
    }
  }

  return (
    <div className="ann-panel">
      <div className="ann-head">
        <b>批注 · {items.length}</b>
        {openItems.length > 0 && <span className="ann-badge open">待交办 {openItems.length}</span>}
        {sentItems.length > 0 && <span className="ann-badge sent">已交办 {sentItems.length}</span>}
        <span className="sp" />
        {sentItems.length > 0 && (
          <button type="button" className="st-btn-lite" onClick={() => void clear("sent")}>全部核销</button>
        )}
        {resolvedItems.length > 0 && (
          <button type="button" className="st-btn-lite" onClick={() => void clear("resolved")}>清空已核销</button>
        )}
        <button
          type="button"
          className="btn sm p"
          disabled={!openItems.length || busy || sending}
          onClick={() => void handoff()}
        >
          {busy ? "正在发给队员…" : `交给队员改 (${openItems.length})`}
        </button>
      </div>
      {(wordImport > 0 || onExportWord) && (
        <div className="ann-word">
          {wordImport > 0 && onImportWord && (
            <button type="button" className="st-btn-lite" onClick={onImportWord}>收进 Word 里的 {wordImport} 条批注</button>
          )}
          {onExportWord && (
            <button type="button" className="st-btn-lite" title="用 Word / WPS 打开能在右边看到" onClick={onExportWord}>写进 Word 批注</button>
          )}
        </div>
      )}
      {items.length === 0 ? (
        <div className="ann-empty">划选文字，点「+ 批注」</div>
      ) : (
        <div className="ann-list" ref={listRef}>
          {items.map((it) => (
            <div
              key={it.id}
              data-id={it.id}
              className={`ann-item ${it.status} ${focusId === it.id ? "focus" : ""}`}
              onClick={(e) => {
                if ((e.target as HTMLElement).closest("button")) return;
                onFocus?.(it.id);
              }}
            >
              <div className="ann-item-top">
                {it.anchor && <span className="ann-loc">{it.anchor}</span>}
                {it.author && <span className="ann-who">{it.author}</span>}
                {it.word_id && !it.from_word && <span className="ann-who">已写进 Word</span>}
                <span className={`ann-st ${it.status}`}>
                  {it.status === "open" ? "待交办" : it.status === "sent" ? "已交办" : "已核销"}
                </span>
                <span className="sp" />
                <button type="button" className="lk" onClick={() => void toggleStatus(it)}>
                  {it.status === "resolved" ? "重开" : "核销"}
                </button>
                <button type="button" className="icon-btn" aria-label="删除" onClick={() => void remove(it.id)}>
                  <Icon name="x" size={11} />
                </button>
              </div>
              {it.quote && <div className="ann-item-q">「{it.quote.replace(/\s+/g, " ").slice(0, 120)}」</div>}
              <div className="ann-item-c">{it.comment}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

export interface EditorMenuState {
  x: number;
  y: number;
  quote: string;
  anchor: string;
  hasSelection: boolean;
  targetEl: HTMLElement | null;
}

/** 编辑页面主题右键菜单：替代 WKWebView 原生英文菜单，聚焦双写批注 + 基础编辑 + 保存 */
export function EditorContextMenu({
  menu,
  supportsAnn,
  annCount,
  dirty,
  onClose,
  onAddAnn,
  onToggleAnn,
  onRefToChat,
  onSave,
  onError,
}: {
  menu: EditorMenuState;
  supportsAnn: boolean;
  annCount: number;
  dirty: boolean;
  onClose: () => void;
  onAddAnn: (sel: { quote: string; anchor: string }) => void;
  onToggleAnn: () => void;
  onRefToChat: (sel: { quote: string; anchor: string }) => void;
  onSave?: () => void;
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

  const vw = typeof window !== "undefined" ? window.innerWidth : 1200;
  const vh = typeof window !== "undefined" ? window.innerHeight : 800;
  const left = Math.max(8, Math.min(menu.x, vw - 196));
  const top = Math.max(8, Math.min(menu.y, vh - 300));

  function focusTarget() {
    menu.targetEl?.focus?.();
  }

  async function doCopy() {
    onClose();
    const txt = menu.quote;
    if (!txt) return;
    try {
      await navigator.clipboard.writeText(txt);
    } catch {
      focusTarget();
      document.execCommand?.("copy");
    }
  }

  async function doCut() {
    onClose();
    if (!menu.hasSelection) return;
    focusTarget();
    try {
      if (menu.quote) await navigator.clipboard.writeText(menu.quote);
    } catch { /* ignore */ }
    document.execCommand?.("delete");
  }

  async function doPaste() {
    onClose();
    focusTarget();
    try {
      const text = await navigator.clipboard.readText();
      if (!text) return;
      const el = menu.targetEl;
      if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
        const s = el.selectionStart ?? el.value.length;
        const e = el.selectionEnd ?? el.value.length;
        const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement.prototype : HTMLInputElement.prototype;
        const setter = Object.getOwnPropertyDescriptor(proto, "value")?.set;
        const next = el.value.slice(0, s) + text + el.value.slice(e);
        if (setter) setter.call(el, next);
        else el.value = next;
        el.setSelectionRange(s + text.length, s + text.length);
        el.dispatchEvent(new Event("input", { bubbles: true }));
        return;
      }
      document.execCommand?.("insertText", false, text);
    } catch {
      onError("粘贴失败，可直接按 ⌘V");
    }
  }

  function doSelectAll() {
    onClose();
    const el = menu.targetEl;
    if (el instanceof HTMLInputElement || el instanceof HTMLTextAreaElement) {
      el.focus();
      el.select();
      return;
    }
    focusTarget();
    document.execCommand?.("selectAll");
  }

  const selPayload = { quote: menu.quote, anchor: menu.anchor };

  return (
    <div
      ref={ref}
      className="msg-ctx-menu"
      style={{ left, top }}
      role="menu"
      onContextMenu={(e) => e.preventDefault()}
    >
      {supportsAnn && (
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            onClose();
            onAddAnn(selPayload);
          }}
        >
          <span>添加批注{menu.anchor ? `（${menu.anchor}）` : ""}</span>
        </button>
      )}
      <button
        type="button"
        role="menuitem"
        onClick={() => {
          onClose();
          onRefToChat(selPayload);
        }}
      >
        <span>引用到对话</span>
      </button>

      <div className="msg-ctx-sep" />

      <button type="button" role="menuitem" disabled={!menu.hasSelection} onClick={() => void doCut()}>
        <span>剪切</span>
      </button>
      <button type="button" role="menuitem" disabled={!menu.quote} onClick={() => void doCopy()}>
        <span>复制</span>
      </button>
      <button type="button" role="menuitem" onClick={() => void doPaste()}>
        <span>粘贴</span>
      </button>
      <button type="button" role="menuitem" onClick={doSelectAll}>
        <span>全选</span>
      </button>

      {(onSave || supportsAnn) && <div className="msg-ctx-sep" />}

      {onSave && (
        <button
          type="button"
          role="menuitem"
          disabled={!dirty}
          onClick={() => {
            onClose();
            onSave();
          }}
        >
          <span>保存（⌘S）</span>
        </button>
      )}
      {supportsAnn && (
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            onClose();
            onToggleAnn();
          }}
        >
          <span>批注栏{annCount > 0 ? `（${annCount}）` : ""}</span>
        </button>
      )}
    </div>
  );
}
