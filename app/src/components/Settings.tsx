// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 全屏设置中心：Yip 形象、模型与能力、远程连接（微信扫码对话/飞书/邮箱）、干活与安全、外观与关于。全程即时保存或测通即存。
import { useCallback, useEffect, useRef, useState } from "react";
import type { Settings as S } from "../types";
import { MODES } from "./Composer";
import { Art, type ArtName } from "./Art";
import { Icon } from "./Icon";
import { ModelCaps } from "./ModelCaps";
import { RemoteSection } from "./settings/RemoteSection";
import { SoulSection, TONES } from "./settings/SoulSection";
import { AboutSection, WorkSection } from "./settings/WorkAndAbout";

export { TONES };

export type SettingsTab = "soul" | "model" | "remote" | "work" | "about";
export type LegacySettingsTab = SettingsTab | "general" | "mail" | "feishu" | "wechat";

export function normalizeSettingsTab(t?: LegacySettingsTab | null): SettingsTab {
  if (!t) return "soul";
  if (t === "general") return "work";
  if (t === "mail" || t === "feishu" || t === "wechat") return "remote";
  return t;
}

const NAV: [SettingsTab, string, ArtName, string][] = [
  ["soul", "spark", "soul", "Yip 形象"],
  ["model", "cpu", "model", "模型与能力"],
  ["remote", "chat", "approval", "远程连接"],
  ["work", "folder", "team", "干活与安全"],
  ["about", "info", "info", "外观与关于"],
];

export function SettingsPage({ settings, initial = "soul", onClose, onSaved }: {
  settings: S;
  initial?: LegacySettingsTab;
  onClose: () => void;
  onSaved: () => void;
}) {
  const [tab, setTab] = useState<SettingsTab>(() => normalizeSettingsTab(initial));
  const [savedToast, setSavedToast] = useState("");
  const toastTimer = useRef<number>(0);

  useEffect(() => {
    setTab(normalizeSettingsTab(initial));
  }, [initial]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !e.defaultPrevented && !e.isComposing) {
        onClose();
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  const flashSaved = useCallback((msg = "已自动保存") => {
    window.clearTimeout(toastTimer.current);
    setSavedToast(msg);
    toastTimer.current = window.setTimeout(() => setSavedToast(""), 2000);
  }, []);

  const wxOnline = Boolean(settings.wechat?.connected);
  const fsOnline = Boolean(settings.feishu?.connected);
  const remoteActive = wxOnline || fsOnline || Boolean(settings.mail?.address);
  const brainOk = settings.status?.state === "ok" || settings.configured;
  const shortWs = (settings.yip?.workspace || "~/Documents/Yip").replace(/^\/Users\/[^/]+/, "~");
  const curMode = MODES.find(([m]) => m === settings.yip?.approval)?.[1] || "自动";

  return (
    <section className="page stg-page">
      <div className="ph stg-head" data-tauri-drag-region>
        <h1>设置</h1>
        <div className="stg-pills">
          <button type="button" className="stg-pill" onClick={() => setTab("model")}>
            <i className={`dot ${brainOk ? "ok" : "warn"}`} />
            <span>大脑 · {settings.model_name || "还没接"}</span>
          </button>
          <button type="button" className="stg-pill" onClick={() => setTab("remote")}>
            <i className={`dot ${wxOnline ? "ok" : ""}`} />
            <span>微信 · {wxOnline ? "在线" : settings.wechat?.paired ? "待重连" : "未连"}</span>
          </button>
          <button type="button" className="stg-pill" onClick={() => setTab("work")}>
            <span>{shortWs} · {curMode}</span>
          </button>
        </div>
        <span className="sp" data-tauri-drag-region />
        {savedToast && <span className="stg-toast">✓ {savedToast}</span>}
        <button type="button" className="btn sm" onClick={onClose} title="Esc">返回对话</button>
      </div>

      <div className="stg-shell">
        <nav className="stg-nav">
          {NAV.map(([t, ic, art, label]) => (
            <button key={t} type="button" className={tab === t ? "on" : ""} onClick={() => setTab(t)}>
              <Icon name={ic} />
              <Art name={art} size={20} />
              <span>{label}</span>
              {t === "remote" && remoteActive && <i className={`stg-nav-dot ${wxOnline || fsOnline ? "ok" : ""}`} />}
            </button>
          ))}
        </nav>

        <div className="stg-body">
          {tab === "soul" && (
            <SoulSection
              y={settings.yip}
              onSaved={onSaved}
              onFlash={flashSaved}
              onJumpModel={() => setTab("model")}
            />
          )}
          {tab === "model" && (
            <ModelCaps s={settings} onSaved={onSaved} onFlashSaved={flashSaved} />
          )}
          {tab === "remote" && (
            <RemoteSection
              wechatCfg={settings.wechat || {}}
              feishuCfg={settings.feishu || {}}
              mailCfg={settings.mail || {}}
              onSaved={onSaved}
              onFlash={flashSaved}
            />
          )}
          {tab === "work" && (
            <WorkSection
              y={settings.yip}
              sdkWhy={settings.sdk_why || ""}
              onSaved={onSaved}
              onFlash={flashSaved}
            />
          )}
          {tab === "about" && (
            <AboutSection y={settings.yip} onSaved={onSaved} onFlash={flashSaved} />
          )}
        </div>
      </div>
    </section>
  );
}

// 兼容旧引用名
export const SettingsSheet = SettingsPage;
