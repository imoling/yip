# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""出片流程的工具：render_video 出小样 / 成片，review_kit 给审片员把一版小样量一遍（抽帧看图、转写、响度、静止画面），
find_media / save_media 找真实素材（Wikimedia Commons，带许可）并记下出处。
只给挂着出片流程的项目里的活（谁负责都一样，主人换了人也能用）。

素材账本 .yip/assets.json：每个进了 assets/ 的文件一条，真实素材记来源和许可，生成的记 ai 和提示词；
生成的上限按这本账数（pipeline.GEN_CAP）。"""
from __future__ import annotations

import asyncio
import html
import json
import re
from pathlib import Path

from .. import artifacts, db, events
from . import READ, WRITE, Ctx, Tool, ToolError, clip, obj


def _root(ctx: Ctx) -> Path:
    main = db.task(ctx.main_id) or {}
    pp = (main.get("project_path") or "").strip()
    if not pp:
        raise ToolError("这件事不在项目里")
    return Path(pp)


async def render_video(ctx: Ctx, tier: str = "draft") -> str:
    from .. import render
    root = _root(ctx)
    last = [0.0]

    def prog(p: dict) -> None:
        import time
        if time.time() - last[0] > 2 and p.get("total"):
            last[0] = time.time()
            db.update("tasks", ctx.task_id, note=f"正在渲染 {p['done']}/{p['total']} 帧")
            events.task_changed(ctx.task_id)
    try:
        out = await render.render(root, tier="final" if tier == "final" else "draft", on_progress=prog)
    except render.RenderError as e:
        raise ToolError(str(e)) from e
    artifacts.record(ctx, out)
    return f"已出：{out.relative_to(root).as_posix()}"


async def _ff(*args: str) -> str:
    from ..render import _ffmpeg
    p = await asyncio.create_subprocess_exec(_ffmpeg(), "-hide_banner", *args, stdout=asyncio.subprocess.DEVNULL,
                                             stderr=asyncio.subprocess.PIPE)
    _, err = await p.communicate()
    return err.decode(errors="ignore")


async def _duration(path: Path) -> float:
    err = await _ff("-i", str(path))
    m = re.search(r"Duration:\s*(\d+):(\d+):([\d.]+)", err)
    return int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0


def _mmss(t: float) -> str:
    return f"{int(t // 60):02d}:{int(t % 60):02d}"


async def review_kit(ctx: Ctx, path: str) -> str:
    """一版小样的体检单：每秒一帧拼成九宫格让看图模型逐格说、旁白转写、响度、超过 3 秒不动的画面。"""
    from .. import caps, uploads
    root = _root(ctx)
    v = (root / path).resolve()
    if not v.is_file() or root.resolve() not in v.parents:
        raise ToolError(f"找不到小样：{path}")
    dur = await _duration(v)
    tmp = root / ".yip" / "tmp" / "review"
    tmp.mkdir(parents=True, exist_ok=True)
    for old in tmp.glob("sheet_*.jpg"):
        old.unlink()
    await _ff("-y", "-loglevel", "error", "-i", str(v), "-vf", "fps=1,scale=360:-2,tile=3x3", "-q:v", "4",
              str(tmp / "sheet_%02d.jpg"))
    sheets = sorted(tmp.glob("sheet_*.jpg"))
    lines = [f"# 小样体检：{path}", f"时长 {dur:.1f} 秒", ""]
    lines.append("## 画面（每秒一帧，九格一张，从左到右、从上到下）")
    for i, sh in enumerate(sheets):
        start = i * 9
        q = (f"这是一条短视频每秒一帧拼成的九宫格，第一格是第 {start} 秒，往后每格加 1 秒。逐格说："
             "画面上有什么、屏幕上的字照录并说清字大不大、手机上能不能看清；哪几格跟前一格几乎一样；有没有空白、错位、穿帮。")
        try:
            desc = await uploads.describe([{"path": str(sh), "mime": "image/jpeg"}], q)
        except Exception:  # noqa: BLE001
            desc = ""
        lines.append(f"### {_mmss(start)}–{_mmss(min(dur, start + 9))}")
        lines.append(desc.strip() or "（看图模型没看成，这一段只按下面的机器结果判）")
    lines.append("\n## 超过 3 秒画面不变")
    err = await _ff("-i", str(v), "-vf", "freezedetect=n=0.003:d=3", "-map", "0:v", "-f", "null", "-")
    starts = [float(x) for x in re.findall(r"freeze_start:\s*([\d.]+)", err)]
    durs = [float(x) for x in re.findall(r"freeze_duration:\s*([\d.]+)", err)]
    lines += [f"- {_mmss(s)} 起 {d:.1f} 秒" for s, d in zip(starts, durs)] or ["- 没有"]
    if len(starts) > len(durs):
        lines.append(f"- {_mmss(starts[-1])} 起一直到结尾")
    lines.append("\n## 响度")
    err = await _ff("-i", str(v), "-map", "0:a?", "-af", "ebur128", "-f", "null", "-")
    i_m = re.findall(r"I:\s*(-?[\d.]+)\s*LUFS", err)
    p_m = re.findall(r"Peak:\s*(-?[\d.]+)\s*dBFS", err)
    if i_m:
        lines.append(f"- 整体响度 {i_m[-1]} LUFS（抖音一般在 -14 左右，低于 -20 偏小）" + (f"；峰值 {p_m[-1]} dBFS" if p_m else ""))
    else:
        lines.append("- 没有声音")
    lines.append("\n## 旁白转写（检查多音字、念错、语速）")
    try:
        r = await caps.run("hear", audio=str(v), lang="zh")
        segs = r.get("segments") or []
        lines += [f"[{_mmss(s['start'])}] {s['text']}" for s in segs] or [r.get("text") or "（没识别到人声）"]
        if segs and dur:
            chars = sum(len(re.sub(r"\W", "", s["text"])) for s in segs)
            lines.append(f"\n语速约 {chars / dur * 60:.0f} 字/分钟（口播舒服的区间 220–280）")
    except Exception as e:  # noqa: BLE001
        lines.append(f"（转写没做成：{e}）")
    return clip("\n".join(lines), 12000)


# ---------- 看录屏：演示片挑段落用 ----------
async def _changes(v: Path, fps: float = 4) -> list[tuple[float, float, tuple[float, float, float, float]]]:
    """录屏每 1/fps 秒比一下前后两帧：返回（时间，变化占画面多少，变化区域的 x y w h 比例）。只用 PIL，不加依赖。"""
    try:
        from PIL import Image, ImageChops
    except ImportError:
        return []
    import io
    from ..render import _ffmpeg
    p = await asyncio.create_subprocess_exec(_ffmpeg(), "-loglevel", "error", "-i", str(v), "-vf", f"fps={fps},scale=320:-2,format=gray",
                                             "-f", "image2pipe", "-c:v", "png", "-", stdout=asyncio.subprocess.PIPE)
    data, _ = await p.communicate()
    sig = b"\x89PNG\r\n\x1a\n"
    frames = []
    for part in data.split(sig)[1:1801]:
        try:
            frames.append(Image.open(io.BytesIO(sig + part)).convert("L"))
        except Exception:  # noqa: BLE001
            continue
    out = []
    for i in range(1, len(frames)):
        a, b = frames[i - 1], frames[i]
        if a.size != b.size:
            continue
        m = ImageChops.difference(a, b).point(lambda x: 255 if x > 18 else 0)
        box = m.getbbox()
        if not box:
            continue
        hist = m.histogram()
        W, H = m.size
        frac = hist[255] / float(W * H)
        if frac < 0.002:
            continue
        x0, y0, x1, y1 = box
        out.append((i / fps, frac, (round(x0 / W, 3), round(y0 / H, 3), round((x1 - x0) / W, 3), round((y1 - y0) / H, 3))))
    return out


async def scan_recording(ctx: Ctx, path: str) -> str:
    """一段录屏的体检单：时长、静音和停顿、画面不动的段落、画面在哪变了（多半是点了什么、页面跳了）、旁白转写。
    剪演示片时先调它，再决定留哪几段、哪里推近。"""
    from .. import caps
    root = pipeline_root(ctx) or ctx.workspace
    v = (root / path).resolve()
    if not v.is_file() or root.resolve() not in v.parents:
        raise ToolError(f"找不到录屏：{path}")
    dur = await _duration(v)
    lines = [f"# 录屏体检：{path}", f"时长 {dur:.1f} 秒", ""]
    err = await _ff("-i", str(v), "-vf", "freezedetect=n=0.002:d=1.5", "-map", "0:v", "-f", "null", "-")
    st = [float(x) for x in re.findall(r"freeze_start:\s*([\d.]+)", err)]
    ds = [float(x) for x in re.findall(r"freeze_duration:\s*([\d.]+)", err)]
    lines.append("## 画面不动（1.5 秒以上，演示片里多半能剪短）")
    lines += [f"- {_mmss(a)} 起 {d:.1f} 秒" for a, d in zip(st, ds)] or ["- 没有"]
    if len(st) > len(ds):
        lines.append(f"- {_mmss(st[-1])} 起一直到结尾")
    err = await _ff("-i", str(v), "-map", "0:a?", "-af", "silencedetect=n=-38dB:d=1.2", "-f", "null", "-")
    ss = [float(x) for x in re.findall(r"silence_start:\s*([\d.]+)", err)]
    se = [float(x) for x in re.findall(r"silence_end:\s*([\d.]+)", err)]
    lines.append("\n## 没声音（1.2 秒以上）")
    if "Stream #0:1" not in err and "Audio" not in err:
        lines.append("- 这段录屏没有音轨")
    else:
        lines += [f"- {_mmss(a)}–{_mmss(b)}（{b - a:.1f} 秒）" for a, b in zip(ss, se)] or ["- 没有"]
    ch = await _changes(v)
    lines.append("\n## 画面在哪变了（按时间；区域是画面宽高的比例 x y w h，小块变化多半是点了按钮或在打字）")
    if not ch:
        lines.append("- （没量成，或者画面一直没变）")
    else:
        merged, last = [], -9.0
        for t, frac, box in ch:
            if t - last < 0.6 and merged:
                continue
            last = t
            kind = "整页变了（跳页或滚动）" if frac > 0.35 else ("一块区域变了" if frac > 0.03 else "小地方变了（点击、输入、悬停）")
            merged.append(f"- {_mmss(t)}（{t:.1f} 秒）{kind}：x {box[0]} y {box[1]} w {box[2]} h {box[3]}")
        lines += merged[:80]
    lines.append("\n## 旁白转写")
    try:
        r = await caps.run("hear", audio=str(v), lang="zh")
        segs = r.get("segments") or []
        lines += [f"[{s['start']:.1f}-{s['end']:.1f}] {s['text']}" for s in segs] or [r.get("text") or "（没识别到人声）"]
    except Exception as e:  # noqa: BLE001
        lines.append(f"（转写没做成：{e}）")
    return clip("\n".join(lines), 12000)


# ---------- 素材账本 ----------
OK_LICENSE = re.compile(r"(public domain|^pd|cc0|cc[- ]by(?![- ]?nc)(?:[- ]sa)?)", re.I)


def ledger(root: Path) -> list[dict]:
    try:
        d = json.loads((root / ".yip" / "assets.json").read_text("utf-8"))
        return d if isinstance(d, list) else []
    except (OSError, json.JSONDecodeError):
        return []


def log_asset(root: Path, entry: dict) -> None:
    rows = [r for r in ledger(root) if r.get("file") != entry.get("file")] + [entry]
    p = root / ".yip" / "assets.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(rows, ensure_ascii=False, indent=1), "utf-8")
    write_sources(root)


LEDGER_A, LEDGER_B = "<!-- yip:素材表 按 .yip/assets.json 自动写，别手改 -->", "<!-- /yip:素材表 -->"


def _cell(x) -> str:
    return str(x or "").replace("|", "／").replace("\n", " ")


def write_sources(root: Path) -> Path:
    """素材来源.md 里的那张表由账本生成：存一张图就记一行，队员轮数用完也不会漏记出处。表外的说明原样保留。"""
    rows = [r for r in ledger(root) if (root / str(r.get("file") or "")).is_file()]
    lines = [LEDGER_A, "| 文件 | 镜头 | 类型 | 出处 / 模型 | 许可 | 作者 |", "|---|---|---|---|---|---|"]
    for r in rows:
        if r.get("ai"):
            kind, lic = ("生成视频" if r.get("kind") == "video" else "生成图"), "AI 生成"
            src = _cell(r.get("how")) + (f"；提示词：{_cell(r.get('prompt'))[:60]}" if r.get("prompt") else "")
        else:
            kind, src = "真实", _cell(r.get("source"))
            lic = _cell(r.get("license")) + ("" if r.get("license_ok") else "（待确认）")
        lines.append(f"| `{_cell(r.get('file'))}` | {_cell(r.get('shot'))} | {kind} | {src} | {lic} | {_cell(r.get('author'))} |")
    ai_img = sum(1 for r in rows if r.get("ai") and r.get("kind") != "video")
    ai_vid = sum(1 for r in rows if r.get("ai") and r.get("kind") == "video")
    lines += ["", f"真实素材 {len(rows) - ai_img - ai_vid} 个，生成图 {ai_img} 张，生成视频 {ai_vid} 段", LEDGER_B]
    table = "\n".join(lines)
    f = root / "素材来源.md"
    old = f.read_text("utf-8") if f.is_file() else ""
    if LEDGER_A in old and LEDGER_B in old:
        a, b = old.index(LEDGER_A), old.index(LEDGER_B) + len(LEDGER_B)
        text = old[:a] + table + old[b:]
    else:
        rest = old.strip().removeprefix("# 素材来源").strip()
        text = "# 素材来源\n\n" + table + "\n" + (f"\n{rest}\n" if rest else "")
    f.write_text(text, "utf-8")
    return f


def pipeline_root(ctx: Ctx) -> Path | None:
    main = db.task(ctx.main_id) or {}
    pp = (main.get("project_path") or "").strip()
    return Path(pp) if pp and (Path(pp) / ".yip" / "pipeline.json").is_file() else None


def gen_left(root: Path, kind: str) -> int:
    from .. import pipeline
    cap = {**pipeline.GEN_CAP, **(pipeline.load(root).get("gen_cap") or {})}
    used = sum(1 for r in ledger(root) if r.get("ai") and r.get("kind") == kind)
    return int(cap.get(kind, 0)) - used


# ---------- 找真实素材 ----------
COMMONS = "https://commons.wikimedia.org/w/api.php"
UA = {"User-Agent": "Yip/1.0 (desktop app; media search)"}
_FOUND: dict[str, list[dict]] = {}  # task_id -> 上一次搜到的，save_media 按编号取


def _plain(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", "", s or ""))).strip()


async def find_media(ctx: Ctx, query: str, limit: int = 8) -> str:
    import httpx
    params = {"action": "query", "format": "json", "generator": "search", "gsrnamespace": "6", "gsrsearch": query,
              "gsrlimit": str(max(1, min(int(limit or 8), 15))), "prop": "imageinfo",
              "iiprop": "url|size|extmetadata|mime", "iiurlwidth": "1600"}
    try:
        async with httpx.AsyncClient(timeout=25, headers=UA, follow_redirects=True) as c:
            r = await c.get(COMMONS, params=params)
            r.raise_for_status()
            pages = (r.json().get("query") or {}).get("pages") or {}
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"Wikimedia Commons 没连上：{str(e)[:120]}；可以换个说法再搜，或者用 web_search 找官方机构的图") from e
    found = []
    for pg in sorted(pages.values(), key=lambda x: x.get("index", 0)):
        info = (pg.get("imageinfo") or [{}])[0]
        mime = str(info.get("mime") or "")
        if not mime.startswith(("image/", "video/")):
            continue
        meta = info.get("extmetadata") or {}
        lic = _plain((meta.get("LicenseShortName") or {}).get("value", ""))
        found.append({"title": str(pg.get("title") or "").removeprefix("File:"),
                      "url": info.get("thumburl") or info.get("url"), "page": info.get("descriptionurl") or "",
                      "w": info.get("width"), "h": info.get("height"), "license": lic,
                      "author": _plain((meta.get("Artist") or {}).get("value", ""))[:80],
                      "desc": _plain((meta.get("ImageDescription") or {}).get("value", ""))[:120],
                      "ok": bool(OK_LICENSE.search(lic))})
    _FOUND[ctx.task_id] = found
    if not found:
        return f"Commons 上没搜到「{query}」；换英文或更具体的地名、人名再搜"
    lines = [f"搜到 {len(found)} 张（「可用」= 公有领域或 CC BY / BY-SA，署名后能商用；其他不要用）："]
    for i, f in enumerate(found, 1):
        lines.append(f"{i}. {f['title']}｜{f['w']}×{f['h']}｜{f['license'] or '许可不明'}{'（可用）' if f['ok'] else '（不可用）'}"
                     f"｜作者 {f['author'] or '不明'}｜{f['desc']}")
    lines.append("用 save_media 按编号存下来")
    return "\n".join(lines)


async def save_media(ctx: Ctx, pick: str, filename: str, shot: str = "", source: str = "", license: str = "",
                     author: str = "") -> str:
    """pick：find_media 的编号，或者一个图片直链（官方机构、新闻发布页的图，这时 source / license 要自己填）。"""
    import httpx
    root = pipeline_root(ctx) or ctx.workspace
    found = _FOUND.get(ctx.task_id) or []
    if pick.strip().isdigit():
        i = int(pick) - 1
        if not 0 <= i < len(found):
            raise ToolError("编号不对，先用 find_media 搜")
        f = found[i]
        if not f["ok"]:
            raise ToolError(f"这张的许可是「{f['license'] or '不明'}」，不能商用，换一张")
        url, source, license, author = f["url"], f["page"], f["license"], f["author"]
    else:
        url = pick.strip()
        if not url.startswith(("http://", "https://")):
            raise ToolError("pick 要么是编号，要么是图片链接")
        if not source:
            raise ToolError("直链要写清 source（出处页面）")
    name = Path(filename).name
    if not name or Path(name).suffix.lower() not in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".mp4", ".webm", ".mov"):
        raise ToolError("filename 要带图片或视频的扩展名，比如 合肥天鹅湖.jpg")
    out = root / "assets" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        async with httpx.AsyncClient(timeout=60, headers=UA, follow_redirects=True) as c:
            r = await c.get(url)
            r.raise_for_status()
            if len(r.content) > 30 * 1024 * 1024:
                raise ToolError("文件超过 30 MB")
            out.write_bytes(r.content)
    except ToolError:
        raise
    except Exception as e:  # noqa: BLE001
        raise ToolError(f"下载失败：{str(e)[:120]}") from e
    ok = bool(OK_LICENSE.search(license or ""))
    log_asset(root, {"file": f"assets/{name}", "kind": "video" if out.suffix.lower() in (".mp4", ".webm", ".mov") else "image",
                     "ai": False, "shot": shot, "source": source, "license": license or "待确认", "author": author,
                     "license_ok": ok})
    artifacts.record(ctx, out)
    tail = "" if ok else "；许可没写清，在素材来源.md 里标「待确认」，让主人定"
    return f"已存：assets/{name}（{license or '许可待确认'}，作者 {author or '不明'}）{tail}；记得写进 素材来源.md"


RENDER = Tool(
    "render_video",
    "把 scenes/ 的镜头页面按 storyboard.json 渲染成视频，混上 audio/narration 和音效，叠 subtitles.srt 字幕。"
    "tier=draft 出 720P 小样到 drafts/v{n}_720p.mp4，tier=final 出 1080P 成片到 final/；没改过的镜头用缓存。",
    obj({"tier": {"type": "string", "enum": ["draft", "final"], "description": "draft 小样 / final 成片，默认 draft"}}, []),
    render_video, WRITE, lambda a: "出成片" if a.get("tier") == "final" else "出小样", "渲染")
KIT = Tool(
    "review_kit",
    "审片前先调：给一版小样做体检，返回每秒抽帧的画面描述、超过 3 秒不变的画面、响度、旁白转写和语速。",
    obj({"path": {"type": "string", "description": "小样路径，如 drafts/v1_720p.mp4"}}, ["path"]),
    review_kit, READ, lambda a: f"给 {a.get('path', '')} 做体检", "审片")


FIND = Tool(
    "find_media",
    "在 Wikimedia Commons 搜真实素材（地标、历史照片、公众人物、实景），每张带许可；英文关键词搜得更全。"
    "国界地图不在这里找：用自然资源部标准地图，主人提供。",
    obj({"query": {"type": "string", "description": "搜什么，如 Hefei skyline night、El Nino sea surface temperature"},
         "limit": {"type": "integer", "description": "最多几张，默认 8"}}, ["query"]),
    find_media, READ, lambda a: f"找素材「{a.get('query', '')}」", "找素材")
SAVE = Tool(
    "save_media",
    "把 find_media 搜到的某一张（按编号）或一个图片直链存进 assets/，记下出处、许可、作者和用在哪一镜。"
    "只存许可允许商用的；直链要写 source。",
    obj({"pick": {"type": "string", "description": "find_media 的编号，或图片直链"},
         "filename": {"type": "string", "description": "存成什么名字，如 s03_合肥天鹅湖.jpg"},
         "shot": {"type": "string", "description": "用在哪一镜，如 s03"},
         "source": {"type": "string", "description": "直链时必填：出处页面"},
         "license": {"type": "string", "description": "直链时填：许可"},
         "author": {"type": "string", "description": "直链时填：作者或机构"}}, ["pick", "filename"]),
    save_media, WRITE, lambda a: f"存素材 {a.get('filename', '')}", "找素材")


async def trim_recording(ctx: Ctx, path: str, keep: list, filename: str, shot: str = "", speed: float = 1.0) -> str:
    """按要留的几段（[[开始秒，结束秒]，…]）把录屏剪成一段，存进 assets/；speed>1 整段加速（去掉等待感，最多 4 倍）。
    声音一起剪；不改原录屏。镜头页面里用 <video src="../assets/…"> 引用它。"""
    from ..render import _ffmpeg
    root = pipeline_root(ctx) or ctx.workspace
    v = (root / path).resolve()
    if not v.is_file() or root.resolve() not in v.parents:
        raise ToolError(f"找不到录屏：{path}")
    segs = []
    for k in keep or []:
        try:
            a, b = float(k[0]), float(k[1])
        except (TypeError, ValueError, IndexError):
            raise ToolError("keep 要写成 [[开始秒，结束秒]，…]") from None
        if b - a >= 0.2:
            segs.append((max(0.0, a), b))
    if not segs:
        raise ToolError("keep 里没有能用的段落")
    sp = max(1.0, min(float(speed or 1), 4.0))
    name = Path(filename).stem + ".mp4"
    out = root / "assets" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    has_a = "Audio" in await _ff("-i", str(v))
    parts, cat = [], ""
    for i, (a, b) in enumerate(segs):
        parts.append(f"[0:v]trim={a}:{b},setpts=PTS-STARTPTS[v{i}]")
        if has_a:
            parts.append(f"[0:a]atrim={a}:{b},asetpts=PTS-STARTPTS[a{i}]")
        cat += f"[v{i}]" + (f"[a{i}]" if has_a else "")
    parts.append(f"{cat}concat=n={len(segs)}:v=1:a={1 if has_a else 0}[cv]" + ("[ca]" if has_a else ""))
    vf = f"[cv]setpts=PTS/{sp},pad=ceil(iw/2)*2:ceil(ih/2)*2[ov]"
    parts.append(vf)
    maps = ["-map", "[ov]"]
    if has_a:
        tempo = ",".join(["atempo=2.0"] * int(sp >= 2) + ([f"atempo={sp / 2 if sp >= 2 else sp:.3f}"] if sp != 2 else []))
        parts.append(f"[ca]{tempo or 'anull'}[oa]")
        maps += ["-map", "[oa]"]
    err = await _ff("-y", "-loglevel", "error", "-i", str(v), "-filter_complex", ";".join(parts), *maps,
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
                    *(["-c:a", "aac", "-b:a", "160k"] if has_a else []), "-movflags", "+faststart", str(out))
    if not out.is_file():
        raise ToolError("剪录屏失败：" + err.strip()[-200:])
    try:
        rel_src = v.relative_to(root.resolve()).as_posix()
    except ValueError:
        rel_src = path
    log_asset(root, {"file": f"assets/{name}", "kind": "video", "ai": False, "shot": shot,
                     "source": f"主人的录屏 {rel_src}（留 " + "、".join(f"{a:.1f}–{b:.1f}" for a, b in segs) + " 秒）",
                     "license": "主人提供", "license_ok": True, "author": "主人"})
    artifacts.record(ctx, out)
    return f"已剪：assets/{name}，{sum(b - a for a, b in segs) / sp:.1f} 秒（{len(segs)} 段{'，' + str(sp) + ' 倍速' if sp > 1 else ''}）"


TRIM = Tool(
    "trim_recording",
    "按要留的段落把录屏剪成一段存进 assets/（不改原录屏）；keep 写 [[开始秒，结束秒]，…]，speed 可以整段加速（最多 4 倍）。先用 scan_recording 看哪里能剪。",
    obj({"path": {"type": "string", "description": "录屏路径（相对项目）"},
         "keep": {"type": "array", "items": {"type": "array", "items": {"type": "number"}}, "description": "留哪几段，秒"},
         "filename": {"type": "string", "description": "存成什么名字，镜号开头，如 s04_新建项目.mp4"},
         "shot": {"type": "string", "description": "用在哪一镜"},
         "speed": {"type": "number", "description": "整段加速倍数，默认 1"}}, ["path", "keep", "filename"]),
    trim_recording, WRITE, lambda a: f"剪录屏 {a.get('filename', '')}", "找素材")
SCAN = Tool(
    "scan_recording",
    "剪演示片前先调：给一段录屏做体检，返回画面不动、没声音的段落，画面在哪变了（多半是点击和跳页，带区域坐标），和旁白转写。",
    obj({"path": {"type": "string", "description": "录屏路径（相对项目），如 录屏/下单.mov"}}, ["path"]),
    scan_recording, READ, lambda a: f"看录屏 {a.get('path', '')}", "找素材")


def tools_for_task(task_id: str) -> list[Tool]:
    t = db.task(task_id) or {}
    main = db.task(t.get("parent_id") or "") or t
    pp = (main.get("project_path") or "").strip()
    if not pp or not (Path(pp) / ".yip" / "pipeline.json").is_file():
        return []
    return [RENDER, KIT, FIND, SAVE, CAPTURE, SCAN, TRIM]



# ---------- 截产品界面：给发布片、演示片用 ----------
async def capture_ui(ctx: Ctx, filename: str, url: str = "", seconds: float = 0, shot: str = "",
                     scroll: bool = False, width: int = 0, height: int = 0) -> str:
    """用 Yip 浏览器（主人登录过的资料都在）打开产品页：seconds=0 截一张图；>0 录一段（逐帧截图交给 ffmpeg），scroll 时边录边慢慢往下滚。
    存进 assets/，记进素材账本（来源写这个网址，许可写「主人的产品」）。"""
    from ..render import _ffmpeg
    from . import browser as t_browser
    root = pipeline_root(ctx) or ctx.workspace
    name = Path(filename).name
    if not name:
        raise ToolError("filename 要写，比如 s05_产品首页.png 或 s06_下单流程.mp4")
    sec = max(0.0, min(float(seconds or 0), 20.0))
    want = ".mp4" if sec else ".png"
    if Path(name).suffix.lower() != want:
        name = Path(name).stem + want
    page = await t_browser.B.page(ctx.task_id)
    if url:
        await t_browser.browser_open(ctx, url)
    if width and height:
        await page.set_viewport_size({"width": max(320, min(int(width), 2560)), "height": max(320, min(int(height), 2560))})
    out = root / "assets" / name
    out.parent.mkdir(parents=True, exist_ok=True)
    src = page.url
    if not sec:
        await page.screenshot(path=str(out))
    else:
        fps = 15
        n = int(sec * fps)
        tmp = out.with_suffix(".part.mp4")
        proc = await asyncio.create_subprocess_exec(
            _ffmpeg(), "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg", "-i", "-",
            "-vf", "pad=ceil(iw/2)*2:ceil(ih/2)*2", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
            "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(tmp), stdin=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        import time as _t
        t0 = _t.monotonic()
        try:
            step = 0
            if scroll:
                total_h = await page.evaluate("() => document.documentElement.scrollHeight - innerHeight")
                step = max(0, total_h) / max(1, n)
            for i in range(n):
                if step:
                    await page.evaluate(f"() => window.scrollTo(0, {step * (i + 1):.1f})")
                img = await page.screenshot(type="jpeg", quality=85)
                proc.stdin.write(img)
                await proc.stdin.drain()
                lag = t0 + (i + 1) / fps - _t.monotonic()
                if lag > 0:
                    await asyncio.sleep(lag)
            proc.stdin.close()
            _, err = await proc.communicate()
            if proc.returncode != 0:
                raise ToolError("录屏编码失败：" + err.decode(errors="ignore")[-160:])
            tmp.replace(out)
        finally:
            if proc.returncode is None:
                proc.kill()
            tmp.unlink(missing_ok=True)
    log_asset(root, {"file": f"assets/{name}", "kind": "video" if sec else "image", "ai": False, "shot": shot,
                     "source": src, "license": "主人的产品", "license_ok": True, "author": "产品界面"})
    artifacts.record(ctx, out)
    return f"已存：assets/{name}（{'录了 ' + str(sec) + ' 秒' if sec else '截图'}，来自 {src}）"


CAPTURE = Tool(
    "capture_ui",
    "截或录产品界面（发布片、演示片的真实画面）：用 Yip 浏览器打开网址，seconds=0 截一张图，>0 录一段（最长 20 秒，scroll=true 边录边往下滚）。"
    "要在录之前先点到某个页面，就先用 browser_open / browser_click 操作好，再不带 url 调它。需要登录先 browser_login。",
    obj({"filename": {"type": "string", "description": "存成什么名字，镜号开头，如 s05_产品首页.png、s06_下单流程.mp4"},
         "url": {"type": "string", "description": "要打开的网址；不填就截当前页"},
         "seconds": {"type": "number", "description": "录几秒；0 或不填是截图"},
         "shot": {"type": "string", "description": "用在哪一镜，如 s05"},
         "scroll": {"type": "boolean", "description": "录的时候慢慢往下滚到底"},
         "width": {"type": "integer", "description": "浏览器宽（像素），竖屏产品页可填 430"},
         "height": {"type": "integer", "description": "浏览器高（像素），竖屏产品页可填 932"}}, ["filename"]),
    capture_ui, WRITE, lambda a: f"截产品界面 {a.get('filename', '')}", "找素材")
