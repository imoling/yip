// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 模型与能力：左栏 8 项分工总表（大脑 + 听说看画拍搜），右栏同屏服务配置工作台，测通即存、当场勾选分工。
import { useEffect, useRef, useState } from "react";
import { api, rawUrl } from "../api";
import type { Settings as S, YipSettings } from "../types";
import { ProviderLogo } from "./Logo";
import { AudioPlayer } from "./MediaPlayer";

interface CapRow {
  slot: string;
  group: "brain" | "media";
  icon: string;
  title: string;
  sub: string;
  ref: string;
  who: string;
  logo: string;
  state: "ok" | "warn" | "off";
  text: string;
  action: string;
}

interface CandidateGroup {
  service_id: string;
  name: string;
  logo: string;
  badge?: string;
  items: { ref: string; label: string; note?: string }[];
}

interface ServiceCard {
  id: string;
  name: string;
  logo: string;
  connected: boolean;
  status_text: string;
  badge?: string;
  builtin: boolean;
  kind: "local" | "xfyun-tts" | "provider" | "adapter";
}

interface DiscoveredSkill {
  id: string;
  skill: string;
  service_id: string;
  slot: string;
  title: string;
}

interface CapsStatus {
  rows: CapRow[];
  services: ServiceCard[];
  connected_count: number;
  discovered: DiscoveredSkill[];
  candidates: Record<string, CandidateGroup[]>;
  has_brain: boolean;
}

const SEARCH_NAMES: Record<YipSettings["search"]["provider"], string> = {
  keenable: "Keenable · 免密",
  ddgs: "DuckDuckGo · 免密",
  bocha: "博查搜索",
  tavily: "Tavily 搜索",
};

const SLOT_CN: Record<string, string> = {
  daily: "日常对话",
  hard: "难活深想",
  hear: "听（语音转文字）",
  speak: "说（文字转语音）",
  see: "看（读图与自查）",
  draw: "画（生图与自拍）",
  film: "拍（生视频）",
};

