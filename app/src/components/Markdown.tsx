// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 网页链接默认点一下在右侧内置浏览器打开（按住 Cmd/Ctrl 点走外部浏览器），不让壳跳走。
// 给了 fileRef：指向本地文件的链接和 `文件名` 能点，点一下在右栏打开。
// 文字没变就不重新解析：对话里几百条消息，流式吐字时每一帧都整页重渲染，解析 Markdown 是最贵的一步。
import { memo, useMemo, useRef } from "react";
import ReactMarkdown, { type Components } from "react-markdown";
import remarkGfm from "remark-gfm";
import { cjkMarkdown } from "../cjkMarkdown";

/** 一个文件引用（路径、相对路径、文件名）能不能打开：能就返回打开它的函数 */
export type FileRef = (ref: string) => (() => void) | null;

const PLUGINS = [remarkGfm];

function MarkdownInner({ text, fileRef }: { text: string; fileRef?: FileRef }) {
  // fileRef 每次渲染都是新函数：放进 ref，组件表只建一次，点的时候用最新的
  const refFn = useRef(fileRef);
  refFn.current = fileRef;
  const hasRef = !!fileRef;
  const components = useMemo<Components>(() => ({
    code: ({ node: _n, children, className, ...props }) => {
      const raw = typeof children === "string" ? children : "";
      const fr = refFn.current;
      const open = fr && raw && !className && !raw.includes("\n") ? fr(raw) : null;
      if (open) return <code {...props} className="md-file" role="button" title="点一下打开" onClick={open}>{children}</code>;
      return <code className={className} {...props}>{children}</code>;
    },
    a: ({ node: _n, href, children, ...props }) => {
      const isWeb = !!href && /^https?:\/\//i.test(href);
      const fr = refFn.current;
      const open = !isWeb && href && fr ? fr(safeDecode(href)) : null;
      if (open)
        return <a href={href} {...props} className="md-file" onClick={(e) => { e.preventDefault(); open(); }}>{children}</a>;
      return (
        <a
          href={href}
          {...props}
          target="_blank"
          rel="noreferrer"
          title={isWeb ? "点一下在内置浏览器打开（按住 Cmd/Ctrl 外部打开）" : undefined}
          onClick={(e) => {
            if (isWeb && !e.metaKey && !e.ctrlKey && !e.shiftKey && !e.altKey) {
              e.preventDefault();
              window.dispatchEvent(new CustomEvent("yip:open-url", { detail: href }));
            }
          }}
        >
          {children}
        </a>
      );
    },
  }), [hasRef]); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className="md">
      <ReactMarkdown remarkPlugins={PLUGINS} components={components}>
        {cjkMarkdown(text)}
      </ReactMarkdown>
    </div>
  );
}

/** 只比文字和「有没有文件引用」：文字一样就复用上次解析好的结果 */
export const Markdown = memo(MarkdownInner, (a, b) => a.text === b.text && !!a.fileRef === !!b.fileRef);

function safeDecode(x: string): string {
  try {
    return decodeURI(x);
  } catch {
    return x;
  }
}
