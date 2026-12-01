"""工作文件夹里的读写：路径一律解析到工作文件夹内，越界直接拒绝。写出的文件记成产物。"""
from __future__ import annotations

from pathlib import Path

from .. import artifacts
from . import READ, WRITE, Ctx, Tool, ToolError, clip, obj

TEXT_EXT = {".md", ".txt", ".csv", ".json", ".html", ".htm", ".xml", ".yaml", ".yml", ".py", ".js", ".ts", ".tsv", ".log"}


def skill_roots() -> list[Path]:
    """技能目录：技能里的参考资料和脚本只读放行。"""
    from .. import db
    from ..workers import registry
    from . import skills
    return [skills.builtin_dir().resolve(), (db.DATA_DIR / "skills").resolve(), registry.BUILTIN_DIR.resolve(),
            (db.DATA_DIR / "workers").resolve()]


def inside(ctx: Ctx, rel: str, read: bool = False) -> Path:
    ws = ctx.workspace
    ws.mkdir(parents=True, exist_ok=True)
    rel = (rel or ".").strip()
    p = (ws / rel).resolve() if not Path(rel).is_absolute() else Path(rel).resolve()
    if p != ws and ws not in p.parents:
        if read and any(r in p.parents for r in skill_roots()):
            return p
        raise ToolError(f"只能读写工作文件夹 {ws} 里的文件")
    return p


async def list_dir(ctx: Ctx, path: str = ".") -> str:
    p = inside(ctx, path, read=True)
    if not p.exists():
        return f"（还没有「{path}」这个文件夹，写文件时会自动创建）"
    if p.is_file():
        return f"{p.name}（文件，{p.stat().st_size} 字节）"
    rows = []
    for c in sorted(p.iterdir(), key=lambda x: (x.is_file(), x.name))[:200]:
        if c.name.startswith("."):
            continue
        rows.append(f"{c.name}/" if c.is_dir() else f"{c.name}  {c.stat().st_size} 字节")
    return "\n".join(rows) or "（空文件夹）"


async def read_file(ctx: Ctx, path: str) -> str:
    p = inside(ctx, path, read=True)
    if not p.is_file():
        raise ToolError(f"没有这个文件：{path}")
    if p.suffix.lower() in (".docx", ".xlsx", ".xlsm", ".pptx", ".pdf"):  # Office / PDF：抽出文字给你看
        from .. import uploads
        return clip(uploads.extract(p) or f"{p.name} 抽不出文字", 20000)
    if p.suffix.lower() not in TEXT_EXT and p.stat().st_size > 0:
        head = p.read_bytes()[:2048]
        if b"\x00" in head:
            raise ToolError(f"{p.name} 不是文本文件，读不了")
    return clip(p.read_text("utf-8", errors="replace"), 20000)


async def write_file(ctx: Ctx, path: str, content: str) -> str:
    from .. import project
    p = inside(ctx, path)
    conflict = project.mark_write_start(p, ctx.task_id, ctx.worker_id)
    if conflict:
        raise ToolError(conflict)
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content or "", "utf-8")
        artifacts.record(ctx, p)
        return f"已写入 {p.relative_to(ctx.workspace)}（{p.stat().st_size} 字节）"
    finally:
        project.mark_write_end(p, ctx.task_id)


async def edit_file(ctx: Ctx, path: str, old: str, new: str) -> str:
    from .. import project
    p = inside(ctx, path)
    if not p.is_file():
        raise ToolError(f"没有这个文件：{path}")
    conflict = project.mark_write_start(p, ctx.task_id, ctx.worker_id)
    if conflict:
        raise ToolError(conflict)
    try:
        text = p.read_text("utf-8")
        n = text.count(old)
        if n == 0:
            raise ToolError("没找到要替换的原文")
        if n > 1:
            raise ToolError(f"原文出现了 {n} 次，多带点上下文让它唯一")
        p.write_text(text.replace(old, new, 1), "utf-8")
        artifacts.record(ctx, p)
        return f"已修改 {p.relative_to(ctx.workspace)}"
    finally:
        project.mark_write_end(p, ctx.task_id)


SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target", ".next", ".cache", ".yip"}
MAX_HITS = 200


def _walk(root: Path):
    for d, dirs, files in __import__("os").walk(root):
        dirs[:] = [x for x in dirs if x not in SKIP and not x.startswith(".")]
        for f in files:
            if not f.startswith("."):
                yield Path(d) / f


def _rel(ctx: Ctx, p: Path) -> str:
    try:
        return str(p.relative_to(ctx.workspace.resolve()))
    except ValueError:
        return str(p)


async def glob_files(ctx: Ctx, pattern: str, path: str = ".") -> str:
    """按文件名找：**/*.md、*需求*.xlsx"""
    root = inside(ctx, path, read=True)
    if not root.is_dir():
        raise ToolError(f"没有这个文件夹：{path}")
    import fnmatch
    pat = pattern.strip() or "*"
    flat = pat.removeprefix("**/")
    hits = []
    for f in _walk(root):
        rel = str(f.relative_to(root))
        if fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(f.name, flat):
            hits.append((f.stat().st_mtime, _rel(ctx, f)))
            if len(hits) >= MAX_HITS * 5:
                break
    hits.sort(reverse=True)  # 新改的在前
    rows = [h[1] for h in hits[:MAX_HITS]]
    more = f"\n…还有 {len(hits) - MAX_HITS} 个，换个更细的模式" if len(hits) > MAX_HITS else ""
    return ("\n".join(rows) + more) if rows else f"没有匹配「{pattern}」的文件"