export function ModelCaps({ s, onSaved, onFlashSaved }: {
  s: S;
  onSaved: () => void;
  onFlashSaved?: (msg?: string) => void;
}) {
  const [data, setData] = useState<CapsStatus | null>(null);
  const [openPop, setOpenPop] = useState<string>("");
  const [trying, setTrying] = useState<Record<string, { state: string; text: string; audioUrl?: string }>>({});
  const [activeSid, setActiveSid] = useState<string>("");

  async function refresh() {
    const r = await api<CapsStatus>("/api/caps");
    setData(r);
    if (!activeSid && r.services.length > 0) {
      const firstConn = r.services.find((c) => c.connected && c.kind === "provider") || r.services.find((c) => c.connected) || r.services[0];
      if (firstConn) setActiveSid(firstConn.id);
    }
  }

  useEffect(() => {
    void refresh();
    api<CapsStatus>("/api/caps/refresh-models", { method: "POST" }).then(setData).catch(() => {});
  }, [s.model, s.fast_model, s.vision_model, s.image_model, s.video_model]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!openPop) return;
    const onDown = (e: PointerEvent) => {
      if (!(e.target as HTMLElement | null)?.closest(".cap-who-wrap")) setOpenPop("");
    };
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setOpenPop("");
    };
    document.addEventListener("pointerdown", onDown);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("pointerdown", onDown);
      document.removeEventListener("keydown", onKey);
    };
  }, [openPop]);

  async function pickSlot(slot: string, ref: string) {
    setOpenPop("");
    const r = await api<CapsStatus>("/api/caps/slots", { method: "PUT", body: { [slot]: ref } });
    setData(r);
    onSaved();
    onFlashSaved?.();
  }

  async function pickSearch(provider: YipSettings["search"]["provider"]) {
    setOpenPop("");
    await api("/api/settings", { method: "PUT", body: { yip: { search: { ...s.yip.search, provider } } } });
    onSaved();
    onFlashSaved?.();
    if (provider === "bocha" || provider === "tavily") {
      setActiveSid("__search__");
    }
  }

  async function runRowAction(row: CapRow) {
    if (row.action === "接一个") {
      const firstOff = data?.services.find((x) => !x.connected && x.kind === "provider") || data?.services[0];
      if (firstOff) setActiveSid(firstOff.id);
      return;
    }
    if (row.action === "换一个") {
      setOpenPop(row.slot);
      return;
    }
    if (row.action === "装一下") {
      setActiveSid("local");
      return;
    }
    setTrying((m) => ({ ...m, [row.slot]: { state: "busy", text: "正在试…" } }));
    try {
      const r = await api<{ ok: boolean; text?: string; error?: string; preview?: { type?: string; url?: string } }>(
        "/api/caps/try",
        { body: { target: row.slot } }
      );
      setTrying((m) => ({
        ...m,
        [row.slot]: {
          state: r.ok ? "ok" : "bad",
          text: r.ok ? (r.text || "能用") : (r.error || "没通"),
          audioUrl: r.preview?.type === "audio" ? r.preview.url : undefined,
        },
      }));
      await refresh();
    } catch (e) {
      setTrying((m) => ({ ...m, [row.slot]: { state: "bad", text: (e as Error).message } }));
    }
  }

  async function adopt(item: DiscoveredSkill) {
    try {
      await api(`/api/caps/discover/${item.id}/adopt`, { method: "POST" });
      await refresh();
      onSaved();
      onFlashSaved?.("已接上现成服务");
    } catch {
      setActiveSid(item.service_id);
    }
  }

  async function dismiss(item: DiscoveredSkill) {
    const r = await api<CapsStatus>(`/api/caps/discover/${item.id}/dismiss`, { method: "POST" });
    setData(r);
  }

  if (!data) return <div className="note">正在读取模型与能力…</div>;

  const brainRows = data.rows.filter((r) => r.group === "brain");
  const mediaRows = data.rows.filter((r) => r.group === "media");
  const searchProv = s.yip.search?.provider || "keenable";
  const searchNeedsKey = searchProv === "bocha" || searchProv === "tavily";
  const searchReady = !searchNeedsKey || Boolean(s.yip.search?.api_key);

  const renderRow = (row: CapRow) => {
    const t = trying[row.slot];
    const groups = data.candidates[row.slot] || [];
    const curPid = row.ref.includes(":") ? row.ref.split(":")[0] : "";
    const askYipFix = () => {
      const errText = t?.state === "bad" ? t.text : row.text;
      const msg = [
        `「${SLOT_CN[row.slot] || row.title}」现在用不了，帮我在这台电脑上排查并修好。`,
        `当前服务：${row.who || "未选"}（${row.ref || "无"}）`,
        `报错提示：${errText}`,
      ].join("\n");
      window.dispatchEvent(new CustomEvent("yip:ask", { detail: msg }));
    };
    const needFix = row.state === "warn" || t?.state === "bad";
    return (
      <div key={row.slot} className="cap-row-wrap">
        <div className="cap-row">
          <span className="cap-ic">{row.icon}</span>
          <div className="cap-meta">
            <b>{row.title}</b>
            <small>{row.sub}</small>
          </div>
          <div className="cap-who-wrap">
            <button
              type="button"
              className={`cap-who ${!row.ref || row.ref === "off" ? "none" : ""}`}
              onClick={() => setOpenPop(openPop === row.slot ? "" : row.slot)}
            >
              {row.logo && row.logo !== "local" && <ProviderLogo id={row.logo} size={15} />}
              <span>{row.who}</span>
              <span className="cap-chev">{openPop === row.slot ? "▴" : "▾"}</span>
            </button>
            {openPop === row.slot && (
              <div className="cap-pop">
                {groups.map((g) => (
                  <div key={g.service_id || g.name}>
                    <div className="cap-pop-h">
                      {g.logo && g.logo !== "local" && <ProviderLogo id={g.logo} size={13} />}
                      <span>{g.name}</span>
                      {g.badge && <span className="cap-badge">{g.badge}</span>}
                    </div>
                    {g.items.map((it) => (
                      <button
                        type="button"
                        key={it.ref || "same"}
                        className={`cap-pop-it ${row.ref === it.ref ? "on" : ""}`}
                        onClick={() => void pickSlot(row.slot, it.ref)}
                      >
                        <span>{row.ref === it.ref ? "✓ " : ""}{it.label}</span>
                        {it.note && <small>{it.note}</small>}
                      </button>
                    ))}
                  </div>
                ))}
                <div className="cap-pop-sep" />
                {row.slot !== "daily" && (
                  <button type="button" className="cap-pop-it" onClick={() => void pickSlot(row.slot, "off")}>关</button>
                )}
                <button type="button" className="cap-pop-it new" onClick={() => {
                  setOpenPop("");
                  setActiveSid(curPid || "custom");
                }}>在右栏配置服务 ›</button>
              </div>
            )}
          </div>
          <span className={`cap-st ${t?.state === "bad" ? "warn" : row.state}`} onClick={() => curPid && setActiveSid(curPid)} style={{ cursor: curPid ? "pointer" : "default" }}>
            <i />
            <span>{t ? t.text : row.text}</span>
          </span>
          <div className="cap-act">
            {needFix && (
              <button
                type="button"
                className="btn sm"
                title="切到对话，把报错发给 Yip 让它帮你排查和修复"
                onClick={askYipFix}
              >
                交给 Yip
              </button>
            )}
            {row.action && (
              <button
                type="button"
                className={`btn sm ${row.action === "接一个" && row.slot === "daily" ? "p" : ""}`}
                disabled={t?.state === "busy"}
                onClick={() => void runRowAction(row)}
              >
                {row.action}
              </button>
            )}
          </div>
        </div>
        {t?.audioUrl && (
          <div className="cap-audio-preview">
            <AudioPlayer compact autoPlay src={rawUrl(t.audioUrl)} />
          </div>
        )}
      </div>
    );
  };

  return (
    <div className="caps-workbench">
      {data.discovered.length > 0 && (
        <div className="caps-found-bar">
          {data.discovered.map((d) => (
            <div key={d.id} className="cap-found">
              <span>发现本机现成凭证：{d.title}</span>
              <span className="sp" />
              <button type="button" className="btn sm p" onClick={() => void adopt(d)}>一键接上</button>
              <button type="button" className="btn sm" onClick={() => void dismiss(d)}>忽略</button>
            </div>
          ))}
        </div>
      )}

      <div className="caps-split">
        {/* 左栏：8 项能力分工总表 */}
        <div className="caps-left">
          <div className="caps-grp">大脑</div>
          <div className="caps-rows">{brainRows.map(renderRow)}</div>

          <div className="caps-grp">多模态与检索</div>
          <div className="caps-rows">
            {mediaRows.map(renderRow)}

            {/* 第 8 项：平时联网搜索（从原通用页并入） */}
            <div className="cap-row-wrap">
              <div className="cap-row">
                <span className="cap-ic">搜</span>
                <div className="cap-meta">
                  <b>搜</b>
                  <small>查实时新闻、价格、事实</small>
                </div>
                <div className="cap-who-wrap">
                  <button
                    type="button"
                    className="cap-who"
                    onClick={() => setOpenPop(openPop === "__search__" ? "" : "__search__")}
                  >
                    <span>{SEARCH_NAMES[searchProv]}</span>
                    <span className="cap-chev">{openPop === "__search__" ? "▴" : "▾"}</span>
                  </button>
                  {openPop === "__search__" && (
                    <div className="cap-pop">
                      {(Object.keys(SEARCH_NAMES) as YipSettings["search"]["provider"][]).map((k) => (
                        <button
                          type="button"
                          key={k}
                          className={`cap-pop-it ${searchProv === k ? "on" : ""}`}
                          onClick={() => void pickSearch(k)}
                        >
                          <span>{searchProv === k ? "✓ " : ""}{SEARCH_NAMES[k]}</span>
                        </button>
                      ))}
                    </div>
                  )}
                </div>
                <span className={`cap-st ${searchReady ? "ok" : "warn"}`} onClick={() => setActiveSid("__search__")} style={{ cursor: "pointer" }}>
                  <i />
                  <span>{searchReady ? "能用" : "差密钥"}</span>
                </span>
                <div className="cap-act">
                  {searchNeedsKey && (
                    <button type="button" className="btn sm" onClick={() => setActiveSid("__search__")}>填密钥</button>
                  )}
                </div>
              </div>
            </div>
          </div>
        </div>

        {/* 右栏：同屏常驻服务配置台 */}
        <div className="caps-right">
          {(() => {
            const voiceLocalIds = new Set(["local", "xfyun-tts"]);
            const llmSvcs = data.services.filter((c) => !voiceLocalIds.has(c.id));
            const voiceSvcs = data.services.filter((c) => voiceLocalIds.has(c.id));
            const renderChip = (c: ServiceCard) => (
              <button
                type="button"
                key={c.id}
                className={`cap-svc-chip ${activeSid === c.id ? "sel" : ""} ${c.connected ? "on" : ""}`}
                onClick={() => setActiveSid(c.id)}
              >
                <i className={`dot ${c.connected ? "ok" : ""}`} />
                {c.logo && c.logo !== "local" && <ProviderLogo id={c.logo} size={14} />}
                <span>{c.name}</span>
              </button>
            );
            return (
              <div className="cap-chip-groups">
                <div className="cap-chip-grp">
                  <div className="caps-grp">大模型与多模态</div>
                  <div className="cap-chip-wall">{llmSvcs.map(renderChip)}</div>
                </div>
                <div className="cap-chip-row2">
                  {voiceSvcs.length > 0 && (
                    <div className="cap-chip-grp">
                      <div className="caps-grp">语音与本机</div>
                      <div className="cap-chip-wall">{voiceSvcs.map(renderChip)}</div>
                    </div>
                  )}
                  <div className="cap-chip-grp">
                    <div className="caps-grp">联网检索</div>
                    <div className="cap-chip-wall">
                      <button
                        type="button"
                        className={`cap-svc-chip ${activeSid === "__search__" ? "sel" : ""} ${searchReady ? "on" : ""}`}
                        onClick={() => setActiveSid("__search__")}
                      >
                        <i className={`dot ${searchReady ? "ok" : ""}`} />
                        <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
                          <circle cx="8" cy="8" r="6" />
                          <path d="M2.4 8h11.2M8 2a9 9 0 0 1 0 12M8 2a9 9 0 0 0 0 12" />
                        </svg>
                        <span>联网搜索</span>
                      </button>
                    </div>
                  </div>
                </div>
              </div>
            );
          })()}

          <div className="cap-bench-card">
            {activeSid === "__search__" ? (
              <SearchBench yip={s.yip} onSaved={() => { onSaved(); onFlashSaved?.(); }} />
            ) : activeSid ? (
              <ServiceDetail
                sid={activeSid}
                data={data}
                onPickSlot={pickSlot}
                onChanged={async (flash) => {
                  await refresh();
                  api<CapsStatus>("/api/caps/refresh-models", { method: "POST" }).then(setData).catch(() => {});
                  onSaved();
                  if (flash) onFlashSaved?.(flash);
                }}
              />
            ) : (
              <div className="note">点上方任一服务查看或填入密钥</div>
            )}
          </div>

          <div className="cap-ask-yip">
            <span>手头只有陌生接口文档或脚本？</span>
            <button
              type="button"
              className="lk"
              onClick={() => window.dispatchEvent(new CustomEvent("yip:ask", {
                detail: "我想接入一个新的模型或多媒体服务，等下把接口文档和密钥发给你帮我接好",
              }))}
            >
              去对话里丢给 Yip 接 ›
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}

