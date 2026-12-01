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
from pathlib import Path

JUNK_SUFFIX = {".log", ".patch", ".diff", ".orig", ".rej", ".out", ".pyc", ".pyo"}
CACHE_PARTS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", "node_modules", ".DS_Store", ".yip"}
# 仓库没写 .gitignore 时的依赖和缓存目录：拍快照就跳过，不然 node_modules 几千个文件每次都要扫
SKIP_SPEC = [f":(exclude,glob)**/{d}/**" for d in sorted(CACHE_PARTS - {".DS_Store"})] + [":(exclude,glob)**/.DS_Store"]
TEST_OUT = re.compile(r"(?m)\b\d+ (?:passed|failed)\b|^(?:ok|FAIL|PASS)\s+\S+|^test result:|Tests?:\s+\d+")
TEST_CMD = re.compile(r"(?i)\b(?:pytest|go test|cargo test|npm (?:run )?test|pnpm (?:run )?test|yarn test|vitest|jest"
                      r"|tsc --noEmit|go vet|mvn test|gradle test|make test|ruff|eslint)\b")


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


def snapshot(root: Path) -> str:
    """工作区此刻的样子写成一个 git 树对象，返回树的 sha；不是仓库或出错返回空串。

    临时 index 留在 .git/yip/index 里复用：没提交的大文件（视频、素材）只在变了时重新算哈希，
    第一次要一两秒，之后几十毫秒。每次 add -A 都会让它和工作区完全一致，主人的暂存区不受影响。"""
    root = Path(root)
    git_dir = (_git(root, "rev-parse", "--absolute-git-dir") or "").strip()
    if not git_dir:
        return ""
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


def changes(root: Path, base: str) -> list[dict]:
    """从快照 base 到现在改了哪些文件：[{path, add, del, status}]，status 是 A 新建 / M 修改 / D 删除；二进制 add/del 为 None。"""
    root = Path(root)
    if not base:
        return []
    now = snapshot(root)
    if not now or now == base:
        return []
    st = {}
    for line in (_git(root, "diff", "--name-status", "--no-renames", base, now) or "").splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            st[parts[-1]] = parts[0][:1]
    out = []
    # 大于 2 MB 的当二进制，不逐行比（视频、素材、打包产物）
    for line in (_git(root, "-c", "core.bigFileThreshold=2m", "diff", "--numstat", "--no-renames", base, now) or "").splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        a, d, path = parts[0], parts[1], parts[2]
        if CACHE_PARTS & set(Path(path).parts):  # 仓库没写 .gitignore 时的缓存，不算改动
            continue
        out.append({"path": path, "add": None if a == "-" else int(a), "del": None if d == "-" else int(d),
                    "status": st.get(path, "M")})
    return out


def file_diff(root: Path, base: str, rel: str, limit: int = 60000) -> str:
    """单个文件从快照到现在的 unified diff。"""
    root = Path(root)
    now = snapshot(root)
    if not base or not now:
        return ""
    return (_git(root, "diff", "--no-renames", "-U3", base, now, "--", rel) or "")[:limit]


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


def checks(kids: list[dict], events_of) -> list[dict]:
    """队员跑过的测试、类型检查：[{cmd, ok}]。同一条命令留最后一次；后面有通过的，之前没通过的就不列了（已经修好）。"""
    runs: list[dict] = []
    for k in kids:
        for e in events_of(k["id"]):
            p = e.get("payload") or {}
            if isinstance(p, str):
                try:
                    p = json.loads(p)
                except ValueError:
                    continue
            if e.get("type") != "step" or p.get("tool") != "run_shell":
                continue
            cmd = re.sub(r"^执行\s*", "", str(p.get("text") or "")).strip()
            out = str(p.get("output") or "")
            if not (TEST_CMD.search(cmd) or TEST_OUT.search(out)):
                continue
            m = re.match(r"退出码 (-?\d+)", out)
            if not m:
                continue
            ok = m.group(1) == "0"
            runs = [r for r in runs if r["cmd"] != cmd and (r["ok"] or not ok)]
            runs.append({"cmd": cmd, "ok": ok})
    return runs[-4:]
