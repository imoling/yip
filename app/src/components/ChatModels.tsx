// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 给内置队员选对话模型：配好的服务 + 「设置 · 模型」拉过的模型名；空着就跟着设置的日常模型走。
import { useEffect, useMemo, useState } from "react";
import { api } from "../api";

export interface ChatModel { id: string; name: string; provider: string; tag: string }

let cache: ChatModel[] | null = null;

export function useChatModels(): { models: ChatModel[]; loading: boolean } {
  const [models, setModels] = useState<ChatModel[]>(cache || []);
  const [loading, setLoading] = useState(!cache);
  useEffect(() => {
    if (cache) return;
    api<{ models: ChatModel[] }>("/api/chat-models")
      .then((r) => { cache = r.models; setModels(r.models); })
      .catch(() => {})
      .finally(() => setLoading(false));
  }, []);
  return { models, loading };
}

export function modelLabel(ref: string, models: ChatModel[]): string {
  const m = models.find((x) => x.id === ref);
  return m ? m.name : ref.split(":").slice(1).join(":") || ref;
}

/** 队员页「用哪个模型」：跟着设置 / 选一个；按服务分组，能搜 */
export function ChatModelPicker({ value, onChange }: { value: string; onChange: (v: string) => void }) {
  const { models, loading } = useChatModels();
  const [q, setQ] = useState("");
  const groups = useMemo(() => {
    const k = q.trim().toLowerCase();
    const hit = models.filter((m) => !k || m.id.toLowerCase().includes(k) || m.provider.toLowerCase().includes(k));
    const out: Record<string, ChatModel[]> = {};
    for (const m of hit) (out[m.provider] ||= []).push(m);
    return Object.entries(out);
  }, [models, q]);
  return (
    <div className="cmp">
      <div className="cmp-top">
        <button type="button" className={`cmp-def ${!value ? "on" : ""}`} onClick={() => onChange("")}>跟着设置</button>
        {value && <span className="cmp-cur">{modelLabel(value, models)}</span>}
        <span className="sp" />
        <input className="input cmp-q" value={q} onChange={(e) => setQ(e.target.value)} placeholder="搜模型或服务" />
      </div>
      {loading && <small className="note">正在读…</small>}
      {!loading && !models.length && <small className="note">还没有拉过模型列表：到「设置 · 模型」里点一下服务的模型名下拉</small>}
      <div className="cmp-list">
        {groups.map(([prov, ms]) => (
          <div key={prov} className="cmp-g">
            <div className="h">{prov}</div>
            <div className="mchips">
              {ms.map((m) => (
                <button key={m.id} type="button" className={value === m.id ? "on" : ""} title={m.id}
                  onClick={() => onChange(value === m.id ? "" : m.id)}>
                  {m.name}{m.tag && <small>{m.tag}</small>}
                </button>
              ))}
            </div>
          </div>
        ))}
      </div>
      <small className="note">只管这个队员的日常；难活、返工照旧换设置里的难活模型；服务连不上时这一轮先用日常模型</small>
    </div>
  );
}
