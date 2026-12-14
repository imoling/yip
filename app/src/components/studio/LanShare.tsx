// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 局域网地址：同一网络里的电脑、手机打开服务用；复制地址或扫二维码。二维码本地生成，不经外部服务。
import qrcode from "qrcode-generator";
import { useMemo, useState } from "react";
import { Icon } from "../Icon";

function QrSvg({ text }: { text: string }) {
  const cells = useMemo(() => {
    const qr = qrcode(0, "M");
    qr.addData(text);
    qr.make();
    const n = qr.getModuleCount();
    const out: string[] = [];
    for (let r = 0; r < n; r++) for (let c = 0; c < n; c++) if (qr.isDark(r, c)) out.push(`M${c} ${r}h1v1h-1z`);
    return { n, d: out.join("") };
  }, [text]);
  // 扫码要深色码、浅色底，这里不跟主题走
  return (
    <svg className="lan-qr" viewBox={`-2 -2 ${cells.n + 4} ${cells.n + 4}`} shapeRendering="crispEdges" aria-label={text}>
      <rect x={-2} y={-2} width={cells.n + 4} height={cells.n + 4} fill="#fff" />
      <path d={cells.d} fill="#111" />
    </svg>
  );
}

export function LanPop({ url, at, onClose }: { url: string; at: { left: number; top: number }; onClose: () => void }) {
  const [copied, setCopied] = useState(false);
  return (
    <>
      <div className="lan-mask" onClick={onClose} />
      <div className="lan-pop" style={at} onKeyDown={(e) => { if (e.key === "Escape") onClose(); }}>
        <QrSvg text={url} />
        <div className="lan-url mono">{url}</div>
        <button className="btn sm" onClick={() => {
          navigator.clipboard.writeText(url).then(() => setCopied(true)).catch(() => {});
        }}>{copied ? "已复制" : "复制地址"}</button>
        <div className="lan-note">同一网络里的人都能打开</div>
      </div>
    </>
  );
}

/** 一个按钮：点开看局域网地址和二维码；浮层按按钮的位置固定定位，不被左栏的滚动区裁掉 */
export function LanButton({ url, className }: { url: string; className: string }) {
  const [at, setAt] = useState<{ left: number; top: number } | null>(null);
  return (
    <span className="lan-anchor">
      <button className={className} title="局域网地址" onClick={(e) => {
        if (at) { setAt(null); return; }
        const r = e.currentTarget.getBoundingClientRect();
        const left = Math.max(8, Math.min(window.innerWidth - 212, r.left + r.width / 2 - 98));
        const top = r.bottom + 260 > window.innerHeight ? Math.max(8, r.top - 262) : r.bottom + 6;
        setAt({ left, top });
      }}><Icon name="link" size={12} /></button>
      {at && <LanPop url={url} at={at} onClose={() => setAt(null)} />}
    </span>
  );
}
