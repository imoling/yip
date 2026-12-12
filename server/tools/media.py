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


def _gen_guard(ctx: Ctx, kind: str):
    """出片项目里生成有上限；返回项目根，用完记进素材账本。"""
    from . import video as t_video
    root = t_video.pipeline_root(ctx)
    if root and t_video.gen_left(root, kind) <= 0:
        what = "图" if kind == "image" else "视频"
        raise ToolError(f"这条片生成{what}已到上限；先用已有的，或者请主人在 .yip/pipeline.json 的 gen_cap 里调高")
    return root


def _gen_log(ctx: Ctx, root, got: list[Path], kind: str, prompt: str, how: str, refs: list[str]) -> None:
    if not root:
        return
    from . import video as t_video
    for p in got:
        try:
            rel = p.resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            continue
        t_video.log_asset(root, {"file": rel, "kind": kind, "ai": True, "prompt": prompt[:400], "how": how[:80],
                                 "refs": refs})


def _save_as(ctx: Ctx, got: list[Path], name: str) -> list[Path]:
    """把生成的第一个文件改名放到 assets/<name>（可以带一层子文件夹，如 角色/向导.png）；扩展名跟着原文件。"""
    name = (name or "").strip().strip("/")
    if not name or not got:
        return got
    base = out_dir(ctx).resolve()
    dest = (base / name).resolve()
    if base not in dest.parents:
        raise ToolError("save_as 只能是 assets/ 里的相对路径")
    dest = dest.with_suffix(got[0].suffix or dest.suffix)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        dest.unlink()
    got[0].replace(dest)
    return [dest] + got[1:]


async def generate_image(ctx: Ctx, prompt: str, size: str = "", ref_images: list[str] | None = None,
                         save_as: str = "") -> str:
    from .. import caps
    root = _gen_guard(ctx, "image")
    try:
        r = await caps.run("draw", prompt=prompt, out_dir=out_dir(ctx), size=size, refs=[_abs(ctx, x) for x in ref_images or []])
        got = [Path(p) for p in (r.get("paths") or ([r["path"]] if r.get("path") else []))]
        how = str(r.get("how") or "已生成")
    except (media.MediaError, caps.CapError) as e:
        raise ToolError(str(e)) from e
    got = _save_as(ctx, got, save_as)
    _gen_log(ctx, root, got, "image", prompt, how, list(ref_images or []))
    return _done(ctx, got, how)


async def generate_video(ctx: Ctx, prompt: str, seconds: int = 5, first_frame: str = "", save_as: str = "") -> str:
    from .. import caps
    root = _gen_guard(ctx, "video")

    def wait(sec: int) -> None:
        db.update("tasks", ctx.task_id, note=f"正在生成视频，已等 {sec} 秒")
        events.task_changed(ctx.task_id)
    try:
        r = await caps.run("film", prompt=prompt, out_dir=out_dir(ctx), seconds=seconds,
                           first_frame=_abs(ctx, first_frame), on_wait=wait)
        got = [Path(p) for p in (r.get("paths") or ([r["path"]] if r.get("path") else []))]
        how = str(r.get("how") or "已生成")
    except (media.MediaError, caps.CapError) as e:
        raise ToolError(str(e)) from e
    got = _save_as(ctx, got, save_as)
    _gen_log(ctx, root, got, "video", prompt, how, [first_frame] if first_frame else [])
    return _done(ctx, got, how)


async def transcribe_audio(ctx: Ctx, path: str, lang: str = "auto") -> str:
    from .. import caps
    try:
        r = await caps.run("hear", audio=_abs(ctx, path), lang=lang)
    except caps.CapError as e:
        raise ToolError(str(e)) from e
    segs = r.get("segments") or []
    lines = [f"[{s['start']:.1f}-{s['end']:.1f}] {s['text']}" for s in segs]
    return "\n".join(lines) if lines else (r.get("text") or "（未识别到人声）")


