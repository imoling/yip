// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 批注高亮：在渲染好的文档里找到每条批注的原文，用 CSS Highlight 接口标出来。
// 不往文档里插 <mark>：Tiptap、React 渲染的表格、pdf.js 文字层都归别人管，改它们的 DOM 迟早出事。
// 找原文时忽略空白（docx-preview、pdf.js 会把一句话拆成好几段、插空格），原文重复时用前文认是哪一处。
import { useCallback, useEffect, useRef, useState } from "react";

export interface AnnLike {
  id: string;
  quote: string;
  status: string;
  before?: string;
}

const squash = (s: string) => s.replace(/\s+/g, "");

interface TextIndex {
  nodes: Text[];
  /** 去掉空白后的全文 */
  flat: string;
  /** flat 里每个字对应哪个文字节点、节点里第几个字 */
  map: Int32Array;
  mapOff: Int32Array;
}

function indexText(root: Node): TextIndex {
  const nodes: Text[] = [];
  const chars: string[] = [];
  const nodeIdx: number[] = [];
  const offs: number[] = [];
  const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, {
    acceptNode: (n) => {
      const p = (n as Text).parentElement;
      if (!p || p.closest("textarea, .ov-edit, .rv-composer, script, style")) return NodeFilter.FILTER_REJECT;
      return NodeFilter.FILTER_ACCEPT;
    },
  });
  while (w.nextNode()) {
    const t = w.currentNode as Text;
    const k = nodes.length;
    nodes.push(t);
    const d = t.data;
    for (let i = 0; i < d.length; i++) {
      const c = d[i];
      if (/\s/.test(c)) continue;
      chars.push(c);
      nodeIdx.push(k);
      offs.push(i);
    }
  }
  return { nodes, flat: chars.join(""), map: Int32Array.from(nodeIdx), mapOff: Int32Array.from(offs) };
}

function rangeAt(ix: TextIndex, start: number, len: number): Range | null {
  if (len <= 0 || start < 0 || start + len > ix.flat.length) return null;
  const r = document.createRange();
  try {
    r.setStart(ix.nodes[ix.map[start]], ix.mapOff[start]);
    const e = start + len - 1;
    r.setEnd(ix.nodes[ix.map[e]], ix.mapOff[e] + 1);
  } catch {
    return null;
  }
  return r;
}

/** 在 root 里给每条批注找一段原文；找不到的不进结果（原文被改掉了） */
export function locate(root: Node, anns: AnnLike[]): Map<string, Range> {
  const out = new Map<string, Range>();
  if (!anns.length) return out;
  const ix = indexText(root);
  if (!ix.flat) return out;
  for (const a of anns) {
    // 跨段的批注只认第一行，太长的只认前 80 个字：够定位，又不怕中间被改了一个字就找不到
    let q = squash(a.quote.split("\n")[0]).slice(0, 80);
    if (q.length < 2) continue;
    let hits: number[] = [];
    for (let i = ix.flat.indexOf(q); i >= 0; i = ix.flat.indexOf(q, i + 1)) hits.push(i);
    if (!hits.length && q.length > 12) {
      // 原文中间改过几个字：退一步只认开头
      q = q.slice(0, 12);
      for (let i = ix.flat.indexOf(q); i >= 0; i = ix.flat.indexOf(q, i + 1)) hits.push(i);
    }
    if (!hits.length) continue;
    if (hits.length > 1 && a.before) {
      const b = squash(a.before).slice(-16);
      const scored = hits.map((h) => {
        let n = b.length;
        while (n > 0 && !ix.flat.slice(0, h).endsWith(b.slice(b.length - n))) n--;
        return { h, n };
      });
      scored.sort((x, y) => y.n - x.n);
      hits = [scored[0].h];
    }
    const r = rangeAt(ix, hits[0], q.length);
    if (r) out.set(a.id, r);
  }
  return out;
}

// ---------- 画出来：全局几块 Highlight，按实例合并（右栏和审阅浮层可能同时开着） ----------
type Painted = { ranges: Map<string, Range>; status: Map<string, string>; focus: string | null };
const PAINTED = new Map<string, Painted>();

