"""改派接力（Handoff）：打包前任队员的已有产物、进展与小队沟通，供新队员无缝接着做。"""
from __future__ import annotations

from pathlib import Path

from . import db, team
from .workers import registry

KEEP_EVENTS = ("step", "thought", "tool_error", "rework", "verified", "constraint_applied", "handed_off")


def build_brief(task_id: str, prev_worker_id: str) -> str:
    """为即将接手 task_id 的新队员生成精简交接单（无模型依赖，≤1800 字）。"""
    t = db.task(task_id) or {}
    prev = registry.get(prev_worker_id)
    prev_name = prev.name if prev else (prev_worker_id or "前任队员")
    pct = f"{round((t.get('progress') or 0) * 100)}%"

    parts: list[str] = [f"前任队员：{prev_name}（交接时进度 {pct}，请保留已有成果直接接着做，不要推倒重来）"]

    # 1. 已落盘的产物文件
    arts = db.q(
        "SELECT name, path, preview FROM artifacts WHERE task_id=? ORDER BY id DESC LIMIT 12",
        (task_id,),
    )
    existing = [a for a in arts if a.get("path") and Path(a["path"]).exists()]
    if existing:
        lines = []
        for a in reversed(existing):
            pv = (a.get("preview") or "").strip().splitlines()
            head = f" — {pv[0][:80]}" if pv else ""
            lines.append(f"- `{a['name']}`{head}")
        parts.append("### 已写出的文件（都在项目文件夹里，先读再改）\n" + "\n".join(lines))

    # 2. 最近关键进展
    evs = db.q(
        "SELECT type, payload FROM task_events WHERE task_id=? ORDER BY id DESC LIMIT 24",
        (task_id,),
    )
    steps: list[str] = []
    for e in reversed(evs):
        if e["type"] not in KEEP_EVENTS:
            continue
        p = e.get("payload") or {}
        text = str(p.get("text") or "").strip()
        if not text:
            continue
        out = str(p.get("output") or "").strip()
        line = f"- [{e['type']}] {text[:120]}"
        if out and e["type"] in ("step", "tool_error"):
            line += f"（{out.splitlines()[0][:80]}）"
        steps.append(line)
    if steps:
        parts.append("### 前任已完成的步骤\n" + "\n".join(steps[-8:]))

    # 3. 已有文字结果（如前任已交付或中途出错前的总结）
    res = (t.get("result") or "").strip()
    if res:
        parts.append("### 前任留下的说明\n" + res[:600])

    # 4. 小队频道相关留言
    if t.get("parent_id"):
        msgs = [
            m for m in team.listing(t["parent_id"], limit=20)
            if m.get("from_task") == task_id or m.get("to_task") == task_id or m.get("to_task") is None
        ]
        if msgs:
            tlines = [f"- {m['from']} → {m['to'] or '全队'}：{str(m['text'])[:120]}" for m in msgs[-5:]]
            parts.append("### 小队频道记录\n" + "\n".join(tlines))

    return "\n\n".join(parts)[:1800]
