"""工作文件夹透明上下文文件（YIP_CONTEXT.md）：双向同步项目目标、约束、产物与主人手写补充。

- 写入（sync_write）：在项目目录下原子生成/刷新 YIP_CONTEXT.md，绝不覆盖「## 主人手写补充」区块里的手写内容。
- 回读（pull_user_edits）：若主人手动编辑了「## 主人手写补充」，自动把新增条目同步为任务约束（constraints）并落事件。
"""
from __future__ import annotations

import re
from pathlib import Path

from . import db, events, memory, settings
from .workers import registry

FILENAME = "YIP_CONTEXT.md"
USER_HEADER = "## 主人手写补充"
USER_HINT = "<!-- 你可以在这里直接补充要求，保存后队员下一轮会自动照着做；系统刷新不会覆盖本区块 -->"

_LAST_MTIME: dict[str, float] = {}


def project_dir(main_id: str) -> Path:
    main = db.task(main_id) or {}
    if main.get("project_path"):
        p = Path(main["project_path"]).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p
    ws = settings.workspace().resolve()
    folder = (main.get("title") or "任务").replace("/", "-").strip() or "任务"
    p = (ws / folder).resolve()
    if ws not in p.parents and p != ws:
        p = ws
    p.mkdir(parents=True, exist_ok=True)
    return p


def context_path(main_id: str) -> Path:
    main = db.task(main_id) or {}
    root = project_dir(main_id)
    if main.get("project_path"):
        from . import project
        rel = project.context_file_rel(root)
        p = root / rel
        if rel.startswith(".yip/"):
            p.parent.mkdir(parents=True, exist_ok=True)
            project._ignore_yip_in_git(root)
        return p
    return root / FILENAME


def _extract_user_section(text: str) -> str:
    m = re.search(r"^##\s*主人手写补充\s*$", text, re.M)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^##\s+", rest, re.M)
    body = rest[:nxt.start()] if nxt else rest
    lines = [ln for ln in body.splitlines() if ln.strip() != USER_HINT]
    return "\n".join(lines).strip()


def _parse_user_items(body: str) -> list[str]:
    items: list[str] = []
    for raw in (body or "").splitlines():
        s = raw.strip()
        if not s or s.startswith("<!--"):
            continue
        s = re.sub(r"^[-*•\d.\s]+", "", s).strip()
        if len(s) >= 2:
            items.append(s[:240])
    return items


def sync_write(main_id: str) -> Path | None:
    """刷新项目目录下的上下文文件：
    - 目录工作台任务（带 project_path）：保持 .yip/CONTEXT.md 作为长期项目记忆（由 /init 与演进沉淀维护），不用单次任务覆盖；
    - 独立任务子文件夹：刷新 YIP_CONTEXT.md 任务看板，完整保留主人手写补充区块。
    """
    main = db.task(main_id)
    if not main or main.get("parent_id"):
        return None
    if main.get("project_path"):
        from . import project
        root = project_dir(main_id)
        p = project.ensure_context_file(root)
        try:
            _LAST_MTIME[main_id] = p.stat().st_mtime
        except OSError:
            pass
        return p
    p = context_path(main_id)
    existing_user = ""
    if p.exists():
        try:
            existing_user = _extract_user_section(p.read_text("utf-8"))
        except OSError:
            existing_user = ""

    parts: list[str] = [f"# {main.get('title') or '当前任务'} · 项目上下文"]

    # 1. 目标与验收
    goal_lines = [f"- 目标：{main.get('goal') or ''}"]
    if main.get("goal_id"):
        g = db.q1("SELECT title, target, progress_note FROM goals WHERE id=?", (main["goal_id"],))
        if g:
            goal_lines.append(f"- 所属长期目标：{g['title']}（{g['target']}）")
            if g.get("progress_note"):
                goal_lines.append(f"- 长期进展：{g['progress_note']}")
    parts.append("## 目标与背景\n" + "\n".join(goal_lines))

    # 2. 最新约束
    cons = [str(c).strip() for c in (main.get("constraints") or []) if str(c).strip()]
    parts.append("## 最新约束\n" + ("\n".join(f"- {c}" for c in cons) if cons else "- 暂无额外约束"))

    # 3. 队员分工与当前产物
    kids = db.children(main_id)
    if kids:
        k_lines = []
        for k in kids:
            card = registry.get(k["worker_id"])
            wname = card.name if card else (k.get("worker_id") or "队员")
            note = f"（{k['note']}）" if k.get("note") else ""
            k_lines.append(f"- {k['label']} {k['title']} · {wname} · {k['status']}{note}")
        parts.append("## 队员分工\n" + "\n".join(k_lines))

    arts = db.q("SELECT name, path FROM artifacts WHERE main_id=? ORDER BY id DESC LIMIT 20", (main_id,))
    valid_arts = [a for a in arts if a.get("name") != FILENAME and a.get("path") and Path(a["path"]).exists()]
    if valid_arts:
        parts.append("## 当前产物\n" + "\n".join(f"- `{a['name']}`" for a in reversed(valid_arts)))

    # 4. 已定结论与踩坑
    mems = [m for m in memory.relevant(main.get("goal") or "", 6) if m["kind"] in ("conclusion", "lesson", "workflow")]
    if mems:
        parts.append("## 已定结论与踩坑\n" + "\n".join(f"- [{memory.KINDS.get(m['kind'], m['kind'])}] {m['content']}" for m in mems))

    # 5. 主人手写补充（原样保留）
    user_block = f"{USER_HEADER}\n{USER_HINT}\n" + (f"{existing_user}\n" if existing_user else "")
    parts.append(user_block.rstrip())

    content = "\n\n".join(parts) + "\n"
    tmp = p.with_suffix(".md.tmp")
    tmp.write_text(content, "utf-8")
    tmp.replace(p)
    try:
        _LAST_MTIME[main_id] = p.stat().st_mtime
    except OSError:
        pass
    return p


def pull_user_edits(main_id: str) -> list[str]:
    """检查 YIP_CONTEXT.md 是否被主人手动编辑，若新增了手写补充则同步进任务 constraints。"""
    main = db.task(main_id)
    if not main or main.get("parent_id"):
        return []
    p = context_path(main_id)
    if not p.exists():
        return []
    try:
        mt = p.stat().st_mtime
    except OSError:
        return []
    prev_mt = _LAST_MTIME.get(main_id)
    if prev_mt is not None and mt <= prev_mt:
        return []
    _LAST_MTIME[main_id] = mt

    try:
        body = _extract_user_section(p.read_text("utf-8"))
    except OSError:
        return []
    items = _parse_user_items(body)
    if not items:
        return []

    existing = list(main.get("constraints") or [])
    added = [it for it in items if it not in existing]
    if not added:
        return []

    db.update("tasks", main_id, constraints=existing + added)
    events.task_changed(main_id)
    for k in db.children(main_id):
        if k["status"] not in db.TERMINAL:
            kcons = list(k.get("constraints") or [])
            extra = [it for it in added if it not in kcons]
            if extra:
                db.update("tasks", k["id"], constraints=kcons + extra)
                events.task_changed(k["id"])
    events.event(main_id, "context_edited", f"从 {FILENAME} 同步了 {len(added)} 条手写补充：{'；'.join(added)[:160]}")
    return added
