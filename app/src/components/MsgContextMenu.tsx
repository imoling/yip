// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 对话气泡主题右键菜单：复制、引用、朗读、媒体访达显示/复制文件、删除消息。
import { useEffect, useRef } from "react";
import { api, rawUrl } from "../api";
import type { Message } from "../types";

export interface MsgMenuState {
  x: number;
  y: number;
  msg: Message;
  selection: string;
}

function mediaNameOf(url?: string): string {
  if (!url) return "";
  const clean = url.split("?")[0];
  const parts = clean.split("/").filter(Boolean);
  return parts[parts.length - 1] || "";
}

export function MsgContextMenu({
  menu,
  onClose,
  onQuote,
  onDeleted,
  onError,
}: {
  menu: MsgMenuState;
  onClose: () => void;
  onQuote: (text: string) => void;
  onDeleted: () => void;
  onError: (msg: string) => void;
}) {
  const ref = useRef<HTMLDivElement>(null);

  useEffect(() => {
    const onDown = (e: MouseEvent) => {
      if (ref.current && !ref.current.contains(e.target as Node)) onClose();
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("mousedown", onDown);
    window.addEventListener("keydown", onKey);
    window.addEventListener("scroll", onClose, true);
    return () => {
      window.removeEventListener("mousedown", onDown);
      window.removeEventListener("keydown", onKey);
      window.removeEventListener("scroll", onClose, true);
    };
  }, [onClose]);

  const m = menu.msg;
  const meta = m.meta || {};
  const text = (m.content || "").trim();
  const mediaUrl = meta.selfie?.url || meta.video?.url || meta.voice?.url || "";
  const mediaName = mediaUrl.includes("/api/chat-media/") ? mediaNameOf(mediaUrl) : "";
  const mediaLabel = meta.selfie ? "图片" : meta.video ? "视频" : meta.voice ? "语音" : "文件";

  // 防止菜单贴边超出视口
  const vw = typeof window !== "undefined" ? window.innerWidth : 1200;
  const vh = typeof window !== "undefined" ? window.innerHeight : 800;
  const left = Math.min(menu.x, vw - 188);
  const top = Math.min(menu.y, vh - 260);

  async function copyText(t: string) {
    onClose();
    try {
      await navigator.clipboard.writeText(t);
    } catch {
      onError("复制失败");
    }
  }

  async function speakText(t: string) {
    onClose();
    try {
      const r = await api<{ ok: boolean; url?: string }>("/api/chat/speak", { method: "POST", body: { text: t.slice(0, 240) } });
      if (r.ok && r.url) {
        const a = new Audio(rawUrl(r.url));
        void a.play().catch(() => {});
      }
    } catch (e) {
      onError(`朗读失败：${(e as Error).message}`);
    }
  }

  async function revealMedia() {
    onClose();
    if (!mediaName) return;
    try {
      await api(`/api/chat-media/${encodeURIComponent(mediaName)}/reveal`, { method: "POST" });
    } catch (e) {
      onError((e as Error).message);
    }
  }

  async function copyMediaFile() {
    onClose();
    if (!mediaName) return;
    try {
      await api(`/api/chat-media/${encodeURIComponent(mediaName)}/copy`, { method: "POST" });
    } catch (e) {
      onError(`复制文件失败：${(e as Error).message}`);
    }
  }

  async function deleteMsg() {
    onClose();
    try {
      await api(`/api/messages/${m.id}`, { method: "DELETE" });
      onDeleted();
    } catch (e) {
      onError(`删除失败：${(e as Error).message}`);
    }
  }

  return (
    <div
      ref={ref}
      className="msg-ctx-menu"
      style={{ left, top }}
      role="menu"
      onContextMenu={(e) => e.preventDefault()}
    >
      {menu.selection && (
        <button type="button" role="menuitem" onClick={() => void copyText(menu.selection)}>
          <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><rect x="5" y="5" width="8.5" height="8.5" rx="1.5" /><path d="M11 5V3.5A1.5 1.5 0 0 0 9.5 2h-6A1.5 1.5 0 0 0 2 3.5v6A1.5 1.5 0 0 0 3.5 11H5" /></svg>
          <span>复制选中文字</span>
        </button>
      )}
      {text && (
        <button type="button" role="menuitem" onClick={() => void copyText(text)}>
          <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><rect x="5" y="5" width="8.5" height="8.5" rx="1.5" /><path d="M11 5V3.5A1.5 1.5 0 0 0 9.5 2h-6A1.5 1.5 0 0 0 2 3.5v6A1.5 1.5 0 0 0 3.5 11H5" /></svg>
          <span>复制全文</span>
        </button>
      )}
      {text && (
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            onClose();
            const clip = text.replace(/\s+/g, " ").slice(0, 60);
            onQuote(`「${clip}${text.length > 60 ? "…" : ""}」\n`);
          }}
        >
          <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><path d="M6 7L2.5 10.5 6 14" /><path d="M13.5 3v4.5a3 3 0 0 1-3 3h-8" /></svg>
          <span>引用回复</span>
        </button>
      )}
      {text && m.role === "assistant" && text.length <= 240 && (
        <button type="button" role="menuitem" onClick={() => void speakText(text)}>
          <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><path d="M2.5 6v4h3l3.5 3V3L5.5 6h-3z" /><path d="M11.5 5.5a3.5 3.5 0 0 1 0 5" /></svg>
          <span>朗读这段话</span>
        </button>
      )}
      {mediaName && (
        <>
          <button type="button" role="menuitem" onClick={() => void copyMediaFile()}>
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><rect x="4.5" y="4.5" width="9" height="9" rx="1.5" /><path d="M11 4.5V3a1 1 0 0 0-1-1H3a1 1 0 0 0-1 1v7a1 1 0 0 0 1 1h1.5" /></svg>
            <span>复制{mediaLabel}文件</span>
          </button>
          <button type="button" role="menuitem" onClick={() => void revealMedia()}>
            <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><path d="M2 4.5A1.5 1.5 0 0 1 3.5 3h3l1.5 1.5h4.5A1.5 1.5 0 0 1 14 6v6a1.5 1.5 0 0 1-1.5 1.5h-9A1.5 1.5 0 0 1 2 12V4.5z" /></svg>
            <span>在访达中显示</span>
          </button>
        </>
      )}
      <div className="msg-ctx-sep" />
      <button type="button" role="menuitem" className="danger" onClick={() => void deleteMsg()}>
        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><path d="M2.5 4h11M6 4V2.5h4V4M4.5 4l.7 9.5h5.6l.7-9.5" /></svg>
        <span>删除这条消息</span>
      </button>
    </div>
  );
}
