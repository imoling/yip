// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 工作台项目设定卡、默认页签规则与右侧原型预览台。
import { useEffect, useState } from "react";
import { api, rawUrl } from "../../api";
import type { ProfileCatalogItem, ProjectInfo, Worker } from "../../types";
import { avatarOf } from "../Avatar";
import { Icon } from "../Icon";
import { home, type WbTab } from "./studioUtils";

export function defaultTab(pr: ProjectInfo): WbTab {
  if (pr.goal && pr.goal.status !== "draft") return "log";
  if (pr.pipeline) return "flow";
  if (pr.kind === "code") return "changes";
  if (pr.kind === "solution" && pr.solution?.proto_rel) return "proto";
  return "file";
}

/** 首次打开新目录 / 点齿轮重调的 4×2 八宫格「开工设定卡」 */
export function ProjectSetupCard({ project, profiles, workers, onPickOther, onSubmit, onCancel }: {
  project: ProjectInfo;
  profiles: ProfileCatalogItem[];
  workers: Worker[];
  onPickOther: () => void;
  onSubmit: (kind: string, squad: string[], ruleNote: string, traceMode: "detailed" | "compact") => void;
  onCancel?: () => void;
}) {
  const [kind, setKind] = useState(project.kind);
  const [squad, setSquad] = useState<string[]>(project.squad);
  const [allShown, setAllShown] = useState(false);
  const [rule, setRule] = useState(project.rule_note || "");

  useEffect(() => {
    setKind(project.kind);
    setSquad(project.squad);
    setRule(project.rule_note || "");
  }, [project.path]); // eslint-disable-line react-hooks/exhaustive-deps

  function selectKind(nextKind: string) {
    setKind(nextKind);
    const prof = profiles.find((x) => x.kind === nextKind);
    if (prof) setSquad(prof.recommended_squad);
  }

  function toggleWorker(id: string) {
    setSquad((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  const curProf = profiles.find((x) => x.kind === kind) || profiles[0];
  const activeWorkers = workers.filter((w) => w.enabled);
  const orderedWorkers = [
    ...activeWorkers.filter((w) => squad.includes(w.id) || curProf?.recommended_squad.includes(w.id)),
    ...activeWorkers.filter((w) => !squad.includes(w.id) && !curProf?.recommended_squad.includes(w.id)),
  ];

  return (
    <div className="st-setup-bg">
      <div className="st-setup-card">
        <div className="st-setup-head">
          <div className="st-folder-badge"><Icon name="folder" size={20} /></div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <h1>{project.name}</h1>
            <div className="note">{home(project.path)} · {project.summary}</div>
          </div>
          <button className="st-btn-lite" onClick={onPickOther}>换个文件夹… ⌘O</button>
        </div>

        <div className="st-setup-sec">
          <div className="st-setup-lbl">
            <span>工作台</span>
            <small>已按文件特征自动识别，8 种工作面随时可换</small>
          </div>
          <div className="st-mode-grid">
            {profiles.map((prof) => {
              const on = prof.kind === kind;
              const isAuto = prof.kind === (project.auto_kind || project.kind);
              return (
                <button key={prof.kind} className={`st-mode-opt ${on ? "on" : ""}`} onClick={() => selectKind(prof.kind)}>
                  <div className="st-m-top">
                    <b>{prof.label}</b>
                    {isAuto && <span className="st-auto-tag">识别</span>}
                  </div>
                  <small>{prof.desc}</small>
                </button>
              );
            })}
          </div>
        </div>

        <div className="st-setup-sec">
          <div className="st-setup-lbl">
            <span>本项目驻场小队</span>
            <small className="muted">随类型自动配好，点一下可增减</small>
          </div>
          <div className="st-sq-picker">
            {(allShown ? orderedWorkers : orderedWorkers.slice(0, 12)).map((w) => {
              const on = squad.includes(w.id);
              return (
                <button key={w.id} className={`st-sq-chip ${on ? "on" : ""}`} onClick={() => toggleWorker(w.id)} title={w.introduction}>
                  <img src={avatarOf(w.id, workers)} alt="" />
                  <span>{w.name}</span>
                  <i>{on ? "✓" : "+"}</i>
                </button>
              );
            })}
            {!allShown && orderedWorkers.length > 12 && (
              <button className="st-sq-chip st-sq-more" onClick={() => setAllShown(true)}>
                还有 {orderedWorkers.length - 12} 位
              </button>
            )}
          </div>
        </div>

        <div className="st-setup-sec">
          <div className="st-setup-lbl">
            <span>补充约定（选填）</span>
            <small className="muted">项目架构与常用命令会自动抽取进 .yip/CONTEXT.md，并随执行持续演进</small>
          </div>
          <textarea
            className="st-rule-input"
            rows={2}
            value={rule}
            onChange={(e) => setRule(e.target.value)}
            placeholder={curProf?.placeholder || "写一句这个项目的特殊约束或偏好…"}
          />
        </div>

        <div className="st-setup-foot">
          <span className="note">进入后随时可在输入框运行 /init 重新扫描提炼上下文</span>
          <div style={{ display: "flex", gap: 8 }}>
            {onCancel && <button className="btn" onClick={onCancel}>返回</button>}
            <button className="btn p" onClick={() => onSubmit(kind, squad, rule, "detailed")}>进入工作台</button>
          </div>
        </div>
      </div>
    </div>
  );
}

/** 右侧辅栏「原型与浏览器预览」面板（支持 mock/index.html 或外部系统 URL + 一键截图入库 + 底部素材篮） */
export function ProtoWorkbench({
  project, fsTick, onSelectFile, onRef, onError,
}: {
  project: ProjectInfo; fsTick: number;
  onSelectFile: (rel: string) => void; onRef: (s: string) => void; onError: (m: string) => void;
}) {
  const [protoTarget, setProtoTarget] = useState<string>(project.solution?.proto_rel || "");
  const [capturing, setCapturing] = useState(false);

  useEffect(() => {
    setProtoTarget(project.solution?.proto_rel || "");
  }, [project.path, project.solution?.proto_rel]);

  const isExternalUrl = /^https?:\/\//i.test(protoTarget.trim());
  const protoSrc = protoTarget.trim()
    ? (isExternalUrl
      ? protoTarget.trim()
      : rawUrl(`/api/projects/raw?path=${encodeURIComponent(project.path)}&rel=${encodeURIComponent(protoTarget.trim())}`))
    : "";

  async function captureShot() {
    if (!protoTarget.trim()) {
      onError("请先填入原型文件路径（如 mock/index.html）或系统网址");
      return;
    }
    setCapturing(true);
    try {
      const r = await api<{ rel: string; name: string }>("/api/projects/capture", {
        body: { path: project.path, target: protoTarget.trim() },
      });
      onRef(`#${r.rel}`);
    } catch (e) {
      onError((e as Error).message);
    } finally {
      setCapturing(false);
    }
  }

  const shots = project.solution?.shots || [];

  return (
    <div className="st-sol-wrap">
      <div className="st-proto-pane" style={{ flex: 1 }}>
        <div className="st-proto-bar">
          <input
            className="st-proto-url mono"
            value={protoTarget}
            onChange={(e) => setProtoTarget(e.target.value)}
            placeholder="输入 mock/index.html 或 http:// 系统地址…"
          />
          <button className="st-btn-lite accent" disabled={capturing} onClick={captureShot}>
            {capturing ? "正在截图…" : "截图入库"}
          </button>
        </div>
        {protoSrc ? (
          <iframe key={`${protoSrc}-${fsTick}`} className="fview" src={protoSrc} title="原型系统预览"
            sandbox="allow-scripts allow-same-origin allow-forms" />
        ) : (
          <div className="st-proto-empty">
            <span>还没有打开的页面或原型</span>
            <small>在中间对话流让小队在 mock/ 下生成可交互系统原型，或在上方地址栏填入本地/线上地址实时预览截图</small>
          </div>
        )}
      </div>

      <div className="st-shot-tray">
        <div className="st-shot-lbl">素材篮<br />{shots.length} 项</div>
        {shots.length === 0 ? (
          <div className="note">点「截图入库」或让队员截图录屏后，素材会排列在这里，点一下即可引用入文</div>
        ) : (
          shots.map((s) => (
            <button key={s.rel} className="st-shot-card" onClick={() => onRef(`#${s.rel}`)} onDoubleClick={() => onSelectFile(s.rel)} title="点一下引用到输入框，双击打开查看">
              <span className="st-shot-tag">{s.media === "video" ? "录屏" : "截图"}</span>
              <span className="st-shot-nm">{s.name}</span>
            </button>
          ))
        )}
      </div>
    </div>
  );
}