function repaint() {
  const reg = (globalThis as { CSS?: { highlights?: Map<string, unknown> } }).CSS?.highlights;
  const H = (globalThis as { Highlight?: new (...r: Range[]) => unknown }).Highlight;
  if (!reg || !H) return;  // 老系统没有这个接口：不高亮，别的照常
  const open: Range[] = [];
  const sent: Range[] = [];
  const focus: Range[] = [];
  for (const p of PAINTED.values()) {
    for (const [id, r] of p.ranges) {
      if (id === p.focus) focus.push(r);
      else if (p.status.get(id) === "sent") sent.push(r);
      else open.push(r);
    }
  }
  reg.set("yip-ann", new H(...open));
  reg.set("yip-ann-sent", new H(...sent));
  reg.set("yip-ann-focus", new H(...focus));
}

/**
 * 跟着文档变化重新找、重新画：文档异步渲染、队员改了文件、PDF 滚到新的一页，都会重来一遍。
 * 返回找到的位置和一个计数（变了就加一，给批注边栏对齐用）。
 */
export function useAnnPaint(rootRef: React.RefObject<HTMLElement>, anns: AnnLike[], focus: string | null, enabled = true) {
  const key = useRef(`p${Math.random().toString(36).slice(2)}`).current;
  const ranges = useRef<Map<string, Range>>(new Map());
  const [tick, setTick] = useState(0);
  const annsRef = useRef(anns);
  annsRef.current = anns;
  const focusRef = useRef(focus);
  focusRef.current = focus;
  const sig = anns.map((a) => `${a.id}:${a.status}:${a.quote.length}`).join("|");

  const run = useCallback(() => {
    const root = rootRef.current;
    if (!root || !enabled) {
      PAINTED.delete(key);
      repaint();
      return;
    }
    const list = annsRef.current.filter((a) => a.status !== "resolved");
    ranges.current = locate(root, list);
    PAINTED.set(key, { ranges: ranges.current, status: new Map(list.map((a) => [a.id, a.status])), focus: focusRef.current });
    repaint();
    setTick((n) => n + 1);
  }, [rootRef, key, enabled]);

  useEffect(() => {
    run();
  }, [run, sig]);

  useEffect(() => {
    const p = PAINTED.get(key);
    if (p) {
      p.focus = focus;
      repaint();
    }
  }, [focus, key]);

  useEffect(() => {
    const root = rootRef.current;
    if (!root || !enabled) return;
    let t = 0;
    const later = () => {
      window.clearTimeout(t);
      t = window.setTimeout(run, 180);
    };
    const mo = new MutationObserver(later);
    mo.observe(root, { childList: true, subtree: true, characterData: true });
    const ro = new ResizeObserver(later);
    ro.observe(root);
    return () => {
      window.clearTimeout(t);
      mo.disconnect();
      ro.disconnect();
    };
  }, [rootRef, run, enabled]);

  useEffect(() => () => {
    PAINTED.delete(key);
    repaint();
  }, [key]);

  /** 鼠标点到的位置落在哪条批注上 */
  const hit = useCallback((x: number, y: number): string | null => {
    const d = document as Document & { caretRangeFromPoint?: (x: number, y: number) => Range | null };
    const c = d.caretRangeFromPoint?.(x, y);
    if (!c) return null;
    for (const [id, r] of ranges.current) {
      try {
        if (r.isPointInRange(c.startContainer, c.startOffset)) return id;
      } catch { /* 不在同一棵树里 */ }
    }
    return null;
  }, []);

  /** 滚到某条批注的原文 */
  const scrollTo = useCallback((id: string) => {
    const r = ranges.current.get(id);
    if (!r) return false;
    let el: HTMLElement | null = (r.startContainer.parentElement as HTMLElement | null);
    while (el && !(el.scrollHeight > el.clientHeight + 4 && /(auto|scroll)/.test(getComputedStyle(el).overflowY))) el = el.parentElement;
    const box = r.getBoundingClientRect();
    if (el) {
      const eb = el.getBoundingClientRect();
      el.scrollTo({ top: el.scrollTop + box.top - eb.top - eb.height / 3, behavior: "smooth" });
    } else {
      r.startContainer.parentElement?.scrollIntoView({ block: "center", behavior: "smooth" });
    }
    return true;
  }, []);

  return { ranges, tick, hit, scrollTo };
}
