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
        if pid == "doubao" and model:
            return ("ark_video", pid, model)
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


# ---------- OpenAI 兼容 /images/generations（带参考图时优先 /images/edits，不通自动回退） ----------
async def _openai_image(pid: str, model: str, prompt: str, size: str, out_dir: Path,
                        refs: list[str] | None = None) -> list[Path]:
    data = settings.load()
    base, key = settings._creds(pid, data["providers"].get(pid, {}))
    if not (base and model):
        raise MediaError("生图服务没配好：要有地址和模型名")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    ref_files = [Path(x) for x in (refs or []) if x and Path(x).is_file()]
    async with httpx.AsyncClient(timeout=90, trust_env=False) as c:
        r = None
        # 火山方舟（豆包 Seedream）原生在 /images/generations 的 JSON 里接 image 字段（data URI 或列表）
        if pid == "doubao":
            body: dict = {"model": model, "prompt": prompt, "n": 1, "response_format": "b64_json"}
            if size:
                body["size"] = size
            if ref_files:
                imgs = [f"data:image/png;base64,{base64.b64encode(p.read_bytes()).decode('ascii')}" for p in ref_files[:3]]
                body["image"] = imgs if len(imgs) > 1 else imgs[0]
            r = await c.post(base.rstrip("/") + "/images/generations", json=body, headers=headers)
        elif ref_files:
            try:
                files_arg = [("image[]" if len(ref_files) > 1 else "image", (p.name, p.read_bytes(), "image/png")) for p in ref_files[:3]]
                form = {"model": model, "prompt": prompt, "n": "1"}
                if size:
                    form["size"] = size
                r_ed = await c.post(base.rstrip("/") + "/images/edits", data=form, files=files_arg, headers=headers, timeout=45)
                if r_ed.status_code < 400 and (r_ed.json() or {}).get("data"):
                    r = r_ed
            except Exception:  # noqa: BLE001 — 网关不支持 /images/edits 或超时时回退 /images/generations
                r = None
        if r is None:
            body = {"model": model, "prompt": prompt, "n": 1}
            if size:
                body["size"] = size
            if "gpt-image" not in model:  # gpt-image 系列不认 response_format，其它要 b64_json
                body["response_format"] = "b64_json"
            r = await c.post(base.rstrip("/") + "/images/generations", json=body, headers=headers)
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
        return await _openai_image(b[1], b[2], prompt, size, out_dir, refs=refs), f"用 {b[1]} 的 {b[2]} 生成"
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


async def _ark_video(pid: str, model: str, prompt: str, seconds: int, first_frame: str, out_dir: Path,
                     on_wait=None) -> tuple[list[Path], str]:
    """火山方舟原生生视频：POST /contents/generations/tasks → 轮询状态 → 下载 mp4。"""
    data = settings.load()
    base, key = settings._creds(pid, data["providers"].get(pid, {}))
    if not (base and key and model):
        raise MediaError("豆包生视频没配好：要有地址、密钥和模型名")
    content: list[dict] = [{"type": "text", "text": f"{prompt} --duration {int(seconds or 5)}"}]
    if first_frame and Path(first_frame).is_file():
        raw = base64.b64encode(Path(first_frame).read_bytes()).decode("ascii")
        mime = "image/jpeg" if first_frame.lower().endswith((".jpg", ".jpeg")) else "image/png"
        content.append({"type": "image_url", "image_url": {"url": f"data:{mime};base64,{raw}"}})
    headers = {"Authorization": f"Bearer {key}"}
    url = base.rstrip("/") + "/contents/generations/tasks"
    async with httpx.AsyncClient(timeout=120, trust_env=False) as c:
        r = await c.post(url, json={"model": model, "content": content}, headers=headers)
        if r.status_code >= 400:
            raise MediaError(f"豆包生视频失败：HTTP {r.status_code} {r.text[:180]}")
        task_id = str((r.json() or {}).get("id") or "")
        if not task_id:
            raise MediaError("豆包生视频没有返回任务号")
        t0 = time.monotonic()
        video_url = ""
        while time.monotonic() - t0 < 900:
            if on_wait:
                on_wait(int(time.monotonic() - t0))
            await asyncio.sleep(8)
            g = await c.get(f"{url}/{task_id}", headers=headers)
            if g.status_code >= 400:
                continue
            info = g.json() or {}
            st = str(info.get("status") or "").lower()
            if st in ("succeeded", "completed"):
                video_url = str(((info.get("content") or {}).get("video_url")) or info.get("video_url") or "")
                break
            if st in ("failed", "cancelled", "expired"):
                raise MediaError(f"豆包生视频失败：{info.get('error') or st}")
        if not video_url:
            raise MediaError("豆包生视频超时，请稍后在方舟控制台查看")
        raw_mp4 = (await c.get(video_url)).content
        out_dir.mkdir(parents=True, exist_ok=True)
        dest = out_dir / f"视频-{time.strftime('%m%d-%H%M%S')}.mp4"
        dest.write_bytes(raw_mp4)
        return [dest], f"用 豆包 {model} 生成"


async def video(prompt: str, out_dir: Path, *, seconds: int = 5, first_frame: str = "",
                on_wait=None) -> tuple[list[Path], str]:
    """视频要几分钟：Switchboard 90 秒内没做完会给任务号，这里每 10 秒问一次 get_job，最多等 15 分钟。"""
    b = backend("video")
    if not b:
        raise MediaError(f"生视频没开：{why_off('video')}")
    out_dir.mkdir(parents=True, exist_ok=True)
    if b[0] == "ark_video":
        return await _ark_video(b[1], b[2], prompt, seconds, first_frame, out_dir, on_wait=on_wait)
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
