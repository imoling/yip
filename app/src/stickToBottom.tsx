// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 消息、逐字稿这类往下长的列表：进来停在最新；在底部时跟着新内容走（流式吐字、图片加载撑高也跟）；
// 往上翻了就停住，浮出「回到最新」，翻回底部或点按钮再接着跟。对话、项目对话、队员进度、听到的共用这一套。
import { useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";

const NEAR = 48;

export function useStickToBottom(resetKey: string, count: number) {
  const [el, setEl] = useState<HTMLDivElement | null>(null);
  const awayRef = useRef(false);
  const countRef = useRef(count);
  countRef.current = count;
  // null = 在底部；数字 = 离开底部那一刻有几条，用来算新来了几条
  const [seen, setSeen] = useState<number | null>(null);

  const pin = useCallback(() => {
    if (el) el.scrollTop = el.scrollHeight;
  }, [el]);

  // 换了一场会、一个项目、一个页签，或者列表刚挂上：回到最新
  useLayoutEffect(() => {
    awayRef.current = false;
    setSeen(null);
    pin();
    const r = window.requestAnimationFrame(pin);
    return () => window.cancelAnimationFrame(r);
  }, [resetKey, pin]);

  useEffect(() => {
    if (!el) return;
    const follow = () => { if (!awayRef.current) el.scrollTop = el.scrollHeight; };
    const mo = new MutationObserver(follow);
    mo.observe(el, { childList: true, subtree: true, characterData: true });
    const ro = new ResizeObserver(follow);
    ro.observe(el);
    el.addEventListener("load", follow, true);  // 图片加载完会撑高，不触发 DOM 变化
    return () => {
      mo.disconnect();
      ro.disconnect();
      el.removeEventListener("load", follow, true);
    };
  }, [el]);

  const onScroll = useCallback((e: React.UIEvent<HTMLElement>) => {
    const t = e.currentTarget;
    const at = t.scrollHeight - t.scrollTop - t.clientHeight < NEAR;
    if (at !== awayRef.current) return;
    awayRef.current = !at;
    setSeen(at ? null : countRef.current);
  }, []);

  const jump = useCallback(() => {
    awayRef.current = false;
    setSeen(null);
    pin();
  }, [pin]);

  return { ref: setEl, el, onScroll, away: seen !== null, fresh: seen === null ? 0 : Math.max(0, count - seen), jump };
}

/** 浮在列表底部正中；父元素要 position: relative（用 .stick-wrap 包一层） */
export function JumpToLatest({ away, fresh, unit, onJump }: { away: boolean; fresh: number; unit: string; onJump: () => void }) {
  if (!away) return null;
  return (
    <button type="button" className="jump-latest" onClick={onJump}>
      ↓ {fresh > 0 ? `${fresh} ${unit}新的` : "回到最新"}
    </button>
  );
}
