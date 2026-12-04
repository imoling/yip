// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// Office 原样预览 + 人机双写：Word 用 docx-preview、PPT 用 pptx-renderer 照原件排版，Excel 显示计算后的值。
// 划选文字加批注；双击一段就地改字（按原文写回，样式不动）；批注过的原文在文档里高亮。
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { api, BASE } from "../api";
import { useAnnPaint } from "../annHighlight";

export interface OfficeSel {
  quote: string;
  anchor: string;
  before: string;
  after: string;
}

interface OutlineItem { where: string; text: string }
interface GridCell { v: string; f?: string; nocache?: boolean }
interface GridSheet { name: string; cols: string[]; rows: GridCell[][]; truncated?: boolean }

type Kind = "docx" | "pptx" | "xlsx";

export function officeKind(rel: string): Kind | null {
  const l = rel.toLowerCase();
  if (l.endsWith(".docx")) return "docx";
  if (l.endsWith(".pptx")) return "pptx";
  if (l.endsWith(".xlsx") || l.endsWith(".xlsm")) return "xlsx";
  return null;
}

const q = (p: string, r: string) => `path=${encodeURIComponent(p)}&rel=${encodeURIComponent(r)}`;
const squash = (s: string) => s.replace(/\s+/g, "");

/** 把划选的字对回原文：先看在哪一段（outline），再取前后文，后端按这些定位 */
function placeQuote(outline: OutlineItem[], quote: string, hintBefore: string): { anchor: string; before: string; after: string } {
  const qq = squash(quote);
  if (!qq) return { anchor: "", before: "", after: "" };
  let hits = outline.filter((o) => squash(o.text).includes(qq));
  let pick: OutlineItem | undefined = hits[0];
  if (hits.length > 1) {
    // 前文按文档顺序对：渲染出来的前文 = outline 里前面几段 + 本段摘录前的字
    const hb = squash(hintBefore).slice(-16);
    const scored = hits.map((o) => {
      const idx = outline.indexOf(o);
      const here = squash(o.text);
      const j = here.indexOf(qq);
      const prev = outline.slice(Math.max(0, idx - 3), idx).map((x) => squash(x.text)).join("") + here.slice(0, j);
      let n = hb.length;
      while (n > 0 && !prev.endsWith(hb.slice(hb.length - n))) n--;
      return { o, n, exact: here === qq };
    });
    scored.sort((a, b) => b.n - a.n || Number(b.exact) - Number(a.exact));
    pick = scored[0].o;
    hits = scored.map((x) => x.o);
  }
  if (!pick) {
    // 跨段的选区：拿第一行定位
    const first = squash(quote.split("\n")[0]);
    pick = outline.find((o) => first && squash(o.text).includes(first));
    if (!pick) return { anchor: "", before: hintBefore.slice(-24), after: "" };
  }
  const t = pick.text;
  const i = t.indexOf(quote.trim());
  // 摘录在段首（常见：整段划选）时段内没有前文，用渲染出来的前文：原文重复时就靠它认是哪一处
  const inPara = i > 0 ? t.slice(Math.max(0, i - 24), i) : "";
  return {
    anchor: pick.where,
    before: inPara || hintBefore.slice(-24),
    after: i >= 0 ? t.slice(i + quote.trim().length, i + quote.trim().length + 24) : "",
  };
}

/** 选区前面紧挨着的几个字（渲染出来的 DOM 里取），原文重复时帮着认是哪一处 */
function textBefore(range: Range, root: HTMLElement, n = 24): string {
  const pre = document.createRange();
  pre.setStart(root, 0);
  try {
    pre.setEnd(range.startContainer, range.startOffset);
  } catch {
    return "";
  }
  const s = pre.toString();
  return s.slice(-n);
}

