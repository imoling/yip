# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""代码工程的改动：开工前给工作区拍一张 git 树快照，收尾时和现在的工作区比，得出这件事改了哪些文件。

快照用临时 index（复制一份 .git/index 再 add -A）写成树对象，不动主人的暂存区、分支和提交历史；
没提交的改动、新建的文件都算在内，.gitignore 忽略的不算。不是 git 仓库时返回空，调用方退回按产物列文件。
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

SNAPSHOT_TTL = 1.5
JUNK_SUFFIX = {".log", ".patch", ".diff", ".orig", ".rej", ".out", ".pyc", ".pyo"}
CACHE_PARTS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", ".DS_Store", ".yip"}
# 仓库没写 .gitignore 时的依赖和缓存目录：拍快照就跳过，不然 node_modules 几千个文件每次都要扫
SKIP_SPEC = [f":(exclude,glob)**/{d}/**" for d in sorted(CACHE_PARTS - {".DS_Store"})] + [":(exclude,glob)**/.DS_Store"]
TEST_OUT = re.compile(r"(?m)\b\d+ (?:passed|failed)\b|^(?:ok|FAIL|PASS)[ \t]+\S+|^test result:|Tests?:[ \t]+\d+")
TEST_CMD = re.compile(r"(?i)\b(?:pytest|go test|cargo test|npm (?:run )?test|pnpm (?:run )?test|yarn test|vitest|jest"
                      r"|tsc --noEmit|go vet|mvn test|gradle test|make test|ruff|eslint"
                      r"|node --test|deno test|bun test|unittest|playwright test)\b")
# 只是挪目录、写文件、看输出的片段，不算检查
_NOT_CHECK = re.compile(r"^(?:cd|cat|echo|printf|tee|mkdir|cp|mv|rm|touch|export|tail|head|grep|sed|ls)\b")


def check_label(cmd: str) -> str:
    """一条 shell 命令里真正在检查的那一段，给人看：去掉 cd、heredoc 正文和管道尾巴；挑不出来返回空串。"""
    first = str(cmd).strip().splitlines()[0] if str(cmd).strip() else ""
    first = re.sub(r"<<-?\s*['\"]?\w+['\"]?", "", first)
    parts = [x.strip() for x in re.split(r"&&|\|\||;", first) if x.strip()]
    parts = [re.split(r"\s\|\s", x)[0].strip() for x in parts]
    parts = [re.sub(r"\s*\d?>&?\d?\s*\S*$", "", x).strip() if re.search(r"\d?>&\d", x) else x for x in parts]
    hit = [x for x in parts if x and not _NOT_CHECK.match(x) and TEST_CMD.search(x)]
    whole = re.sub(r"^(?:cd\s+(?:\"[^\"]*\"|'[^']*'|\S+)\s*&&\s*)+", "", first).strip()
    pick = hit[-1] if hit else ("" if not whole or _NOT_CHECK.match(whole) else whole)
    return pick if len(pick) <= 48 else pick[:47] + "…"


# ---------- 纯计算层：路径重合匹配与测试输出识别 ----------


def _paths_overlap(a: str, b: str) -> bool:
    if not a or not b:
        return False
    return a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep)


def _path_inside(child: str, root: str) -> bool:
    if not child or not root:
        return False
    return child == root or child.startswith(root + os.sep)


# ---------- I/O 与按 git_dir 的快照缓存层 ----------


def _git(root: Path, *args: str, env: dict | None = None, timeout: int = 30) -> str | None:
    try:
        r = subprocess.run(["git", *args], cwd=str(root), capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, **(env or {})})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def is_repo(root: Path) -> bool:
    return (_git(root, "rev-parse", "--is-inside-work-tree") or "").strip() == "true"


