// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
import type { Settings } from "../types";
import { Art, type ArtName } from "./Art";
import { Icon } from "./Icon";
import icon from "../assets/icon.webp";

export type View = "chat" | "studio" | "records" | "heard" | "members" | "memory" | "automations" | "skills" | "connectors" | "settings";

interface Props {
  view: View;
  waiting: number;
  settings: Settings | null;
  onView: (v: View) => void;
  onSettings: () => void;
}

// 三组：干活的地方 / 回看 / Yip 的家底（人、会什么、接了什么、记得什么）
// 每项两套图标：线条（Icon）和毛绒（Art），按设置里的「图标」显示一套
const GROUPS: [View, string, ArtName, string, string?][][] = [
  [["chat", "chat", "chat", "对话", "⌘1"], ["studio", "folder", "folder", "项目", "⌘2"], ["automations", "target", "target", "目标", "⌘3"]],
  [["records", "list", "list", "记录", "⌘4"], ["heard", "mic", "media", "听到的", "⌘5"]],
  [["members", "team", "team", "队员"], ["skills", "skill", "skill", "技能"], ["connectors", "plug", "plug", "连接器"], ["memory", "brain", "memory", "记忆"]],
];

export function Side({ view, waiting, settings, onView, onSettings }: Props) {
  const st = settings?.status;
  const btn = ([v, ic, art, label, key]: [View, string, ArtName, string, string?]) => (
    <button key={v} className={`nb ${view === v ? "on" : ""}`} onClick={() => onView(v)} title={key ? `${label} ${key}` : label} aria-label={label}>
      <Icon name={ic} />
      <Art name={art} size={26} />
      <span className="nbl">{label}</span>
      {v === "chat" && waiting > 0 && <span className="badge">{waiting}</span>}
    </button>
  );
  return (
    <aside className="side" data-tauri-drag-region>
      <div className="logo" data-tauri-drag-region>
        <img src={icon} alt="" />
        <b>Yip</b>
      </div>
      {GROUPS.map((g, i) => (
        <div key={i} className="nbg">{i > 0 && <div className="sep" />}{g.map(btn)}</div>
      ))}
      <span className="sp" data-tauri-drag-region />
      <button className={`nb ${view === "settings" ? "on" : ""}`} onClick={onSettings} title="设置 ⌘," aria-label="设置">
        <Icon name="gear" />
        <Art name="gear" size={26} />
        <span className="nbl">设置</span>
      </button>
      <button
        className={`mdl ${st?.state === "ok" ? "ok" : st?.state === "error" ? "error" : ""}`}
        onClick={onSettings}
        title={!st || st.state === "off" ? "没配模型，按规则判断" : `${settings?.model_name || ""} · ${st.text}`}
        aria-label="模型状态"
      >
        <i />
      </button>
    </aside>
  );
}
