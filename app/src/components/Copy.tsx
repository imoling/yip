// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 复制按钮：对话气泡上（鼠标移上去才出现的小图标）和文本产物上（「复制」按钮）共用。
import { useState } from "react";
import { Icon } from "./Icon";

/** 写剪贴板；WebKit 里 navigator.clipboard 偶尔不让用，退回老办法 */
export async function copyText(text: string): Promise<void> {
  try {
    await navigator.clipboard.writeText(text);
    return;
  } catch {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }
}

/** 文本产物（能直接复制全文的）：md、txt、csv、json 这些 */
export const COPYABLE = /\.(md|markdown|txt|csv|tsv|json|ya?ml)$/i;

/** text 给现成的；get 是点了再取（产物全文要现读） */
export function CopyBtn({ text, get, icon, className = "", label = "复制", onError }: {
  text?: string; get?: () => Promise<string>; icon?: boolean; className?: string; label?: string;
  onError?: (m: string) => void;
}) {
  const [done, setDone] = useState<"" | "ok" | "busy">("");
  async function go(e: React.MouseEvent) {
    e.stopPropagation();
    if (done === "busy") return;
    try {
      setDone("busy");
      await copyText(text ?? (get ? await get() : ""));
      setDone("ok");
      window.setTimeout(() => setDone(""), 1500);
    } catch (err) {
      setDone("");
      onError?.(`复制失败：${(err as Error).message}`);
    }
  }
  if (icon)
    return (
      <button className={`copy-ic ${done === "ok" ? "ok" : ""} ${className}`} title={done === "ok" ? "已复制" : "复制"}
        aria-label="复制" onClick={go}>
        <Icon name={done === "ok" ? "check" : "copy"} size={13} />
      </button>
    );
  return (
    <button className={`btn sm ${className}`} onClick={go} disabled={done === "busy"}>
      {done === "ok" ? "已复制" : done === "busy" ? "正在复制…" : label}
    </button>
  );
}