export function OfficeView({
  projectPath, rel, fsTick, annQuotes, focusAnn, onSelect, onEdited, onError, onOpenAnn,
}: {
  projectPath: string;
  rel: string;
  fsTick: number;
  annQuotes: { id: string; quote: string; status: string; before?: string }[];
  focusAnn: string | null;
  onSelect: (sel: OfficeSel | null) => void;
  onEdited: () => void;
  onError: (m: string) => void;
  onOpenAnn: (id: string) => void;
}) {
  const kind = officeKind(rel)!;
  const hostRef = useRef<HTMLDivElement>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const viewerRef = useRef<{ destroy: () => void } | null>(null);
  const mtimeRef = useRef<number>(0);
  const selfWrite = useRef(false);
  const [outline, setOutline] = useState<OutlineItem[]>([]);
  const [grid, setGrid] = useState<GridSheet[]>([]);
  const [sheet, setSheet] = useState(0);
  const [state, setState] = useState<"loading" | "ready" | "error">("loading");
  const [err, setErr] = useState("");
  const [renderTick, setRenderTick] = useState(0);
  const [edit, setEdit] = useState<{ el: HTMLElement; text: string; where: string; before: string; after: string; rect: DOMRect } | null>(null);
  const [saving, setSaving] = useState(false);

  // 读原件并渲染；文件没变（mtime 一样）就不重渲，滚动位置不跳
  const load = useCallback(async (force: boolean, keep = false) => {
    try {
      const token = window.__SA_TOKEN__;
      const r = await fetch(`${BASE}/api/projects/office/raw?${q(projectPath, rel)}`, {
        headers: token ? { authorization: `Bearer ${token}` } : {},
      });
      if (!r.ok) {
        const d = await r.json().catch(() => ({}));
        throw new Error((d as { detail?: string }).detail || `打不开：${r.status}`);
      }
      const mt = Number(r.headers.get("X-Mtime") || 0);
      if (!force && mt && mt === mtimeRef.current) return;
      mtimeRef.current = mt;
      const buf = await r.arrayBuffer();
      const keepTop = force && !keep ? 0 : scrollRef.current?.scrollTop || 0;  // 换文件回到开头，同一个文件刷新留在原处
      if (kind === "xlsx") {
        const g = await api<{ sheets: GridSheet[] }>(`/api/projects/office/grid?${q(projectPath, rel)}`);
        setGrid(g.sheets);
      } else {
        const host = hostRef.current;
        if (!host) return;
        viewerRef.current?.destroy();
        viewerRef.current = null;
        const fresh = document.createElement("div");
        if (kind === "docx") {
          const { renderAsync } = await import("docx-preview");
          await renderAsync(buf, fresh, undefined, {
            className: "dp", inWrapper: true, breakPages: true, ignoreLastRenderedPageBreak: false,
            renderHeaders: true, renderFooters: true, renderFootnotes: true, renderComments: false,
            experimental: true, useBase64URL: true,
          });
          host.replaceChildren(fresh);
        } else {
          const { PptxViewer, RECOMMENDED_ZIP_LIMITS } = await import("@aiden0z/pptx-renderer");
          host.replaceChildren(fresh);
          const v = await PptxViewer.open(buf, fresh, {
            zipLimits: { ...RECOMMENDED_ZIP_LIMITS, maxTotalUncompressedBytes: 1.5e9, maxEntryUncompressedBytes: 6e8, maxMediaBytes: 1.5e9 },
            pdfjs: false, lazyMedia: true, lazySlides: true, fitMode: "contain",
            scrollContainer: scrollRef.current || undefined,
            listOptions: { windowed: true, initialSlides: 3, batchSize: 3 },
            onSlideRendered: () => setRenderTick((n) => n + 1),
          });
          viewerRef.current = v;
        }
      }
      api<{ items: OutlineItem[] }>(`/api/projects/office/outline?${q(projectPath, rel)}`)
        .then((o) => setOutline(o.items))
        .catch(() => setOutline([]));
      setState("ready");
      setErr("");
      requestAnimationFrame(() => {
        if (scrollRef.current) scrollRef.current.scrollTop = keepTop;
        setRenderTick((n) => n + 1);
      });
    } catch (e) {
      setState("error");
      setErr((e as Error).message);
    }
  }, [projectPath, rel, kind]);

  useEffect(() => {
    setState("loading");
    setEdit(null);
    mtimeRef.current = 0;
    setSheet(0);
    void load(true);
    return () => {
      viewerRef.current?.destroy();
      viewerRef.current = null;
    };
  }, [load]);

  // Word 纸张按右栏宽度缩放：A4 有 794 像素宽，右栏常常没这么宽，不缩就被裁掉半截
  useEffect(() => {
    if (kind !== "docx" || state !== "ready") return;
    const host = hostRef.current;
    const box = scrollRef.current;
    if (!host || !box) return;
    const fit = () => {
      const sec = host.querySelector("section.dp") as HTMLElement | null;
      const inner = host.firstElementChild as HTMLElement | null;
      if (!sec || !inner) return;
      inner.style.transform = "";
      inner.style.width = "";
      inner.style.marginLeft = "";
      host.style.height = "";
      const w = sec.offsetWidth;
      const avail = box.clientWidth - 24;
      const k = w > avail && w > 0 ? Math.max(0.35, avail / w) : 1;
      if (k < 1) {
        // 用 transform 缩放：坐标、选区、双击都按缩放后的位置算。
        // 先把内层撑到纸张宽，从左上角缩，再左右居中；外层高度跟着缩，滚动条才对
        inner.style.width = `${w}px`;
        inner.style.transformOrigin = "top left";
        inner.style.transform = `scale(${k})`;
        inner.style.marginLeft = `${Math.max(0, (box.clientWidth - w * k) / 2)}px`;
        host.style.height = `${inner.offsetHeight * k + 56}px`;
      }
    };
    fit();
    const ro = new ResizeObserver(() => fit());
    ro.observe(box);
    return () => ro.disconnect();
  }, [kind, state, renderTick]);

  // 队员或别的应用改了文件：自动重渲（自己刚存的那次也重渲，拿到新的 mtime）
  useEffect(() => {
    if (fsTick > 0 && !edit) void load(selfWrite.current, true);
    selfWrite.current = false;
  }, [fsTick]); // eslint-disable-line react-hooks/exhaustive-deps

  // 批注高亮：CSS Highlight 画在原文上，不动文档的 DOM；审阅模式里由外层自己画，这里传空
  const { hit, scrollTo } = useAnnPaint(scrollRef, annQuotes, focusAnn, annQuotes.length > 0 && state === "ready");
  useEffect(() => {
    if (focusAnn) scrollTo(focusAnn);
  }, [focusAnn, scrollTo]);

  function onMouseUp() {
    const s = window.getSelection();
    const root = scrollRef.current;
    if (!s || s.isCollapsed || !root || !s.rangeCount) {
      onSelect(null);
      return;
    }
    const range = s.getRangeAt(0);
    if (!root.contains(range.commonAncestorContainer)) return;
    const quote = s.toString().trim();
    if (quote.length < 2) {
      onSelect(null);
      return;
    }
    const hint = textBefore(range, root);
    if (kind === "xlsx") {
      const td = (range.startContainer.parentElement as HTMLElement | null)?.closest("td[data-cell]") as HTMLElement | null;
      onSelect({ quote: quote.slice(0, 400), anchor: td?.dataset.cell || "", before: "", after: "" });
      return;
    }
    const p = placeQuote(outline, quote, hint);
    onSelect({ quote: quote.slice(0, 400), ...p });
  }

  // 双击一段：在原位弹一个输入框改这段字
  function onDoubleClick(e: React.MouseEvent) {
    const t = e.target as HTMLElement;
    const root = scrollRef.current;
    if (!root) return;
    const onAnn = hit(e.clientX, e.clientY);
    if (onAnn) {
      onOpenAnn(onAnn);
      return;
    }
    let el: HTMLElement | null;
    if (kind === "xlsx") el = t.closest("td[data-cell]");
    else if (kind === "pptx") {
      // pptx-renderer 一段是一个 div，里面一串 span：取 span 的父级当这一段
      const sp = t.closest("span");
      el = (sp?.parentElement as HTMLElement | null) || null;
      if (el && el.querySelector("div, p, svg, img")) el = sp as HTMLElement | null;
    } else el = t.closest("p, li, td, th, h1, h2, h3, h4, h5, h6") as HTMLElement | null;
    if (!el || !root.contains(el)) return;
    const text = (el.innerText || "").replace(/ /g, " ").replace(/\n+$/, "");
    if (!text.trim()) return;
    window.getSelection()?.removeAllRanges();
    onSelect(null);
    let where = "";
    let before = "";
    let after = "";
    if (kind === "xlsx") {
      where = el.dataset.cell || "";
      const g = grid[sheet]?.rows;
      const [ri, ci] = (el.dataset.rc || "").split(",").map(Number);
      if (g?.[ri]?.[ci]?.f) {
        onError("公式格在 Excel 里改；这里只改普通单元格");
        return;
      }
    } else {
      const range = document.createRange();
      range.selectNodeContents(el);
      const hint = textBefore(range, root);
      ({ anchor: where, before, after } = placeQuote(outline, text, hint));
      if (!where) {
        onError("这段在原文里对不上，可能是页眉页脚或自动编号，用 Word 改");
        return;
      }
    }
    setEdit({ el, text, where, before, after, rect: el.getBoundingClientRect() });
  }

  async function commit(next: string) {
    if (!edit) return;
    const cur = edit;
    if (next === cur.text) {
      setEdit(null);
      return;
    }
    setSaving(true);
    try {
      const r = await api<{ conflict?: boolean; changed: number; results: { ok: boolean; error?: string }[] }>(
        "/api/projects/office/edit",
        { body: { path: projectPath, rel, expected_mtime: mtimeRef.current || null,
          edits: [{ quote: cur.text.trim(), new: next.trim(), where: cur.where, before: cur.before, after: cur.after }] } },
      );
      if (r.conflict) {
        onError("文件刚被改过，已载入新版，再改一次");
        setEdit(null);
        void load(true, true);
        return;
      }
      if (!r.changed) {
        onError(`没改成：${r.results[0]?.error || "原文对不上"}`);
        return;
      }
      selfWrite.current = true;
      setEdit(null);
      onEdited();
      void load(true, true);
    } catch (e) {
      onError(`保存失败：${(e as Error).message}`);
    } finally {
      setSaving(false);
    }
  }

  const sh = grid[sheet];
  const editBox = useMemo(() => {
    if (!edit || !scrollRef.current) return null;
    const box = scrollRef.current.getBoundingClientRect();
    return {
      left: Math.max(8, edit.rect.left - box.left + scrollRef.current.scrollLeft - 4),
      top: edit.rect.top - box.top + scrollRef.current.scrollTop - 4,
      width: Math.max(220, Math.min(edit.rect.width + 8, box.width - 16)),
    };
  }, [edit]);

  return (
    <div className={`ov ov-${kind}`}>
      {kind === "xlsx" && grid.length > 1 && (
        <div className="ov-tabs" role="tablist">
          {grid.map((g, i) => (
            <button key={g.name} role="tab" className={i === sheet ? "on" : ""} onClick={() => setSheet(i)}>{g.name}</button>
          ))}
        </div>
      )}
      <div className="ov-scroll" ref={scrollRef} onMouseUp={onMouseUp} onDoubleClick={onDoubleClick}>
        {state === "loading" && <div className="st-pad note">正在打开…</div>}
        {state === "error" && <div className="st-pad note bad">{err}</div>}
        {kind !== "xlsx" && <div ref={hostRef} className="ov-host" />}
        {kind === "xlsx" && sh && (
          <div className="ov-grid-wrap">
            <table className="ov-grid">
              <thead>
                <tr><th className="rh" />{sh.cols.map((c) => <th key={c}>{c}</th>)}</tr>
              </thead>
              <tbody>
                {sh.rows.map((row, ri) => (
                  <tr key={ri}>
                    <th className="rh">{ri + 1}</th>
                    {sh.cols.map((c, ci) => {
                      const cell = row[ci];
                      return (
                        <td
                          key={c}
                          data-cell={`${sh.name}!${c}${ri + 1}`}
                          data-rc={`${ri},${ci}`}
                          className={cell?.f ? (cell.nocache ? "fx nocache" : "fx") : /^-?[\d,.]+%?$/.test(cell?.v || "") ? "num" : ""}
                          title={cell?.f ? (cell.nocache ? `${cell.f}（还没算过，用 Excel 打开存一次就有值）` : cell.f) : undefined}
                        >
                          {cell?.v}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
            {sh.truncated && <div className="note ov-more">只显示前 300 行、40 列，其余用 Excel 看</div>}
          </div>
        )}
        {edit && editBox && (
          <InlineEdit
            text={edit.text}
            box={editBox}
            saving={saving}
            onCancel={() => setEdit(null)}
            onCommit={(t) => void commit(t)}
          />
        )}
      </div>
    </div>
  );
}

function InlineEdit({ text, box, saving, onCancel, onCommit }: {
  text: string;
  box: { left: number; top: number; width: number };
  saving: boolean;
  onCancel: () => void;
  onCommit: (t: string) => void;
}) {
  const [v, setV] = useState(text);
  const ref = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.focus();
    el.select();
  }, []);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = `${Math.min(el.scrollHeight + 2, 320)}px`;
  }, [v]);
  return (
    <div className="ov-edit" style={{ left: box.left, top: box.top, width: box.width }} onMouseUp={(e) => e.stopPropagation()} onDoubleClick={(e) => e.stopPropagation()}>
      <textarea
        ref={ref}
        value={v}
        disabled={saving}
        onChange={(e) => setV(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Escape") {
            e.preventDefault();
            onCancel();
          } else if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
            e.preventDefault();
            onCommit(v);
          }
        }}
      />
      <div className="ov-edit-bar">
        <span className="note">{saving ? "正在保存…" : "格式不变"}</span>
        <span className="sp" />
        <button type="button" className="btn sm" disabled={saving} onClick={onCancel}>取消</button>
        <button type="button" className="btn sm p" disabled={saving || v === text} onClick={() => onCommit(v)}>保存</button>
      </div>
    </div>
  );
}
