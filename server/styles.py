# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""出片的风格库：每种风格一个文件夹，STYLE.md（规则文档）+ frame.webp / frame.png（样帧）。

内置在仓库 styles/，主人自己加的放 data/styles/（同名的盖过内置）。选定后整份复制进项目成为 style.md，
分镜、镜头、找素材、审片都照它来。
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

from . import db

FRAMES = ("frame.webp", "frame.png", "frame.jpg")


def builtin_dir() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "styles"
    return db.ROOT / "styles"


def user_dir() -> Path:
    return db.DATA_DIR / "styles"


def _meta(text: str) -> dict:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n", text, re.S)
    out: dict[str, str] = {}
    for line in (m.group(1) if m else "").splitlines():
        k, _, v = line.partition(":")
        if v.strip():
            out[k.strip()] = v.strip()
    return out


def _one(d: Path, builtin: bool) -> dict | None:
    f = d / "STYLE.md"
    if not f.is_file():
        return None
    meta = _meta(f.read_text("utf-8"))
    frame = next((d / n for n in FRAMES if (d / n).is_file()), None)
    return {"id": meta.get("id") or d.name, "name": meta.get("name") or d.name, "essence": meta.get("essence", ""),
            "suits": meta.get("suits", ""), "builtin": builtin, "dir": str(d), "frame": str(frame) if frame else ""}


def all_styles() -> list[dict]:
    seen: dict[str, dict] = {}
    for base, builtin in ((builtin_dir(), True), (user_dir(), False)):
        if not base.is_dir():
            continue
        for d in sorted(base.iterdir()):
            s = _one(d, builtin) if d.is_dir() else None
            if s:
                seen[s["id"]] = s
    return list(seen.values())


def get(sid: str) -> dict | None:
    return next((s for s in all_styles() if s["id"] == sid), None)


def text_of(sid: str) -> str:
    s = get(sid)
    return (Path(s["dir"]) / "STYLE.md").read_text("utf-8") if s else ""


def catalog() -> str:
    """给队员看的风格清单：一行一个。"""
    return "\n".join(f"- `{s['id']}` {s['name']}：{s['essence']}（适合：{s['suits']}）" for s in all_styles())


def section(text: str, title: str) -> str:
    m = re.search(rf"^##\s*{re.escape(title)}\s*$(.*?)(?=^##\s|\Z)", text, re.M | re.S)
    return m.group(1).strip() if m else ""


def apply(root: Path, sid: str) -> Path:
    """选定：复制进项目成为 style.md（已有的照样覆盖，换风格就是重选）。"""
    s = get(sid)
    if not s:
        raise ValueError(f"没有这个风格：{sid}")
    out = root / "style.md"
    out.write_text(text_of(sid), "utf-8")
    return out


def chosen(root: Path) -> str:
    """项目当前用的风格 id（style.md 头上的 id）。"""
    try:
        return _meta((root / "style.md").read_text("utf-8")).get("id", "")
    except OSError:
        return ""


LIB_IN_PROJECT = ".yip/风格库"


def sync_into(root: Path) -> dict[str, str]:
    """队员只能读项目里的文件：把风格库的规则文档复制一份到 .yip/风格库/<id>.md，返回 {id: 相对路径}。"""
    d = root / LIB_IN_PROJECT
    d.mkdir(parents=True, exist_ok=True)
    out = {}
    for s in all_styles():
        rel = f"{LIB_IN_PROJECT}/{s['id']}.md"
        (root / rel).write_text(text_of(s["id"]), "utf-8")
        out[s["id"]] = rel
    return out
