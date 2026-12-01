// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 网页链接默认点一下在右侧内置浏览器打开（按住 Cmd/Ctrl 点走外部浏览器），不让壳跳走。
// 给了 fileRef：指向本地文件的链接和 `文件名` 能点，点一下在右栏打开。
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

/** 一个文件引用（路径、相对路径、文件名）能不能打开：能就返回打开它的函数 */
export type FileRef = (ref: string) => (() => void) | null;

export function Markdown({ text, fileRef }: { text: string; fileRef?: FileRef }) {
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          code: ({ node: _n, children, className, ...props }) => {
            const raw = typeof children === "string" ? children : "";
            const open = fileRef && raw && !className && !raw.includes("\n") ? fileRef(raw) : null;
            if (open) return <code {...props} className="md-file" role="button" title="点一下打开" onClick={open}>{children}</code>;
            return <code className={className} {...props}>{children}</code>;
          },
          a: ({ node: _n, href, children, ...props }) => {
            const isWeb = !!href && /^https?:\/\//i.test(href);
            const open = !isWeb && href && fileRef ? fileRef(safeDecode(href)) : null;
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
        }}
      >
        {text}
      </ReactMarkdown>
    </div>
  );
}

function safeDecode(x: string): string {
  try {
    return decodeURI(x);
  } catch {
    return x;
  }
}
