// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 项目和目标共用（v15）：列表页的卡片、「继续」卡、新建弹窗的骨架。
import { useState, type ReactNode } from "react";
import { Icon } from "./Icon";
import code from "../assets/kinds/code.webp";
import data from "../assets/kinds/data.webp";
import general from "../assets/kinds/general.webp";
import media from "../assets/kinds/media.webp";
import proposal from "../assets/kinds/proposal.webp";
import slides from "../assets/kinds/slides.webp";
import solution from "../assets/kinds/solution.webp";
import writing from "../assets/kinds/writing.webp";
import target from "../assets/ui/target.webp";
import { Sheet } from "./Sheet";

/** 列表卡：标题行（图标、名字、一个标签）、第二行（项目：最近一件事；目标：进度）、第三行（左右两段小字）。 */
export function Tile({ icon, title, tag, body, line, footL, footR, onClick }: {
  icon: ReactNode;
  title: string;
  tag?: { text: string; tone?: "live" | "late" | "" } | null;
  body?: ReactNode;
  line?: ReactNode;
  footL?: string;
  footR?: string;
  onClick?: () => void;
}) {
  return (
    <button className="tile" onClick={onClick}>
      <div className="tile-hd">
        {icon}
        <b title={title}>{title}</b>
        {tag && <span className={`tile-tag ${tag.tone || ""}`}>{tag.text}</span>}
      </div>
      {body}
      {line && <div className="tile-line">{line}</div>}
      {(footL || footR) && <div className="tile-ft"><span>{footL}</span><span>{footR}</span></div>}
    </button>
  );
}

export function TileNew({ label, onClick }: { label: string; onClick: () => void }) {
  return <button className="tile new" onClick={onClick}><Icon name="plus" size={14} />{label}</button>;
}

/** 列表页顶上：点一下回到上次那个。 */
export function ContinueCard({ icon, title, sub, onClick }: { icon: ReactNode; title: string; sub?: string; onClick: () => void }) {
  return (
    <button className="cont-card" onClick={onClick}>
      {icon}
      <span className="tx"><b>{title}</b>{sub && <span>{sub}</span>}</span>
      <span className="cont-go">继续</span>
    </button>
  );
}

const KIND_IMG: Record<string, string> = { code, writing, media, solution, slides, data, proposal, general };

/** 项目类型的图（和茉莉同一套毛绒材质，素材原图在 assets/brand/kind-icons/）。 */
export const kindImg = (kind?: string) => kind === "goal" ? target : KIND_IMG[kind || "general"] || general;

/** 类型小图标：项目按类型给图，目标统一用靶心。 */
export function KindIcon({ kind, goal, size = "" }: { kind?: string; goal?: boolean; size?: "" | "lg" }) {
  if (goal) return <img className={`kind-ic img ${size}`} src={target} alt="" />;
  return <img className={`kind-ic img ${size}`} src={kindImg(kind)} alt="" />;
}

export interface AutoRow {
  label: string;
  value: ReactNode;
  /** 点「改」后在这一行展开的编辑控件 */
  editor: ReactNode;
}

/** 新建弹窗骨架：一句话 + 灰底的自动填写块（每项一个「改」）+ 折叠的一行 + 底部按钮。 */
export function QuickSheet({ title, label, text, onText, placeholder, middle, rows, fold, foot, onClose, onEnter }: {
  title: string;
  label: string;
  text: string;
  onText: (t: string) => void;
  placeholder: string;
  /** 一句话和自动填写块之间要摊开给人挑的东西（新建项目的工作台模板） */
  middle?: ReactNode;
  rows: AutoRow[];
  fold?: { label: string; open: boolean; onOpen: () => void; body: ReactNode };
  foot: ReactNode;
  onClose: () => void;
  onEnter?: () => void;
}) {
  const [editing, setEditing] = useState<string | null>(null);
  return (
    <Sheet title={title} wide onClose={onClose} foot={foot}>
      <label className="field">
        <span>{label}</span>
        <textarea className="input" rows={2} autoFocus value={text} placeholder={placeholder} onChange={(e) => onText(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && onEnter) { e.preventDefault(); onEnter(); } }} />
      </label>
      {middle}
      <div className="qs-auto">
        {rows.map((r) => (
          <div key={r.label} className="qs-row">
            <span className="k">{r.label}</span>
            {editing === r.label ? <span className="v">{r.editor}</span> : <span className="v">{r.value}</span>}
            <button className="lk" onClick={() => setEditing(editing === r.label ? null : r.label)}>{editing === r.label ? "好" : "改"}</button>
          </div>
        ))}
      </div>
      {fold && (fold.open ? fold.body : (
        <button className="npfold" onClick={fold.onOpen}><Icon name="right" size={12} />{fold.label}</button>
      ))}
    </Sheet>
  );
}
