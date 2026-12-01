# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""生图、生视频：设置里的 image_model / video_model 决定走哪。

- "auto"（默认）：本机装了 Switchboard 就用它（stdio MCP：generate_image / generate_video / get_job），没装当作关
- "switchboard" 或 "switchboard:<型号>"：指定走 Switchboard，可点名型号
- "<服务>:<模型>"：生图走这家的 OpenAI 兼容 /images/generations（OpenAI、豆包方舟、OpenRouter…）；生视频第一版只支持 Switchboard
- ""：关

出的文件由调用方记成产物；这里只管生成、落盘、回路径。
"""
from __future__ import annotations

import asyncio
import base64
import re
import time
from pathlib import Path

import httpx

from . import settings

SB_BIN = Path("/Applications/Switchboard.app/Contents/MacOS/imls")
SB_CONN = "_yip_media"  # 和主人在「连接器」里接的分开，不占名字
KINDS = ("image", "video")
MEDIA_EXT = r"(?:png|jpe?g|webp|gif|mp4|mov|webm)"


class MediaError(Exception):
    pass


def sb_available() -> bool:
    return SB_BIN.exists()


def choice(kind: str) -> str:
    v = settings.load().get(f"{kind}_model")
    return "auto" if v is None else str(v)


def backend(kind: str) -> tuple[str, str, str] | None:
    """（后端，服务，模型）；后端是 switchboard / openai，关了或用不了返回 None"""
    v = choice(kind).strip()
    if not v:
        return None
    if v == "auto":
        return ("switchboard", "switchboard", "") if sb_available() else None
    pid, _, model = v.partition(":")
    if pid == "switchboard":
        return ("switchboard", pid, model) if sb_available() else None
    if kind == "video":
        return None
    return ("openai", pid, model)


def why_off(kind: str) -> str:
    """设置页那一行副文案用：现在为什么用不了，能用返回空串"""
    v = choice(kind).strip()
    if not v:
        return "已关"
    if backend(kind):
        return ""
    if v == "auto" or v.startswith("switchboard"):
        return "本机没装 Switchboard"
    return "生视频暂时只能用 Switchboard"


def enabled(kind: str) -> bool:
    return backend(kind) is not None


# ---------- Switchboard ----------
async def _sb(tool: str, args: dict, timeout: float) -> str:
    from .tools import mcp
    c = await mcp.connect(SB_CONN, {"command": str(SB_BIN), "args": ["mcp"]})
    if c.session is None:
        raise MediaError(f"Switchboard 没连上：{mcp.human(c.error)}")
    try:
        res = await asyncio.wait_for(c.session.call_tool(tool, args), timeout)
    except asyncio.TimeoutError as e:
        raise MediaError("Switchboard 太久没回") from e
    text = mcp._text(res)
    if getattr(res, "isError", False):
        raise MediaError(text[:300] or "Switchboard 报错")
    return text


def paths_in(text: str, out_dir: Path) -> list[Path]:
    """从回话里捞出生成的文件路径；捞不到就看保存目录里刚出现的文件"""
    found = []
    for m in re.finditer(rf"(/[^\s`'\"，。；）)]+?\.{MEDIA_EXT})", text, re.I):
        p = Path(m.group(1))
        if p.exists() and p not in found:
            found.append(p)
    return found


def _fresh(out_dir: Path, since: float) -> list[Path]:
    if not out_dir.is_dir():
        return []
    return sorted((p for p in out_dir.iterdir() if p.is_file() and p.stat().st_mtime >= since
                   and re.search(rf"\.{MEDIA_EXT}$", p.name, re.I)), key=lambda p: p.stat().st_mtime)


def _cost(text: str) -> str:
    m = re.search(r"(费用|花费|cost)[^\n]{0,40}", text, re.I)
    return m.group(0).strip() if m else ""


# ---------- OpenAI 兼容 /images/generations ----------
async def _openai_image(pid: str, model: str, prompt: str, size: str, out_dir: Path) -> list[Path]:
    data = settings.load()
    base, key = settings._creds(pid, data["providers"].get(pid, {}))
    if not (base and model):
        raise MediaError("生图服务没配好：要有地址和模型名")
    body: dict = {"model": model, "prompt": prompt, "n": 1}
    if size:
        body["size"] = size
    if "gpt-image" not in model:  # gpt-image 系列不认 response_format，其它要 b64_json
        body["response_format"] = "b64_json"
    async with httpx.AsyncClient(timeout=180, trust_env=False) as c:
        r = await c.post(base.rstrip("/") + "/images/generations", json=body,
                         headers={"Authorization": f"Bearer {key}"} if key else {})
        if r.status_code >= 400:
            raise MediaError(f"生图失败：HTTP {r.status_code} {r.text[:160]}")
        items = (r.json() or {}).get("data") or []
        out_dir.mkdir(parents=True, exist_ok=True)
        got = []
        for i, it in enumerate(items):
            if it.get("b64_json"):
                raw = base64.b64decode(it["b64_json"])
            elif it.get("url"):
                raw = (await c.get(it["url"])).content
            else:
                continue
            p = out_dir / f"图片-{time.strftime('%m%d-%H%M%S')}-{i + 1}.png"
            p.write_bytes(raw)
            got.append(p)
    if not got:
        raise MediaError("生图服务没有返回图片")
    return got


# ---------- 对外 ----------
async def image(prompt: str, out_dir: Path, *, size: str = "", refs: list[str] | None = None) -> tuple[list[Path], str]:
    """返回（生成的文件，一句说明：用的什么、花了多少）"""
    b = backend("image")
    if not b:
        raise MediaError(f"生图没开：{why_off('image')}")
    out_dir.mkdir(parents=True, exist_ok=True)
    since = time.time() - 1
    if b[0] == "openai":
        return await _openai_image(b[1], b[2], prompt, size, out_dir), f"用 {b[1]} 的 {b[2]} 生成"
    args: dict = {"prompt": prompt, "out_dir": str(out_dir)}
    if size:
        args["size"] = size
    if refs:
        args["image_paths"] = refs
    if b[2]:
        args["model"] = b[2]
    text = await _sb("generate_image", args, 300)
    got = paths_in(text, out_dir) or _fresh(out_dir, since)
    if not got:
        raise MediaError(text[:200] or "Switchboard 没有返回图片")
    return got, "用 Switchboard 生成" + (f"，{_cost(text)}" if _cost(text) else "")


async def video(prompt: str, out_dir: Path, *, seconds: int = 5, first_frame: str = "",
                on_wait=None) -> tuple[list[Path], str]:
    """视频要几分钟：Switchboard 90 秒内没做完会给任务号，这里每 10 秒问一次 get_job，最多等 15 分钟。"""
    b = backend("video")
    if not b:
        raise MediaError(f"生视频没开：{why_off('video')}")
    out_dir.mkdir(parents=True, exist_ok=True)
    since = time.time() - 1
    args: dict = {"prompt": prompt, "seconds": int(seconds or 5), "out_dir": str(out_dir)}
    if first_frame:
        args["image_path"] = first_frame
    if b[2]:
        args["model"] = b[2]
    text = await _sb("generate_video", args, 150)
    got = paths_in(text, out_dir)
    job = re.search(r"(?:任务号|job[_ ]?id)[^A-Za-z0-9_-]*([A-Za-z0-9_-]{6,})", text, re.I)
    t0 = time.monotonic()
    while not got and job and time.monotonic() - t0 < 900:
        if on_wait:
            on_wait(int(time.monotonic() - t0))
        await asyncio.sleep(10)
        text = await _sb("get_job", {"job_id": job.group(1)}, 60)
        if re.search(r"失败|failed|error", text, re.I) and not paths_in(text, out_dir):
            raise MediaError(text[:200])
        got = paths_in(text, out_dir)
    got = got or _fresh(out_dir, since)
    if not got:
        raise MediaError("视频还没做好" if job else (text[:200] or "Switchboard 没有返回视频"))
    return got, "用 Switchboard 生成" + (f"，{_cost(text)}" if _cost(text) else "")
