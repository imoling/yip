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
  const [err, setErr] = useState("");
  const touched = useRef({ name: false, kind: false });
  const [profiles, setProfiles] = useState<ProfileCatalogItem[]>(given);
  useEffect(() => {  // 取最新的预置工作台（推荐队员按当前在岗的算）
    api<ProfileCatalogItem[]>("/api/projects/profiles").then((r) => r.length && setProfiles(r)).catch(() => {});
  }, []);

  useEffect(() => {  // 停笔 0.6 秒按这句话猜名字和类型；主人改过的不再覆盖
    const src = git.trim() || text.trim();
    const t = window.setTimeout(() => {
      api<{ name: string; kind: string; parent: string }>("/api/projects/guess", { body: { text: src } })
        .then((g) => {
          setParent((p) => p || g.parent);
          if (!src) return;
          if (!touched.current.name) setName(g.name);
          if (!touched.current.kind) { setKind(g.kind); setGuessed(g.kind); }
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
        body: { text, name, kind, parent, git: gitOpen ? git.trim() : "" },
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