async def synthesize_speech(ctx: Ctx, text: str, filename: str = "配音.mp3", voice: str = "") -> str:
    from .. import caps
    raw = (filename or "配音.mp3").strip()
    if "/" in raw:  # 带文件夹的按项目里的路径存（出片流程的 audio/narration.mp3），不许跳出工作文件夹
        dest = (ctx.workspace / raw).resolve()
        if ctx.workspace.resolve() not in dest.parents:
            raise ToolError("只能存到工作文件夹里")
        dest.parent.mkdir(parents=True, exist_ok=True)
    else:
        dest = out_dir(ctx) / Path(raw).name
    try:
        r = await caps.run("speak", text=text, out=dest, voice=voice)
    except caps.CapError as e:
        raise ToolError(str(e)) from e
    return _done(ctx, [Path(r["path"])], f"时长 {r.get('duration', 0)} 秒 {r.get('cost', '')}".strip())


IMAGE = Tool(
    "generate_image",
    "生成一张成品图（插画、封面、海报、配图、头像）并存进 assets/；不要自己写 SVG 或脚本画图冒充。"
    "有参考图就把路径放进 ref_images。按张计费，一件事里别反复重画。",
    obj({"prompt": {"type": "string", "description": "画什么，越具体越好：主体、风格、构图、色调；有参考图时写清保留什么、改什么"},
         "size": {"type": "string", "description": "如 1024x1024、1536x1024，不填用默认"},
         "ref_images": {"type": "array", "items": {"type": "string"}, "description": "参考图路径，相对工作文件夹"},
         "save_as": {"type": "string", "description": "存成 assets/ 下的什么名字，可带一层文件夹，如 角色/向导.png；不填自动起名"}},
        ["prompt"]),
    generate_image, EXTERNAL, lambda a: f"生成图片：{str(a.get('prompt') or '')[:40]}", "生图")
VIDEO = Tool(
    "generate_video",
    "生成一段短视频（默认 5 秒）存进 assets/；要几分钟，按秒计费。图生视频把首帧图片路径放进 first_frame。",
    obj({"prompt": {"type": "string", "description": "画面内容和怎么动"},
         "seconds": {"type": "integer", "description": "时长秒数，默认 5"},
         "first_frame": {"type": "string", "description": "首帧图片路径，相对工作文件夹"},
         "save_as": {"type": "string", "description": "存成 assets/ 下的什么名字，如 s09_海面.mp4；不填自动起名"}}, ["prompt"]),
    generate_video, EXTERNAL, lambda a: f"生成视频：{str(a.get('prompt') or '')[:40]}", "生视频")


TRANSCRIBE = Tool(
    "transcribe_audio",
    "把音频或视频文件转成带时间轴的文字（优先本机离线 SenseVoice）。",
    obj({"path": {"type": "string", "description": "音视频文件路径"},
         "lang": {"type": "string", "description": "语种：auto / zh / en / yue / ja / ko，默认 auto"}}, ["path"]),
    transcribe_audio, EXTERNAL, lambda a: f"转写音频：{str(a.get('path') or '')[:40]}", "听写")
SPEAK = Tool(
    "synthesize_speech",
    "把文字合成成配音音频文件（mp3）存进 assets/，用于配音、念稿、课件旁白。",
    obj({"text": {"type": "string", "description": "要朗读的文字"},
         "filename": {"type": "string", "description": "输出文件名，默认 配音.mp3 存进 assets/；带文件夹的（audio/narration.mp3）按项目里的路径存"},
         "voice": {"type": "string", "description": "可选音色名"}}, ["text"]),
    synthesize_speech, EXTERNAL, lambda a: f"合成语音：{str(a.get('text') or '')[:30]}", "配音")


def tools_for(worker_id: str) -> list[Tool]:
    """哪些队员带：workers/_skills.json 的 _media 列表里的，外加主人自建的队员；设置里关了就不给"""
    from . import skills
    from .. import caps
    st = {r["slot"]: r["state"] for r in caps.status()["rows"]}
    can_img = media.enabled("image") or st.get("draw") == "ok"
    can_vid = media.enabled("video") or st.get("film") == "ok"
    can_hear = st.get("hear") == "ok"
    can_speak = st.get("speak") == "ok"
    if not (can_img or can_vid or can_hear or can_speak):
        return []
    who = set(skills.defaults("_media"))
    from ..workers import registry
    card = registry.get(worker_id)
    out: list[Tool] = []
    if can_hear:
        out.append(TRANSCRIBE)
    if worker_id in who or (card and card.source not in ("builtin",)):
        if can_img:
            out.append(IMAGE)
        if can_vid:
            out.append(VIDEO)
        if can_speak:
            out.append(SPEAK)
    return out