function SearchBench({ yip, onSaved }: { yip: YipSettings; onSaved: () => void }) {
  const [prov, setProv] = useState<YipSettings["search"]["provider"]>(yip.search.provider || "keenable");
  const [key, setKey] = useState(yip.search.api_key || "");
  const [note, setNote] = useState<{ cls: string; text: string }>({ cls: "", text: "" });

  useEffect(() => {
    setProv(yip.search.provider || "keenable");
    setKey(yip.search.api_key || "");
  }, [yip.search.provider, yip.search.api_key]);

  async function saveSearch(nextProv: YipSettings["search"]["provider"], nextKey: string) {
    await api("/api/settings", {
      method: "PUT",
      body: { yip: { search: { ...yip.search, provider: nextProv, api_key: nextKey } } },
    });
    setNote({ cls: "ok", text: "已保存" });
    onSaved();
  }

  return (
    <div className="cap-det">
      <div className="cap-dh"><b>联网搜索服务</b></div>
      <div className="field">
        <span>平时搜索用哪家</span>
        <div className="seg" style={{ justifySelf: "start" }}>
          {(["keenable", "ddgs", "bocha", "tavily"] as const).map((p) => (
            <button
              key={p}
              type="button"
              className={prov === p ? "on" : ""}
              onClick={() => {
                setProv(p);
                if (p === "keenable" || p === "ddgs") void saveSearch(p, key);
              }}
            >
              {p === "keenable" ? "Keenable（免密）" : p === "ddgs" ? "DuckDuckGo（免密）" : p === "bocha" ? "博查" : "Tavily"}
            </button>
          ))}
        </div>
      </div>
      {(prov === "bocha" || prov === "tavily") && (
        <label className="field">
          <span>{prov === "bocha" ? "博查" : "Tavily"} 密钥</span>
          <div style={{ display: "flex", gap: 8 }}>
            <input
              className="input"
              style={{ flex: 1 }}
              type="password"
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder="填完点右侧保存"
            />
            <button type="button" className="btn sm p" onClick={() => void saveSearch(prov, key)}>保存启用</button>
          </div>
        </label>
      )}
      <small className="note">免密搜索开箱即用，搜不动时会自动切备用源；深度调研也可以在左侧「连接器」里接 Tavily。</small>
      {note.text && <div className={`note ${note.cls}`}>{note.text}</div>}
    </div>
  );
}

