// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 外部队员能用哪些模型：从它自己那里读（Codex 的 model/list、ACP 会话报的、私有扩展登记的几档），读不到就空着照样能手填。
import { useEffect, useState } from "react";
import { api } from "../api";

export interface ExtModel { id: string; name: string }

interface St { models: ExtModel[]; def: string; loading: boolean; error: string }
const cache: Record<string, St> = {};

/** fresh 变了就重读（队员页改了默认模型后） */
export function useExtModels(id: string | null, fresh = 0): St {
  const [st, setSt] = useState<St>(id && cache[id] ? cache[id] : { models: [], def: "", loading: !!id, error: "" });
  useEffect(() => {
    if (!id) return;
    if (cache[id] && !fresh) { setSt(cache[id]); return; }
    let off = false;
    setSt((x) => ({ ...x, loading: true }));
    api<{ models: ExtModel[]; default: string; error: string }>(`/api/external-agents/${id}/models`)
      .then((r) => {
        const v = { models: r.models, def: r.default, loading: false, error: r.error };
        cache[id] = v;
        if (!off) setSt(v);
      })
      .catch((e) => { if (!off) setSt({ models: [], def: "", loading: false, error: (e as Error).message }); });
    return () => { off = true; };
  }, [id, fresh]);
  return st;
}

/** 队员页存了默认模型：下次读要重拉 */
export function forgetExtModels(id: string): void {
  delete cache[id];
}
