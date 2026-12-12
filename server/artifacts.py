"""产物：队员写进工作文件夹的文件，和每件事最后汇总出的文档。

同一个路径只记一条：再写一次就更新大小、预览和时间。单个文件只进右栏「产物」，对话里只在整件事交付时出一条。
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from pathlib import Path

from . import db, events


def view_token(aid: int) -> str:
    """按产物派生的只读预览签名令牌：避免把全局 SA_API_TOKEN 明文暴露给产物 URL/Referer。"""
    tok = os.environ.get("SA_API_TOKEN", "")
    if not tok:
        return "-"
    return hmac.new(tok.encode("utf-8"), f"view:{int(aid)}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def with_view_token(rows: list[dict]) -> list[dict]:
    for r in rows:
        if "id" in r:
            r["view_token"] = view_token(r["id"])
    return rows

KIND = {".md": "doc", ".txt": "doc", ".docx": "doc", ".pdf": "doc", ".html": "doc", ".srt": "doc",
        ".csv": "sheet", ".tsv": "sheet", ".xlsx": "sheet", ".xls": "sheet", ".json": "sheet",
        ".pptx": "slides", ".ppt": "slides", ".key": "slides",
        ".mp4": "media", ".mov": "media", ".mkv": "media", ".webm": "media", ".mp3": "media", ".m4a": "media", ".wav": "media",
        ".py": "code", ".ts": "code", ".tsx": "code", ".js": "code", ".jsx": "code", ".rs": "code", ".go": "code"}


def kind_of(p: Path) -> str:
    return KIND.get(p.suffix.lower(), "other")


def preview(p: Path, n: int = 2) -> str:
    if kind_of(p) not in ("doc", "sheet") or p.suffix.lower() in (".docx", ".pdf", ".xlsx", ".xls"):
        return ""
    try:
        lines = [ln.strip(" #>-*\t") for ln in p.read_text("utf-8", errors="replace").splitlines()]
    except OSError:
        return ""
    lines = [ln for ln in lines if ln and not set(ln) <= set("|-: ")]
    return "\n".join(ln[:80] for ln in lines[:n])


def record(ctx, path: Path, *, announce: bool = False) -> int:
    """ctx 只要有 task_id / main_id / worker_id。返回产物 id。"""
    path = Path(path)
    if _code_junk(ctx, path) or is_partial(path):
        return 0
    size = path.stat().st_size if path.exists() else 0
    row = db.q1("SELECT * FROM artifacts WHERE path=?", (str(path),))
    pv = preview(path)
    if row:
        db.update("artifacts", row["id"], size=size, preview=pv, created_at=db.now(), task_id=ctx.task_id,
                  worker_id=ctx.worker_id)
        aid = row["id"]
    else:
        aid = db.insert("artifacts", task_id=ctx.task_id, main_id=ctx.main_id, worker_id=ctx.worker_id,
                        path=str(path), name=path.name, kind=kind_of(path), size=size, preview=pv,
                        created_at=db.now())
        if announce:
            t = db.task(ctx.task_id) or {}
            from .workers import registry
            who = registry.part_name(t) if t.get("parent_id") else ""
            events.message(ctx.main_id, "assistant", f"{who}交了 {path.name}", kind="file", artifact_id=aid)
    events.event(ctx.task_id, "artifact", f"写入 {path.name}", artifact_id=aid)
    events.publish("artifact", {"id": aid})
    return aid


_PARTIAL = re.compile(r"\.f\d{2,4}\.(?:mp4|webm|m4a|mp3|opus|mkv)$|\.(?:part|ytdl|temp)$|\.part-Frag\d+$|\.temp\.\w+$", re.I)


def is_partial(path: Path) -> bool:
    """下载器、转码器的中间文件（yt-dlp 分开下的画面 / 声音轨、没下完的 .part）不当产物；下完合并后它们本来也会被删掉。"""
    return bool(_PARTIAL.search(Path(path).name))


def _code_junk(ctx, path: Path) -> bool:
    """代码工程里的日志、补丁、编译产物不当产物：改动按 git 算，这些只是中间物。"""
    from . import codechange, project
    if not codechange.is_junk(path):
        return False
    main = db.task(getattr(ctx, "main_id", None) or "") or {}
    pp = main.get("project_path") or ""
    return bool(pp) and project.project_kind(pp) == "code"


def listing(main_id: str | None = None, *, main_ids: list[str] | None = None, include_orphan: bool = False) -> list[dict]:
    if main_id:
        rows = db.q("SELECT * FROM artifacts WHERE main_id=? ORDER BY created_at DESC", (main_id,))
        return with_view_token(rows)
    if main_ids is not None:
        if main_ids:
            ph = ",".join("?" * len(main_ids))
            cond = f"(main_id IN ({ph}) OR main_id IS NULL OR main_id='')" if include_orphan else f"main_id IN ({ph})"
            rows = db.q(f"SELECT * FROM artifacts WHERE {cond} ORDER BY created_at DESC LIMIT 500", tuple(main_ids))
        elif include_orphan:
            rows = db.q("SELECT * FROM artifacts WHERE main_id IS NULL OR main_id='' ORDER BY created_at DESC LIMIT 500")
        else:
            rows = []
        return with_view_token(rows)
    return with_view_token(db.q("SELECT * FROM artifacts ORDER BY created_at DESC LIMIT 500"))


def is_note(name: str) -> bool:
    """队员自己的工作笔记：新名字「整理成果-报告撰写员.md」（末尾是队员名），老名字「A-整理成果.md」。
    交付时笔记不单独列给主人，除非没有更正式的东西。"""
    import re
    from pathlib import Path
    if re.match(r"^[A-Z]-", name or ""):
        return True
    stem = Path(name or "").stem
    if "-" not in stem:
        return False
    from .workers import registry
    tail = stem.rsplit("-", 1)[1]
    return any(tail == c.name.replace(" ", "") for c in registry.all_cards())
