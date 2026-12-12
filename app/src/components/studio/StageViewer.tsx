// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 工作台右侧核心文件预览/编辑画布（源码、富文本 Markdown、Office、PDF、音视频审片与批注联动）。
import { Suspense, lazy, useCallback, useEffect, useRef, useState } from "react";
import { api, BASE, rawUrl } from "../../api";
import { on } from "../../bus";
import type { PipelineDraft, ProjectInfo, TreeNode } from "../../types";
import { size } from "../../util";
import { AnnotationComposer, AnnotationPanel, EditorContextMenu, type DocAnnotation, type EditorMenuState } from "../AnnotationDrawer";
import { CopyBtn } from "../Copy";
import { Icon } from "../Icon";
import { OfficeView } from "../OfficeView";
import { PdfView } from "../PdfView";
import { ReviewMode } from "../ReviewMode";
import { CodeView } from "./CodeView";
import { clearPendingSeek, fmtTime, getPendingSeek, parseSrt, type SrtCue } from "./studioUtils";

const RichMarkdownEditor = lazy(() => import("../RichMarkdownEditor").then((m) => ({ default: m.RichMarkdownEditor })));

export type AnnSel = { quote: string; anchor: string; before?: string; after?: string };

/** 文件台账列表视图 */
export function GeneralLedgerStage({ tree, onSelect, onRef }: { tree: TreeNode[]; onSelect: (rel: string) => void; onRef: (s: string) => void }) {
  const rows: TreeNode[] = [];
  const collect = (ns: TreeNode[]) => {
    for (const n of ns) {
      if (n.dir) collect(n.children || []);
      else rows.push(n);
    }
  };
  collect(tree);
  return (
    <div className="st-ledger">
      <table className="st-table">
        <thead>
          <tr><th>文件路径</th><th>大小</th><th>操作</th></tr>
        </thead>
        <tbody>
          {rows.slice(0, 100).map((f) => (
            <tr key={f.rel}>
              <td><button className="lk" onClick={() => onSelect(f.rel)}>{f.rel}</button></td>
              <td>{size(f.size || 0)}</td>
              <td><button className="st-btn-lite" onClick={() => onRef(`#${f.rel}`)}># 引用</button></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 文件检视器：支持音视频 + 同步 SRT 字幕条、代码带行号与选区气泡、Markdown 所见即所得双写编辑与批注、Office 划词批注 */
export function StageViewer({ project, rel, flatFiles, fsTick, sending = false, drafts, onOpen, onRef, onSendPrompt, onError }: {
  project: ProjectInfo; rel: string; flatFiles: string[]; fsTick: number; sending?: boolean;
  /** 出片流程的各版小样：播放小样时在进度条上标审片问题、能切上一版 */
  drafts?: PipelineDraft[]; onOpen?: (rel: string, sec?: number) => void;
  onRef: (snippet: string) => void; onSendPrompt?: (prompt: string) => Promise<boolean>; onError: (m: string) => void;
}) {
  const projectPath = project.path;
  const lower = rel.toLowerCase();
  const isVideo = /\.(mp4|mov|mkv|webm|m4v)$/.test(lower);
  const isAudio = /\.(mp3|m4a|wav|flac|aac)$/.test(lower);
  const isImg = /\.(png|jpe?g|gif|webp|bmp|svg)$/.test(lower);
  const isPdf = lower.endsWith(".pdf");
  const isWeb = /\.(html|htm)$/.test(lower);
  const isOffice = /\.(docx|xlsx|xlsm|pptx)$/.test(lower);
  const isMd = /\.(md|markdown)$/.test(lower);
  const isPaperMode = isMd && (project.kind === "writing" || project.kind === "proposal" || project.kind === "solution");
  const supportsAnn = isMd || isOffice || lower.endsWith(".pdf");

  const [text, setText] = useState<string>("");
  const [mtime, setMtime] = useState<number | null>(null);
  const [fsize, setFsize] = useState(0);
  const [dirty, setDirty] = useState(false);
  const [conflict, setConflict] = useState(false);
  const [mode, setMode] = useState<"view" | "edit">(isMd ? "view" : "edit");
  const [loading, setLoading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [loadErr, setLoadErr] = useState("");
  const [selRange, setSelRange] = useState<{ a: number; b: number } | null>(null);
  const [rate, setRate] = useState(1);
  const [curTime, setCurTime] = useState(0);
  const [cues, setCues] = useState<SrtCue[]>([]);
  const [anns, setAnns] = useState<DocAnnotation[]>([]);
  const [annOpen, setAnnOpen] = useState(false);
  const [focusAnn, setFocusAnn] = useState<string | null>(null);
  const [wordCount, setWordCount] = useState(0);
  const [docSel, setDocSel] = useState<AnnSel | null>(null);
  const [addingAnn, setAddingAnn] = useState<AnnSel | null>(null);
  const [editorMenu, setEditorMenu] = useState<EditorMenuState | null>(null);
  const [reviewing, setReviewing] = useState(false);  // 审阅模式：铺满主窗口
  const [webMode, setWebMode] = useState<"preview" | "code">("preview");
  const [reloadN, setReloadN] = useState(0);
  const [wrap, setWrap] = useState(() => localStorage.getItem("yip.code.wrap") !== "0");
  const toggleWrap = () => setWrap((v) => { localStorage.setItem("yip.code.wrap", v ? "0" : "1"); return !v; });

  const taRef = useRef<HTMLTextAreaElement>(null);
  const mediaRef = useRef<HTMLMediaElement>(null);
  const [mdur, setMdur] = useState(0);
  // 出片小样：这一版的审片问题标在进度条上；流程页点了某一条，跳到那一秒
  const draft = drafts?.find((d) => d.rel === rel);
  const issues = draft?.review && !draft.review.pass ? draft.review.issues : [];
  useEffect(() => on("yip:seek", (d) => {
    if (d?.rel === rel && mediaRef.current) {
      mediaRef.current.currentTime = d.sec;
      clearPendingSeek();
    }
  }), [rel]);

  const loadAnns = useCallback(() => {
    if (!supportsAnn || !rel) { setAnns([]); return; }
    api<{ items: DocAnnotation[] }>(`/api/projects/annotations?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`)
      .then((r) => setAnns(r.items || []))
      .catch(() => {});
  }, [projectPath, rel, supportsAnn]);

  useEffect(() => {
    setDocSel(null);
    setAddingAnn(null);
    setFocusAnn(null);
    setReviewing(false);
    loadAnns();
  }, [loadAnns]);

  // Word 里别人用 Word / WPS 写的批注：数一下还有几条没收进批注栏
  const loadWordCount = useCallback(() => {
    if (!lower.endsWith(".docx")) { setWordCount(0); return; }
    api<{ items: { word_id: string }[] }>(`/api/projects/office/comments?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`)
      .then((r) => {
        const have = new Set(anns.map((a) => a.word_id).filter(Boolean));
        setWordCount(r.items.filter((x) => !have.has(x.word_id)).length);
      })
      .catch(() => setWordCount(0));
  }, [projectPath, rel, lower, anns]);
  useEffect(() => { loadWordCount(); }, [loadWordCount, fsTick]);

  async function importWord() {
    try {
      const r = await api<{ count: number }>("/api/projects/office/comments/import", { body: { path: projectPath, rel } });
      loadAnns();
      if (!r.count) onError("Word 里的批注都已经在这了");
    } catch (e) {
      onError(`收批注失败：${(e as Error).message}`);
    }
  }

  async function exportWord() {
    try {
      const r = await api<{ count: number; failed: { comment: string; error: string }[] }>(
        "/api/projects/office/comments/export", { body: { path: projectPath, rel } },
      );
      loadAnns();
      if (r.failed.length) onError(`写进 Word ${r.count} 条，${r.failed.length} 条对不上原文：${r.failed[0].error}`);
    } catch (e) {
      onError(`写进 Word 失败：${(e as Error).message}`);
    }
  }

  useEffect(() => {
    setMode(isMd ? "view" : "edit");
    setWebMode("preview");
    setSelRange(null);
    setConflict(false);
    setLoadErr("");
  }, [rel, isMd]);

  useEffect(() => {
    setCues([]);
    if (!isVideo && !isAudio) return;
    const stem = rel.replace(/\.[^.]+$/, "").toLowerCase();
    const srtRel = flatFiles.find((f) => f.toLowerCase() === `${stem}.srt`);
    if (!srtRel) return;
    api<{ content: string }>(`/api/projects/file?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(srtRel)}`)
      .then((r) => setCues(parseSrt(r.content)))
      .catch(() => {});
  }, [projectPath, rel, isVideo, isAudio, flatFiles, fsTick]);

  const loadText = useCallback(async (silent = false) => {
    if (isVideo || isAudio || isImg || isOffice || isPdf) return;
    if (!silent) setLoading(true);
    try {
      const r = await api<{ content: string; mtime: number; size: number }>(
        `/api/projects/file?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`
      );
      if (silent && dirty) {
        if (mtime !== null && Math.abs(r.mtime - mtime) > 50) setConflict(true);
        return;
      }
      setText(r.content);
      setMtime(r.mtime);
      setFsize(r.size);
      setDirty(false);
      setConflict(false);
      setLoadErr("");
    } catch (e) {
      if (!silent) setLoadErr((e as Error).message);
    } finally {
      if (!silent) setLoading(false);
    }
  }, [projectPath, rel, isVideo, isAudio, isImg, isOffice, isPdf, dirty, mtime]);

  useEffect(() => { loadText(false); }, [projectPath, rel]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { if (fsTick > 0) loadText(true); }, [fsTick]); // eslint-disable-line react-hooks/exhaustive-deps

  async function save(force = false) {
    setSaving(true);
    try {
      const r = await api<{ mtime: number; size: number }>("/api/projects/file", {
        method: "PUT",
        body: { path: projectPath, rel, content: text, expected_mtime: force ? null : mtime },
      });
      setMtime(r.mtime);
      setFsize(r.size);
      setDirty(false);
      setConflict(false);
    } catch (e) {
      const msg = (e as Error).message;
      if (msg.includes("更新")) setConflict(true);
      onError(`保存失败：${msg}`);
    } finally {
      setSaving(false);
    }
  }

  function updateSel() {
    const el = taRef.current;
    if (!el || el.selectionStart === el.selectionEnd) {
      setSelRange(null);
      return;
    }
    const a = text.slice(0, el.selectionStart).split("\n").length;
    const b = text.slice(0, el.selectionEnd).split("\n").length;
    setSelRange({ a, b });
  }

  const rawSrc = rawUrl(`/api/projects/raw?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`);

  if (isVideo || isAudio) {
    let activeCueIdx = -1;
    for (let i = 0; i < cues.length; i++) {
      if (cues[i].start <= curTime + 0.2) activeCueIdx = i;
      else break;
    }
    return (
      <div className="st-media">
        {isVideo ? (
          <video
            ref={mediaRef as React.RefObject<HTMLVideoElement>}
            src={rawSrc}
            controls
            className="st-video"
            onTimeUpdate={(e) => setCurTime(e.currentTarget.currentTime)}
            onLoadedMetadata={(e) => {
              setMdur(e.currentTarget.duration || 0);
              const ps = getPendingSeek(); if (ps?.rel === rel) { e.currentTarget.currentTime = ps.sec; clearPendingSeek(); }
            }}
          />
        ) : (
          <div className="st-audio-box">
            <Icon name="play" size={28} />
            <b>{rel}</b>
            <audio
              ref={mediaRef as React.RefObject<HTMLAudioElement>}
              src={rawSrc}
              controls
              onTimeUpdate={(e) => setCurTime(e.currentTarget.currentTime)}
            />
          </div>
        )}
        {issues.length > 0 && mdur > 0 && (() => {
          const at = (t: string) => { const [m, x] = t.split(":").map(Number); return (m || 0) * 60 + (x || 0); };
          const near = [...issues].reverse().find((it) => curTime >= at(it.t) - 0.5 && curTime < at(it.t) + 3);
          const go = (sec: number) => { if (mediaRef.current) mediaRef.current.currentTime = sec; };
          return (
            <div className="st-rv">
              <div className="st-rv-track" onClick={(e) => {
                const r = e.currentTarget.getBoundingClientRect();
                go(((e.clientX - r.left) / r.width) * mdur);
              }}>
                <span className="fill" style={{ width: `${Math.min(100, (curTime / mdur) * 100)}%` }} />
                {issues.map((it, i) => (
                  <button key={i} className={`mk ${near === it ? "on" : ""}`} style={{ left: `${Math.min(99, (at(it.t) / mdur) * 100)}%` }}
                    title={`${it.t} ${it.dim}：${it.text}`} onClick={(e) => { e.stopPropagation(); go(at(it.t)); }} />
                ))}
              </div>
              {near && (
                <div className="st-rv-tip"><code>{near.dim}</code><span>{near.text}</span><small>{near.file.split("/").pop()}</small></div>
              )}
            </div>
          );
        })()}
        {cues.length > 0 && (
          <div className="st-srt-strip">
            {cues.map((c, idx) => (
              <button
                key={idx}
                className={`st-srt-line ${idx === activeCueIdx ? "cur" : ""}`}
                onClick={() => {
                  if (mediaRef.current) {
                    mediaRef.current.currentTime = c.start;
                    mediaRef.current.play().catch(() => {});
                  }
                }}
                onDoubleClick={() => onRef(`#${rel}@${c.label}`)}
                title="点一下跳转播放进度，双击引用该时间点"
              >
                <code>{c.label}</code>
                <span>{c.text}</span>
              </button>
            ))}
          </div>
        )}
        <div className="st-mbar">
          <span>倍速</span>
          {[1, 1.25, 1.5, 2].map((v) => (
            <button key={v} className={`chip ${rate === v ? "on" : ""}`} onClick={() => {
              setRate(v);
              if (mediaRef.current) mediaRef.current.playbackRate = v;
            }}>{v}x</button>
          ))}
          <span className="sp" />
          {draft && drafts && drafts.length > 1 && onOpen && (
            <span className="seg st-vseg">
              {drafts.slice(-3).map((d) => (
                <button key={d.v} className={d.rel === rel ? "on" : ""}
                  onClick={() => d.rel !== rel && onOpen(d.rel, mediaRef.current?.currentTime || 0)}>v{d.v}</button>
              ))}
            </span>
          )}
          <button className="st-btn-lite accent" onClick={() => {
            const tm = fmtTime(mediaRef.current?.currentTime || 0);
            onRef(`#${rel}@${tm}`);
          }}>+ 标记 {fmtTime(curTime)}</button>
        </div>
      </div>
    );
  }

  if (isImg) {
    return <div className="fbody fimg"><img src={`${rawSrc}&t=${fsTick}`} alt={rel} /></div>;
  }
  // 走 /site/ 路径而不是 ?rel= 查询参数：页面里 <script src="engine.js"> 这类相对引用才找得到
  const siteSrc = isWeb && project.site ? `${BASE}${project.site}/${rel.split("/").map(encodeURIComponent).join("/")}` : rawSrc;
  const webSeg = isWeb && (
    <div className="st-seg">
      <button className={webMode === "preview" ? "on" : ""} onClick={() => setWebMode("preview")}>预览</button>
      <button className={webMode === "code" ? "on" : ""} onClick={() => setWebMode("code")}>代码</button>
    </div>
  );
  const openInBrowser = () => {
    const url = new URL(siteSrc, window.location.href).href;
    api("/api/browser/open_external", { body: { url } }).catch((e) => onError(`没能打开浏览器：${(e as Error).message}`));
  };
  const browserBtn = isWeb && (
    <button type="button" className="st-btn-lite" title="在浏览器打开" onClick={openInBrowser}>
      <Icon name="globe" size={13} />{webMode === "preview" && " 在浏览器打开"}
    </button>
  );
  if (isWeb && webMode === "preview") {
    return (
      <div className="st-doc">
        <div className="st-dbar">
          {webSeg}
          <span className="sp" />
          <button type="button" className="st-btn-lite" onClick={() => setReloadN((n) => n + 1)}>
            <Icon name="restart" size={13} /> 刷新
          </button>
          {browserBtn}
        </div>
        {/* 文件存盘（mtime 变了）或点刷新才重载：项目里别的动静不打断正在跑的页面 */}
        <iframe key={`${mtime}:${reloadN}`} className="fview" src={siteSrc} title={rel} sandbox="allow-scripts allow-same-origin allow-forms" />
      </div>
    );
  }
  const openAnnCount = anns.filter((x) => x.status === "open").length;
  const fallbackSend = async (prompt: string) => {
    if (onSendPrompt) return onSendPrompt(prompt);
    onRef(prompt);
    return true;
  };

  function openEditorMenu(e: React.MouseEvent) {
    e.preventDefault();
    e.stopPropagation();
    const target = e.target as HTMLElement | null;
    let quote = "";
    let hasSelection = false;
    let anchor = docSel?.anchor || "";
    if (target instanceof HTMLInputElement || target instanceof HTMLTextAreaElement) {
      const s = target.selectionStart ?? 0;
      const en = target.selectionEnd ?? 0;
      if (en > s) {
        quote = target.value.slice(s, en).trim();
        hasSelection = true;
      } else if (target.value.trim()) {
        quote = target.value.trim().slice(0, 200);
      }
    } else {
      const ws = window.getSelection?.()?.toString().trim() || "";
      if (ws) {
        quote = ws;
        hasSelection = true;
      }
    }
    if (!quote && docSel?.quote) quote = docSel.quote;
    setEditorMenu({
      x: e.clientX,
      y: e.clientY,
      quote: quote.slice(0, 400),
      anchor,
      hasSelection,
      targetEl: target,
    });
  }

  function refFromMenu(sel: { quote: string; anchor: string }) {
    const loc = sel.anchor ? `（${sel.anchor}）` : "";
    const q = sel.quote ? `「${sel.quote.replace(/\s+/g, " ").slice(0, 100)}」` : "";
    onRef(`#${rel}${loc}${q ? ` ${q}` : ""}`);
  }

  const reviewEl = reviewing ? (
    <ReviewMode
      projectPath={projectPath}
      rel={rel}
      fsTick={fsTick}
      sending={sending}
      onSendPrompt={async (prompt) => { const ok = await fallbackSend(prompt); if (ok) setReviewing(false); return ok; }}
      onClose={() => { setReviewing(false); loadAnns(); }}
      onError={onError}
      onChanged={() => {}}
    />
  ) : null;
  const reviewBtn = (
    <button type="button" className="st-btn-lite accent" title="铺满窗口审阅，批注贴在原文旁边" onClick={() => setReviewing(true)}>
      <Icon name="edit" size={13} /> 审阅
    </button>
  );

  if (isPdf) {
    return (
      <div className="st-doc">
        <div className="st-dbar">
          <span className="note">划选加批注</span>
          <span className="sp" />
          {docSel && (
            <button type="button" className="st-ask-pill" onClick={() => { setAddingAnn(docSel); setAnnOpen(true); }}>
              + 批注{docSel.anchor ? `（${docSel.anchor}）` : ""}
            </button>
          )}
          <button type="button" className={`st-btn-lite ${openAnnCount > 0 ? "accent" : ""}`} onClick={() => setAnnOpen((v) => !v)}>
            批注{anns.length > 0 ? ` (${anns.length})` : ""}
          </button>
          {reviewBtn}
        </div>
        {addingAnn && (
          <AnnotationComposer
            projectPath={projectPath}
            rel={rel}
            selection={addingAnn}
            onAdded={() => { setAddingAnn(null); setDocSel(null); window.getSelection()?.removeAllRanges(); loadAnns(); setAnnOpen(true); }}
            onCancel={() => setAddingAnn(null)}
            onError={onError}
          />
        )}
        {reviewing ? <div className="st-pad note">正在审阅…</div>
          : <PdfView url={`/api/projects/office/raw?path=${encodeURIComponent(projectPath)}&rel=${encodeURIComponent(rel)}`} fsTick={fsTick} onSelect={setDocSel} />}
        {annOpen && !reviewing && (
          <AnnotationPanel
            projectPath={projectPath}
            rel={rel}
            items={anns}
            sending={sending}
            focusId={focusAnn}
            onFocus={setFocusAnn}
            onChanged={loadAnns}
            onSendPrompt={fallbackSend}
            onError={onError}
          />
        )}
        {reviewEl}
      </div>
    );
  }

  if (isOffice) {
    const isWord = lower.endsWith(".docx");
    const unexported = anns.filter((x) => x.status !== "resolved" && !x.word_id).length;
    return (
      <div className="st-doc" onContextMenu={openEditorMenu}>
        <div className="st-dbar">
          <span className="note">双击改字，划选加批注</span>
          <span className="sp" />
          {docSel && (
            <button type="button" className="st-ask-pill" onClick={() => { setAddingAnn(docSel); setAnnOpen(true); }}>
              + 批注{docSel.anchor ? `（${docSel.anchor}）` : ""}
            </button>
          )}
          <button
            type="button"
            className={`st-btn-lite ${openAnnCount > 0 ? "accent" : ""}`}
            onClick={() => setAnnOpen((v) => !v)}
          >
            批注{anns.length > 0 ? ` (${anns.length})` : ""}
          </button>
          {reviewBtn}
          <button
            type="button"
            className="st-btn-lite"
            title="用 Word、WPS、PowerPoint 或 Excel 打开；那边保存后这里自动刷新"
            onClick={() => api("/api/projects/reveal", { body: { path: projectPath, rel, open: true } }).catch((e) => onError((e as Error).message))}
          >
            用本机应用打开
          </button>
        </div>
        {addingAnn && (
          <AnnotationComposer
            projectPath={projectPath}
            rel={rel}
            selection={addingAnn}
            onAdded={() => { setAddingAnn(null); setDocSel(null); window.getSelection()?.removeAllRanges(); loadAnns(); setAnnOpen(true); }}
            onCancel={() => setAddingAnn(null)}
            onError={onError}
          />
        )}
        {reviewing ? <div className="st-pad note">正在审阅…</div> : <OfficeView
          projectPath={projectPath}
          rel={rel}
          fsTick={fsTick}
          annQuotes={anns}
          focusAnn={focusAnn}
          onSelect={setDocSel}
          onEdited={() => {}}
          onError={onError}
          onOpenAnn={(id) => { setAnnOpen(true); setFocusAnn(id); }}
        />}
        {annOpen && !reviewing && (
          <AnnotationPanel
            projectPath={projectPath}
            rel={rel}
            items={anns}
            sending={sending}
            focusId={focusAnn}
            onFocus={setFocusAnn}
            wordImport={isWord ? wordCount : 0}
            onImportWord={isWord ? importWord : undefined}
            onExportWord={isWord && unexported > 0 ? exportWord : undefined}
            onChanged={loadAnns}
            onSendPrompt={fallbackSend}
            onError={onError}
          />
        )}
        {editorMenu && (
          <EditorContextMenu
            menu={editorMenu}
            supportsAnn
            annCount={anns.length}
            dirty={false}
            onClose={() => setEditorMenu(null)}
            onAddAnn={(sel) => { setAddingAnn({ ...(docSel || {}), ...sel }); setAnnOpen(true); }}
            onToggleAnn={() => setAnnOpen((v) => !v)}
            onRefToChat={refFromMenu}
            onError={onError}
          />
        )}
        {reviewEl}
      </div>
    );
  }

  // 富文本双写时隐藏顶栏内部标记注释，保存时自动拼回原标记
  const markerMatch = /^<!--\s*yip-project-context:[^>]+-->\s*\n?/.exec(text);
  const markerPrefix = markerMatch ? markerMatch[0] : "";
  const cleanMd = markerPrefix ? text.slice(markerPrefix.length) : text;

  return (
    <div className="st-doc" onContextMenu={openEditorMenu}>
      <div className="st-dbar">
        {isMd && (
          <div className="st-seg">
            <button className={mode === "view" ? "on" : ""} onClick={() => setMode("view")}>双写</button>
            <button className={mode === "edit" ? "on" : ""} onClick={() => setMode("edit")}>源码</button>
          </div>
        )}
        {webSeg}
        <span className="note">{size(fsize)}{dirty ? " · 未保存" : ""}</span>
        <span className="sp" />
        {isMd && docSel && mode === "view" && (
          <button type="button" className="st-ask-pill" onClick={() => { setAddingAnn(docSel); setAnnOpen(true); }}>
            + 批注{docSel.anchor ? `（${docSel.anchor}）` : ""}
          </button>
        )}
        {selRange && mode === "edit" && (
          <button className="st-ask-pill" onClick={() => {
            if (isMd) {
              const lines = text.split("\n").slice(selRange.a - 1, selRange.b).join("\n").trim();
              setAddingAnn({ quote: lines.slice(0, 400), anchor: `第 ${selRange.a}–${selRange.b} 行` });
              setAnnOpen(true);
            } else {
              onRef(`#${rel}:L${selRange.a}-L${selRange.b}`);
            }
            setSelRange(null);
          }}>{isMd ? `+ 批注第 ${selRange.a}–${selRange.b} 行` : `交给队员改第 ${selRange.a}–${selRange.b} 行 ↗`}</button>
        )}
        {isMd && (
          <button
            type="button"
            className={`st-btn-lite ${openAnnCount > 0 ? "accent" : ""}`}
            onClick={() => setAnnOpen((v) => !v)}
          >
            批注{anns.length > 0 ? ` (${anns.length})` : ""}
          </button>
        )}
        {isMd && reviewBtn}
        {!loading && !loadErr && text && <CopyBtn text={isMd ? cleanMd : text} label="复制全文" className="st-copy" />}
        {mode === "edit" && !loadErr && (
          <button type="button" className={`st-btn-lite ${wrap ? "on" : ""}`} title="⌥Z" onClick={toggleWrap}>换行</button>
        )}
        {browserBtn}
        {(mode === "edit" || (isMd && dirty)) && (
          <button className="st-btn-lite" disabled={!dirty || saving} onClick={() => save(false)}>
            {saving ? "正在保存…" : "保存 ⌘S"}
          </button>
        )}
      </div>
      {conflict && (
        <div className="st-conflict">
          <span>队员刚更新了这个文件</span>
          <span className="sp" />
          <button className="btn sm" onClick={() => loadText(false)}>载入新版</button>
          <button className="btn sm p" onClick={() => save(true)}>保留我的</button>
        </div>
      )}
      {addingAnn && (
        <AnnotationComposer
          projectPath={projectPath}
          rel={rel}
          selection={addingAnn}
          onAdded={() => { setAddingAnn(null); setDocSel(null); loadAnns(); setAnnOpen(true); }}
          onCancel={() => setAddingAnn(null)}
          onError={onError}
        />
      )}
      {loadErr ? (
        <div className="st-pad note bad">{loadErr}</div>
      ) : loading ? (
        <div className="st-pad note">正在打开…</div>
      ) : mode === "view" && isMd ? (
        <Suspense fallback={<div className="st-pad note">正在打开…</div>}>
          <RichMarkdownEditor
            value={cleanMd}
            paper={isPaperMode}
            onChange={(nextMd) => {
              setText(markerPrefix + nextMd);
              setDirty(true);
            }}
            onSave={() => { if (dirty) save(false); }}
            onSelectQuote={setDocSel}
          />
        </Suspense>
      ) : (
        <CodeView
          key={rel}
          rel={rel}
          text={text}
          wrap={wrap}
          onToggleWrap={toggleWrap}
          taRef={taRef}
          onChange={(next) => { setText(next); setDirty(true); }}
          onSelect={updateSel}
          onSave={() => { if (dirty) void save(false); }}
        />
      )}
      {isMd && annOpen && (
        <AnnotationPanel
          projectPath={projectPath}
          rel={rel}
          items={anns}
          sending={sending}
          onChanged={loadAnns}
          onSendPrompt={fallbackSend}
          onError={onError}
        />
      )}
      {reviewEl}
      {editorMenu && (
        <EditorContextMenu
          menu={editorMenu}
          supportsAnn={isMd}
          annCount={anns.length}
          dirty={dirty}
          onClose={() => setEditorMenu(null)}
          onAddAnn={(sel) => { setAddingAnn(sel); setAnnOpen(true); }}
          onToggleAnn={() => setAnnOpen((v) => !v)}
          onRefToChat={refFromMenu}
          onSave={() => { if (dirty) void save(false); }}
          onError={onError}
        />
      )}
    </div>
  );
}
