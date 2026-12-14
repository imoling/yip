// Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
// 工作台右栏「改动」面板：Git 改动文件列表与选中文件 Diff 视图。
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../../api";
import type { CodeChange } from "../../types";

/** 右栏「改动」：改了哪些文件 + 选中文件的 diff。taskId 为空时看全部没提交的 */
/** 串行加载：同一时间只跑一个；跑的期间再叫就记下最后一次，跑完补一次。key 变了的旧结果不落地。 */
function useSerialLoad() {
  type Job = { key: string; run: (fresh: () => boolean) => Promise<unknown> };
  const st = useRef<{ busy: boolean; next: Job | null; key: string }>({ busy: false, next: null, key: "" });
  return useCallback((key: string, run: Job["run"]) => {
    const s = st.current;
    s.key = key;
    if (s.busy) { s.next = { key, run }; return; }
    const go = (job: Job) => {
      s.busy = true;
      job.run(() => st.current.key === job.key && !st.current.next).finally(() => {
        s.busy = false;
        const n = s.next;
        s.next = null;
        if (n) go(n);
      });
    };
    go({ key, run });
  }, []);
}

export function ChangesPane({
  projectPath,
  taskId,
  commit,
  commitTitle,
  rel,
  fsTick,
  jobTitle,
  onScope,
  onPick,
  onOpenFile,
  onDirtySync,
}: {
  projectPath: string;
  taskId: string;
  commit: string;
  commitTitle: string;
  rel: string;
  fsTick: number;
  jobTitle: string;
  onScope: (taskId: string) => void;
  onPick: (rel: string) => void;
  onOpenFile: (rel: string) => void;
  onDirtySync?: (files: CodeChange[]) => void;
}) {
  const [files, setFiles] = useState<CodeChange[] | null>(null);
  const [repo, setRepo] = useState(true);
  const [diff, setDiff] = useState<string | null>(null);
  const q = `path=${encodeURIComponent(projectPath)}&task=${encodeURIComponent(taskId)}&commit=${encodeURIComponent(commit)}`;
  const syncRef = useRef(onDirtySync);
  syncRef.current = onDirtySync;

  // 队员写文件时 fsTick 一直在跳：同一时间只发一个请求，跳的期间攒着，回来后补一次
  const listLoad = useSerialLoad();
  const prevQRef = useRef("");
  useEffect(() => {
    const immediate = prevQRef.current !== q;
    prevQRef.current = q;
    const trigger = () => listLoad(q, (fresh) =>
      api<{ files: CodeChange[]; repo: boolean }>(`/api/projects/changes?${q}`)
        .then((r) => {
          if (!fresh()) return;
          setFiles(r.files);
          setRepo(r.repo);
          if (!taskId && !commit && syncRef.current) syncRef.current(r.files);
        })
        .catch(() => { if (fresh()) setFiles([]); }));
    if (immediate) {
      trigger();
      return;
    }
    const t = window.setTimeout(trigger, 400);
    return () => window.clearTimeout(t);
  }, [q, taskId, commit, fsTick, listLoad]);

  const cur = files?.some((f) => f.path === rel) ? rel : files?.[0]?.path || "";
  const diffLoad = useSerialLoad();
  const prevDiffKeyRef = useRef("");
  useEffect(() => {
    if (!cur) {
      prevDiffKeyRef.current = "";
      setDiff(null);
      return;
    }
    const key = `${q}|${cur}`;
    const immediate = prevDiffKeyRef.current !== key;
    prevDiffKeyRef.current = key;
    const trigger = () => diffLoad(key, (fresh) =>
      api<{ diff: string }>(`/api/projects/diff?${q}&rel=${encodeURIComponent(cur)}`)
        .then((r) => { if (fresh()) setDiff(r.diff); })
        .catch(() => { if (fresh()) setDiff(""); }));
    if (immediate) {
      trigger();
      return;
    }
    const t = window.setTimeout(trigger, 400);
    return () => window.clearTimeout(t);
  }, [cur, q, fsTick, diffLoad]);

  return (
    <div className="chg-pane">
      <div className="chg-scope">
        <span>{commit ? `「${commitTitle}」这一段的改动` : taskId ? `「${jobTitle}」的改动` : "没提交的改动"}</span>
        <span className="sp" />
        {(taskId || commit) && <button className="lk" onClick={() => onScope("")}>看全部没提交的</button>}
      </div>
      {!files ? (
        <div className="st-blank-stage"><span className="note">…</span></div>
      ) : !repo ? (
        <div className="st-blank-stage"><span className="note">这个项目不是 git 仓库，看不了改动</span></div>
      ) : files.length === 0 ? (
        <div className="st-blank-stage"><span className="note">没有改动</span></div>
      ) : (
        <>
          <div className="chg-list">
            {files.map((f) => (
              <button key={f.path} className={`chg-row ${f.path === cur ? "on" : ""}`} onClick={() => onPick(f.path)} title={f.path}>
                <span className="mono p">{f.path}</span>
                <span className="mono n">
                  {f.status === "A" && <em>新建</em>}
                  {f.status === "D" && <em>删除</em>}
                  {f.add != null && f.add > 0 && <span className="a">+{f.add}</span>}
                  {f.del != null && f.del > 0 && <span className="r">−{f.del}</span>}
                </span>
              </button>
            ))}
          </div>
          <div className="chg-diff">
            <div className="chg-diff-hd">
              <span className="mono">{cur}</span>
              <span className="sp" />
              {files.find((f) => f.path === cur)?.status !== "D" && <button className="lk" onClick={() => onOpenFile(cur)}>打开文件</button>}
            </div>
            <DiffView text={diff} />
          </div>
        </>
      )}
    </div>
  );
}

export function DiffView({ text }: { text: string | null }) {
  if (text === null) return <div className="note" style={{ padding: 12 }}>…</div>;
  if (!text.trim()) return <div className="note" style={{ padding: 12 }}>二进制文件或没有文字改动</div>;
  const rows: JSX.Element[] = [];
  let oldNo = 0;
  let newNo = 0;
  let started = false;
  text.split("\n").forEach((ln, i) => {
    const h = /^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/.exec(ln);
    if (h) {
      started = true;
      oldNo = Number(h[1]);
      newNo = Number(h[2]);
      rows.push(<div key={i} className="df-l hunk"><i /><span>{h[3].trim() || "…"}</span></div>);
      return;
    }
    if (!started || ln.startsWith("\\")) return;
    if (ln.startsWith("+")) rows.push(<div key={i} className="df-l a"><i>{newNo++}</i><span>{ln.slice(1)}</span></div>);
    else if (ln.startsWith("-")) rows.push(<div key={i} className="df-l r"><i>{oldNo++}</i><span>{ln.slice(1)}</span></div>);
    else if (i < text.length) {
      rows.push(<div key={i} className="df-l"><i>{newNo}</i><span>{ln.slice(1)}</span></div>);
      oldNo++;
      newNo++;
    }
  });
  return <div className="diff-view mono sel">{rows}</div>;
}
