# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""队员的生图、生视频工具：按设置走 Switchboard 或指定的服务（server/media.py），出的文件存进 assets/ 记成产物。"""
from __future__ import annotations

from pathlib import Path

from .. import artifacts, db, events, media
from . import EXTERNAL, Ctx, Tool, ToolError, obj


def out_dir(ctx: Ctx) -> Path:
    """项目里放项目的 assets/；不在项目里放这件事的文件夹下的 assets/"""
    main = db.task(ctx.main_id) or {}
    if (main.get("project_path") or "").strip():
        return ctx.workspace / "assets"
    folder = (main.get("title") or "").replace("/", "-").strip()
    return ctx.workspace / folder / "assets" if folder else ctx.workspace / "assets"


def _abs(ctx: Ctx, p: str) -> str:
    if not p or p.startswith(("http://", "https://")):
        return p
    q = Path(p).expanduser()
    return str(q if q.is_absolute() else ctx.workspace / q)


def _done(ctx: Ctx, got: list[Path], how: str) -> str:
    for p in got:
        artifacts.record(ctx, p)
    rels = []
    for p in got:
        try:
            rels.append(str(p.relative_to(ctx.workspace)))
        except ValueError:
            rels.append(str(p))
    return f"已生成：{'、'.join(rels)}（{how}）"


async def generate_image(ctx: Ctx, prompt: str, size: str = "", ref_images: list[str] | None = None) -> str:
    try:
        got, how = await media.image(prompt, out_dir(ctx), size=size, refs=[_abs(ctx, x) for x in ref_images or []])
    except media.MediaError as e:
        raise ToolError(str(e)) from e
    return _done(ctx, got, how)


async def generate_video(ctx: Ctx, prompt: str, seconds: int = 5, first_frame: str = "") -> str:
    def wait(sec: int) -> None:
        db.update("tasks", ctx.task_id, note=f"正在生成视频，已等 {sec} 秒")
        events.task_changed(ctx.task_id)
    try:
        got, how = await media.video(prompt, out_dir(ctx), seconds=seconds, first_frame=_abs(ctx, first_frame),
                                     on_wait=wait)
    except media.MediaError as e:
        raise ToolError(str(e)) from e
    return _done(ctx, got, how)


IMAGE = Tool(
    "generate_image",
    "生成一张成品图（插画、封面、海报、配图、头像）并存进 assets/；不要自己写 SVG 或脚本画图冒充。"
    "有参考图就把路径放进 ref_images。按张计费，一件事里别反复重画。",
    obj({"prompt": {"type": "string", "description": "画什么，越具体越好：主体、风格、构图、色调；有参考图时写清保留什么、改什么"},
         "size": {"type": "string", "description": "如 1024x1024、1536x1024，不填用默认"},
         "ref_images": {"type": "array", "items": {"type": "string"}, "description": "参考图路径，相对工作文件夹"}},
        ["prompt"]),
    generate_image, EXTERNAL, lambda a: f"生成图片：{str(a.get('prompt') or '')[:40]}", "生图")
VIDEO = Tool(
    "generate_video",
    "生成一段短视频（默认 5 秒）存进 assets/；要几分钟，按秒计费。图生视频把首帧图片路径放进 first_frame。",
    obj({"prompt": {"type": "string", "description": "画面内容和怎么动"},
         "seconds": {"type": "integer", "description": "时长秒数，默认 5"},
         "first_frame": {"type": "string", "description": "首帧图片路径，相对工作文件夹"}}, ["prompt"]),
    generate_video, EXTERNAL, lambda a: f"生成视频：{str(a.get('prompt') or '')[:40]}", "生视频")


def tools_for(worker_id: str) -> list[Tool]:
    """哪些队员带：workers/_skills.json 的 _media 列表里的，外加主人自建的队员；设置里关了就不给"""
    from . import skills
    if not (media.enabled("image") or media.enabled("video")):
        return []
    who = set(skills.defaults("_media"))
    from ..workers import registry
    card = registry.get(worker_id)
    if worker_id not in who and not (card and card.source not in ("builtin",)):
        return []
    return ([IMAGE] if media.enabled("image") else []) + ([VIDEO] if media.enabled("video") else [])
