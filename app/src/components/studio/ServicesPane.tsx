// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 左栏「服务」：项目里要一直开着的进程（server/services.py）。一行一个：状态点、名字、端口、起停 / 重启 / 打开；
// 点名字打开它的终端页签看日志；挂了的显示出错那一行，能交给队员；端口被别的程序占着时说清是谁，能结束它。
import { useCallback, useEffect, useState } from "react";
import { api } from "../../api";
import { on } from "../../bus";
import { Icon } from "../Icon";
import { LanButton } from "./LanShare";

export type Service = {
  id: string; name: string; cmd: string; cwd: string; port: number; auto: boolean;
  status: "running" | "stopped" | "error"; ports: number[]; error: string; session: string;
  /** lan：主人开了「让局域网访问」；lan_url：此刻听在所有网卡上时的地址；local_only：只听本机 */
  lan?: boolean; lan_url: string; local_only: boolean; can_lan: boolean;
};
type Busy = { id: string; pid: number; name: string; port: number };
type Draft = { id: string; name: string; cmd: string; cwd: string; port: string };

const EMPTY: Draft = { id: "", name: "", cmd: "", cwd: "", port: "" };

export function ServicesPane({ projectPath, onOpenLog, onOpenUrl, onTellWorker, onError }: {
  projectPath: string;
  onOpenLog: (session: string, name: string) => void;
  onOpenUrl: (url: string, name: string, lanUrl: string) => void;
  onTellWorker: (text: string) => void;
  onError: (msg: string) => void;
}) {
  const [items, setItems] = useState<Service[] | null>(null);
  const [busyIds, setBusyIds] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<Busy | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [menu, setMenu] = useState("");

  const load = useCallback(() => {
    api<{ services: Service[] }>(`/api/projects/services?path=${encodeURIComponent(projectPath)}`)
      .then((r) => setItems(r.services)).catch(() => setItems([]));
  }, [projectPath]);

  useEffect(() => {
    setItems(null);
    load();
  }, [load]);
  useEffect(() => on("yip:services", (d) => { if (!d?.path || d.path === projectPath) load(); }), [load, projectPath]);
  // 在跑的服务可能自己挂掉、端口晚几秒才开：有在跑的就隔几秒看一眼
  const anyRunning = !!items?.some((s) => s.status === "running");
  useEffect(() => {
    if (!anyRunning) return;
    const t = window.setInterval(load, 4000);
    return () => window.clearInterval(t);
  }, [anyRunning, load]);

  async function act(action: "start" | "stop" | "restart", s: Service) {
    setBusyIds((cur) => new Set(cur).add(s.id));
    setBusy(null);
    try {
      const r = await api<Service & { ok: boolean; busy?: { pid: number; name: string; port: number } }>(
        `/api/projects/services/${action}`, { body: { path: projectPath, id: s.id } });
      if (r.busy) setBusy({ id: s.id, ...r.busy });
      load();
    } catch (e) {
      onError(`${s.name} 没${action === "stop" ? "停" : "起"}成：${(e as Error).message}`);
    } finally {
      setBusyIds((cur) => { const n = new Set(cur); n.delete(s.id); return n; });
    }
  }

  async function free(b: Busy) {
    try {
      await api("/api/projects/services/free", { body: { path: projectPath, pid: b.pid, port: b.port } });
      setBusy(null);
      const s = items?.find((x) => x.id === b.id);
      if (s) window.setTimeout(() => act("start", s), 600);
    } catch (e) {
      onError(`没结束掉：${(e as Error).message}`);
    }
  }

  async function save() {
    if (!draft || !draft.cmd.trim()) return;
    try {
      await api("/api/projects/services/save", {
        body: { path: projectPath, id: draft.id, name: draft.name, cmd: draft.cmd, cwd: draft.cwd, port: Number(draft.port) || 0 },
      });
      setDraft(null);
      load();
    } catch (e) {
      onError(`没存上：${(e as Error).message}`);
    }
  }

  async function setLan(s: Service, on: boolean) {
    setMenu("");
    setBusyIds((cur) => new Set(cur).add(s.id));
    try {
      await api("/api/projects/services/lan", { body: { path: projectPath, id: s.id, on } });
      load();
    } catch (e) {
      onError(`${s.name} 没改成：${(e as Error).message}`);
    } finally {
      setBusyIds((cur) => { const n = new Set(cur); n.delete(s.id); return n; });
    }
  }

  async function remove(s: Service) {
    setMenu("");
    if (s.status === "running") await act("stop", s);
    await api("/api/projects/services/remove", { body: { path: projectPath, id: s.id } }).catch(() => {});
    load();
  }

  async function tell(s: Service) {
    const r = await api<{ log: string }>(
      `/api/projects/services/log?path=${encodeURIComponent(projectPath)}&id=${encodeURIComponent(s.id)}&lines=40`,
    ).catch(() => ({ log: "" }));
    onTellWorker(`服务「${s.name}」（\`${s.cmd}\`）起不来，最后的输出：\n\`\`\`\n${r.log.trim()}\n\`\`\`\n看看是什么原因，修好后用 service 工具重新起一下`);
  }

  if (!items || (items.length === 0 && !draft)) {
    return items ? (
      <div className="st-sec">
        <div className="st-sec-hd"><b>服务</b><button className="sv-ico" title="加一个服务" onClick={() => setDraft(EMPTY)}><Icon name="plus" size={12} /></button></div>
      </div>
    ) : null;
  }

  return (
    <div className="st-sec">
      <div className="st-sec-hd">
        <b>服务</b>
        <button className="sv-ico" title="加一个服务" onClick={() => setDraft(EMPTY)}><Icon name="plus" size={12} /></button>
      </div>
      {items.map((s) => {
        const port = s.ports[0] || 0;
        const wait = busyIds.has(s.id);
        return (
          <div key={s.id} className={`sv-row ${s.status}`}>
            <div className="sv-main">
              <span className={`sv-dot ${s.status}`} />
              <button className="sv-name" title={`${s.cmd}${s.cwd ? `（在 ${s.cwd}）` : ""}\n点一下看日志`}
                onClick={() => s.session ? onOpenLog(s.session, s.name) : act("start", s)}>{s.name}</button>
              {s.lan_url && <span className="sv-lan" title={`局域网能访问：${s.lan_url}`}><Icon name="link" size={11} /></span>}
              {port > 0 && (
                <button className="sv-port mono" title={`打开 http://localhost:${port}`}
                  onClick={() => onOpenUrl(`http://localhost:${port}`, s.name, s.lan_url)}>:{port}</button>
              )}
              <span className="sv-acts">
                {s.lan_url && <LanButton url={s.lan_url} className="sv-ico" />}
                {port > 0 && (
                  <button className="sv-ico" title={`打开 http://localhost:${port}`}
                    onClick={() => onOpenUrl(`http://localhost:${port}`, s.name, s.lan_url)}><Icon name="external" size={12} /></button>
                )}
                {s.status === "running" ? (
                  <>
                    <button className="sv-ico" disabled={wait} title="停下" onClick={() => act("stop", s)}><Icon name="stop" size={11} /></button>
                    <button className="sv-ico" disabled={wait} title="重启" onClick={() => act("restart", s)}><Icon name="restart" size={12} /></button>
                  </>
                ) : (
                  <button className="sv-ico" disabled={wait} title="起来" onClick={() => act("start", s)}><Icon name="play" size={11} /></button>
                )}
                <button className="sv-ico" title="改、删" onClick={() => setMenu(menu === s.id ? "" : s.id)}><Icon name="more" size={12} /></button>
              </span>
            </div>
            {wait && <div className="sv-sub">{s.status === "running" ? "正在停…" : "正在起…"}</div>}
            {!wait && s.status === "error" && (
              <div className="sv-sub err">
                <span title={s.error}>{s.error || "挂了"}</span>
                <button className="lk" onClick={() => tell(s)}>交给队员</button>
              </div>
            )}
            {!wait && s.status === "running" && s.local_only && (
              <div className="sv-sub">
                <span>只听本机，局域网连不上</span>
                {s.can_lan
                  ? <button className="lk" onClick={() => setLan(s, true)}>让局域网访问</button>
                  : <span title="在启动命令里让它监听 0.0.0.0">改命令才行</span>}
              </div>
            )}
            {busy?.id === s.id && (
              <div className="sv-sub err">
                <span>端口 {busy.port} 被 {busy.name}（pid {busy.pid}）占着</span>
                <button className="lk" onClick={() => free(busy)}>结束它</button>
              </div>
            )}
            {menu === s.id && (
              <div className="sv-menu">
                <button onClick={() => { setMenu(""); setDraft({ id: s.id, name: s.name, cmd: s.cmd, cwd: s.cwd, port: s.port ? String(s.port) : "" }); }}>改</button>
                {s.lan ? (
                  <button onClick={() => setLan(s, false)}>只给本机</button>
                ) : s.can_lan ? (
                  <button onClick={() => setLan(s, true)}>让局域网访问</button>
                ) : null}
                <button onClick={() => remove(s)}>删</button>
              </div>
            )}
          </div>
        );
      })}
      {draft && (
        <div className="sv-form" onKeyDown={(e) => { if (e.key === "Escape") setDraft(null); }}>
          <input className="input" autoFocus placeholder="启动命令，比如 npm run dev" value={draft.cmd}
            onChange={(e) => setDraft({ ...draft, cmd: e.target.value })}
            onKeyDown={(e) => { if (e.key === "Enter" && !e.nativeEvent.isComposing) save(); }} />
          <div className="sv-form-row">
            <input className="input" placeholder="名字" value={draft.name} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
            <input className="input" placeholder="子目录" value={draft.cwd} onChange={(e) => setDraft({ ...draft, cwd: e.target.value })} />
            <input className="input" placeholder="端口" value={draft.port} inputMode="numeric"
              onChange={(e) => setDraft({ ...draft, port: e.target.value.replace(/\D/g, "") })} />
          </div>
          <div className="sv-form-row end">
            <button className="btn sm" onClick={() => setDraft(null)}>取消</button>
            <button className="btn sm p" disabled={!draft.cmd.trim()} onClick={save}>{draft.id ? "保存" : "加上"}</button>
          </div>
        </div>
      )}
    </div>
  );
}

/** 右栏「网页」：服务开的本机端口直接在这里看；刷新、转到浏览器、关掉在页签那一排 */
export function WebPane({ url, round }: { url: string; round: number }) {
  return <iframe key={round} src={url} title={url} className="sv-frame" />;
}
