// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 网页链接默认点一下在右侧内置浏览器打开（按住 Cmd/Ctrl 点走外部浏览器），不让壳跳走。
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";

export function Markdown({ text }: { text: string }) {
  return (
    <div className="md">
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        components={{
          a: ({ node: _n, href, children, ...props }) => {
            const isWeb = !!href && /^https?:\/\//i.test(href);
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