async def grep_files(ctx: Ctx, pattern: str, path: str = ".", glob: str = "", ignore_case: bool = True) -> str:
    """按内容搜正则，每行返回文件、行号和内容，最多 200 行。有 rg 用 rg，没有用 Python 扫。"""
    import asyncio
    import re
    import shutil
    root = inside(ctx, path, read=True)
    rg = shutil.which("rg")
    if rg:
        cmd = [rg, "-n", "--no-heading", "--color", "never", "-M", "300", "--max-count", "50"]
        if ignore_case:
            cmd.append("-i")
        if glob:
            cmd += ["-g", glob]
        cmd += ["-e", pattern, str(root)]
        proc = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate(), 30)
        except asyncio.TimeoutError:
            proc.kill()
            raise ToolError("搜太久了，缩小范围再试")
        if proc.returncode == 2:
            raise ToolError(f"搜索出错：{err.decode('utf-8', 'replace')[:200]}")
        base = str(ctx.workspace.resolve()) + "/"
        lines = [ln.removeprefix(base) for ln in out.decode("utf-8", "replace").splitlines()]
    else:
        try:
            rx = re.compile(pattern, re.I if ignore_case else 0)
        except re.error as e:
            raise ToolError(f"正则写得不对：{e}")
        import fnmatch
        lines = []
        for f in (_walk(root) if root.is_dir() else [root]):
            if glob and not fnmatch.fnmatch(f.name, glob):
                continue
            if f.suffix.lower() not in TEXT_EXT and f.stat().st_size > 2_000_000:
                continue
            try:
                for i, ln in enumerate(f.read_text("utf-8", errors="strict").splitlines(), 1):
                    if rx.search(ln):
                        lines.append(f"{_rel(ctx, f)}:{i}:{ln[:300]}")
            except (UnicodeDecodeError, OSError):
                continue
            if len(lines) > MAX_HITS:
                break
    if not lines:
        return f"没搜到「{pattern}」"
    more = f"\n…还有 {len(lines) - MAX_HITS} 行，缩小范围再搜" if len(lines) > MAX_HITS else ""
    return "\n".join(lines[:MAX_HITS]) + more


def _size(a: dict) -> str:
    n = len((a.get("content") or "").encode())
    return f"{n / 1024:.1f} KB" if n >= 1024 else f"{n} 字节"


TOOLS = [
    Tool("list_dir", "列出工作文件夹里某个目录的内容，路径相对工作文件夹。",
         obj({"path": {"type": "string", "description": "相对路径，默认 ."}}, []),
         list_dir, READ, lambda a: f"看文件夹 {a.get('path') or '.'}", "看文件夹"),
    Tool("read_file", "读取工作文件夹里的文本文件。",
         obj({"path": {"type": "string", "description": "相对工作文件夹的路径"}}),
         read_file, READ, lambda a: f"读取 {a.get('path', '')}", "读取"),
    Tool("glob", "按文件名找文件，支持通配符，如 **/*.md、*需求*.xlsx；新改的排前面。",
         obj({"pattern": {"type": "string", "description": "文件名模式"},
              "path": {"type": "string", "description": "从哪个文件夹找，默认 ."}}, ["pattern"]),
         glob_files, READ, lambda a: f"找文件 {a.get('pattern', '')}", "找文件"),
    Tool("grep", "按内容搜文件（正则），每行返回文件、行号和那一行；先搜再读，比挨个 read_file 快。",
         obj({"pattern": {"type": "string", "description": "正则或关键词"},
              "path": {"type": "string", "description": "从哪个文件夹搜，默认 ."},
              "glob": {"type": "string", "description": "只搜这些文件，如 *.py"},
              "ignore_case": {"type": "boolean"}}, ["pattern"]),
         grep_files, READ, lambda a: f"搜索 {a.get('pattern', '')}", "搜索"),
    Tool("write_file", "在工作文件夹里写一个文件（新建或整个覆盖）。交付物用它落盘，Markdown 优先。",
         obj({"path": {"type": "string", "description": "相对工作文件夹的路径，如 竞品简报/定价.md"},
              "content": {"type": "string", "description": "完整文件内容"}}),
         write_file, WRITE, lambda a: f"写入 {a.get('path', '')} · {_size(a)}", "写入"),
    Tool("edit_file", "替换工作文件夹里某个文件中唯一的一段原文。",
         obj({"path": {"type": "string"}, "old": {"type": "string", "description": "要替换的原文，必须唯一"},
              "new": {"type": "string", "description": "替换成"}}),
         edit_file, WRITE, lambda a: f"修改 {a.get('path', '')}", "修改"),
]
