# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""目录工作台底层文件系统原语：安全路径沙箱、目录树扫描、文本原子读写、目录树指纹监听、导入粘贴与废纸篓删除。"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import os
from pathlib import Path

from . import db, events
from .workers import registry

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target",
    ".next", ".nuxt", ".cache", ".yip", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".DS_Store", ".Trash",
}
FORBIDDEN_ROOTS = {Path("/"), Path("/System"), Path("/Library"), Path("/usr"), Path("/bin"), Path("/sbin"), Path("/etc")}

CODE_MARKERS = {"package.json", "pyproject.toml", "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "Makefile", "CMakeLists.txt"}
CODE_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".rs", ".go", ".java", ".c", ".cpp", ".h", ".swift", ".kt", ".rb", ".php", ".vue", ".css", ".scss", ".sql", ".sh"}
MEDIA_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mp3", ".m4a", ".wav", ".flac", ".aac", ".srt", ".ass"}
SLIDES_EXT = {".pptx", ".ppt", ".key"}
DATA_EXT = {".csv", ".tsv", ".xlsx", ".xls", ".parquet"}
DOC_EXT = {".docx", ".doc", ".pdf"}
WRITING_EXT = {".md", ".markdown", ".txt", ".rst"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}
TEXT_EDIT_EXT = WRITING_EXT | CODE_EXT | {".json", ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".csv", ".tsv", ".srt", ".ass", ".log", ".ini", ".env", ".gitignore"}


ACTIVE_WRITES: dict[str, dict] = {}
_WATCHED: dict[str, dict[str, float]] = {}


def site_token(key: str) -> str:
    """项目网页预览的只读签名：放进路径里，不把全局 SA_API_TOKEN 带进页面地址和 Referer。"""
    tok = os.environ.get("SA_API_TOKEN", "")
    if not tok:
        return "-"
    return hmac.new(tok.encode("utf-8"), f"site:{key}".encode("utf-8"), hashlib.sha256).hexdigest()[:32]


def site_base(key: str) -> str:
    """项目网页预览的路径前缀 /site/<签名>/<项目>：页面里相对引用的脚本、样式、图片照原样加载。"""
    enc = base64.urlsafe_b64encode(key.encode("utf-8")).decode("ascii").rstrip("=")
    return f"/site/{site_token(key)}/{enc}"


def site_root(tok: str, enc: str) -> Path:
    """从预览路径认回项目文件夹：签名对、而且是登记过的项目才给，别的文件夹一律不认。"""
    try:
        key = base64.urlsafe_b64decode(enc + "=" * (-len(enc) % 4)).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as e:
        raise ValueError("预览地址不对") from e
    if not hmac.compare_digest(tok.encode(), site_token(key).encode()):
        raise PermissionError("预览签名不对")
    if not db.q1("SELECT 1 FROM projects WHERE path=?", (key,)):
        raise ValueError("不是登记过的项目")
    return resolve_project(key)


def resolve_project(raw_path: str) -> Path:
    s = (raw_path or "").strip()
    if not s:
        raise ValueError("请先选择一个文件夹")
    p = Path(os.path.expanduser(s)).resolve()
    if p in FORBIDDEN_ROOTS:
        raise ValueError("不能直接把系统根目录当成工作目录")
    if not p.exists() or not p.is_dir():
        raise ValueError("文件夹不存在或已被移走")
    return p


def safe_file(root: Path, rel: str) -> Path:
    r = (rel or "").strip().lstrip("/")
    if not r:
        raise ValueError("缺少文件路径")
    p = (root / r).resolve()
    if p != root and root not in p.parents:
        raise ValueError("路径超出了当前项目范围")
    return p


def file_kind(p: Path) -> str:
    suf = p.suffix.lower()
    if suf in MEDIA_EXT:
        return "media"
    if suf in IMAGE_EXT:
        return "image"
    if suf in CODE_EXT:
        return "code"
    if suf in SLIDES_EXT:
        return "slides"
    if suf in DATA_EXT:
        return "sheet"
    if suf in DOC_EXT or suf in WRITING_EXT or suf in (".html", ".htm", ".json", ".yaml", ".yml"):
        return "doc"
    return "other"


def is_text_editable(p: Path) -> bool:
    if p.suffix.lower() in TEXT_EDIT_EXT:
        return True
    if not p.exists() or not p.is_file():
        return False
    if p.stat().st_size > 2 * 1024 * 1024:
        return False
    try:
        head = p.read_bytes()[:2048]
        return b"\x00" not in head
    except OSError:
        return False


