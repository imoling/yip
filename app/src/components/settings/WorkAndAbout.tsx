// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 设置 · 干活与安全 + 外观与关于。
import { useEffect, useRef, useState } from "react";
import { api } from "../../api";
import { emit } from "../../bus";
import { pickFolder } from "../../tauri";
import type { YipSettings } from "../../types";
import { MODES } from "../Composer";
import icon from "../../assets/icon.webp";

/* ---------------- 4. 干活与安全 ---------------- */
export function WorkSection({ y, sdkWhy, onSaved, onFlash }: {
  y: YipSettings;
  sdkWhy: string;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const [f, setF] = useState<YipSettings>(y);
  const debounceRef = useRef<number>(0);

  useEffect(() => { setF(y); }, [y]);

  async function savePatch(next: YipSettings) {
    await api("/api/settings", { method: "PUT", body: { yip: next } });
    emit("yip:settings");
    onSaved();
    onFlash();
  }

  function setImmediate<K extends keyof YipSettings>(k: K, v: YipSettings[K]) {
    const next = { ...f, [k]: v };
    setF(next);
    void savePatch(next);
  }

  function setDebounced<K extends keyof YipSettings>(k: K, v: YipSettings[K]) {
    const next = { ...f, [k]: v };
    setF(next);
    window.clearTimeout(debounceRef.current);
    debounceRef.current = window.setTimeout(() => void savePatch(next), 450);
  }

  async function chooseFolder() {
    const picked = await pickFolder();
    if (picked) setImmediate("workspace", picked);
  }

  return (
    <div className="stg-stack">
      <div className="stg-card">
        <div className="stg-card-hd"><b>工作文件夹</b></div>
        <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
          <input className="input" style={{ flex: 1 }} value={f.workspace} onChange={(e) => setDebounced("workspace", e.target.value)} />
          <button type="button" className="btn sm" onClick={() => void chooseFolder()}>选择文件夹…</button>
          {f.workspace !== "~/Documents/Yip" && (
            <button type="button" className="btn sm" onClick={() => setImmediate("workspace", "~/Documents/Yip")}>恢复默认</button>
          )}
        </div>
        <small className="note" style={{ marginTop: 6, display: "block" }}>队员默认只在这个目录里读写文件，交出来的产物也存放在这里。</small>
      </div>

      <div className="stg-card">
        <div className="stg-card-hd"><b>动手前要不要先问你（放行模式）</b></div>
        <div className="stg-mode-grid">
          {MODES.map(([v, label, desc]) => (
            <button
              key={v}
              type="button"
              className={`stg-mode-card ${f.approval === v ? "on" : ""}`}
              onClick={() => setImmediate("approval", v)}
            >
              <div className="stg-mode-top">
                <b>{label}</b>
                {f.approval === v && <span className="cap-badge ok">当前</span>}
              </div>
              <small>{desc}</small>
            </button>
          ))}
        </div>
        <small className="note" style={{ marginTop: 8, display: "block" }}>对外发邮件等不可逆动作，在任何模式下都会先经过你点头。</small>
      </div>

      <div className="stg-card">
        <div className="stg-card-hd"><b>干活引擎与安全阀微调</b></div>
        <div className="field">
          <span>队员干活引擎</span>
          <div className="seg big" style={{ justifySelf: "start" }}>
            {([["classic", "标准"], ["deep", "Deep Agents（试验）"], ["sdk", "Agent SDK（试验）"]] as const).map(([v, label]) => (
              <button
                key={v}
                type="button"
                className={(f.engine || "classic") === v ? "on" : ""}
                disabled={v === "sdk" && !!sdkWhy && f.engine !== "sdk"}
                title={v === "sdk" && sdkWhy ? sdkWhy : undefined}
                onClick={() => setImmediate("engine", v)}
              >
                {label}
              </button>
            ))}
          </div>
          <small>
            {(f.engine || "classic") === "sdk"
              ? (sdkWhy || "队员用 Claude Code 的工具链干活，从下一件事生效")
              : (f.engine || "classic") === "deep"
                ? "先列计划、长任务自动压缩上下文，从下一件事生效"
                : sdkWhy ? `标准工具循环（Agent SDK：${sdkWhy}）` : "标准工具调用循环，响应最快"}
          </small>
        </div>

        <div className="grid3">
          <label className="field">
            <span>同时干活的队员上限</span>
            <input className="input" type="number" min={1} max={50} value={f.max_parallel}
              onChange={(e) => setDebounced("max_parallel", Number(e.target.value))} />
          </label>
          <label className="field">
            <span>每块子任务最多几轮</span>
            <input className="input" type="number" min={1} max={50} value={f.max_rounds}
              onChange={(e) => setDebounced("max_rounds", Number(e.target.value))} />
          </label>
          <label className="field">
            <span>单任务 Token 安全阀</span>
            <input className="input" type="number" min={0} max={2000000} step={10000} value={f.max_task_tokens ?? 300000}
              onChange={(e) => setDebounced("max_task_tokens", Math.max(0, Number(e.target.value) || 0))} />
            <small>0 表示不限</small>
          </label>
        </div>

        <details className="smore">
          <summary>插话与推翻判断阈值</summary>
          <div className="grid3" style={{ marginTop: 8 }}>
            <label className="field">
              <span>推翻需确认的进度（%）</span>
              <input className="input" type="number" min={0} max={100} step={5} value={Math.round(f.overturn_confirm * 100)}
                onChange={(e) => setDebounced("overturn_confirm", Number(e.target.value) / 100)} />
            </label>
            <label className="field">
              <span>判断插话超时（秒）</span>
              <input className="input" type="number" min={0.5} max={30} step={0.5} value={f.classify_timeout}
                onChange={(e) => setDebounced("classify_timeout", Number(e.target.value))} />
            </label>
            <label className="field">
              <span>低把握排队门槛</span>
              <input className="input" type="number" min={0} max={1} step={0.05} value={f.low_confidence}
                onChange={(e) => setDebounced("low_confidence", Number(e.target.value))} />
            </label>
          </div>
        </details>
      </div>
    </div>
  );
}

/* ---------------- 5. 外观与关于 ---------------- */
interface StorageStats {
  checkpoints_bytes: number;
  app_db_bytes: number;
  office_runtime_bytes: number;
  browser_bytes: number;
  chat_media_bytes: number;
  temp_audio_bytes: number;
}

function fmtBytes(b: number): string {
  if (!b) return "0 B";
  if (b < 1024) return `${b} B`;
  if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
  if (b < 1024 * 1024 * 1024) return `${(b / (1024 * 1024)).toFixed(1)} MB`;
  return `${(b / (1024 * 1024 * 1024)).toFixed(2)} GB`;
}

export function AboutSection({ y, onSaved, onFlash }: {
  y: YipSettings;
  onSaved: () => void;
  onFlash: (msg?: string) => void;
}) {
  const curIcons = y.icons || "simple";
  const [st, setSt] = useState<StorageStats | null>(null);
  const [cleaning, setCleaning] = useState(false);

  useEffect(() => {
    api<StorageStats>("/api/storage").then(setSt).catch(() => {});
  }, []);

  async function pickTheme(icons: "simple" | "plush") {
    await api("/api/settings", { method: "PUT", body: { yip: { ...y, icons } } });
    document.documentElement.dataset.icons = icons;
    onSaved();
    onFlash("界面风格已切换");
  }

  async function runCleanup(removeOfficeRuntime: boolean) {
    if (cleaning) return;
    setCleaning(true);
    try {
      const r = await api<{ freed_bytes: number; stats: StorageStats }>("/api/storage/cleanup", {
        body: { max_age_days: 7, remove_office_runtime: removeOfficeRuntime },
      });
      setSt(r.stats);
      onFlash(r.freed_bytes > 0 ? `已释放 ${fmtBytes(r.freed_bytes)}` : "当前没有可清理的缓存");
    } finally {
      setCleaning(false);
    }
  }

  return (
    <div className="stg-stack">
      <div className="stg-card">
        <div className="stg-card-hd"><b>界面风格</b></div>
        <div className="stg-theme-grid">
          <button
            type="button"
            className={`stg-theme-card ${curIcons === "simple" ? "on" : ""}`}
            onClick={() => void pickTheme("simple")}
          >
            <div className="stg-theme-preview simple">
              <i /><span />
            </div>
            <div>
              <b>简洁线条</b>
              <small>清爽克制的现代工具感，专注高密度阅读与办公</small>
            </div>
          </button>
          <button
            type="button"
            className={`stg-theme-card ${curIcons === "plush" ? "on" : ""}`}
            onClick={() => void pickTheme("plush")}
          >
            <div className="stg-theme-preview plush">
              <i /><span />
            </div>
            <div>
              <b>毛绒绘本</b>
              <small>暖土色纸张质感配手绘毛绒图标，温润柔和</small>
            </div>
          </button>
        </div>
      </div>

      {st && (
        <div className="stg-card">
          <div className="stg-card-hd"><b>本机存储</b></div>
          <div style={{ display: "flex", flexWrap: "wrap", gap: "8px 18px", fontSize: 13, color: "var(--muted)", marginBottom: 10 }}>
            <span>运行快照：{fmtBytes(st.checkpoints_bytes)}</span>
            <span>对话媒体：{fmtBytes(st.chat_media_bytes)}</span>
            <span>浏览器缓存：{fmtBytes(st.browser_bytes)}</span>
            {st.office_runtime_bytes > 0 && <span>旧版组件：{fmtBytes(st.office_runtime_bytes)}</span>}
          </div>
          <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
            <button type="button" className="btn sm" disabled={cleaning} onClick={() => void runCleanup(false)}>
              {cleaning ? "正在清理…" : "清理过期快照与试听缓存"}
            </button>
            {st.office_runtime_bytes > 0 && (
              <button type="button" className="btn sm" disabled={cleaning} onClick={() => void runCleanup(true)}>
                清理旧版 Office 运行时（{fmtBytes(st.office_runtime_bytes)}）
              </button>
            )}
          </div>
        </div>
      )}

      <div className="stg-card about">
        <img src={icon} alt="" />
        <h3>Yip</h3>
        <p>{__APP_VERSION__}</p>
        <p>yip 是草原犬鼠站岗时提醒同伴的那一声</p>
        <p>iML Studio 出品 · Apache-2.0 许可</p>
        <button type="button" className="btn sm" onClick={() => emit("yip:welcome")}>再走一遍欢迎引导</button>
      </div>
    </div>
  );
}
