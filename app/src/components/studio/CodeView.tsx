// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 代码文件：每行一格（行号 + 高亮的代码），透明文字的 textarea 盖在代码那一列上接输入；
// 两层同字体、同宽、同换行规则，所以逐字对齐。照 VS Code：折行时一行代码只占一个行号，⌥Z 切换换行
import { useEffect, useMemo, useState, type CSSProperties, type RefObject } from "react";

type Hl = typeof import("./hl");

// 超过这个大小只显示纯文字：压缩过的库（three.min.js 这类）高亮一次要好几百毫秒，每敲一个字都卡
const HL_MAX = 120_000;

let hlMod: Promise<Hl> | null = null;
function loadHl(): Promise<Hl> {
  if (!hlMod) hlMod = import("./hl");
  return hlMod;
}

function escapeHtml(s: string): string {
  return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

/** 高亮结果按行切开；跨行的 span（多行注释、模板字符串）在行尾闭合、下一行开头重开 */
export function splitHtmlLines(html: string): string[] {
  const out: string[] = [];
  const open: string[] = [];
  let cur = "";
  for (const tok of html.match(/<span[^>]*>|<\/span>|\n|[^<\n]+/g) || []) {
    if (tok === "\n") {
      out.push(cur + "</span>".repeat(open.length));
      cur = open.join("");
    } else if (tok === "</span>") {
      open.pop();
      cur += tok;
    } else {
      if (tok.startsWith("<span")) open.push(tok);
      cur += tok;
    }
  }
  out.push(cur + "</span>".repeat(open.length));
  return out;
}

export function CodeView({ rel, text, wrap, taRef, onChange, onSelect, onSave, onToggleWrap }: {
  rel: string;
  text: string;
  wrap: boolean;
  taRef: RefObject<HTMLTextAreaElement>;
  onChange: (next: string) => void;
  onSelect: () => void;
  onSave: () => void;
  onToggleWrap: () => void;
}) {
  const [hl, setHl] = useState<Hl | null>(null);
  useEffect(() => {
    let off = false;
    loadHl().then((m) => { if (!off) setHl(m); }).catch(() => undefined);
    return () => { off = true; };
  }, []);

  const lang = hl ? hl.langOf(rel) : null;
  const lines = useMemo(() => {
    let html = escapeHtml(text);
    if (hl && lang && text.length <= HL_MAX) {
      try {
        html = hl.highlight(text, lang);
      } catch {
        html = escapeHtml(text);
      }
    }
    return splitHtmlLines(html);
  }, [hl, lang, text]);

  return (
    <div className={`st-code ${wrap ? "wrap" : "nowrap"}`}>
      <div className="st-code-grid hljs" style={{ "--ln-w": `calc(${String(lines.length).length}ch + 22px)` } as CSSProperties}>
        {lines.map((h, i) => (
          <div key={i} className="st-code-row">
            <span className="st-code-n" aria-hidden="true">{i + 1}</span>
            <span className="st-code-c" aria-hidden="true" dangerouslySetInnerHTML={{ __html: h }} />
          </div>
        ))}
        <textarea
          ref={taRef}
          className="st-code-ta sel"
          value={text}
          wrap={wrap ? "soft" : "off"}
          spellCheck={false}
          autoCapitalize="off"
          autoCorrect="off"
          onChange={(e) => onChange(e.target.value)}
          onSelect={onSelect}
          onKeyUp={onSelect}
          onKeyDown={(e) => {
            if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "s") {
              e.preventDefault();
              onSave();
            }
            if (e.altKey && e.code === "KeyZ") {
              e.preventDefault();
              onToggleWrap();
            }
          }}
        />
      </div>
    </div>
  );
}