def mark_write_start(path: Path, task_id: str, worker_id: str | None) -> str | None:
    """检查并发写冲突并登记正在写入的文件。返回冲突提示（无冲突返回 None）。"""
    key = str(path.resolve())
    cur = ACTIVE_WRITES.get(key)
    if cur and cur.get("task_id") != task_id:
        return f"队友「{cur.get('worker_name') or '其他队员'}」正在修改 {path.name}，请先在小队频道沟通或写到独立文件"
    card = registry.get(worker_id) if worker_id else None
    ACTIVE_WRITES[key] = {
        "task_id": task_id,
        "worker_id": worker_id or "",
        "worker_name": card.name if card else "队员",
    }
    events.publish("fs_changed", {"path": str(path.parent), "file": key, "active": True})
    return None


def mark_write_end(path: Path, task_id: str) -> None:
    key = str(path.resolve())
    cur = ACTIVE_WRITES.get(key)
    if cur and cur.get("task_id") == task_id:
        ACTIVE_WRITES.pop(key, None)
    events.publish("fs_changed", {"path": str(path.parent), "file": key, "active": False})


def scan_tree(root: Path, max_depth: int = 4, max_entries: int = 1500, sub: str = "") -> list[dict]:
    """扫描目录树，忽略噪音构建目录，附带文件类型和队员实时写入状态。

    按层扫：先把上一层扫全再往下钻，额度用完时浅层不会缺东西；没扫到孩子的文件夹标 partial，
    前端展开时用 sub 单独再要这一层。sub 是相对 root 的子文件夹，返回的 rel 仍相对 root。
    """
    base = (root / sub).resolve() if sub else root
    if sub:
        base.relative_to(root.resolve())  # 不许跳出项目
    count = 0
    top: list[dict] = []
    queue: list[tuple[Path, list[dict], int, dict | None]] = [(base, top, 0, None)]
    while queue:
        cur, out, depth, holder = queue.pop(0)
        try:
            items = sorted(cur.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except OSError:
            continue
        for entry in items:
            name = entry.name
            if name in SKIP_DIRS or name.startswith("._"):
                continue
            if count >= max_entries and depth > 0:
                break
            count += 1
            rel = str(entry.relative_to(root)) if not sub else str(Path(sub) / entry.relative_to(base))
            if entry.is_dir():
                node = {"name": name, "rel": rel, "dir": True, "children": [], "partial": True}
                out.append(node)
                if depth + 1 <= max_depth:
                    queue.append((entry, node["children"], depth + 1, node))
                continue
            try:
                st = entry.stat()
                sz, mt = st.st_size, int(st.st_mtime * 1000)
            except OSError:
                sz, mt = 0, 0
            active = ACTIVE_WRITES.get(str(entry.resolve()))
            out.append({
                "name": name,
                "rel": rel,
                "dir": False,
                "kind": file_kind(entry),
                "size": sz,
                "mtime": mt,
                "editable": entry.suffix.lower() in TEXT_EDIT_EXT or name.lower() in TEXT_EDIT_EXT,
                "active_worker": active["worker_name"] if active else "",
            })
        else:
            if holder is not None:  # 这一层扫全了
                holder.pop("partial", None)
    return top


def flat_files(tree: list[dict], limit: int = 200) -> list[str]:
    out: list[str] = []

    def rec(nodes: list[dict]) -> None:
        for n in nodes:
            if len(out) >= limit:
                return
            if n.get("dir"):
                rec(n.get("children") or [])
            else:
                out.append(n["rel"])

    rec(tree)
    return out


def dir_fingerprint(root: Path, *, max_depth: int = 3, max_entries: int = 600) -> dict[str, int]:
    """受控深度采样目录树指纹（最多 3 层 / 600 项），能感知子目录内文件修改，跳过构建与依赖目录。"""
    out: dict[str, int] = {}

    def _walk(cur: Path, prefix: str, depth: int) -> None:
        if len(out) >= max_entries:
            return
        try:
            entries = sorted(cur.iterdir(), key=lambda x: x.name)
        except OSError:
            return
        for entry in entries:
            if len(out) >= max_entries:
                return
            name = entry.name
            if name in SKIP_DIRS or (name.startswith(".") and name != ".yip"):
                continue
            rel = f"{prefix}/{name}" if prefix else name
            try:
                st = entry.stat()
            except OSError:
                continue
            out[rel] = st.st_mtime_ns
            if depth < max_depth and entry.is_dir() and not entry.is_symlink():
                _walk(entry, rel, depth + 1)

    _walk(root, "", 1)
    return out


def read_text_file(raw_path: str, rel: str) -> dict:
    root = resolve_project(raw_path)
    p = safe_file(root, rel)
    if not p.is_file():
        raise FileNotFoundError(f"文件不存在：{rel}")
    if not is_text_editable(p):
        raise ValueError("这类文件不能按文本编辑")
    st = p.stat()
    return {
        "rel": rel,
        "name": p.name,
        "content": p.read_text("utf-8", errors="replace"),
        "mtime": int(st.st_mtime * 1000),
        "size": st.st_size,
    }


def write_text_file(raw_path: str, rel: str, content: str, expected_mtime: int | None = None) -> dict:
    root = resolve_project(raw_path)
    p = safe_file(root, rel)
    if expected_mtime is not None and p.is_file():
        cur_mt = int(p.stat().st_mtime * 1000)
        if abs(cur_mt - int(expected_mtime)) > 50:
            raise PermissionError("CONFLICT")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.yip.tmp")
    tmp.write_text(content or "", encoding="utf-8")
    tmp.replace(p)
    st = p.stat()
    events.publish("fs_changed", {"path": str(root), "file": str(p)})
    return {"rel": rel, "mtime": int(st.st_mtime * 1000), "size": st.st_size}


async def watch_loop() -> None:
    """后台轻量目录变动监听：外部工具或命令增删改文件时自动通知前端刷新。"""
    while True:
        await asyncio.sleep(1.5)
        for key in list(_WATCHED):
            p = Path(key)
            if not p.is_dir():
                _WATCHED.pop(key, None)
                continue
            now_fp = await asyncio.to_thread(dir_fingerprint, p)
            if now_fp != _WATCHED.get(key):
                _WATCHED[key] = now_fp
                events.publish("fs_changed", {"path": key})


def _unique_dest(dest: Path) -> Path:
    """目标路径已存在时自动追加编号，避免静默覆盖。"""
    if not dest.exists():
        return dest
    parent = dest.parent
    is_dotfile = dest.name.startswith(".") and dest.name.count(".") == 1
    stem = dest.name if is_dotfile else dest.stem
    suffix = "" if is_dotfile else dest.suffix
    i = 1
    while True:
        cand = parent / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
        i += 1


def safe_dir(root: Path, rel: str = "") -> Path:
    """解析项目内目标目录：空串为根目录；指向文件时取其父目录。"""
    r = (rel or "").strip().strip("/")
    if not r:
        return root
    target = safe_file(root, r)
    if target.is_file():
        return target.parent
    if not target.exists():
        raise ValueError("目标文件夹不存在")
    return target


def sanitize_rel_parts(rel_path: str) -> list[str]:
    """清理上传文件的相对路径，去掉越界和非法片段。"""
    cleaned = (rel_path or "").replace("\\", "/")
    parts: list[str] = []
    for seg in cleaned.split("/"):
        s = seg.strip()
        if not s or s in (".", ".."):
            continue
        if any(ord(ch) < 32 for ch in s):
            continue
        parts.append(s)
    if not parts:
        raise ValueError("文件名无效")
    return parts


def prepare_upload_dest(raw_path: str, rel_name: str, *, target_dir: str = "") -> tuple[Path, Path]:
    """校验并返回（项目根目录，最终唯一目标文件路径），自动建好父目录。"""
    root = resolve_project(raw_path)
    base = safe_dir(root, target_dir)
    parts = sanitize_rel_parts(rel_name)
    raw_dest = (base / Path(*parts)).resolve()
    if raw_dest != root and root not in raw_dest.parents:
        raise ValueError("路径超出了当前项目范围")
    dest = _unique_dest(raw_dest)
    if dest != root and root not in dest.parents:
        raise ValueError("路径超出了当前项目范围")
    dest.parent.mkdir(parents=True, exist_ok=True)
    return root, dest


def copy_paths_into(raw_path: str, sources: list[str], *, target_dir: str = "") -> list[dict]:
    """把本机已有文件或文件夹复制到项目目录内，重名自动编号。"""
    import shutil

    root = resolve_project(raw_path)
    base = safe_dir(root, target_dir)
    added: list[dict] = []
    for raw in sources:
        s = str(raw or "").strip()
        if not s:
            continue
        src = Path(os.path.expanduser(s)).resolve()
        if not src.exists():
            continue
        if src.is_dir():
            if base == src or src in base.parents:
                raise ValueError(f"不能把「{src.name}」复制到它自己里面")
            dest = _unique_dest(base / src.name)
            shutil.copytree(src, dest, symlinks=True)
            added.append({"rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": True})
        elif src.is_file():
            dest = _unique_dest(base / src.name)
            shutil.copy2(src, dest)
            added.append({"rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": False, "size": dest.stat().st_size})
    return added


def clipboard_file_paths() -> list[str]:
    """读取本机系统剪贴板里复制的文件/文件夹路径（macOS 访达 / Windows 资源管理器）。"""
    import subprocess
    import sys

    try:
        if sys.platform == "darwin":
            script = (
                'ObjC.import("AppKit");'
                'var pb = $.NSPasteboard.generalPasteboard;'
                'var urls = pb.readObjectsForClassesOptions($([$.NSURL]), $({NSPasteboardURLReadingFileURLsOnlyKey: true}));'
                'var out = [];'
                'if (urls) { for (var i = 0; i < urls.count; i++) out.push(ObjC.unwrap(urls.objectAtIndex(i).path)); }'
                'JSON.stringify(out);'
            )
            r = subprocess.run(["osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and r.stdout.strip():
                data = json.loads(r.stdout.strip())
                if isinstance(data, list):
                    return [str(x) for x in data if x]
        elif sys.platform == "win32":
            ps = "Get-Clipboard -Format FileDropList | ForEach-Object { $_.FullName } | ConvertTo-Json -Compress"
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and r.stdout.strip():
                data = json.loads(r.stdout.strip())
                if isinstance(data, str):
                    return [data]
                if isinstance(data, list):
                    return [str(x) for x in data if x]
    except Exception:
        return []
    return []


def _validate_entry_name(name: str) -> str:
    s = (name or "").strip()
    if not s or s in (".", ".."):
        raise ValueError("名称不能为空")
    if "/" in s or "\\" in s or any(ord(ch) < 32 for ch in s):
        raise ValueError("名称不能包含斜杠或控制字符")
    return s


def create_folder(raw_path: str, name: str, *, parent: str = "") -> dict:
    """在项目内新建文件夹。"""
    root = resolve_project(raw_path)
    base = safe_dir(root, parent)
    clean = _validate_entry_name(name)
    dest = (base / clean).resolve()
    if root not in dest.parents:
        raise ValueError("路径超出了当前项目范围")
    if dest.exists():
        raise ValueError(f"「{clean}」已存在")
    dest.mkdir(parents=False, exist_ok=False)
    return {"rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": True}


def rename_entry(raw_path: str, rel: str, new_name: str) -> dict:
    """同目录重命名文件或文件夹。"""
    root = resolve_project(raw_path)
    src = safe_file(root, rel)
    if src == root or not src.exists():
        raise ValueError("文件或文件夹不存在")
    clean = _validate_entry_name(new_name)
    dest = (src.parent / clean).resolve()
    if root not in dest.parents:
        raise ValueError("路径超出了当前项目范围")
    if dest == src:
        return {"old_rel": src.relative_to(root).as_posix(), "rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": dest.is_dir()}
    if dest.exists():
        raise ValueError(f"「{clean}」已存在")
    old_rel = src.relative_to(root).as_posix()
    src.rename(dest)
    return {"old_rel": old_rel, "rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": dest.is_dir()}


def made_by_yip(pp: str) -> bool:
    """这个文件夹是不是 Yip 新建项目时建的（工作文件夹/项目/ 下面）：只有这种才给「连文件夹一起删」。"""
    from . import settings
    try:
        return Path(pp).resolve().parent == (settings.workspace() / "项目").resolve()
    except OSError:
        return False


def project_footprint(raw_path: str) -> dict:
    """删之前给主人看：有几件事、几条对话、是不是还在干活、能不能连文件夹删。"""
    from . import goals
    key = str(Path(raw_path).expanduser().resolve())
    if not db.q1("SELECT path FROM projects WHERE path=?", (key,)):
        raise ValueError("没有这个项目")
    jobs = db.q1("SELECT COUNT(*) n FROM tasks WHERE parent_id IS NULL AND project_path=?", (key,))["n"]
    msgs = db.q1("SELECT COUNT(*) n FROM messages WHERE project_path=?", (key,))["n"]
    live = db.q1("SELECT COUNT(*) n FROM tasks WHERE project_path=? AND status NOT IN ('done','failed','cancelled')", (key,))["n"]
    return {"path": key, "name": Path(key).name, "jobs": jobs, "messages": msgs, "live": live,
            "goal": bool(goals.for_project(key)), "can_trash": made_by_yip(key) and Path(key).is_dir()}


async def delete_project(raw_path: str, trash_folder: bool = False) -> dict:
    """删项目：停掉在跑的活，清掉这个项目在 Yip 里的记录（项目、事、对话、动态、产物、确认请求）；
    trash_folder=True 且是 Yip 建的项目时，文件夹移进废纸篓（能找回），否则文件夹一个字不动。挂着目标的不在这里删。"""
    import shutil
    import sys
    from . import goals, runner
    info = project_footprint(raw_path)
    key = info["path"]
    if info["goal"]:
        raise ValueError("这个项目挂着目标：先在「目标」里把目标结束或删掉")
    if trash_folder and not info["can_trash"]:
        raise ValueError("这个文件夹不是 Yip 建的，只能从列表移除，文件夹请自己处理")
    jobs = [r["id"] for r in db.q("SELECT id FROM tasks WHERE project_path=?", (key,))]
    kids = [r["id"] for r in db.q(f"SELECT id FROM tasks WHERE parent_id IN ({','.join('?' * len(jobs))})", tuple(jobs))] if jobs else []
    ids = list(dict.fromkeys(jobs + kids))
    live = {r["id"] for r in db.q(f"SELECT id FROM tasks WHERE id IN ({','.join('?' * len(ids))}) "
                                  "AND status NOT IN ('done','failed','cancelled')", tuple(ids))} if ids else set()
    if live:  # 只停还在干的；后台还没起来就没有在跑的
        try:
            r = runner.get()
        except AssertionError:
            r = None
        for t in [x for x in ids if x in live]:
            try:
                if r:
                    await r.cancel(t)
            except Exception:  # noqa: BLE001
                pass
    if ids:
        marks = ",".join("?" * len(ids))
        for table, col in (("task_events", "task_id"), ("task_queue", "task_id"), ("approvals", "task_id"),
                           ("artifacts", "task_id"), ("artifacts", "main_id"), ("decisions", "task_id"),
                           ("team_msgs", "main_id")):
            try:
                db.ex(f"DELETE FROM {table} WHERE {col} IN ({marks})", tuple(ids))
            except Exception:  # noqa: BLE001 — 老库可能没有这张表或这一列
                pass
        db.ex(f"DELETE FROM tasks WHERE id IN ({marks})", tuple(ids))
        from . import storage
        storage.purge_checkpoints(ids)
    db.ex("DELETE FROM messages WHERE project_path=?", (key,))
    db.ex("DELETE FROM projects WHERE path=?", (key,))
    _WATCHED.pop(key, None)
    from . import terminal
    await terminal.close_project(key)
    trashed = ""
    if trash_folder and Path(key).is_dir():
        if sys.platform == "darwin":
            trash = Path.home() / ".Trash"
            trash.mkdir(parents=True, exist_ok=True)
            dest = _unique_dest(trash / Path(key).name)
            shutil.move(key, str(dest))
            trashed = str(dest)
        else:
            raise ValueError("这台电脑上不支持移到废纸篓，文件夹请自己处理")
    events.publish("project_updated", {"path": key, "deleted": True})
    return {"path": key, "removed": True, "trashed": trashed, "jobs": info["jobs"], "messages": info["messages"]}


def trash_entry(raw_path: str, rel: str) -> dict:
    """安全删除：移到系统废纸篓（macOS ~/.Trash），不直接物理清空。"""
    import shutil
    import sys

    root = resolve_project(raw_path)
    target = safe_file(root, rel)
    if target == root:
        raise ValueError("不能删除项目根目录")
    if not target.exists():
        raise ValueError("文件或文件夹不存在")
    old_rel = target.relative_to(root).as_posix()
    if sys.platform == "darwin":
        trash = Path.home() / ".Trash"
        trash.mkdir(parents=True, exist_ok=True)
        dest = _unique_dest(trash / target.name)
        shutil.move(str(target), str(dest))
    else:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    return {"rel": old_rel, "trashed": True}
