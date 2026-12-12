// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 删除项目：先看一眼这个项目在 Yip 里有多少东西；Yip 建的文件夹可以一起移进废纸篓，别的文件夹只从列表移除。
import { useEffect, useState } from "react";
import { api } from "../api";
import { Sheet } from "./Sheet";

interface Footprint { path: string; name: string; jobs: number; messages: number; live: number; goal: boolean; can_trash: boolean }

export function RemoveProject({ path, onClose, onDone }: { path: string; onClose: () => void; onDone: () => void }) {
  const [fp, setFp] = useState<Footprint | null>(null);
  const [trash, setTrash] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  useEffect(() => {
    api<Footprint>(`/api/projects/footprint?path=${encodeURIComponent(path)}`)
      .then((r) => { setFp(r); setTrash(r.can_trash); })
      .catch((e) => setErr((e as Error).message));
  }, [path]);
  async function go() {
    setBusy(true);
    setErr("");
    try {
      await api("/api/projects/remove", { body: { path, trash } });
      onDone();
    } catch (e) {
      setErr(`删除失败：${(e as Error).message}`);
      setBusy(false);
    }
  }
  return (
    <Sheet title={`删除「${fp?.name || "项目"}」`} onClose={onClose}
      foot={<>
        <span className="note bad">{err}</span><span className="sp" />
        <button className="btn" onClick={onClose}>取消</button>
        <button className="btn danger" disabled={!fp || fp.goal || busy} onClick={go}>{busy ? "正在删除…" : "删除"}</button>
      </>}>
      {!fp && !err && <p className="note">正在读…</p>}
      {fp && (
        <div className="rmp">
          {fp.goal ? <p>这个项目挂着目标；先在「目标」里把目标结束或删掉</p> : (
            <p>
              {fp.jobs || fp.messages ? `${fp.jobs} 件事、${fp.messages} 条对话会一起删掉，找不回来` : "这个项目在 Yip 里还没有记录"}
              {fp.live > 0 && `；还有 ${fp.live} 件在干，会先停下`}
            </p>
          )}
          {fp.can_trash ? (
            <label className="rmp-opt">
              <input type="checkbox" checked={trash} onChange={(e) => setTrash(e.target.checked)} />
              <span>文件夹也移进废纸篓<small>能从废纸篓找回</small></span>
            </label>
          ) : (
            <p className="note">文件夹不是 Yip 建的，原样留在 {fp.path}</p>
          )}
        </div>
      )}
    </Sheet>
  );
}
