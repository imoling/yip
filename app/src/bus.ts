// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 统一强类型前端事件总线：收敛散落在各处的 window.dispatchEvent(new CustomEvent("yip:..."))，
// 底层仍透传 window CustomEvent，保持与外部脚本和渐进迁移的 100% 兼容。

export interface YipEventMap {
  "yip:ask": string;
  "yip:welcome": void;
  "yip:open-dir": string;
  "yip:open-chat": void;
  "yip:open-url": string;
  "yip:studio-home": void;
  "yip:settings": void;
  "yip:activity": { kind?: string; text?: string };
  "yip:heard": Record<string, unknown>;
  "yip:pipeline": Record<string, unknown>;
  "yip:seek": { rel: string; sec: number };
  "yip:quota": { worker_id: string; status: string };
  "yip:services": { path?: string };
}

export function emit<K extends keyof YipEventMap>(
  type: K,
  ...args: YipEventMap[K] extends void ? [] : [detail: YipEventMap[K]]
): void {
  const detail = args[0];
  if (detail === undefined) {
    window.dispatchEvent(new CustomEvent(type));
  } else {
    window.dispatchEvent(new CustomEvent(type, { detail }));
  }
}

export function on<K extends keyof YipEventMap>(
  type: K,
  handler: (detail: YipEventMap[K]) => void,
): () => void {
  const fn = (ev: Event) => handler((ev as CustomEvent<YipEventMap[K]>).detail);
  window.addEventListener(type, fn);
  return () => window.removeEventListener(type, fn);
}
