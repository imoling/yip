# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""把镜头页面渲染成视频：无头 Chrome 按帧推进时间、逐帧截图交给 ffmpeg，再拼镜头、混配音音效、出小样或成片。

镜头页面的约定（技能 code-video 里写给队员）：
- 页面按逻辑尺寸设计：竖屏 1080×1920，横屏 1920×1080；小样用 2/3 的缩放截成 720P，成片原样 1080P。
- 时间由渲染器控制：页面有 `window.__yip_seek(t)`（t 是这一镜里的秒数）就调它；没有就把页面上所有 CSS / Web Animations 暂停后拨到 t。
- 字幕不写进页面：渲染器按 subtitles.srt 叠在画面下方，【】里的词标亮色。
每一镜按「页面内容 + 共用素材 + 时长 + 尺寸 + 这一镜的字幕」算哈希缓存在 .yip/render/<档>/，改一镜只重渲染这一镜。
"""
from __future__ import annotations

import asyncio
import hashlib
import html
import json
import re
import shutil
import time
from pathlib import Path
from typing import Callable

TIERS = {"draft": {"scale": 2 / 3, "fps": 24, "preset": "veryfast", "crf": "26", "q": 80, "label": "720p"},
         "final": {"scale": 1.0, "fps": 30, "preset": "medium", "crf": "18", "q": 92, "label": "1080p"}}
LOGICAL = {"9:16": (1080, 1920), "16:9": (1920, 1080)}
HILITE = "#ffd166"

SEEK_JS = """
async ([t, sub]) => {
  if (typeof window.__yip_seek === 'function') { await window.__yip_seek(t); }
  else if (typeof window.render === 'function') { await window.render(t); }
  else { for (const a of document.getAnimations()) { try { a.pause(); a.currentTime = t * 1000; } catch (e) {} } }
  const vids = Array.from(document.querySelectorAll('video'));
  await Promise.all(vids.map((v) => new Promise((ok) => {
    try {
      v.muted = true; v.pause();
      const want = Math.max(0, (parseFloat(v.dataset.start || '0') || 0) + t * (parseFloat(v.dataset.rate || '1') || 1));
      const go = () => {
        const end = isFinite(v.duration) ? Math.max(0, v.duration - 0.04) : want;
        const at = Math.min(want, end);
        if (Math.abs(v.currentTime - at) < 0.001 && v.readyState >= 2) return ok(0);
        const done = () => { v.removeEventListener('seeked', done); ok(0); };
        v.addEventListener('seeked', done);
        v.currentTime = at;
        setTimeout(done, 1500);
      };
      if (v.readyState >= 1) go(); else { v.addEventListener('loadedmetadata', go, { once: true }); setTimeout(() => ok(0), 3000); }
    } catch (e) { ok(0); }
  })));
  const el = document.getElementById('__yip_sub');
  if (el && sub !== null && el.dataset.h !== sub) { el.innerHTML = sub; el.dataset.h = sub; }
}
"""
SUB_JS = """
([size, bottom]) => {
  const d = document.createElement('div');
  d.id = '__yip_sub';
  Object.assign(d.style, {position: 'fixed', left: '7%', right: '7%', bottom: bottom, textAlign: 'center',
    zIndex: '2147483647', pointerEvents: 'none', color: '#fff', fontWeight: '700', fontSize: size + 'px',
    lineHeight: '1.35', fontFamily: '-apple-system, "PingFang SC", "Hiragino Sans GB", sans-serif',
    textShadow: '0 2px 8px rgba(0,0,0,.65), 0 0 2px rgba(0,0,0,.8)'});
  document.body.appendChild(d);
}
"""


class RenderError(Exception):
    pass


def _ffmpeg() -> str:
    f = shutil.which("ffmpeg") or next((p for p in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg")
                                       if Path(p).exists()), None)
    if not f:
        raise RenderError("本机没有 ffmpeg：先装上（brew install ffmpeg）")
    return f


def _chrome() -> str:
    from . import verify
    b = verify.browser()
    if not b:
        raise RenderError("本机没有 Chrome / Edge，渲染不了镜头页面")
    return b


# ---------- 读工程 ----------
def _ts(s: str) -> float:
    h, m, rest = s.strip().replace(",", ".").split(":")
    return int(h) * 3600 + int(m) * 60 + float(rest)


def parse_srt(text: str) -> list[tuple[float, float, str]]:
    cues = []
    for block in re.split(r"\n\s*\n", (text or "").replace("\r", "")):
        lines = [x for x in block.strip().splitlines() if x.strip()]
        i = next((k for k, x in enumerate(lines) if "-->" in x), -1)
        if i < 0:
            continue
        a, b = lines[i].split("-->")
        try:
            cues.append((_ts(a), _ts(b.split()[0]), " ".join(lines[i + 1:]).strip()))
        except (ValueError, IndexError):
            continue
    return cues


def sub_html(text: str) -> str:
    """字幕一行：【关键词】标亮色，其余转义。"""
    out, last = [], 0
    for m in re.finditer(r"【(.+?)】", text):
        out.append(html.escape(text[last:m.start()]))
        out.append(f'<span style="color:{HILITE}">{html.escape(m.group(1))}</span>')
        last = m.end()
    out.append(html.escape(text[last:]))
    return "".join(out)


def project_spec(root: Path) -> dict:
    """读 storyboard.json + .yip/pipeline.json：画幅、每一镜（页面、时长、起点）、配音、音效、背景乐、字幕。"""
    try:
        sb = json.loads((root / "storyboard.json").read_text("utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise RenderError("storyboard.json 读不出来：先把分镜写好") from e
    try:
        pl = json.loads((root / ".yip" / "pipeline.json").read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        pl = {}
    aspect = str(sb.get("aspect") or pl.get("aspect") or "9:16")
    if aspect not in LOGICAL:
        aspect = "9:16"
    scenes, t0 = [], 0.0
    for i, s in enumerate(sb.get("scenes") or []):
        if not isinstance(s, dict):
            continue
        sid = str(s.get("id") or f"s{i + 1:02d}")
        page = str(s.get("page") or f"scenes/scene_{i + 1:02d}.html")
        try:
            dur = float(s.get("dur") or 0)
        except (TypeError, ValueError):
            dur = 0
        if dur <= 0:
            raise RenderError(f"第 {i + 1} 镜没写时长（dur）")
        if not (root / page).is_file():
            raise RenderError(f"第 {i + 1} 镜的页面 {page} 不存在")
        sfx = []
        for x in s.get("sfx") or []:
            if isinstance(x, dict) and x.get("file"):
                sfx.append({"t": t0 + float(x.get("t") or 0), "file": str(x["file"]), "volume": float(x.get("volume") or 0.8)})
        scenes.append({"id": sid, "page": page, "dur": dur, "start": t0, "sfx": sfx})
        t0 += dur
    if not scenes:
        raise RenderError("分镜里还没有镜头")
    narr = str(sb.get("audio") or "")
    if not narr:
        hit = sorted((root / "audio").glob("narration.*")) if (root / "audio").is_dir() else []
        narr = hit[0].relative_to(root).as_posix() if hit else ""
    sfx = [x for s in scenes for x in s["sfx"]]
    for x in sb.get("sfx") or []:
        if isinstance(x, dict) and x.get("file"):
            sfx.append({"t": float(x.get("t") or 0), "file": str(x["file"]), "volume": float(x.get("volume") or 0.8)})
    bgm = sb.get("bgm") if isinstance(sb.get("bgm"), dict) and sb["bgm"].get("file") else None
    srt = root / str(sb.get("subtitles") or "subtitles.srt")
    cues = parse_srt(srt.read_text("utf-8")) if sb.get("subtitles") is not False and srt.is_file() else []
    return {"aspect": aspect, "scenes": scenes, "total": t0, "narration": narr, "sfx": sfx, "bgm": bgm,
            "cues": cues, "fps": int(sb.get("fps") or 30)}


def _shared_hash(root: Path) -> str:
    """scenes/ 下除镜头页面以外的共用素材（样式、脚本、图片），改了所有镜头都要重渲染。"""
    h = hashlib.sha1()
    d = root / "scenes"
    for p in sorted(d.rglob("*")) if d.is_dir() else []:
        if p.is_file() and not re.match(r"scene_.*\.html$", p.name):
            h.update(p.relative_to(root).as_posix().encode())
            h.update(p.read_bytes())
    return h.hexdigest()


def _assets_hash(root: Path, page: str) -> bytes:
    """镜头页面里引用到的 assets/ 文件：换了图只重渲用到它的镜头。"""
    h = hashlib.sha1()
    for name in sorted(set(re.findall(r"assets/([^\"')\s?#]+)", page))):
        f = root / "assets" / name
        if f.is_file():
            st = f.stat()
            h.update(f"{name}|{st.st_size}|{st.st_mtime_ns}".encode())
    return h.digest()


def _scene_cues(cues: list, start: float, end: float) -> list:
    return [c for c in cues if c[1] > start and c[0] < end]


def _out_path(root: Path, tier: str) -> Path:
    if tier == "draft":
        d = root / "drafts"
        d.mkdir(parents=True, exist_ok=True)
        ns = [int(m.group(1)) for p in d.glob("v*_720p.mp4") if (m := re.match(r"v(\d+)_", p.name))]
        return d / f"v{max(ns, default=0) + 1}_720p.mp4"
    d = root / "final"
    d.mkdir(parents=True, exist_ok=True)
    p = d / "final_1080p.mp4"
    k = 2
    while p.exists():  # 成片不覆盖：另存 _v2、_v3
        p = d / f"final_1080p_v{k}.mp4"
        k += 1
    return p


# ---------- 渲染 ----------
async def _shot(page, q: int, tries: int = 3) -> bytes:
    """Chrome 偶尔截不到图（Unable to capture screenshot），等一下再截，连着三次不行才算失败。"""
    for k in range(tries):
        try:
            return await page.screenshot(type="jpeg", quality=q)
        except Exception:
            if k == tries - 1:
                raise
            await asyncio.sleep(0.3 * (k + 1))
    raise RenderError("截图失败")


async def frames(root: Path, pages: list[str], out_dir: Path, aspect: str = "9:16") -> list[Path]:
    """样帧：每个页面截一张 PNG（半尺寸）。截在页面自己标的关键时刻 window.__yip_key（秒），没标就 1.5 秒。"""
    from playwright.async_api import async_playwright
    w, h = LOGICAL.get(aspect, LOGICAL["9:16"])
    out_dir.mkdir(parents=True, exist_ok=True)
    got: list[Path] = []
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=_chrome(), headless=True,
                                           args=["--hide-scrollbars", "--force-color-profile=srgb", "--mute-audio"])
        try:
            ctx = await browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=0.5)
            for rel in pages:
                page = await ctx.new_page()
                errs: list[str] = []
                page.on("pageerror", lambda e: errs.append(str(e)[:200]))
                try:
                    await page.goto((root / rel).resolve().as_uri(), wait_until="load", timeout=30000)
                    await page.evaluate("() => document.fonts ? document.fonts.ready.then(() => 1) : 1")
                    t = await page.evaluate("() => typeof window.__yip_key === 'number' ? window.__yip_key : 1.5")
                    await page.evaluate(SEEK_JS, [float(t), None])
                    if errs:
                        raise RenderError(f"{rel} 页面报错：{errs[0]}")
                    out = out_dir / (Path(rel).stem + ".png")
                    out.write_bytes(await page.screenshot(type="png"))
                    got.append(out)
                finally:
                    await page.close()
        finally:
            await browser.close()
    return got


async def _render_scene(ctx, root: Path, sc: dict, spec: dict, tier: str, out: Path,
                        tick: Callable[[int], None]) -> None:
    t = TIERS[tier]
    fps = t["fps"] if tier == "draft" else spec["fps"]
    n = max(1, round(sc["dur"] * fps))
    tmp = out.with_suffix(".part.mp4")
    proc = await asyncio.create_subprocess_exec(
        _ffmpeg(), "-y", "-loglevel", "error", "-f", "image2pipe", "-framerate", str(fps), "-c:v", "mjpeg", "-i", "-",
        "-c:v", "libx264", "-preset", t["preset"], "-crf", t["crf"], "-pix_fmt", "yuv420p", "-r", str(fps),
        "-movflags", "+faststart", "-f", "mp4", str(tmp),
        stdin=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
    page = await ctx.new_page()
    errs: list[str] = []
    page.on("pageerror", lambda e: errs.append(str(e)[:200]))
    try:
        await page.goto((root / sc["page"]).resolve().as_uri(), wait_until="load", timeout=30000)
        await page.evaluate("() => document.fonts ? document.fonts.ready.then(() => 1) : 1")
        if errs:
            raise RenderError(f"{sc['page']} 页面报错：{errs[0]}")
        cues = _scene_cues(spec["cues"], sc["start"], sc["start"] + sc["dur"])
        if cues:
            w = LOGICAL[spec["aspect"]][0]
            portrait = spec["aspect"] == "9:16"
            await page.evaluate(SUB_JS, [round(w * (0.05 if portrait else 0.025)), "15%" if portrait else "7%"])
        for i in range(n):
            local = i / fps
            g = sc["start"] + local
            sub = None
            if cues:
                hit = next((c for c in cues if c[0] <= g < c[1]), None)
                sub = sub_html(hit[2]) if hit else ""
            await page.evaluate(SEEK_JS, [local, sub])
            img = await _shot(page, t["q"])
            proc.stdin.write(img)
            await proc.stdin.drain()
            tick(1)
        proc.stdin.close()
        _, err = await proc.communicate()
        if proc.returncode != 0:
            raise RenderError(f"ffmpeg 编码失败：{err.decode(errors='ignore')[-200:]}")
        tmp.replace(out)
    finally:
        await page.close()
        if proc.returncode is None:
            proc.kill()
        tmp.unlink(missing_ok=True)


async def _run(cmd: list[str]) -> None:
    p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await p.communicate()
    if p.returncode != 0:
        raise RenderError("ffmpeg 合成失败：" + err.decode(errors="ignore").strip()[-240:])


async def _mux(root: Path, spec: dict, video: Path, out: Path) -> None:
    """配音 + 音效 + 背景乐混成一条音轨，跟画面合起来；长度以画面为准。"""
    ff = _ffmpeg()
    cmd = [ff, "-y", "-loglevel", "error", "-i", str(video)]
    parts, k = [], 1
    if spec["narration"] and (root / spec["narration"]).is_file():
        cmd += ["-i", str(root / spec["narration"])]
        parts.append(f"[{k}:a]aresample=48000[a{k}]")
        k += 1
    for x in spec["sfx"]:
        f = root / x["file"]
        if not f.is_file():
            continue
        cmd += ["-i", str(f)]
        ms = int(max(0.0, x["t"]) * 1000)
        parts.append(f"[{k}:a]aresample=48000,volume={x['volume']},adelay={ms}|{ms}[a{k}]")
        k += 1
    if spec["bgm"] and (root / spec["bgm"]["file"]).is_file():
        cmd += ["-stream_loop", "-1", "-i", str(root / spec["bgm"]["file"])]
        parts.append(f"[{k}:a]aresample=48000,volume={float(spec['bgm'].get('volume') or 0.12)}[a{k}]")
        k += 1
    total = f"{spec['total']:.3f}"
    if k == 1:
        cmd += ["-map", "0:v", "-c:v", "copy", "-an", "-t", total, "-movflags", "+faststart", str(out)]
    else:
        ins = "".join(f"[a{i}]" for i in range(1, k))
        fc = ";".join(parts) + f";{ins}amix=inputs={k - 1}:normalize=0:duration=longest,apad,atrim=0:{total}[aout]"
        cmd += ["-filter_complex", fc, "-map", "0:v", "-map", "[aout]", "-c:v", "copy", "-c:a", "aac", "-b:a", "160k",
                "-t", total, "-movflags", "+faststart", str(out)]
    await _run(cmd)


async def render(root: Path, *, tier: str = "draft", on_progress: Callable[[dict], None] | None = None,
                 only: list[str] | None = None) -> Path:
    """渲染整条片，返回新文件路径（小样 drafts/v{n}_720p.mp4，成片 final/final_1080p.mp4，都不覆盖旧的）。"""
    from playwright.async_api import async_playwright
    if tier not in TIERS:
        raise RenderError("只有小样和成片两档")
    root = Path(root)
    spec = project_spec(root)
    t = TIERS[tier]
    fps = t["fps"] if tier == "draft" else spec["fps"]
    w, h = LOGICAL[spec["aspect"]]
    cache = root / ".yip" / "render" / tier
    cache.mkdir(parents=True, exist_ok=True)
    gi = cache.parent / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n", "utf-8")
    shared = _shared_hash(root)
    plan = []
    for sc in spec["scenes"]:
        hh = hashlib.sha1()
        page = (root / sc["page"]).read_bytes()
        hh.update(page)
        hh.update(_assets_hash(root, page.decode("utf-8", "ignore")))
        hh.update(f"{shared}|{sc['dur']}|{fps}|{w}x{h}|{t['scale']}|{t['crf']}".encode())
        rel_cues = [(round(a - sc["start"], 3), round(b - sc["start"], 3), x)
                    for a, b, x in _scene_cues(spec["cues"], sc["start"], sc["start"] + sc["dur"])]
        hh.update(repr(rel_cues).encode())
        plan.append((sc, cache / f"{sc['id']}-{hh.hexdigest()[:12]}.mp4"))
    total = sum(max(1, round(sc["dur"] * fps)) for sc, p in plan if not p.exists())
    states = ["ok" if p.exists() else "" for _, p in plan]
    done = [0]
    t_start = time.time()
    cur = [""]

    def push() -> None:
        if not on_progress:
            return
        el = time.time() - t_start
        eta = int(el / done[0] * (total - done[0])) if done[0] else 0
        on_progress({"done": done[0], "total": total, "scene": cur[0], "scenes": list(states), "eta": eta})

    def tick(k: int) -> None:
        done[0] += k
        if done[0] % 12 == 0:
            push()

    push()
    if total:
        async with async_playwright() as pw:
            browser = await pw.chromium.launch(executable_path=_chrome(), headless=True,
                                               args=["--hide-scrollbars", "--force-color-profile=srgb", "--mute-audio"])
            try:
                ctx = await browser.new_context(viewport={"width": w, "height": h}, device_scale_factor=t["scale"])
                for i, (sc, p) in enumerate(plan):
                    if p.exists():
                        continue
                    cur[0] = sc["id"]
                    states[i] = "go"
                    push()
                    await _render_scene(ctx, root, sc, spec, tier, p, tick)
                    states[i] = "ok"
                    push()
            finally:
                await browser.close()
    lst = cache / "concat.txt"
    lst.write_text("".join(f"file '{p.as_posix()}'\n" for _, p in plan), "utf-8")
    video = cache / "_video.mp4"
    await _run([_ffmpeg(), "-y", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst), "-c", "copy", str(video)])
    out = _out_path(root, tier)
    tmp = out.with_name(out.stem + ".part.mp4")
    try:
        await _mux(root, spec, video, tmp)
        tmp.replace(out)
    finally:
        tmp.unlink(missing_ok=True)
        video.unlink(missing_ok=True)
    _prune(cache, {p.name for _, p in plan})
    return out


def _prune(cache: Path, keep: set[str]) -> None:
    """缓存只留这一版用到的，免得改几轮以后越积越多。"""
    for p in cache.glob("*.mp4"):
        if p.name not in keep:
            p.unlink(missing_ok=True)


if __name__ == "__main__":  # 外部队员用：python -m server.render <项目文件夹> [draft|final]
    import sys
    r = asyncio.run(render(Path(sys.argv[1]), tier=sys.argv[2] if len(sys.argv) > 2 else "draft",
                           on_progress=lambda p: print(f"\r{p['done']}/{p['total']}", end="", flush=True)))
    print(f"\n{r}")
