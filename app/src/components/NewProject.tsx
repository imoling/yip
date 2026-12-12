// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 新建项目（v15 骨架）：一句话要做什么；名字、类型、位置替你填，每项能改；有 Git 仓库的展开最后一行贴地址先克隆。
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { pickFolder } from "../tauri";
import type { ProfileCatalogItem, Worker } from "../types";
import { avatarOf } from "./Avatar";
import { KindIcon, QuickSheet } from "./Tiles";

const home = (p: string) => p.replace(/^\/Users\/[^/]+/, "~");

export function NewProject({ profiles: given, workers, onClose, onCreated }: {
  profiles: ProfileCatalogItem[];
  workers: Worker[];
  onClose: () => void;
  /** go：建好开工（把这句话发出去）；否则只建好，这句话预填进输入框 */
  onCreated: (path: string, text: string, go: boolean) => void;
}) {
  const [text, setText] = useState("");
  const [name, setName] = useState("");
  const [kind, setKind] = useState("");
  const [guessed, setGuessed] = useState(""); // 猜出来的类型：标「猜的」，主人点了别的就不再标
  const [parent, setParent] = useState("");
  const [gitOpen, setGitOpen] = useState(false);
  const [git, setGit] = useState("");
  const [busy, setBusy] = useState(false);
  // 出片：猜出是要从选题做一条片时多一行画幅和时长；点「不用」就是普通剪辑项目
  const [clip, setClip] = useState<{ on: boolean; aspect: string; duration: number; genre: string }>({ on: false, aspect: "9:16", duration: 60, genre: "explain" });
  const clipTouched = useRef(false);
  const [err, setErr] = useState("");
  const touched = useRef({ name: false, kind: false });
  const [profiles, setProfiles] = useState<ProfileCatalogItem[]>(given);
  useEffect(() => {  // 取最新的预置工作台（推荐队员按当前在岗的算）
    api<ProfileCatalogItem[]>("/api/projects/profiles").then((r) => r.length && setProfiles(r)).catch(() => {});
  }, []);

  useEffect(() => {  // 停笔 0.6 秒按这句话猜名字和类型；主人改过的不再覆盖
    const src = git.trim() || text.trim();
    const t = window.setTimeout(() => {
      api<{ name: string; kind: string; parent: string; pipeline?: boolean; genre?: string }>("/api/projects/guess", { body: { text: src } })
        .then((g) => {
          setParent((p) => p || g.parent);
          if (!src) return;
          if (!touched.current.name) setName(g.name);
          if (!touched.current.kind) { setKind(g.kind); setGuessed(g.kind); }
          if (!clipTouched.current) setClip((c) => ({ ...c, on: !!g.pipeline, genre: g.genre || c.genre }));
        })
        .catch(() => {});
    }, src ? 600 : 0);
    return () => window.clearTimeout(t);
  }, [text, git]);

  async function create(go: boolean) {
    setBusy(true);
    setErr("");
    try {
      const r = await api<{ project: { path: string } }>("/api/projects/create", {
        body: { text, name, kind, parent, git: gitOpen ? git.trim() : "",
          ...(clip.on && kind === "media" && !(gitOpen && git.trim()) ? { pipeline: { aspect: clip.aspect, duration: clip.duration, genre: clip.genre } } : {}) },
      });
      onCreated(r.project.path, text.trim(), go && !!text.trim());
    } catch (e) {
      setErr((e as Error).message);
      setBusy(false);
    }
  }

  const ready = !!(text.trim() || (gitOpen && git.trim())) && !!name.trim();
  return (
    <QuickSheet
      title="新建项目" label="要做什么" text={text} onText={setText} placeholder="给 iML 编辑器做一个 Windows 安装包"
      middle={(
        <div className="field">
          <span>工作台</span>
          <div className="wbgrid">
            {profiles.map((pf) => {
              const crew = (pf.recommended_squad || []).map((id) => workers.find((w) => w.id === id)).filter(Boolean).slice(0, 3) as Worker[];
              return (
                <button key={pf.kind} className={`wbcard ${kind === pf.kind ? "on" : ""}`}
                  onClick={() => { touched.current.kind = true; setKind(pf.kind); setGuessed(""); }}>
                  <span className="wbcard-hd">
                    <KindIcon kind={pf.kind} />
                    <b>{pf.label}</b>
                    {kind === pf.kind && guessed === pf.kind && <small>猜的</small>}
                  </span>
                  <span className="wbcard-desc">{pf.desc}</span>
                  <span className="wbcard-crew">
                    {crew.map((w) => <img key={w.id} src={avatarOf(w.id, workers)} alt={w.name} title={w.name} />)}
                    <i>{crew.map((w) => w.name).join("、")}</i>
                  </span>
                </button>
              );
            })}
          </div>
          {clip.on && kind === "media" && (
            <div className="np-clip">
              <span>按出片流程搭好</span>
              <div className="np-clip-row">
                {[["explain", "科普"], ["launch", "发布"], ["demo", "演示"]].map(([v, l]) => (
                  <button key={v} className={`chip ${clip.genre === v ? "on" : ""}`} onClick={() => { clipTouched.current = true; setClip({ ...clip, genre: v }); }}>{l}</button>
                ))}
                <i className="np-sep" />
                {[["9:16", "竖屏 9:16"], ["16:9", "横屏 16:9"]].map(([v, l]) => (
                  <button key={v} className={`chip ${clip.aspect === v ? "on" : ""}`} onClick={() => setClip({ ...clip, aspect: v })}>{l}</button>
                ))}
                <i className="np-sep" />
                {[[30, "30 秒"], [60, "1 分钟"], [180, "3 分钟"]].map(([v, l]) => (
                  <button key={v} className={`chip ${clip.duration === v ? "on" : ""}`} onClick={() => setClip({ ...clip, duration: v as number })}>{l}</button>
                ))}
                <span className="sp" />
                <button className="st-btn-lite" onClick={() => { clipTouched.current = true; setClip({ ...clip, on: false }); }}>不用</button>
              </div>
            </div>
          )}
        </div>
      )}
      onClose={onClose} onEnter={() => ready && text.trim() && create(true)}
      rows={[
        { label: "名字", value: name || <span className="note">—</span>,
          editor: <input className="input" autoFocus value={name} onChange={(e) => { touched.current.name = true; setName(e.target.value); }} /> },
        { label: "位置", value: <span className="mono" title={parent}>{home(parent)}/{name.trim() || "…"}</span>,
          editor: (
            <span className="npwhere">
              <span className="mono" title={parent}>{home(parent)}/{name.trim() || "…"}</span>
              <button className="btn sm" onClick={async () => { const c = await pickFolder(); if (c) setParent(c); }}>选文件夹…</button>
            </span>
          ) },
      ]}
      fold={{
        label: "从 Git 仓库开始", open: gitOpen, onOpen: () => setGitOpen(true),
        body: (
          <label className="field">
            <span>Git 仓库地址</span>
            <input className="input mono" autoFocus value={git} onChange={(e) => setGit(e.target.value)} placeholder="https://github.com/…/….git" />
          </label>
        ),
      }}
      foot={<>
        <span className="note bad">{err}</span><span className="sp" />
        <button className="btn" disabled={!ready || busy} onClick={() => create(false)}>只建好</button>
        <button className="btn p" disabled={!ready || busy || !text.trim()} onClick={() => create(true)}>
          {busy ? (gitOpen && git.trim() ? "正在克隆…" : "正在建…") : "建好开工"}
        </button>
      </>}
    />
  );
}
