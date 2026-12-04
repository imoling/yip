// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// PDF 预览：pdf.js 画页面，上面叠一层透明文字层，划选、复制、批注都能用。
// 以前用 iframe 直接塞 PDF：加了 sandbox 的 iframe 里 WebKit 和 Chrome 都不显示 PDF，右栏一片空白。
import { useEffect, useRef, useState } from "react";
import { BASE } from "../api";

type PdfDoc = import("pdfjs-dist").PDFDocumentProxy;

let pdfjsP: Promise<typeof import("pdfjs-dist")> | null = null;
function pdfjs() {
  // 按需加载（首屏不背 pdf.js）；worker 走 vite 打包出的独立文件，不依赖外网
  pdfjsP ||= Promise.all([
    import("pdfjs-dist"),
    import("pdfjs-dist/build/pdf.worker.min.mjs?url"),
  ]).then(([m, w]) => {
    m.GlobalWorkerOptions.workerSrc = (w as { default: string }).default;
    return m;
  });
  return pdfjsP;
}

export function PdfView({ url, fsTick, onSelect, scale: fixedScale, onPages }: {
  url: string;
  fsTick: number;
  onSelect?: (sel: { quote: string; anchor: string; before: string; after: string } | null) => void;
  scale?: number;
  onPages?: (n: number) => void;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [doc, setDoc] = useState<PdfDoc | null>(null);
  const [sizes, setSizes] = useState<{ w: number; h: number }[]>([]);
  const [err, setErr] = useState("");
  const [width, setWidth] = useState(0);

  useEffect(() => {
    let cancelled = false;
    let loaded: PdfDoc | null = null;
    setErr("");
    (async () => {
      try {
        const m = await pdfjs();
        const token = window.__SA_TOKEN__;
        const r = await fetch(url.startsWith("http") ? url : BASE + url, { headers: token ? { authorization: `Bearer ${token}` } : {} });
        if (!r.ok) throw new Error(r.status === 404 ? "文件不见了" : `打不开：${r.status}`);
        const data = new Uint8Array(await r.arrayBuffer());
        loaded = await m.getDocument({ data }).promise;
        if (cancelled) return;
        const s: { w: number; h: number }[] = [];
        for (let i = 1; i <= loaded.numPages; i++) {
          const vp = (await loaded.getPage(i)).getViewport({ scale: 1 });
          s.push({ w: vp.width, h: vp.height });
        }
        if (cancelled) return;
        setSizes(s);
        setDoc(loaded);
        onPages?.(loaded.numPages);
      } catch (e) {
        if (!cancelled) setErr((e as Error).message.includes("Invalid PDF") ? "这个 PDF 打不开，可能是坏的" : (e as Error).message);
      }
    })();
    return () => {
      cancelled = true;
      void loaded?.loadingTask.destroy();
    };
  }, [url, fsTick]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setWidth(el.clientWidth));
    ro.observe(el);
    setWidth(el.clientWidth);
    return () => ro.disconnect();
  }, []);

  function onMouseUp() {
    if (!onSelect) return;
    const s = window.getSelection();
    const root = scrollRef.current;
    if (!s || s.isCollapsed || !root || !s.rangeCount || !root.contains(s.getRangeAt(0).commonAncestorContainer)) {
      onSelect(null);
      return;
    }
    const quote = s.toString().replace(/\s+\n/g, "\n").trim();
    if (quote.length < 2) {
      onSelect(null);
      return;
    }
    const page = (s.anchorNode?.parentElement?.closest("[data-page]") as HTMLElement | null)?.dataset.page;
    const layer = (s.anchorNode?.parentElement?.closest(".pdf-text") as HTMLElement | null)?.innerText || "";
    const i = layer.indexOf(quote.split("\n")[0]);
    onSelect({
      quote: quote.slice(0, 400),
      anchor: page ? `第 ${page} 页` : "",
      before: i > 0 ? layer.slice(Math.max(0, i - 24), i) : "",
      after: i >= 0 ? layer.slice(i + quote.length, i + quote.length + 24) : "",
    });
  }

  const maxW = sizes.reduce((a, b) => Math.max(a, b.w), 0) || 600;
  const scale = fixedScale || Math.min(2, Math.max(0.4, (width - 32) / maxW));

  return (
    <div className="pdf-scroll" ref={scrollRef} onMouseUp={onMouseUp}>
      {err && <div className="st-pad note bad">{err}</div>}
      {!err && !doc && <div className="st-pad note">正在打开…</div>}
      {doc && width > 0 && sizes.map((sz, i) => (
        <PdfPage key={`${i}-${scale.toFixed(3)}`} doc={doc} n={i + 1} w={sz.w * scale} h={sz.h * scale} scale={scale} root={scrollRef} />
      ))}
    </div>
  );
}

/** 一页：滚到附近才画，滚远了释放画布，几百页的 PDF 也不卡 */
function PdfPage({ doc, n, w, h, scale, root }: {
  doc: PdfDoc; n: number; w: number; h: number; scale: number; root: React.RefObject<HTMLDivElement>;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [near, setNear] = useState(n <= 2);
  useEffect(() => {
    const el = box.current;
    if (!el) return;
    const io = new IntersectionObserver(([e]) => setNear(e.isIntersecting), { root: root.current, rootMargin: "1200px 0px" });
    io.observe(el);
    return () => io.disconnect();
  }, [root]);

  useEffect(() => {
    if (!near) return;
    const el = box.current;
    if (!el) return;
    let cancelled = false;
    let task: { cancel: () => void } | null = null;
    let tl: { cancel: () => void } | null = null;
    (async () => {
      const m = await pdfjs();
      const page = await doc.getPage(n);
      if (cancelled) return;
      const vp = page.getViewport({ scale });
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const canvas = document.createElement("canvas");
      canvas.width = Math.floor(vp.width * dpr);
      canvas.height = Math.floor(vp.height * dpr);
      canvas.style.width = `${vp.width}px`;
      canvas.style.height = `${vp.height}px`;
      const rt = page.render({ canvas, canvasContext: canvas.getContext("2d")!, viewport: vp, transform: dpr !== 1 ? [dpr, 0, 0, dpr, 0, 0] : undefined });
      task = rt;
      await rt.promise;
      if (cancelled) return;
      const text = document.createElement("div");
      text.className = "pdf-text textLayer";
      text.style.setProperty("--scale-factor", String(scale));
      text.style.setProperty("--total-scale-factor", String(scale));
      const layer = new m.TextLayer({ textContentSource: page.streamTextContent(), container: text, viewport: vp });
      tl = layer;
      el.replaceChildren(canvas, text);
      await layer.render();
    })().catch(() => { /* 换页、换文件时取消，不算错 */ });
    return () => {
      cancelled = true;
      task?.cancel();
      tl?.cancel();
      el.replaceChildren();
    };
  }, [near, doc, n, scale]);

  return <div className="pdf-page" ref={box} data-page={n} style={{ width: w, height: h }} />;
}
