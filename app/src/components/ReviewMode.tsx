// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 审阅模式：文档铺满主窗口，左边是原样的大页面，右边是批注边栏。
// 划词就地弹批注框，回车记下；点批注跳到原文，点原文高亮跳到批注；J / K 上下条，E 核销，Esc 退出。
// Word / PPT / Excel / PDF / Markdown 走同一套：文档区只管显示和划选，批注的增删改都在这里。
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api } from "../api";
import { useAnnPaint } from "../annHighlight";
import type { DocAnnotation } from "./AnnotationDrawer";
import { Icon } from "./Icon";
import { OfficeView, officeKind } from "./OfficeView";
import { PdfView } from "./PdfView";
import { Markdown } from "./Markdown";

type Sel = { quote: string; anchor: string; before?: string; after?: string };

const q = (p: string, r: string) => `path=${encodeURIComponent(p)}&rel=${encodeURIComponent(r)}`;

export function ReviewMode({ projectPath, rel, fsTick, sending, onSendPrompt, onClose, onError, onChanged }: {
  projectPath: string;
  rel: string;
  fsTick: number;
  sending: boolean;
  onSendPrompt: (prompt: string) => Promise<boolean>;
  onClose: () => void;
  onError: (m: string) => void;
  onChanged: () => void;
}) {
  const lower = rel.toLowerCase();
  const kind = officeKind(rel) || (lower.endsWith(".pdf") ? "pdf" : /\.(md|markdown)$/.test(lower) ? "md" : null);
  const isWord = kind === "docx";
  const docRef = useRef<HTMLDivElement>(null);
  const railRef = useRef<HTMLDivElement>(null);
  const [anns, setAnns] = useState<DocAnnotation[]>([]);
  const [focus, setFocus] = useState<string | null>(null);
  const [sel, setSel] = useState<Sel | null>(null);
  const [pop, setPop] = useState<{ x: number; y: number } | null>(null);
  const [adding, setAdding] = useState<Sel | null>(null);
  const [filter, setFilter] = useState<"todo" | "all">("todo");
  const [busy, setBusy] = useState("");
  const [wordCount, setWordCount] = useState(0);
  const [mdText, setMdText] = useState("");

  const load = useCallback(() => {
    api<{ items: DocAnnotation[] }>(`/api/projects/annotations?${q(projectPath, rel)}`)
      .then((r) => { setAnns(r.items || []); onChanged(); })
      .catch((e) => onError((e as Error).message));
  }, [projectPath, rel, onError, onChanged]);
  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    if (!isWord) return;
    api<{ items: { word_id: string }[] }>(`/api/projects/office/comments?${q(projectPath, rel)}`)
      .then((r) => {
        const have = new Set(anns.map((a) => a.word_id).filter(Boolean));
        setWordCount(r.items.filter((x) => !have.has(x.word_id)).length);
      })
      .catch(() => setWordCount(0));
  }, [isWord, projectPath, rel, anns, fsTick]);

  useEffect(() => {
    if (kind !== "md") return;
    api<{ content: string }>(`/api/projects/file?${q(projectPath, rel)}`)
      .then((r) => setMdText(r.content.replace(/^<!--\s*yip-project-context:[^>]+-->\s*\n?/, "")))
      .catch((e) => onError((e as Error).message));
  }, [kind, projectPath, rel, fsTick, onError]);

  const shown = useMemo(
    () => anns.filter((a) => filter === "all" || a.status !== "resolved"),
    [anns, filter],
  );
  const { ranges, tick, hit, scrollTo } = useAnnPaint(docRef, anns, focus);

  // 批注卡片跟原文对齐：按原文在文档里的高度排，挤了就往下推
  const [tops, setTops] = useState<Record<string, number>>({});
  const railScroll = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const d = docRef.current?.querySelector(".ov-scroll, .pdf-scroll, .rv-md-scroll") as HTMLElement | null;
    const rail = railScroll.current;
    if (!d || !rail) return;
    const align = () => {
      const db = d.getBoundingClientRect();
      // 边栏顶上有一条筛选、正在写的批注框：卡片的 0 点比文档的 0 点低这么多，要扣掉
      const shift = rail.getBoundingClientRect().top - db.top;
      const out: Record<string, number> = {};
      let floor = 8;
      const items = shown
        .map((a) => ({ a, r: ranges.current.get(a.id) }))
        .map(({ a, r }) => ({ a, y: r ? r.getBoundingClientRect().top - db.top + d.scrollTop - shift - 6 : Number.POSITIVE_INFINITY }))
        .sort((x, y) => x.y - y.y);
      for (const { a, y } of items) {
        const h = (rail.querySelector(`[data-id="${a.id}"]`) as HTMLElement | null)?.offsetHeight || 72;
        const top = Number.isFinite(y) ? Math.max(floor, y) : floor;
        out[a.id] = top;
        floor = top + h + 8;
      }
      setTops(out);
      rail.style.setProperty("--rail-h", `${Math.max(floor, d.scrollHeight)}px`);
    };
    align();
    const sync = () => { rail.scrollTop = d.scrollTop; };
    d.addEventListener("scroll", sync, { passive: true });
    return () => d.removeEventListener("scroll", sync);
  }, [shown, tick, ranges]);

  // 划词：在选区旁边弹一个小按钮，点一下或按回车开始写批注
  const onSelect = useCallback((s: Sel | null) => {
    setSel(s);
    if (!s) { setPop(null); return; }
    const r = window.getSelection()?.rangeCount ? window.getSelection()!.getRangeAt(0).getBoundingClientRect() : null;
    const host = docRef.current?.getBoundingClientRect();
    if (r && host) setPop({ x: Math.min(r.right - host.left, host.width - 140), y: r.bottom - host.top + 6 });
  }, []);

  // Markdown：没有后端 outline，直接用选区和前后文
  function onMdUp() {
    const s = window.getSelection();
    const root = docRef.current;
    if (!s || s.isCollapsed || !root || !s.rangeCount || !root.contains(s.getRangeAt(0).commonAncestorContainer)) return onSelect(null);
    const quote = s.toString().trim();
    if (quote.length < 2) return onSelect(null);
    const i = mdText.indexOf(quote.split("\n")[0]);
    const line = i >= 0 ? mdText.slice(0, i).split("\n").length : 0;
    onSelect({ quote: quote.slice(0, 400), anchor: line ? `第 ${line} 行` : "",
      before: i > 0 ? mdText.slice(Math.max(0, i - 24), i) : "", after: i >= 0 ? mdText.slice(i + quote.length, i + quote.length + 24) : "" });
  }

  function onDocClick(e: React.MouseEvent) {
    if (window.getSelection()?.toString()) return;
    const id = hit(e.clientX, e.clientY);
    if (id) {
      setFocus(id);
      railRef.current?.querySelector(`[data-id="${id}"] textarea, [data-id="${id}"]`)?.scrollIntoView({ block: "nearest" });
    }
  }

  async function addAnn(comment: string) {
    if (!adding) return;
    setBusy("add");
    try {
      const r = await api<{ item: DocAnnotation }>("/api/projects/annotations", {
        body: { path: projectPath, rel, ...adding, comment },
      });
      setAdding(null);
      setSel(null);
      setPop(null);
      window.getSelection()?.removeAllRanges();
      load();
      setFocus(r.item.id);
    } catch (e) {
      onError(`记批注失败：${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  }

  async function patch(a: DocAnnotation, body: Record<string, unknown>) {
    try {
      await api(`/api/projects/annotations/${a.id}`, { method: "PATCH", body: { path: projectPath, rel, ...body } });
      load();
    } catch (e) {
      onError((e as Error).message);
    }
  }

  async function remove(a: DocAnnotation) {
    try {
      await api(`/api/projects/annotations/${a.id}?${q(projectPath, rel)}`, { method: "DELETE" });
      if (focus === a.id) setFocus(null);
      load();
    } catch (e) {
      onError((e as Error).message);
    }
  }

  const open = anns.filter((a) => a.status === "open");
  async function handoff() {
    if (!open.length || busy || sending) return;
    setBusy("handoff");
    try {
      const r = await api<{ prompt: string }>("/api/projects/annotations/handoff", { body: { path: projectPath, rel, ids: open.map((x) => x.id) } });
      await onSendPrompt(r.prompt);
      load();
    } catch (e) {
      onError(`交给队员失败：${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  }

  async function wordIn() {
    setBusy("in");
    try {
      await api("/api/projects/office/comments/import", { body: { path: projectPath, rel } });
      load();
    } catch (e) {
      onError(`收批注失败：${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  }

  async function wordOut() {
    setBusy("out");
    try {
      const r = await api<{ count: number; failed: { error: string }[] }>("/api/projects/office/comments/export", { body: { path: projectPath, rel } });
      load();
      if (r.failed.length) onError(`写进 Word ${r.count} 条，${r.failed.length} 条对不上原文：${r.failed[0].error}`);
    } catch (e) {
      onError(`写进 Word 失败：${(e as Error).message}`);
    } finally {
      setBusy("");
    }
  }

  // 键盘：J / K 上下一条，E 核销，Delete 删掉，Esc 先收起正在写的、再退出
  const order = useMemo(() => [...shown].sort((a, b) => (tops[a.id] ?? 1e9) - (tops[b.id] ?? 1e9)).map((a) => a.id), [shown, tops]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.defaultPrevented) return;
      const t = e.target as HTMLElement | null;
      const typing = !!t && (t.tagName === "TEXTAREA" || t.tagName === "INPUT" || t.isContentEditable);
      if (e.key === "Escape") {
        if (typing || adding || pop) return;  // 输入框自己处理 Esc
        e.preventDefault();
        onClose();
        return;
      }
      if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === "Enter" && sel && pop) {
        e.preventDefault();
        setAdding(sel);
        setPop(null);
        return;
      }
      const i = focus ? order.indexOf(focus) : -1;
      if (e.key === "j" || e.key === "k") {
        e.preventDefault();
        const next = order[e.key === "j" ? Math.min(order.length - 1, i + 1) : Math.max(0, i - 1 < 0 ? 0 : i - 1)];
        if (next) { setFocus(next); scrollTo(next); }
      } else if (e.key === "e" && focus) {
        const a = anns.find((x) => x.id === focus);
        if (a) { e.preventDefault(); void patch(a, { status: a.status === "resolved" ? "open" : "resolved" }); }
      } else if ((e.key === "Backspace" || e.key === "Delete") && focus) {
        const a = anns.find((x) => x.id === focus);
        if (a) { e.preventDefault(); void remove(a); }
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }); // 每次渲染重绑：拿最新的 focus、order

  const name = rel.split("/").pop() || rel;
  const done = anns.filter((a) => a.status === "resolved").length;
  const sent = anns.filter((a) => a.status === "sent").length;

  return (
    <div className="rv" role="dialog" aria-modal="true" aria-label={`审阅 ${name}`}>
      <header className="rv-bar">
        <button type="button" className="rv-back" onClick={onClose} title="Esc">
          <Icon name="back" size={15} />
          <span>退出审阅</span>
        </button>
        <b className="rv-name" title={rel}>{name}</b>
        <span className="sp" />
        {kind && kind !== "md" && kind !== "pdf" && <span className="note">双击改字</span>}
        <button
          type="button"
          className="btn sm"
          onClick={() => api("/api/projects/reveal", { body: { path: projectPath, rel, open: true } }).catch((e) => onError((e as Error).message))}
        >
          用本机应用打开
        </button>
      </header>
      <div className="rv-body">
        <div className="rv-doc" ref={docRef} onClick={onDocClick}>
          {kind === "pdf" ? (
            <PdfView url={`/api/projects/office/raw?${q(projectPath, rel)}`} fsTick={fsTick} onSelect={onSelect} />
          ) : kind === "md" ? (
            <div className="rv-md-scroll" onMouseUp={onMdUp}>
              <article className="rv-md st-paper"><Markdown text={mdText} /></article>
            </div>
          ) : kind ? (
            <OfficeView
              projectPath={projectPath}
              rel={rel}
              fsTick={fsTick}
              annQuotes={[]}
              focusAnn={null}
              onSelect={onSelect}
              onEdited={() => {}}
              onError={onError}
              onOpenAnn={(id) => setFocus(id)}
            />
          ) : (
            <div className="st-pad note">这类文件不能审阅</div>
          )}
          {pop && sel && !adding && (
            <button
              type="button"
              className="rv-pop"
              style={{ left: pop.x, top: pop.y }}
              onMouseDown={(e) => e.preventDefault()}
              onClick={() => { setAdding(sel); setPop(null); }}
            >
              <Icon name="plus" size={12} />
              <span>批注</span>
              <kbd>↵</kbd>
            </button>
          )}
        </div>
        <aside className="rv-rail" ref={railRef}>
          <div className="rv-rail-head">
            <div className="st-seg">
              <button className={filter === "todo" ? "on" : ""} onClick={() => setFilter("todo")}>待处理 {anns.length - done}</button>
              <button className={filter === "all" ? "on" : ""} onClick={() => setFilter("all")}>全部 {anns.length}</button>
            </div>
            <span className="sp" />
            {isWord && wordCount > 0 && (
              <button type="button" className="st-btn-lite" disabled={!!busy} onClick={() => void wordIn()}>收进 Word 里的 {wordCount} 条</button>
            )}
          </div>
          {adding && (
            <Composer sel={adding} busy={busy === "add"} onCancel={() => setAdding(null)} onSubmit={(c) => void addAnn(c)} />
          )}
          <div className="rv-rail-scroll" ref={railScroll}>
            {shown.length === 0 && !adding ? (
              <div className="rv-empty">
                <Icon name="edit" size={22} />
                <b>划选文字，写下要怎么改</b>
                <span>攒齐了一起交给队员；按 J / K 在批注间跳</span>
              </div>
            ) : (
              <div className="rv-rail-track">
                {shown.map((a) => (
                  <Card
                    key={a.id}
                    a={a}
                    top={tops[a.id]}
                    focused={focus === a.id}
                    located={ranges.current.has(a.id)}
                    onFocus={() => { setFocus(a.id); scrollTo(a.id); }}
                    onSave={(c) => void patch(a, { comment: c })}
                    onToggle={() => void patch(a, { status: a.status === "resolved" ? "open" : "resolved" })}
                    onRemove={() => void remove(a)}
                  />
                ))}
              </div>
            )}
          </div>
          <footer className="rv-rail-foot">
            {isWord && anns.some((a) => a.status !== "resolved" && !a.word_id) && (
              <button type="button" className="btn sm" disabled={!!busy} title="用 Word / WPS 打开能在右边看到" onClick={() => void wordOut()}>
                {busy === "out" ? "正在写…" : "写进 Word 批注"}
              </button>
            )}
            <span className="sp" />
            {sent > 0 && <span className="note">{sent} 条已交给队员</span>}
            <button type="button" className="btn sm p" disabled={!open.length || !!busy || sending} onClick={() => void handoff()}>
              {busy === "handoff" ? "正在交给队员…" : `交给队员改 ${open.length || ""}`}
            </button>
          </footer>
        </aside>
      </div>
    </div>
  );
}

function Composer({ sel, busy, onCancel, onSubmit }: { sel: Sel; busy: boolean; onCancel: () => void; onSubmit: (c: string) => void }) {
  const [v, setV] = useState("");
  return (
    <div className="rv-composer">
      <div className="rv-quote">
        {sel.anchor && <span className="ann-loc">{sel.anchor}</span>}
        <span>「{sel.quote.replace(/\s+/g, " ").slice(0, 80)}」</span>
      </div>
      <textarea
        autoFocus
        value={v}
        placeholder="这里要怎么改"
        disabled={busy}
        onChange={(e) => setV(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") { e.preventDefault(); onCancel(); }
          else if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            if (v.trim()) onSubmit(v.trim());
          }
        }}
      />
      <div className="rv-composer-bar">
        <button type="button" className="btn sm" onClick={onCancel}>取消</button>
        <button type="button" className="btn sm p" disabled={busy || !v.trim()} onClick={() => onSubmit(v.trim())}>{busy ? "正在记…" : "记下"}</button>
      </div>
    </div>
  );
}

function Card({ a, top, focused, located, onFocus, onSave, onToggle, onRemove }: {
  a: DocAnnotation; top?: number; focused: boolean; located: boolean;
  onFocus: () => void; onSave: (c: string) => void; onToggle: () => void; onRemove: () => void;
}) {
  const [edit, setEdit] = useState(false);
  const [v, setV] = useState(a.comment);
  useEffect(() => setV(a.comment), [a.comment]);
  return (
    <div
      data-id={a.id}
      className={`rv-card ${a.status} ${focused ? "focus" : ""}`}
      style={top !== undefined ? { top } : undefined}
      onClick={(e) => { if (!(e.target as HTMLElement).closest("button, textarea")) onFocus(); }}
    >
      <div className="rv-card-top">
        {a.anchor && <span className="ann-loc">{a.anchor}</span>}
        {a.author && <span className="ann-who">{a.author}</span>}
        {!located && a.status !== "resolved" && <span className="ann-who" title="原文可能被改掉了">原文没找到</span>}
        <span className="sp" />
        <span className={`ann-st ${a.status}`}>{a.status === "open" ? "待交" : a.status === "sent" ? "已交" : "已核销"}</span>
      </div>
      {a.quote && <div className="rv-card-q">「{a.quote.replace(/\s+/g, " ").slice(0, 60)}」</div>}
      {edit ? (
        <textarea
          autoFocus
          className="rv-card-edit"
          value={v}
          onChange={(e) => setV(e.target.value)}
          onBlur={() => { setEdit(false); if (v.trim() && v.trim() !== a.comment) onSave(v.trim()); }}
          onKeyDown={(e) => {
            if (e.key === "Escape") { e.preventDefault(); setV(a.comment); setEdit(false); }
            else if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) { e.preventDefault(); (e.target as HTMLTextAreaElement).blur(); }
          }}
        />
      ) : (
        <div className="rv-card-c" onDoubleClick={() => setEdit(true)}>{a.comment}</div>
      )}
      {focused && (
        <div className="rv-card-act">
          <button type="button" className="lk" onClick={() => setEdit(true)}>改</button>
          <button type="button" className="lk" onClick={onToggle}>{a.status === "resolved" ? "重开" : "核销"} <kbd>E</kbd></button>
          <span className="sp" />
          <button type="button" className="icon-btn" aria-label="删除" onClick={onRemove}><Icon name="trash" size={13} /></button>
        </div>
      )}
    </div>
  );
}