_LOCKS: dict[str, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()
# git_dir -> (monotonic_ts, tree_sha, work_root)
_SNAP_CACHE: dict[str, tuple[float, str, str]] = {}
_CACHE_GUARD = threading.Lock()


def _lookup_cache_by_path(resolved_path: str, now_ts: float) -> str:
    with _CACHE_GUARD:
        for git_dir, (ts, sha, work_root) in list(_SNAP_CACHE.items()):
            if now_ts - ts >= SNAPSHOT_TTL:
                _SNAP_CACHE.pop(git_dir, None)
                continue
            if _path_inside(resolved_path, work_root) or resolved_path == git_dir:
                return sha
    return ""


def _lookup_cache_by_git_dir(git_dir: str, now_ts: float) -> str:
    with _CACHE_GUARD:
        entry = _SNAP_CACHE.get(git_dir)
        if entry is None:
            return ""
        if now_ts - entry[0] >= SNAPSHOT_TTL:
            _SNAP_CACHE.pop(git_dir, None)
            return ""
        return entry[1]


def _store_cache(git_dir: str, work_root: str, sha: str, now_ts: float) -> None:
    if not git_dir or not sha:
        return
    with _CACHE_GUARD:
        _SNAP_CACHE[git_dir] = (now_ts, sha, work_root)


def invalidate_snapshot(raw_path: str | Path) -> None:
    """收到项目的 fs_changed 时立即作废对应 git_dir 的缓存树哈希。"""
    s = str(raw_path or "").strip()
    if not s:
        return
    target = str(Path(os.path.expanduser(s)).resolve())
    with _CACHE_GUARD:
        for git_dir, (_, _, work_root) in list(_SNAP_CACHE.items()):
            if _paths_overlap(target, work_root) or _paths_overlap(target, git_dir):
                _SNAP_CACHE.pop(git_dir, None)


def _resolve_git_dirs(root: Path) -> tuple[str, str]:
    lines = (_git(root, "rev-parse", "--absolute-git-dir", "--show-toplevel") or "").splitlines()
    if len(lines) < 2:
        return "", ""
    git_dir = str(Path(lines[0].strip()).resolve())
    work_root = str(Path(lines[1].strip()).resolve())
    return git_dir, work_root


def _write_worktree_sha(root: Path, git_dir: str) -> str:
    with _LOCKS_GUARD:
        lock = _LOCKS.setdefault(git_dir, threading.Lock())
    with lock:
        d = Path(git_dir) / "yip"
        idx = d / "index"
        try:
            d.mkdir(exist_ok=True)
            src = Path(git_dir) / "index"
            if not idx.exists() and src.exists():
                shutil.copyfile(src, idx)  # 第一次带上主人 index 的 stat 缓存
        except OSError:
            return ""
        env = {"GIT_INDEX_FILE": str(idx)}
        if _git(root, "add", "-A", "--", ".", *SKIP_SPEC, env=env, timeout=120) is None:
            idx.unlink(missing_ok=True)  # 坏了就下次重建
            return ""
        return (_git(root, "write-tree", env=env) or "").strip()


def snapshot(root: Path, *, use_cache: bool) -> str:
    """工作区此刻的样子写成一个 git 树对象，返回树的 sha；不是仓库或出错返回空串。

    use_cache=False 用于拍开工/收尾基准快照，不读也不留旧缓存；
    use_cache=True 用于界面高频轮询改动与 diff，按 git_dir 共享 1.5 秒内的 now 树哈希。"""
    root_p = Path(root).resolve()
    if use_cache:
        fast_hit = _lookup_cache_by_path(str(root_p), time.monotonic())
        if fast_hit:
            return fast_hit
    git_dir, work_root = _resolve_git_dirs(root_p)
    if not git_dir:
        return ""
    if use_cache:
        hit = _lookup_cache_by_git_dir(git_dir, time.monotonic())
        if hit:
            return hit
    else:
        with _CACHE_GUARD:
            _SNAP_CACHE.pop(git_dir, None)
    sha = _write_worktree_sha(root_p, git_dir)
    if use_cache and sha:
        _store_cache(git_dir, work_root, sha, time.monotonic())
    return sha


def changes(root: Path, base: str, *, use_cache: bool) -> list[dict]:
    """从快照 base 到现在改了哪些文件：[{path, add, del, status}]，status 是 A 新建 / M 修改 / D 删除；二进制 add/del 为 None。"""
    root_p = Path(root)
    if not base:
        return []
    now = snapshot(root_p, use_cache=use_cache)
    if not now or now == base:
        return []
    return tree_changes(root_p, base, now)


EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"


def commit_trees(root: Path, sha: str) -> tuple[str, str]:
    """一次提交前后的两棵树；第一次提交的前面是空树。sha 不是提交时返回 ("", "")"""
    if not re.fullmatch(r"[0-9a-f]{4,40}", sha or ""):
        return "", ""
    after = (_git(Path(root), "rev-parse", "-q", "--verify", f"{sha}^{{tree}}") or "").strip()
    if not after:
        return "", ""
    before = (_git(Path(root), "rev-parse", "-q", "--verify", f"{sha}^^{{tree}}") or "").strip()
    return before or EMPTY_TREE, after


def tree_diff(root: Path, a: str, b: str, rel: str, *, limit: int) -> str:
    return (_git(Path(root), "diff", "--no-renames", "-U3", a, b, "--", rel) or "")[:limit]


def tree_changes(root_p: Path, base: str, now: str) -> list[dict]:
    """两棵树之间改了哪些文件"""
    st = {}
    for line in (_git(root_p, "diff", "--name-status", "--no-renames", base, now) or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            st[parts[-1]] = parts[0][:1]
    out = []
    # 大于 2 MB 的当二进制，不逐行比（视频、素材、打包产物）
    for line in (_git(root_p, "-c", "core.bigFileThreshold=2m", "diff", "--numstat", "--no-renames", base, now) or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        a, d, path = parts[0], parts[1], parts[2]
        if CACHE_PARTS & set(Path(path).parts):  # 仓库没写 .gitignore 时的缓存，不算改动
            continue
        out.append({"path": path, "add": None if a == "-" else int(a), "del": None if d == "-" else int(d),
                    "status": st.get(path, "M")})
    return out


def file_diff(root: Path, base: str, rel: str, *, use_cache: bool, limit: int = 60000) -> str:
    """单个文件从快照到现在的 unified diff。"""
    root_p = Path(root)
    if not base:
        return ""
    now = snapshot(root_p, use_cache=use_cache)
    if not now:
        return ""
    return (_git(root_p, "diff", "--no-renames", "-U3", base, now, "--", rel) or "")[:limit]


def ensure_tmp(root: Path) -> Path:
    """队员放编译产物、日志的地方：.yip/tmp/，里面放一个只写「*」的 .gitignore，不改主人自己的 .gitignore。"""
    d = Path(root) / ".yip" / "tmp"
    d.mkdir(parents=True, exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n", "utf-8")
    return d


def clean_tmp(root: Path) -> None:
    d = Path(root) / ".yip" / "tmp"
    if not d.is_dir():
        return
    for x in d.iterdir():
        if x.name == ".gitignore":
            continue
        shutil.rmtree(x, ignore_errors=True) if x.is_dir() else x.unlink(missing_ok=True)


def is_junk(path: Path) -> bool:
    """代码工程里不当产物的东西：日志、补丁、编译出来的可执行文件、.yip/tmp 下的临时文件。"""
    p = Path(path)
    if p.suffix.lower() in JUNK_SUFFIX or ".yip/tmp" in p.as_posix():
        return True
    try:
        st = p.stat()
    except OSError:
        return False
    if not p.suffix and st.st_mode & 0o111 and st.st_size > 256 * 1024:
        return True
    return False


def tidy_checks(checks: list) -> list[dict]:
    """早先存下的是整条命令（带 cd 和 heredoc 正文），读出来时换成给人看的那一段，写文件的去掉"""
    out: list[dict] = []
    for c in checks:
        label = check_label(str(c.get("cmd") or ""))
        if label and all(x["cmd"] != label for x in out):
            out.append({"cmd": label, "ok": bool(c.get("ok"))})
    return out


def _parse_shell_check_event(ev: dict) -> dict | None:
    if ev.get("type") != "step":
        return None
    p = ev.get("payload") or {}
    if isinstance(p, str):
        try:
            p = json.loads(p)
        except ValueError:
            return None
    if p.get("tool") != "run_shell":
        return None
    cmd = re.sub(r"^执行\s*", "", str(p.get("text") or "")).strip()
    out = str(p.get("output") or "")
    if not (TEST_CMD.search(cmd) or TEST_OUT.search(out)):
        return None
    m = re.match(r"退出码 (-?\d+)", out)
    label = check_label(cmd)
    if not m or not label:
        return None
    return {"cmd": label, "ok": m.group(1) == "0"}


def checks(kids: list[dict], events_of) -> list[dict]:
    """队员跑过的测试、类型检查：[{cmd, ok}]。同一条命令留最后一次；后面有通过的，之前没通过的就不列了（已经修好）。"""
    runs: list[dict] = []
    for k in kids:
        for e in events_of(k["id"]):
            parsed = _parse_shell_check_event(e)
            if parsed is None:
                continue
            ok = parsed["ok"]
            runs = [r for r in runs if r["cmd"] != parsed["cmd"] and (r["ok"] or not ok)]
            runs.append(parsed)
    return runs[-4:]
