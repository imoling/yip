// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 设置 · 远程连接（微信扫码对话 + 飞书审批 + 邮箱）。
import { useEffect, useState } from "react";
import { api } from "../../api";
import type { FeishuConfig, MailConfig, Settings as S, WeChatConfig } from "../../types";
import { MailLogo } from "../Logo";

/* ---------------- 3. 远程连接（微信扫码对话 + 飞书审批 + 邮箱） ---------------- */
interface MailPreset { id: string; name: string; imap: [string, number]; smtp: [string, number]; help: string }

export function RemoteSection({ wechatCfg, feishuCfg, mailCfg, onSaved, onFlash }: {
  wechatCfg: WeChatConfig;
  feishuCfg: FeishuConfig;
  mailCfg: MailConfig;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  return (
    <div className="stg-stack">
      <WeChatCard cfg={wechatCfg} onSaved={onSaved} onFlash={onFlash} />
      <FeishuCard cfg={feishuCfg} onSaved={onSaved} onFlash={onFlash} />
      <MailCard cfg={mailCfg} onSaved={onSaved} onFlash={onFlash} />
    </div>
  );
}

function WeChatCard({ cfg, onSaved, onFlash }: {
  cfg: WeChatConfig;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const [st, setSt] = useState<WeChatConfig>(cfg);
  const [note, setNote] = useState<{ cls: string; text: string }>({ cls: "", text: "" });
  const [busyTest, setBusyTest] = useState(false);

  useEffect(() => {
    setSt(cfg);
  }, [cfg]);

  // 扫码期间自动轮询二维码状态，确认后立刻刷新全局状态
  const qrStatus = st.qr?.status || "idle";
  useEffect(() => {
    if (qrStatus !== "loading" && qrStatus !== "wait" && qrStatus !== "scanned") return;
    const id = window.setInterval(async () => {
      try {
        const next = await api<WeChatConfig>("/api/settings/wechat/status");
        setSt(next);
        if (next.qr?.status === "confirmed" || (next.paired && !cfg.paired)) {
          onSaved();
          onFlash("微信已连上");
        }
      } catch {
        // ignore transient poll error
      }
    }, 1400);
    return () => window.clearInterval(id);
  }, [qrStatus, cfg.paired, onSaved, onFlash]);

  async function startQr() {
    setNote({ cls: "", text: "" });
    const r = await api<WeChatConfig>("/api/settings/wechat/qr/start", { method: "POST" });
    setSt(r);
  }

  async function patchWx(patch: Partial<WeChatConfig>) {
    const next = { ...st, ...patch };
    setSt(next);
    const res = await api<S>("/api/settings", { method: "PUT", body: { wechat: patch } });
    if (res.wechat) setSt(res.wechat);
    onSaved();
    onFlash();
  }

  async function sendTest() {
    setBusyTest(true);
    setNote({ cls: "", text: "正在往微信发消息…" });
    try {
      const r = await api<{ ok: boolean; text?: string; error?: string }>("/api/settings/wechat/test", { method: "POST" });
      setNote(r.ok ? { cls: "ok", text: r.text || "已发到微信，手机上看看" } : { cls: "bad", text: r.error || "没发出去" });
    } finally {
      setBusyTest(false);
    }
  }

  async function disconnect() {
    try {
      const r = await api<WeChatConfig>("/api/settings/wechat", { method: "DELETE" });
      setSt(r);
      setNote({ cls: "", text: "已解除绑定，要再连扫码即可" });
      onSaved();
    } catch (e) {
      setNote({ cls: "bad", text: `解除绑定失败：${(e as Error).message}` });
    }
  }

  const showQrBox = qrStatus === "loading" || qrStatus === "wait" || qrStatus === "scanned" || qrStatus === "expired" || qrStatus === "error";

  return (
    <div className="stg-card stg-wx-card">
      <div className="stg-card-hd">
        <span className="stg-chan-badge wx">微信</span>
        <div>
          <b>微信远程对话</b>
          <small className="note" style={{ display: "block" }}>出门在外用手机微信直接跟 Yip 说话、派活、批条子、收做好的文件和自拍（免公网 IP）</small>
        </div>
        <span className="sp" />
        <span className={`cap-st ${st.connected ? "ok" : st.paired ? "warn" : "off"}`}>
          <i />
          <span>{st.connected ? "在线监听中" : st.paired ? (st.enabled === false ? "已暂停" : "重连中") : "未连接"}</span>
        </span>
      </div>

      {st.paired && !showQrBox ? (
        <>
          <div className="stg-toggles">
            <label className="stg-switch-row">
              <div>
                <b>启用微信远程对话</b>
                <small>账号标识：{st.account_id?.slice(0, 18) || "已绑定"}{st.owner_id ? ` · 主人已绑定` : " · 在微信发第一句话即绑定你本人"}</small>
              </div>
              <input type="checkbox" checked={st.enabled !== false} onChange={(e) => void patchWx({ enabled: e.target.checked })} />
            </label>
            <label className="stg-switch-row">
              <div>
                <b>做完的文件和自拍自动推回微信</b>
                <small>任务收尾产物（≤25 MB）、自拍图与小视频同步发到你手机上</small>
              </div>
              <input type="checkbox" checked={st.push_deliveries !== false} onChange={(e) => void patchWx({ push_deliveries: e.target.checked })} />
            </label>
            <label className="stg-switch-row">
              <div>
                <b>待确认审批同步发到微信</b>
                <small>直接回「允许」「本次都允许」或「不行」就能远程放行</small>
              </div>
              <input type="checkbox" checked={st.push_approvals !== false} onChange={(e) => void patchWx({ push_approvals: e.target.checked })} />
            </label>
          </div>
          {st.error && <div className="note bad" style={{ marginTop: 8 }}>{st.error}</div>}
          <div className="acts" style={{ marginTop: 12 }}>
            <button type="button" className="btn sm p" disabled={busyTest} onClick={() => void sendTest()}>
              {busyTest ? "发送中…" : "发条测试消息"}
            </button>
            <button type="button" className="btn sm" onClick={() => void startQr()}>换号重扫</button>
            <button type="button" className="btn sm" style={{ color: "var(--danger)" }} onClick={() => void disconnect()}>断开绑定</button>
            {note.text && <span className={`note ${note.cls}`}>{note.text}</span>}
          </div>
        </>
      ) : (
        <div className="stg-wx-connect">
          {showQrBox ? (
            <div className="stg-qr-box">
              {st.qr?.qr_image ? (
                <img src={st.qr.qr_image} alt="微信扫码" className="stg-qr-img" />
              ) : (
                <div className="stg-qr-placeholder">{qrStatus === "loading" ? "正在取码…" : "二维码未生成"}</div>
              )}
              <div className="stg-qr-info">
                <b>
                  {qrStatus === "scanned"
                    ? "✓ 已扫码，请在手机微信上点确认"
                    : qrStatus === "expired"
                      ? "二维码已过期"
                      : qrStatus === "error"
                        ? "获取二维码出错"
                        : "请打开手机微信扫一扫"}
                </b>
                <p className="note">
                  {st.qr?.error || "扫完在手机上点一下确认连接，连上后给它发第一句话即可随时远程对话和收文件。"}
                </p>
                <div className="acts">
                  <button type="button" className="btn sm p" onClick={() => void startQr()}>刷新二维码</button>
                  {st.qr?.qr_url && (
                    <a className="lk" href={st.qr.qr_url} target="_blank" rel="noreferrer">打不开码？点此打开链接</a>
                  )}
                </div>
              </div>
            </div>
          ) : (
            <div className="acts">
              <button type="button" className="btn p" onClick={() => void startQr()}>扫码连接微信</button>
              <span className="note">使用腾讯官方机器人通道，不用填密钥，扫一下就通</span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function FeishuCard({ cfg, onSaved, onFlash }: {
  cfg: FeishuConfig;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const [f, setF] = useState<FeishuConfig>({ enabled: false, receive_id_type: "open_id", ...cfg });
  const [open, setOpen] = useState<boolean>(Boolean(cfg.enabled || cfg.app_id));
  const [note, setNote] = useState<{ cls: string; text: string }>({ cls: "", text: "" });
  const [busy, setBusy] = useState(false);

  const set = <K extends keyof FeishuConfig>(k: K, v: FeishuConfig[K]) => setF({ ...f, [k]: v });

  async function testAndSave() {
    setBusy(true);
    setNote({ cls: "", text: "正在保存并发测试卡片…" });
    try {
      const next = { ...f, enabled: true };
      setF(next);
      await api("/api/settings", { method: "PUT", body: { feishu: next } });
      const r = await api<{ ok: boolean; error?: string }>("/api/settings/feishu/test", { body: next });
      setNote(r.ok ? { cls: "ok", text: "已保存并发到飞书，去手机看看" } : { cls: "bad", text: `已保存配置，但发送未通：${r.error || "请检查凭证"}` });
      onSaved();
      if (r.ok) onFlash("飞书审批已启用");
    } catch (e) {
      setNote({ cls: "bad", text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  async function toggleEnabled(en: boolean) {
    const next = { ...f, enabled: en };
    setF(next);
    await api("/api/settings", { method: "PUT", body: { feishu: next } });
    onSaved();
    onFlash();
  }

  return (
    <div className="stg-card">
      <div className="stg-card-hd" style={{ cursor: "pointer" }} onClick={() => setOpen(!open)}>
        <span className="stg-chan-badge fs">飞书</span>
        <div>
          <b>飞书互动卡片审批</b>
          <small className="note" style={{ display: "block" }}>推送带按钮的审批卡片到飞书，免公网 IP 长连接</small>
        </div>
        <span className="sp" />
        <span className={`cap-st ${cfg.connected ? "ok" : cfg.enabled ? "warn" : "off"}`}>
          <i />
          <span>{cfg.connected ? "长连接在线" : cfg.error || (cfg.enabled ? "待连接" : "未启用")}</span>
        </span>
        <button type="button" className="lk">{open ? "收起" : "配置 ›"}</button>
      </div>

      {open && (
        <div style={{ marginTop: 12 }}>
          <label className="stg-switch-row" style={{ marginBottom: 12 }}>
            <div><b>启用飞书长连接审批</b></div>
            <input type="checkbox" checked={Boolean(f.enabled)} onChange={(e) => void toggleEnabled(e.target.checked)} />
          </label>
          <div className="grid2">
            <label className="field">
              <span>App ID</span>
              <input className="input" value={f.app_id || ""} onChange={(e) => set("app_id", e.target.value)} placeholder="cli_xxxxxxxx" />
            </label>
            <label className="field">
              <span>App Secret</span>
              <input className="input" type="password" autoComplete="off" value={f.app_secret || ""} onChange={(e) => set("app_secret", e.target.value)} />
            </label>
          </div>
          <div className="grid2">
            <label className="field">
              <span>接收类型</span>
              <select className="input" value={f.receive_id_type || "open_id"} onChange={(e) => set("receive_id_type", e.target.value as "open_id" | "chat_id")}>
                <option value="open_id">个人（open_id）</option>
                <option value="chat_id">群聊（chat_id）</option>
              </select>
            </label>
            <label className="field">
              <span>接收人 / 群 ID</span>
              <input className="input" value={f.receive_id || ""} onChange={(e) => set("receive_id", e.target.value)} placeholder="ou_xxx 或 oc_xxx" />
            </label>
          </div>
          <div className="acts">
            <button type="button" className="btn sm p" disabled={busy} onClick={() => void testAndSave()}>
              {busy ? "测试中…" : "发测试卡片并启用"}
            </button>
            <span className={`note ${note.cls}`}>{note.text}</span>
          </div>
        </div>
      )}
    </div>
  );
}

function MailCard({ cfg, onSaved, onFlash }: {
  cfg: MailConfig;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const [presets, setPresets] = useState<MailPreset[]>([]);
  const [f, setF] = useState<MailConfig>({ provider: "qq", imap_port: 993, smtp_port: 465, ...cfg });
  const [open, setOpen] = useState<boolean>(Boolean(cfg.address));
  const [more, setMore] = useState(f.provider === "custom");
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ cls: string; text: string }>({ cls: "", text: "" });

  useEffect(() => { api<MailPreset[]>("/api/mail/presets").then(setPresets).catch(() => {}); }, []);

  const preset = presets.find((p) => p.id === f.provider);
  function pick(id: string) {
    const p = presets.find((x) => x.id === id);
    setF({ ...f, provider: id, imap_host: p?.imap[0] || "", imap_port: p?.imap[1] || 993, smtp_host: p?.smtp[0] || "", smtp_port: p?.smtp[1] || 465 });
    setMore(id === "custom");
  }
  const set = (k: keyof MailConfig) => (e: { target: { value: string } }) => setF({ ...f, [k]: k.endsWith("port") ? Number(e.target.value) : e.target.value });

  async function testAndSave() {
    setBusy(true);
    setNote({ cls: "", text: "正在测试连接…" });
    try {
      const r = await api<{ ok: boolean; text?: string; error?: string }>("/api/mail/test", { body: f });
      if (r.ok) {
        await api("/api/settings", { method: "PUT", body: { mail: f } });
        setNote({ cls: "ok", text: `${r.text || "连接成功"} · 已自动保存` });
        onSaved();
        onFlash("邮箱已连上");
      } else {
        setNote({ cls: "bad", text: r.error || "连不上，请检查授权码" });
      }
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="stg-card">
      <div className="stg-card-hd" style={{ cursor: "pointer" }} onClick={() => setOpen(!open)}>
        <span className="stg-chan-badge mail">邮箱</span>
        <div>
          <b>工作邮箱</b>
          <small className="note" style={{ display: "block" }}>队员可搜信、读信、起草邮件；真正发信前每封必先问你</small>
        </div>
        <span className="sp" />
        <span className={`cap-st ${cfg.address ? "ok" : "off"}`}>
          <i />
          <span>{cfg.address || "未接"}</span>
        </span>
        <button type="button" className="lk">{open ? "收起" : "配置 ›"}</button>
      </div>

      {open && (
        <div style={{ marginTop: 12 }}>
          <div className="pwall">
            {presets.map((p) => (
              <button key={p.id} type="button" className={`pcard ${f.provider === p.id ? "on" : ""}`} onClick={() => pick(p.id)}>
                <MailLogo id={p.id} />
                <span><b>{p.name}</b></span>
              </button>
            ))}
          </div>
          {preset?.help && <div className="note" style={{ marginBottom: 10 }}>{preset.help}</div>}
          <div className="grid2">
            <label className="field"><span>邮箱地址</span><input className="input" value={f.address || ""} onChange={set("address")} placeholder="name@qq.com" /></label>
            <label className="field"><span>授权码</span><input className="input" type="password" autoComplete="off" value={f.password || ""} onChange={set("password")} />
              <small>邮箱设置里生成的客户端授权码</small></label>
          </div>
          <label className="field"><span>发信署名</span><input className="input" value={f.name || ""} onChange={set("name")} placeholder="收件人看到的名字，可不填" /></label>
          {more ? (
            <div className="grid2">
              <label className="field"><span>收信服务器（IMAP）</span><input className="input" value={f.imap_host || ""} onChange={set("imap_host")} /></label>
              <label className="field"><span>端口</span><input className="input" type="number" value={f.imap_port || 993} onChange={set("imap_port")} /></label>
              <label className="field"><span>发信服务器（SMTP）</span><input className="input" value={f.smtp_host || ""} onChange={set("smtp_host")} /></label>
              <label className="field"><span>端口</span><input className="input" type="number" value={f.smtp_port || 465} onChange={set("smtp_port")} /></label>
            </div>
          ) : (
            <button type="button" className="lk" style={{ marginBottom: 12 }} onClick={() => setMore(true)}>自定义服务器地址 ›</button>
          )}
          <div className="acts">
            <button type="button" className="btn sm p" disabled={busy} onClick={() => void testAndSave()}>
              {busy ? "连接中…" : "测试并保存"}
            </button>
            <span className={`note ${note.cls}`}>{note.text}</span>
          </div>
        </div>
      )}
    </div>
  );
}
