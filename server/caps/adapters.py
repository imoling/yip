# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""自定义能力接入：加载、保存、查看和运行 data/adapters/<id>/。

每个接入文件夹包含：
- adapter.json：name、caps、params、hosts、secrets、made_by、tested、cost_hint、connect_log
- run.py：统一 CLI 入口，按 cap 接收 --json-args '<json>' 并输出一行 JSON
- NOTES.md：Yip 读文档和实测记下的要点
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path

from .. import db
from . import secrets
from .builtin import CapError

VALID_CAPS = ("chat", "hear", "speak", "see", "draw", "film")
SAFE_ID = re.compile(r"^[a-z0-9][a-z0-9_-]{1,39}$")


def adapters_dir() -> Path:
    return db.DATA_DIR / "adapters"


def _clean_id(raw: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower()).strip("-_")
    if not s or not SAFE_ID.match(s):
        raise CapError(f"接入标识不合法：{raw}")
    return s


def list_adapters() -> list[dict]:
    root = adapters_dir()
    if not root.is_dir():
        return []
    out: list[dict] = []
    for sub in sorted(root.iterdir()):
        if not sub.is_dir() or sub.name.startswith("_"):
            continue
        meta_file = sub / "adapter.json"
        if not meta_file.is_file():
            continue
        try:
            meta = json.loads(meta_file.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        aid = sub.name
        req_sec = [str(k) for k in (meta.get("secrets") or []) if str(k).strip()]
        sec_info = secrets.summary(aid, req_sec)
        caps = [c for c in (meta.get("caps") or []) if c in VALID_CAPS]
        out.append({
            "id": aid,
            "name": str(meta.get("name") or aid),
            "caps": caps,
            "params": meta.get("params") if isinstance(meta.get("params"), dict) else {},
            "hosts": [str(h) for h in (meta.get("hosts") or []) if str(h).strip()],
            "secrets": req_sec,
            "secrets_ready": sec_info["ready"] if req_sec else True,
            "secrets_summary": sec_info,
            "made_by": str(meta.get("made_by") or "yip"),
            "tested": str(meta.get("tested") or ""),
            "last_cost": str(meta.get("last_cost") or ""),
            "cost_hint": str(meta.get("cost_hint") or ""),
            "connect_log": str(meta.get("connect_log") or ""),
            "dir": str(sub),
            "rel_dir": f"data/adapters/{aid}/",
            "builtin": False,
        })
    return out


def get_adapter(aid: str) -> dict | None:
    return next((a for a in list_adapters() if a["id"] == aid), None)


def save_adapter(aid: str, meta: dict, run_py: str, notes_md: str = "") -> dict:
    cid = _clean_id(aid)
    sub = adapters_dir() / cid
    sub.mkdir(parents=True, exist_ok=True)
    clean_meta = {
        "name": str(meta.get("name") or cid),
        "caps": [c for c in (meta.get("caps") or []) if c in VALID_CAPS],
        "params": meta.get("params") if isinstance(meta.get("params"), dict) else {},
        "hosts": [str(h).strip() for h in (meta.get("hosts") or []) if str(h).strip()],
        "secrets": [str(s).strip() for s in (meta.get("secrets") or []) if str(s).strip()],
        "made_by": str(meta.get("made_by") or "yip"),
        "tested": str(meta.get("tested") or ""),
        "last_cost": str(meta.get("last_cost") or ""),
        "cost_hint": str(meta.get("cost_hint") or ""),
        "connect_log": str(meta.get("connect_log") or ""),
    }
    (sub / "adapter.json").write_text(json.dumps(clean_meta, ensure_ascii=False, indent=2), "utf-8")
    (sub / "run.py").write_text(run_py, "utf-8")
    if notes_md:
        (sub / "NOTES.md").write_text(notes_md, "utf-8")
    return get_adapter(cid) or {}


def update_meta(aid: str, patch: dict) -> dict:
    sub = adapters_dir() / _clean_id(aid)
    meta_file = sub / "adapter.json"
    if not meta_file.is_file():
        raise CapError(f"找不到接入：{aid}")
    cur = json.loads(meta_file.read_text("utf-8"))
    cur.update(patch)
    meta_file.write_text(json.dumps(cur, ensure_ascii=False, indent=2), "utf-8")
    return get_adapter(aid) or {}


def read_code(aid: str) -> dict:
    sub = adapters_dir() / _clean_id(aid)
    if not sub.is_dir():
        raise CapError(f"找不到接入：{aid}")
    return {
        "id": aid,
        "adapter_json": (sub / "adapter.json").read_text("utf-8") if (sub / "adapter.json").is_file() else "",
        "run_py": (sub / "run.py").read_text("utf-8") if (sub / "run.py").is_file() else "",
        "notes_md": (sub / "NOTES.md").read_text("utf-8") if (sub / "NOTES.md").is_file() else "",
    }


def delete_adapter(aid: str) -> None:
    cid = _clean_id(aid)
    sub = adapters_dir() / cid
    if sub.is_dir():
        shutil.rmtree(sub)
    secrets.remove_service(cid)


def _runner_cmd(adir: Path, cap: str, args_json: str) -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run-cap-adapter", str(adir), cap, "--json-args", args_json]
    return [sys.executable, "-m", "server.caps.runner_entry", str(adir), cap, "--json-args", args_json]


async def run_adapter(aid: str, cap: str, payload: dict, *, timeout: float = 180) -> dict:
    """在带网络围栏和环境变量注入的子进程中运行自定义接入。"""
    meta = get_adapter(aid)
    if not meta:
        raise CapError(f"找不到接入：{aid}")
    if cap not in meta["caps"]:
        raise CapError(f"{meta['name']} 不支持「{cap}」能力")
    sec_vals = secrets.get_service(aid)
    missing = [k for k in meta["secrets"] if not sec_vals.get(k)]
    if missing:
        raise CapError(f"{meta['name']} 缺少密钥：{'、'.join(missing)}")

    env = dict(os.environ)
    for k, v in sec_vals.items():
        env[k] = v
    # 国内/外部 API 避免受开发机本地代理拖累（如用户没显式要走代理）
    for pk in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"):
        env.pop(pk, None)

    args_json = json.dumps(payload, ensure_ascii=False)
    cmd = _runner_cmd(Path(meta["dir"]), cap, args_json)
    proc = await asyncio.create_subprocess_exec(
        *cmd, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env
    )
    try:
        out, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError as e:
        proc.kill()
        raise CapError(f"{meta['name']} 执行超时（>{int(timeout)} 秒）") from e

    stdout = out.decode("utf-8", "replace").strip()
    stderr = err.decode("utf-8", "replace").strip()
    if proc.returncode != 0:
        msg = stderr.splitlines()[-1] if stderr else (stdout[:200] or f"退出码 {proc.returncode}")
        raise CapError(msg)

    lines = [ln for ln in stdout.splitlines() if ln.strip().startswith("{")]
    if not lines:
        return {"ok": True, "text": stdout}
    try:
        parsed = json.loads(lines[-1])
    except json.JSONDecodeError:
        return {"ok": True, "text": stdout}
    if parsed.get("ok") is False:
        raise CapError(str(parsed.get("error") or "执行失败"))
    update_meta(aid, {"tested": time.strftime("%Y-%m-%d %H:%M ok"), "last_cost": str(parsed.get("cost") or meta.get("last_cost") or "")})
    return parsed