/** 服务内嵌工作台：本机模型 / 讯飞超拟人 / 自定义接入 / OpenAI 兼容服务（测通即保存 + 当场勾分工） */
function ServiceDetail({ sid, data, onPickSlot, onChanged }: {
  sid: string;
  data: CapsStatus;
  onPickSlot: (slot: string, ref: string) => Promise<void>;
  onChanged: (flash?: string) => Promise<void>;
}) {
  const [d, setD] = useState<any>(null);
  const [note, setNote] = useState<{ cls: string; text: string; detail?: string; audioUrl?: string }>({ cls: "", text: "" });
  const [code, setCode] = useState<{ adapter_json: string; run_py: string; notes_md: string } | null>(null);
  const [base, setBase] = useState("");
  const [key, setKey] = useState("");
  const [modelName, setModelName] = useState("");
  const [models, setModels] = useState<string[]>([]);
  const [xf, setXf] = useState({ APPID: "", APIKey: "", APISecret: "" });
  const [customVcn, setCustomVcn] = useState("");
  const [busy, setBusy] = useState(false);
  const timerRef = useRef<number>(0);

  async function loadModels(id: string, b: string, k: string) {
    const r = await api<{ models: string[] }>("/api/settings/models", { body: { provider: id, base_url: b, api_key: k } })
      .catch(() => ({ models: [] as string[] }));
    setModels(r.models || []);
  }

  async function load() {
    setNote({ cls: "", text: "" });
    setCode(null);
    const r = await api<any>(`/api/caps/services/${sid}`);
    setD(r);
    if (r.kind === "provider") {
      setBase(r.base_url || "");
      setKey(r.has_key ? "••••••" : "");
      setModelName(r.model || "");
      if (r.has_key || r.managed || !r.needs_key) void loadModels(r.id, r.base_url || "", "");
    }
  }

  useEffect(() => {
    void load();
    return () => window.clearInterval(timerRef.current);
  }, [sid]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    window.clearInterval(timerRef.current);
    if (d?.kind === "local" && (d.models || []).some((m: any) => m.state === "downloading")) {
      timerRef.current = window.setInterval(() => void load(), 1200);
    }
    return () => window.clearInterval(timerRef.current);
  }, [d]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!d) return <div className="note">正在读取服务…</div>;

  async function disconnect() {
    await api(`/api/caps/services/${sid}`, { method: "DELETE" });
    await onChanged("已断开服务");
    await load();
  }

  if (d.kind === "local") {
    return (
      <div className="cap-det">
        <div className="cap-dh">
          <span className="cap-sc-glyph big">本</span>
          <b>本机离线模型</b>
          <span className="sp" />
          <span className="note">占用 {d.disk.used_human} · 剩余 {d.disk.free_human}</span>
        </div>
        {(d.models || []).map((m: any) => (
          <div key={m.id} className="cap-lr">
            <div><b>{m.name}</b><small>{m.cap}</small></div>
            <span className={m.state === "installed" || m.state === "shared" ? "ok" : "note"}>
              {m.state === "installed" ? "已装" : m.state === "shared" ? "本机已有" : `${m.size_mb} MB`}
            </span>
            <div className="cap-lr-where">
              {m.state === "downloading" ? (
                <>
                  <div className="cap-bar"><i style={{ width: `${m.progress || 5}%` }} /></div>
                  <small>正在下载 {m.progress || 0}%</small>
                </>
              ) : (
                <span>{m.where}</span>
              )}
            </div>
            <div>
              {m.state === "missing" || m.state === "paused" || m.state === "error" ? (
                <button type="button" className="btn sm p" onClick={async () => {
                  await api(`/api/caps/local/${m.id}/install`, { method: "POST" });
                  await load();
                }}>装一下</button>
              ) : m.state === "downloading" ? (
                <button type="button" className="btn sm" onClick={async () => {
                  await api(`/api/caps/local/${m.id}/pause`, { method: "POST" });
                  await load();
                }}>暂停</button>
              ) : m.removable ? (
                <button type="button" className="btn sm" onClick={async () => {
                  await api(`/api/caps/local/${m.id}`, { method: "DELETE" });
                  await load();
                  await onChanged();
                }}>删除</button>
              ) : null}
            </div>
          </div>
        ))}
        <div className="cap-lr">
          <div><b>Ollama</b><small>{d.ollama.cap}</small></div>
          <span className={d.ollama.running ? "ok" : d.ollama.installed ? "warn" : "note"}>
            {d.ollama.running ? "运行中" : d.ollama.installed ? "装了没开" : "没装"}
          </span>
          <div className="cap-lr-where">{d.ollama.where}</div>
          <div>
            {d.ollama.installed && !d.ollama.running && (
              <button type="button" className="btn sm" onClick={async () => {
                const r = await api<{ ok: boolean; error?: string }>("/api/caps/local/ollama/start", { method: "POST" });
                setNote(r.ok ? { cls: "ok", text: "Ollama 已打开" } : { cls: "bad", text: r.error || "没拉起来" });
                await load();
                await onChanged();
              }}>打开</button>
            )}
          </div>
        </div>
        {note.text && <div className={`note ${note.cls}`}>{note.text}</div>}
      </div>
    );
  }

  if (d.kind === "xfyun-tts") {
    return (
      <div className="cap-det">
        <div className="cap-dh">
          <ProviderLogo id="xfyun" size={24} />
          <b>讯飞超拟人语音</b>
          <span className="sp" />
          <button type="button" className="btn sm" onClick={async () => {
            setNote({ cls: "", text: "正在试听…" });
            const r = await api<{ ok: boolean; text?: string; error?: string; preview?: { type?: string; url?: string } }>("/api/caps/try", { body: { target: "service:xfyun-tts" } });
            setNote(r.ok
              ? { cls: "ok", text: r.text || "通了", audioUrl: r.preview?.type === "audio" ? r.preview.url : undefined }
              : { cls: "bad", text: r.error || "没通" });
          }}>试听一句</button>
        </div>
        {note.audioUrl && (
          <div className="cap-audio-preview">
            <AudioPlayer compact autoPlay src={rawUrl(note.audioUrl)} />
          </div>
        )}
        <div className="field">
          <span>音色角色（点一下立即切换）</span>
          <div className="mchips">
            {(d.voices || []).map((v: { id: string; label: string; note: string }) => (
              <button
                key={v.id}
                type="button"
                className={d.current_voice === v.id ? "on" : ""}
                title={`${v.id} · ${v.note}`}
                onClick={async () => {
                  await api("/api/caps/services/xfyun-tts/secrets", { method: "PUT", body: { secrets: { default_vcn: v.id } } });
                  await api("/api/caps/slots", { method: "PUT", body: { speak: `xfyun-tts:${v.id}` } });
                  setNote({ cls: "ok", text: `已换成 ${v.label}` });
                  await load();
                  await onChanged("音色已切换");
                }}
              >
                {v.label} · {v.note}
              </button>
            ))}
          </div>
          <div style={{ display: "flex", gap: 6, marginTop: 6 }}>
            <input
              className="input"
              style={{ flex: 1 }}
              value={customVcn}
              onChange={(e) => setCustomVcn(e.target.value)}
              placeholder="其他发音人编码，如 x6_lingxiaoxuan_pro"
            />
            <button type="button" className="btn sm" onClick={async () => {
              const v = customVcn.trim();
              if (!v) return;
              await api("/api/caps/services/xfyun-tts/secrets", { method: "PUT", body: { secrets: { default_vcn: v } } });
              await api("/api/caps/slots", { method: "PUT", body: { speak: `xfyun-tts:${v}` } });
              setCustomVcn("");
              setNote({ cls: "ok", text: `已换成 ${v}` });
              await load();
              await onChanged("音色已切换");
            }}>使用</button>
          </div>
        </div>
        <div className="field">
          <span>语速</span>
          <div className="seg" style={{ justifySelf: "start" }}>
            {(d.speeds || [{ value: 44, label: "稍慢" }, { value: 52, label: "标准" }, { value: 58, label: "稍快" }, { value: 66, label: "快" }]).map((sp: { value: number; label: string }) => (
              <button
                key={sp.value}
                type="button"
                className={Number(d.speed || 58) === sp.value ? "on" : ""}
                onClick={async () => {
                  await api("/api/caps/services/xfyun-tts/secrets", { method: "PUT", body: { secrets: { speed: String(sp.value) } } });
                  setNote({ cls: "ok", text: `语速已调为${sp.label}` });
                  await load();
                  await onChanged("语速已保存");
                }}
              >
                {sp.label}
              </button>
            ))}
          </div>
        </div>
        <details className="smore" open={!d.secrets?.ready}>
          <summary>{d.secrets?.ready ? "更新密钥（已存妥）" : "填入讯飞密钥"}</summary>
          <div className="grid3" style={{ marginTop: 8 }}>
            <label className="field"><span>APPID</span><input className="input" value={xf.APPID} onChange={(e) => setXf({ ...xf, APPID: e.target.value })} placeholder="不改留空" /></label>
            <label className="field"><span>APIKey</span><input className="input" type="password" value={xf.APIKey} onChange={(e) => setXf({ ...xf, APIKey: e.target.value })} /></label>
            <label className="field"><span>APISecret</span><input className="input" type="password" value={xf.APISecret} onChange={(e) => setXf({ ...xf, APISecret: e.target.value })} /></label>
          </div>
          <div className="acts">
            <button type="button" className="btn sm p" onClick={async () => {
              await api("/api/caps/services/xfyun-tts/secrets", { method: "PUT", body: { secrets: xf } });
              setXf({ APPID: "", APIKey: "", APISecret: "" });
              const r = await api<{ ok: boolean; text?: string; error?: string; preview?: { type?: string; url?: string } }>("/api/caps/try", { body: { target: "service:xfyun-tts" } });
              setNote(r.ok
                ? { cls: "ok", text: `密钥已保存 · ${r.text || "试听通过"}`, audioUrl: r.preview?.type === "audio" ? r.preview.url : undefined }
                : { cls: "bad", text: `已存，但试听未通：${r.error || ""}` });
              await load();
              await onChanged("密钥已保存");
            }}>保存并试听</button>
            {d.secrets?.ready && (
              <button type="button" className="btn sm" style={{ color: "var(--danger)" }} onClick={() => void disconnect()}>断开</button>
            )}
          </div>
        </details>
        {note.text && <div className={`note ${note.cls}`}>{note.text}</div>}
      </div>
    );
  }

  if (d.kind === "adapter") {
    return (
      <div className="cap-det">
        <div className="cap-dh">
          <span className="cap-sc-glyph big">{d.name.slice(0, 1)}</span>
          <b>{d.name}</b>
          {d.made_by === "yip" && <span className="cap-badge">Yip 接的</span>}
          <span className="sp" />
          <button type="button" className="btn sm" onClick={async () => {
            setNote({ cls: "", text: "正在试…" });
            const r = await api<{ ok: boolean; text?: string; error?: string }>("/api/caps/try", { body: { target: `service:${d.id}` } });
            setNote(r.ok ? { cls: "ok", text: r.text || "通了" } : { cls: "bad", text: r.error || "没通" });
          }}>试一下</button>
        </div>
        <div className="cap-kv">
          <span>支持能力</span><span>{(d.cap_labels || []).join("、")}</span>
          <span>当前负责</span><span>{(d.used_in || []).join("、") || "未分配"}</span>
          <span>允许域名</span><code>{(d.hosts || []).join("、") || "无"}</code>
          <span>脚本位置</span>
          <span>
            <code>{d.rel_dir}</code>{" "}
            <button type="button" className="lk" onClick={async () => {
              if (code) { setCode(null); return; }
              setCode(await api(`/api/caps/adapters/${d.id}/code`));
            }}>{code ? "收起代码" : "看代码"}</button>
          </span>
        </div>
        {code && <pre className="cap-code">{code.run_py}</pre>}
        <div className="acts">
          <button type="button" className="btn sm" style={{ color: "var(--danger)" }} onClick={() => void disconnect()}>断开</button>
          <span className={`note ${note.cls}`}>{note.text}</span>
        </div>
      </div>
    );
  }

  // OpenAI 兼容 / 豆包 / 自定义网关：测试并保存一步走完 + 当场勾选分工槽位
  const assignableSlots = (["daily", "hard", "see", "draw", "film", "hear", "speak"] as const)
    .map((slot) => {
      const grp = (data.candidates[slot] || []).find((g) => g.service_id === d.id);
      const curRow = data.rows.find((r) => r.slot === slot);
      return grp && grp.items.length > 0 ? { slot, items: grp.items, curRef: curRow?.ref || "" } : null;
    })
    .filter(Boolean) as { slot: string; items: { ref: string; label: string }[]; curRef: string }[];

  async function testAndSave() {
    setBusy(true);
    setNote({ cls: "", text: "正在测试连接并保存…" });
    try {
      const firstModel = modelName.replace(/，/g, ",").split(",").map((x) => x.trim()).find(Boolean) || "";
      const r = await api<{ ok: boolean; text?: string; error?: string; detail?: string; model?: string }>(
        "/api/settings/test",
        { body: { provider: d.id, base_url: base, api_key: key, model: firstModel } }
      );
      const finalModel = !firstModel && r.ok && r.model ? r.model : modelName;
      if (r.ok && !firstModel && r.model) setModelName(r.model);
      if (r.ok) {
        await api("/api/settings", {
          method: "PUT",
          body: { providers: { [d.id]: d.managed ? {} : { base_url: base, api_key: key, model: finalModel } } },
        });
        setNote({ cls: "ok", text: `${r.text || "已连上"} · 已自动保存` });
        await onChanged("已连上并保存");
        await load();
      } else {
        setNote({ cls: "bad", text: r.error || "连不上，请核对地址或密钥", detail: r.detail });
      }
    } finally {
      setBusy(false);
    }
  }

  async function saveOnly() {
    await api("/api/settings", {
      method: "PUT",
      body: { providers: { [d.id]: d.managed ? {} : { base_url: base, api_key: key, model: modelName } } },
    });
    setNote({ cls: "ok", text: "已保存" });
    await onChanged("已保存");
    await load();
  }

  return (
    <div className="cap-det">
      <div className="cap-dh">
        <ProviderLogo id={d.id} size={24} />
        <b>{d.name}</b>
        {d.has_key && <span className="cap-badge ok">已存密钥</span>}
      </div>
      {d.note && <div className="note">{d.note}</div>}
      {!d.managed && (
        <label className="field">
          <span>服务地址</span>
          <input className="input" value={base} onChange={(e) => setBase(e.target.value)}
            onBlur={() => void loadModels(d.id, base, key)} placeholder="https://…/v1" />
        </label>
      )}
      {d.needs_key && !d.managed && (
        <label className="field">
          <span>API 密钥</span>
          <input className="input" type="password" autoComplete="off" value={key} onChange={(e) => setKey(e.target.value)}
            onBlur={() => void loadModels(d.id, base, key)} />
          {d.key_url && <small>去 <a href={d.key_url} target="_blank" rel="noreferrer" style={{ color: "var(--accent)" }}>{d.name} 控制台</a> 获取</small>}
        </label>
      )}
      {!d.managed && (
        <label className="field">
          <span>{d.id === "doubao" ? "对话模型或接入点（只用生图/生视频可留空）" : "常用模型名（可选）"}</span>
          <datalist id="cap-svc-models">{models.map((m) => <option key={m} value={m} />)}</datalist>
          <input className="input" list="cap-svc-models" value={modelName} onChange={(e) => setModelName(e.target.value)}
            placeholder={d.id === "doubao" ? "如 ep-xxxx；留空也能直接用下方画图与生视频" : "留空用默认，多个用逗号隔开"} />
        </label>
      )}

      <div className="acts">
        <button type="button" className="btn sm p" disabled={busy} onClick={() => void testAndSave()}>
          {busy ? "正在测试…" : "测试并启用"}
        </button>
        {!d.managed && (
          <button type="button" className="btn sm" onClick={() => void saveOnly()}>直接保存</button>
        )}
        {!d.managed && d.has_key && (
          <button type="button" className="btn sm" style={{ color: "var(--danger)" }} onClick={() => void disconnect()}>断开</button>
        )}
        <span className={`note ${note.cls}`}>{note.text}</span>
      </div>

      {note.detail && (
        <details className="smore">
          <summary>错误详情</summary>
          <pre className="cap-code">{note.detail}</pre>
        </details>
      )}

      {assignableSlots.length > 0 && (
        <div className="cap-assign-box">
          <div className="cap-assign-title">用这家服务负责哪几项（点一下即生效）</div>
          <div className="cap-assign-list">
            {assignableSlots.map(({ slot, items, curRef }) => {
              const activeItem = items.find((it) => it.ref === curRef);
              const defItem = activeItem || items[0];
              return (
                <div key={slot} className="cap-assign-row">
                  <span className="cap-assign-slot">{SLOT_CN[slot] || slot}</span>
                  <select
                    className="input sm"
                    value={activeItem ? activeItem.ref : ""}
                    onChange={(e) => {
                      if (e.target.value) void onPickSlot(slot, e.target.value);
                    }}
                  >
                    <option value="">{activeItem ? "切换型号…" : "未分配给它"}</option>
                    {items.map((it) => (
                      <option key={it.ref} value={it.ref}>{it.label}</option>
                    ))}
                  </select>
                  {!activeItem ? (
                    <button type="button" className="btn sm" onClick={() => void onPickSlot(slot, defItem.ref)}>设为它</button>
                  ) : (
                    <span className="note ok">正在用</span>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
