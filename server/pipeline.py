# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""一句话出片：音视频项目里从选题到成片的 12 步流程（界面稿 docs/视觉对比/v19-一句话出片.html）。

- 状态看文件：每一步有产物（brief.md、旁白稿.md、drafts/v2_720p.mp4…），产物在不在、比上游旧不旧，推出这一步的状态。
- `.yip/pipeline.json` 只记文件推不出来的：画幅时长、每步负责人、主人点过的「就按这个」、正在跑哪一步、自动返工还剩几轮。
- 每一步直接交给负责人（驻场对话，不经 Yip 拆活）；审片员每次都开新会话，不带交接单，只看小样、brief 和资料来源。
- 关口：human 等主人点「就按这个」，auto 做完接着下一步；审片全过自动放行，有不过的等「交给队员改」或「我拍板放行」。
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from dataclasses import dataclass
from pathlib import Path

from . import db, events

FILE = ".yip/pipeline.json"
CW, VE, VR = "content-writer", "video-editor", "video-reviewer"
AUTO_ROUNDS = 2  # 「交给队员改」以后最多自动转几轮（改 → 出小样 → 审片）
GO = re.compile(r"^(?:好|行|可以|就按这个|就这样|就这么办|没问题|ok|OK|好的|定了|通过|过)[吧啊呀！!。.～~]*$")


@dataclass(frozen=True)
class Step:
    id: str
    title: str
    owner: str
    products: tuple[str, ...]   # 相对项目的 glob
    gate: str                   # human 等你看 / auto 做完接着走 / review 审片
    deps: tuple[str, ...] = ()  # 这些步骤的产物比我新，我就「过时」


STEPS: tuple[Step, ...] = (
    Step("brief", "立项", CW, ("brief.md",), "human"),
    Step("research", "查资料", CW, ("资料来源.md",), "auto", ("brief",)),
    Step("angles", "拆题", CW, ("拆题.md",), "human", ("brief", "research")),
    Step("script", "旁白稿", CW, ("旁白稿.md",), "human", ("angles",)),
    Step("style", "选风格", VE, ("style.md",), "human", ("script",)),
    Step("storyboard", "分镜", CW, ("storyboard.json",), "human", ("script", "style")),
    Step("assets", "找素材", CW, ("素材来源.md",), "human", ("storyboard", "style")),
    Step("voice", "配音", VE, ("audio/narration.*",), "human", ("script",)),
    Step("scenes", "镜头", VE, ("scenes/scene_*.html",), "human", ("storyboard", "style", "assets")),
    Step("draft", "小样", VE, ("drafts/v*_720p.mp4",), "auto", ("storyboard", "voice", "scenes")),
    Step("review", "审片", VR, ("审片单_v*.md",), "review", ("draft",)),
    Step("final", "成片", VE, ("final/*.mp4",), "human", ("review",)),
)
BY_ID = {s.id: s for s in STEPS}
ASPECTS = {"9:16": "竖屏 9:16", "16:9": "横屏 16:9"}
# 改哪个文件交给哪一步的负责人
FILE_STEP = (("scenes/", "scenes"), ("assets/", "assets"), ("素材来源", "assets"), ("style.md", "style"),
             ("audio/", "voice"), ("subtitles", "voice"), ("storyboard", "storyboard"),
             ("旁白稿", "script"), ("拆题", "angles"), ("资料来源", "research"), ("brief", "brief"))
RENDERS: dict[str, dict] = {}  # 项目路径 -> 正在渲染：{tier, done, total, scene, error}
GEN_CAP = {"image": 12, "video": 3}  # 每条片默认最多生成几张图、几段视频（pipeline.json 的 gen_cap 能改）
CANDS = "style_frames/候选.json"


# ---------- 读写 .yip/pipeline.json ----------
def _path(root: Path) -> Path:
    return root / FILE


def enabled(root: Path) -> bool:
    return _path(root).is_file()


def load(root: Path) -> dict:
    try:
        d = json.loads(_path(root).read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def save(root: Path, d: dict) -> None:
    p = _path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(p)


def _now() -> float:
    return time.time()


# ---------- 搭骨架 ----------
GENRES = {"explain": "科普", "launch": "发布", "demo": "演示"}
LAUNCH_WORDS = r"发布|上线|新品|新功能|产品介绍|宣传片|官宣|卖点"
DEMO_WORDS = r"演示|教程|实操|手把手|怎么用|上手|操作|录屏|使用指南"


def guess_genre(text: str) -> str:
    """一句话猜片型：演示（教人用）/ 发布（介绍产品）/ 科普（讲清一件事，默认）。"""
    t = text or ""
    if re.search(DEMO_WORDS, t):
        return "demo"
    if re.search(LAUNCH_WORDS, t):
        return "launch"
    return "explain"


BRIEF = """# 立项

- 选题：{topic}
- 片型：{genre_label}
- 画幅：{aspect_label}
- 时长：约 {duration} 秒
- 目标：【看完想转发 / 想收藏 / 想评论，选一个】
- 观众：【谁会刷到它，他们原来知道多少】
- 风格参考：【可选，一条爆款链接】
"""


def scaffold(root: Path, *, topic: str = "", aspect: str = "9:16", duration: int = 60, genre: str = "") -> dict:
    """按出片流程搭文件夹：已有的文件一个不动；brief.md 先填上选题、画幅、时长，交给内容主笔补全。"""
    aspect = aspect if aspect in ASPECTS else "9:16"
    duration = max(10, min(int(duration or 60), 600))
    genre = genre if genre in GENRES else guess_genre(topic)
    for d in ("scenes", "audio", "drafts", "final", "assets", "style_frames"):
        (root / d).mkdir(parents=True, exist_ok=True)
    seeded: dict[str, float] = {}
    brief = BRIEF.format(topic=(topic or "【一句话选题】").strip(), aspect_label=ASPECTS[aspect], duration=duration,
                         genre_label=GENRES[genre])
    if genre != "explain":
        brief += "- 产品：【叫什么、在哪打开（网址或应用名）、要不要登录】\n- 录屏：【有现成的录屏就写放在哪个文件夹，没有写“没有”】\n"
    files = {"brief.md": brief,
             "资料来源.md": "", "拆题.md": "", "旁白稿.md": "", "storyboard.json": ""}
    for rel, text in files.items():
        p = root / rel
        if p.exists():
            continue
        p.write_text(text, "utf-8")
        seeded[rel] = p.stat().st_mtime
    old = load(root)
    d = {"version": 1, "aspect": aspect, "duration": duration, "topic": topic.strip()[:200], "genre": genre,
         "owners": old.get("owners") or {}, "seeded": {**(old.get("seeded") or {}), **seeded},
         "ok": old.get("ok") or {}, "running": None, "errors": {}, "rounds": 0,
         "gen_cap": old.get("gen_cap") or dict(GEN_CAP)}
    save(root, d)
    _ignore_render(root)
    return d


def _ignore_render(root: Path) -> None:
    """渲染缓存放 .yip/render/，里面放一个只写「*」的 .gitignore。"""
    d = root / ".yip" / "render"
    d.mkdir(parents=True, exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text("*\n", "utf-8")


# ---------- 状态 ----------
def _matches(root: Path, step: Step, seeded: dict) -> list[Path]:
    out = []
    for pat in step.products:
        for p in sorted(root.glob(pat)):
            try:
                st = p.stat()
            except OSError:
                continue
            if not p.is_file() or st.st_size == 0:
                continue
            rel = p.relative_to(root).as_posix()
            if rel in seeded and st.st_mtime <= seeded[rel] + 0.001:
                continue  # 骨架里填好的模板，还没人动过
            out.append(p)
    return out


def version_of(p: Path) -> int:
    m = re.search(r"(?:^|_)v(\d+)", p.stem)
    return int(m.group(1)) if m else 0


def drafts(root: Path) -> list[dict]:
    """各轮小样，旧的在前；带这一轮的审片结果。"""
    out = []
    for p in sorted(root.glob("drafts/v*_720p.mp4"), key=version_of):
        n = version_of(p)
        r = review_of(root, n)
        out.append({"v": n, "rel": p.relative_to(root).as_posix(), "mtime": int(p.stat().st_mtime * 1000),
                    "review": r and {"pass": r.get("pass"), "fails": len(r.get("issues") or []),
                                     "rel": r.get("_rel", ""), "issues": (r.get("issues") or [])[:12]}})
    return out


def review_of(root: Path, v: int) -> dict | None:
    """第 v 版小样的审片结果：审片员写的 .yip/review_v{v}.json。"""
    p = root / ".yip" / f"review_v{v}.json"
    try:
        d = json.loads(p.read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(d, dict):
        return None
    issues = [i for i in (d.get("issues") or []) if isinstance(i, dict) and str(i.get("text") or "").strip()]
    d["issues"] = issues
    d["pass"] = bool(d.get("pass")) and not issues
    md = root / f"审片单_v{v}.md"
    d["_rel"] = md.name if md.exists() else ""
    return d


def latest_draft(root: Path) -> Path | None:
    ds = sorted(root.glob("drafts/v*_720p.mp4"), key=version_of)
    return ds[-1] if ds else None


def _job_alive(job: str) -> bool:
    t = db.task(job) if job else None
    if not t:
        return False
    if t.get("kind") == "resident":
        kids = db.children(t["id"])
        return bool(kids) and kids[0]["status"] not in db.TERMINAL
    return t["status"] not in db.TERMINAL


def owner(d: dict, step: Step) -> str:
    from .workers import registry
    wid = str((d.get("owners") or {}).get(step.id) or "")
    return wid if wid and registry.get(wid) else step.owner


def status(raw_path: str) -> dict | None:
    """整条流程的状态：每一步 todo 没开始 / running 在做 / wait 等你看 / stale 上游改过 / bad 审片不过 / error 出错 / done。"""
    from . import project
    from .workers import registry
    root = project.resolve_project(raw_path)
    if not enabled(root):
        return None
    d = load(root)
    key = str(root)
    seeded = d.get("seeded") or {}
    ok = d.get("ok") or {}
    errors = d.get("errors") or {}
    run = d.get("running") or None
    if run and run.get("kind") != "render" and not _job_alive(str(run.get("job") or "")):
        run = None
    rend = RENDERS.get(key)
    mt: dict[str, float] = {}
    files: dict[str, list[str]] = {}
    for s in STEPS:
        got = _matches(root, s, seeded)
        if s.id == "draft":
            last = latest_draft(root)
            got = [last] if last and last in got else []
        if s.id == "review":
            last = latest_draft(root)
            md = root / f"审片单_v{version_of(last)}.md" if last else None
            got = [md] if md and md.exists() and md.stat().st_size else []
        if s.id == "final":
            got = sorted(got, key=lambda p: p.stat().st_mtime)[-1:]
        mt[s.id] = max((p.stat().st_mtime for p in got), default=0.0)
        files[s.id] = [p.relative_to(root).as_posix() for p in got][:6]
    rows = []
    for i, s in enumerate(STEPS):
        own = mt[s.id]
        dep = max((mt[x] for x in s.deps), default=0.0)
        fresh = max(own, float(ok.get(s.id) or 0))
        st = "todo"
        if own:
            if s.gate == "review":
                last = latest_draft(root)
                r = review_of(root, version_of(last)) if last else None
                st = "done" if (r and r["pass"]) or float(ok.get(s.id) or 0) >= own else ("bad" if r else "wait")
            elif s.gate == "human":
                st = "done" if float(ok.get(s.id) or 0) >= own else "wait"
            else:
                st = "done"
            if s.deps and dep > fresh + 0.001 and st in ("done", "wait"):
                st = "stale"
        if errors.get(s.id) and not (own and str(errors[s.id]).startswith("没写出")):  # 后来写出来了就不算错
            st = "error"
        if run and run.get("step") == s.id:
            st = "running"
        if rend and rend.get("step") == s.id and not rend.get("error"):
            st = "running"
        wid = owner(d, s)
        card = registry.get(wid)
        row = {"id": s.id, "n": i + 1, "title": s.title, "state": st, "owner": wid,
               "owner_name": card.name if card else wid, "files": files[s.id], "gate": s.gate,
               "error": (errors.get(s.id) or "") if st == "error" else ""}
        if s.id == "style":
            row["candidates"] = style_candidates(root)
            row["chosen"] = _chosen_style(root)
            from . import styles as _styles
            row["chosen_name"] = ((_styles.get(row["chosen"]) or {}).get("name") or "") if row["chosen"] else ""
            if not own and row["candidates"] and st == "todo" and not errors.get(s.id):
                st = row["state"] = "wait"  # 样帧出好了，等主人挑
        if s.id == "assets" and own:
            row["assets"] = asset_list(root)
        if s.id == "storyboard" and own:
            row["scenes"] = len(_storyboard(root).get("scenes") or [])
        if s.id == "scenes" and own:
            row["count"] = len(list(root.glob("scenes/scene_*.html")))
        if s.id == "review" and st in ("bad", "wait", "done"):
            last = latest_draft(root)
            r = review_of(root, version_of(last)) if last else None
            if r:
                row["review"] = {"v": version_of(last), "scores": r.get("scores") or {},
                                 "issues": r["issues"][:12], "rel": r.get("_rel", "")}
        if rend and rend.get("step") == s.id:
            row["render"] = {k: rend.get(k) for k in ("tier", "done", "total", "scene", "scenes", "eta", "error")}
        rows.append(row)
    # 主人在对话里直接找负责人改（「改一下」）：这一步的负责人正在干，就算在做（已在跑流程某一步的不算）
    busy = _busy_workers(key) - {r["owner"] for r in rows if r["state"] == "running"}
    for r in rows:
        if r["state"] in ("wait", "stale") and r["owner"] in busy:
            r["state"] = "running"
            break
    cur = next((r for r in rows if r["state"] != "done"), None)
    return {"aspect": d.get("aspect") or "9:16", "duration": d.get("duration") or 60, "topic": d.get("topic") or "",
            "genre": d.get("genre") or "explain",
            "steps": rows, "current": cur["id"] if cur else "", "drafts": drafts(root),
            "rounds": int(d.get("rounds") or 0)}


def _busy_workers(pp: str) -> set[str]:
    from . import resident
    out = set()
    for m in resident.active(pp):
        k = resident.kid_of(m)
        if k and k["status"] not in db.TERMINAL:
            out.add(m["worker_id"])
    return out


def _storyboard(root: Path) -> dict:
    try:
        d = json.loads((root / "storyboard.json").read_text("utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _changed(key: str) -> None:
    events.publish("pipeline", {"path": key})


# ---------- 选风格、找素材 ----------
def style_candidates(root: Path) -> list[dict]:
    """剪辑师挑的候选风格（style_frames/候选.json，第一个是推荐）+ 各自的样帧。"""
    from . import styles
    try:
        raw = json.loads((root / CANDS).read_text("utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    out = []
    for c in raw if isinstance(raw, list) else []:
        sid = str((c or {}).get("id") or "") if isinstance(c, dict) else ""
        meta = styles.get(sid)
        if not meta:
            continue
        png = root / "style_frames" / f"{sid}.png"
        out.append({"id": sid, "name": meta["name"], "essence": meta["essence"], "why": str(c.get("why") or "")[:80],
                    "frame": png.relative_to(root).as_posix() if png.is_file() else ""})
    return out[:3]


def _chosen_style(root: Path) -> str:
    from . import styles
    return styles.chosen(root)


IMG = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg")
VID = (".mp4", ".mov", ".webm")


def asset_list(root: Path) -> list[dict]:
    """assets/ 里的图和视频（角色定妆图也在里面）；按文件名排。"""
    from .tools import video as t_video
    book = {r.get("file"): r for r in t_video.ledger(root)}
    d = root / "assets"
    out = []
    for p in sorted(d.rglob("*")) if d.is_dir() else []:
        if p.is_file() and p.suffix.lower() in IMG + VID:
            rel = p.relative_to(root).as_posix()
            r = book.get(rel) or {}
            out.append({"rel": rel, "video": p.suffix.lower() in VID, "ai": bool(r.get("ai")),
                        "shot": str(r.get("shot") or ""), "license": str(r.get("license") or ""),
                        "check": bool(r) and not r.get("ai") and not r.get("license_ok"),
                        "role": p.parent.name == "角色"})
    return out[:60]


async def choose_style(raw_path: str, sid: str, *, go_next: bool = True) -> dict:
    """点一张样帧（或从风格库里挑一个）：复制成 style.md，这一步就算定了。"""
    from . import project, styles
    root = project.resolve_project(raw_path)
    if not enabled(root):
        raise ValueError("这个项目没有出片流程")
    styles.apply(root, sid)
    return await approve(str(root), "style", go_next=go_next)


def asset_mine(raw_path: str, rel: str) -> dict:
    """主人自己放进 assets/ 的图（拖进流程页的素材格子）：记成主人提供，许可不用再问。"""
    from . import project
    from .tools import video as t_video
    root = project.resolve_project(raw_path)
    rel = rel.strip().lstrip("/")
    if not rel.startswith("assets/") or not (root / rel).is_file():
        raise ValueError("只能标 assets/ 里的文件")
    t_video.log_asset(root, {"file": rel, "kind": "video" if rel.lower().endswith(VID) else "image", "ai": False,
                             "source": "主人提供", "license": "主人提供", "license_ok": True})
    _changed(str(root))
    return {"ok": True}


async def render_style_frames(root: Path) -> None:
    """剪辑师写好了样帧页面：每个截一张图，出好了流程页上并排给主人挑。"""
    from . import render
    key = str(root)
    pages = [f"style_frames/{c['id']}.html" for c in _raw_cands(root) if (root / "style_frames" / f"{c['id']}.html").is_file()]
    RENDERS[key] = {"step": "style", "tier": "frame", "done": 0, "total": len(pages)}
    _changed(key)
    try:
        await render.frames(root, pages, root / "style_frames", aspect=load(root).get("aspect") or "9:16")
    except Exception as e:  # noqa: BLE001
        logging.getLogger("yip.pipeline").warning("样帧失败 %s：%s", key, e)
        d = load(root)
        d.setdefault("errors", {})["style"] = (str(e) if isinstance(e, render.RenderError) else "样帧没截出来，再试一次通常就好")[:200]
        save(root, d)
    finally:
        RENDERS.pop(key, None)
        _changed(key)


def _raw_cands(root: Path) -> list[dict]:
    try:
        raw = json.loads((root / CANDS).read_text("utf-8"))
        return [c for c in raw if isinstance(c, dict) and c.get("id")] if isinstance(raw, list) else []
    except (OSError, json.JSONDecodeError):
        return []


# ---------- 派活 ----------
def _skill_section(sid: str, title: str) -> str:
    """把技能里这一步的做法原样带进派活的话：换来的队员（外部队员也一样）不用另外找技能。"""
    from .tools import skills as t_skills
    for base in (t_skills.global_dir(), t_skills.builtin_dir()):
        f = base / sid / "SKILL.md"
        if f.exists():
            body = f.read_text("utf-8")
            common = re.search(r"^##\s*通用规矩\s*$(.*?)(?=^##\s|\Z)", body, re.M | re.S)
            m = re.search(rf"^##\s*{re.escape(title)}\s*$(.*?)(?=^##\s|\Z)", body, re.M | re.S)
            parts = [x.group(1).strip() for x in (common, m) if x]
            return "\n\n".join(parts)
    return ""


SKILL_OF = {"brief": "short-video-script", "research": "short-video-script", "angles": "short-video-script",
            "script": "short-video-script", "storyboard": "short-video-script", "assets": "short-video-script",
            "style": "code-video", "voice": "code-video",
            "scenes": "code-video", "draft": "code-video", "final": "code-video", "review": ""}


def step_prompt(root: Path, step: Step, note: str = "") -> str:
    d = load(root)
    head = (f"出片流程第 {STEPS.index(step) + 1} 步「{step.title}」。这条片：{GENRES.get(d.get('genre') or 'explain', '科普')}片，"
            f"{ASPECTS.get(d.get('aspect'), '竖屏 9:16')}，"
            f"约 {d.get('duration') or 60} 秒" + (f"，选题：{d['topic']}" if d.get("topic") else "") + "。")
    want = "style_frames/<风格 id>.html（2 到 3 个）和 style_frames/候选.json" if step.id == "style" else "、".join(step.products)
    how = _skill_section(SKILL_OF.get(step.id, ""), step.title) if SKILL_OF.get(step.id) else ""
    lines = [head, f"这一步交付：{want}（写在项目根目录下，路径照这个）。"]
    if how:
        lines.append("## 这一步的做法\n" + how)
    if step.id == "style":
        from . import styles
        rels = styles.sync_into(root)
        lines.append("## 风格库\n" + styles.catalog() + "\n\n每个风格的完整规则（项目里的副本）："
                     + "；".join(f"`{k}` → {v}" for k, v in rels.items()))
    elif step.id in ("storyboard", "assets", "scenes") and (root / "style.md").is_file():
        lines.append("## 风格\n这条片的风格定在 `style.md`，先读它，配色、字幕、材质、运镜、素材处理、禁忌都照它来。")
    if step.id == "assets":
        cap = {**GEN_CAP, **(d.get("gen_cap") or {})}
        lines.append(f"## 生成的上限\n这条片最多生成 {cap['image']} 张图、{cap['video']} 段视频（已经生成过的也算）。")
    if note.strip():
        lines.append("## 主人说\n" + note.strip())
    lines.append("只做这一步，做完用一两句话说结果和要主人看什么；不要接着做下一步。原有文件要改就直接改，不另存副本。")
    return "\n\n".join(lines)


REVIEW_PROMPT = """给第 {v} 版小样审片：`{draft}`。
你只看这几样：小样本身、`brief.md`、`资料来源.md`、`style.md`（风格规则）、`素材来源.md`（每张图的出处）。不要读旁白稿、分镜、镜头页面和以前的审片单，你要像第一次刷到这条片的观众一样看。

1. 先调用 review_kit 拿到这版小样的抽帧描述、转写、响度和静止画面；
2. 按九个维度逐项判：钩子、闭环、讲法、事实、画面、声音、节奏、像不像 PPT、守风格，每项只判过或不过；
   - 像不像 PPT：有没有章节标题栏、标题加要点、淡入后就不动、硬切翻页；
   - 守风格：逐条对照 style.md，强调色有没有挪作他用、有没有犯禁忌、真图有没有按「素材处理」处理、竖屏排版对不对；用了 AI 生成的镜头角上有没有「AI 生成」小标；
3. 不过的每一条写清：时间码（mm:ss）、哪个维度、一句话说问题、该改哪个文件（旁白稿.md / storyboard.json / scenes/scene_XX.html / assets/… / audio/）；改文字的再摘一句原文；
4. 写两个文件：
   - `审片单_v{v}.md`：给人看，一张表九个维度，下面列不过的条目；
   - `.yip/review_v{v}.json`：{{"version": {v}, "pass": true/false, "scores": {{"钩子": true, …九项}}, "issues": [{{"t": "00:21", "dim": "画面", "text": "图注 7 号字，手机上看不清", "file": "scenes/scene_04.html", "quote": ""}}]}}
全部达标 pass 才是 true。只挑真问题，同一个问题只写一次，最多 8 条。"""


async def _say(root: Path, wid: str, text: str, shown: str, *, isolated: bool = False) -> str:
    from . import resident
    r = await resident.say(text, pp=str(root), wid=wid, shown=shown, isolated=isolated)
    return str(r.get("job") or "")


async def run_step(raw_path: str, sid: str, note: str = "", *, quiet: bool = False) -> dict:
    """「做这一步」：交给这一步的负责人；小样和成片直接渲染，不用队员。"""
    from . import project
    root = project.resolve_project(raw_path)
    if not enabled(root):
        raise ValueError("这个项目没有出片流程")
    step = BY_ID.get(sid)
    if not step:
        raise ValueError(f"没有这一步：{sid}")
    d = load(root)
    d.setdefault("errors", {}).pop(sid, None)
    save(root, d)
    if sid in ("draft", "final"):
        return await start_render(str(root), "draft" if sid == "draft" else "final")
    wid = owner(d, step)
    if sid == "review":
        last = latest_draft(root)
        if not last:
            raise ValueError("还没有小样")
        v = version_of(last)
        text = REVIEW_PROMPT.format(v=v, draft=last.relative_to(root).as_posix())
        job = await _say(root, wid, text, f"审第 {v} 版小样", isolated=True)
    else:
        job = await _say(root, wid, step_prompt(root, step, note), f"做第 {STEPS.index(step) + 1} 步：{step.title}"
                         + (f"\n{note.strip()}" if note.strip() and not quiet else ""))
    d = load(root)
    d["running"] = {"step": sid, "job": job, "wid": wid, "kind": "step", "at": _now()}
    save(root, d)
    _changed(str(root))
    return {"ok": True, "job": job}


def _product_mtime(root: Path, sid: str) -> float:
    st = status(str(root)) or {}
    row = next((r for r in st.get("steps") or [] if r["id"] == sid), None)
    return max(((root / f).stat().st_mtime for f in (row or {}).get("files") or [] if (root / f).exists()), default=0.0)


async def approve(raw_path: str, sid: str, *, go_next: bool = True) -> dict:
    """「就按这个」：记下这一步定了；下一步还没做就接着做。审片这一步是「我拍板放行」。"""
    from . import project
    root = project.resolve_project(raw_path)
    step = BY_ID.get(sid)
    if not step or not enabled(root):
        raise ValueError("没有这一步")
    if sid == "style" and not (root / "style.md").is_file():  # 「就按这个」= 用剪辑师推荐的那个
        cands = _raw_cands(root)
        if not cands:
            raise ValueError("还没有候选风格")
        from . import styles
        styles.apply(root, str(cands[0]["id"]))
    d = load(root)
    d.setdefault("ok", {})[sid] = max(_now(), _product_mtime(root, sid))
    d.setdefault("errors", {}).pop(sid, None)
    save(root, d)
    _changed(str(root))
    nxt = _next_todo(root, sid) if go_next else None
    if nxt and nxt != "final":  # 成片要主人自己点「出成片」
        await run_step(str(root), nxt, ok_note(step.title, style=_chosen_name(root) if sid == "style" else ""), quiet=True)
    return {"ok": True, "next": nxt or ""}


def ok_note(title: str, words: str = "", *, style: str = "") -> str:
    """上一步定了：告诉下一步的人主人认了哪版，免得又停下来问选哪个。只给队员看，不进对话。"""
    if style:
        return f"风格定了：{style}，规则在 style.md。"
    said = f"（原话：{words.strip()}）" if words.strip() else ""
    return f"上一步「{title}」我看过了，就按这个{said}；里面给了几个备选的，用推荐的那个，不用再问我。"


def _chosen_name(root: Path) -> str:
    from . import styles
    sid = styles.chosen(root)
    return ((styles.get(sid) or {}).get("name") or sid) if sid else ""


def _next_todo(root: Path, after: str) -> str | None:
    st = status(str(root)) or {}
    ids = [s.id for s in STEPS]
    i = ids.index(after)
    for r in st.get("steps", [])[i + 1:]:
        if r["state"] in ("todo", "stale"):
            return r["id"]
        if r["state"] in ("wait", "bad", "running", "error"):
            return None
    return None


def set_owner(raw_path: str, sid: str, wid: str) -> dict:
    from . import project
    from .workers import registry
    root = project.resolve_project(raw_path)
    if sid not in BY_ID or not enabled(root):
        raise ValueError("没有这一步")
    if not registry.get(wid):
        raise ValueError(f"找不到队员：{wid}")
    d = load(root)
    d.setdefault("owners", {})[sid] = wid
    save(root, d)
    _changed(str(root))
    return {"ok": True}


# ---------- 审片不过：交给队员改 ----------
def _step_for_file(rel: str) -> str:
    for key, sid in FILE_STEP:
        if key in rel:
            return sid
    return "scenes"


def rework_plan(root: Path, review: dict) -> list[tuple[str, str]]:
    """把不过的条目按负责人分组，写成要说的话；先改稿和分镜（内容），再改配音和镜头。"""
    d = load(root)
    groups: dict[str, list[dict]] = {}
    for it in review.get("issues") or []:
        sid = _step_for_file(str(it.get("file") or ""))
        wid = owner(d, BY_ID[sid])
        groups.setdefault(wid, []).append(it)
    order = sorted(groups, key=lambda w: 0 if any(_step_for_file(str(i.get("file") or "")) in
                                                     ("brief", "research", "angles", "script", "storyboard")
                                                     for i in groups[w]) else 1)
    out = []
    v = review.get("version")
    for wid in order:
        lines = [f"第 {v} 版小样审片没过，下面几条归你改（审片单：审片单_v{v}.md）："]
        for it in groups[wid]:
            q = f"（原文：{it['quote']}）" if it.get("quote") else ""
            lines.append(f"- {it.get('t', '')} {it.get('dim', '')}：{it.get('text')} → `{it.get('file', '')}`{q}")
        lines.append("改完说一句改了什么。旁白稿改了的话，同步改 storyboard.json 里对应的旁白句；"
                     "配音要跟着变的，重合成 audio/narration 并更新 subtitles.srt 和分镜时长。不要出小样，Yip 会自己出。")
        out.append((wid, "\n".join(lines)))
    return out


async def rework(raw_path: str, *, auto: bool = False) -> dict:
    """「交给队员改」：按文件分给负责人，一个接一个改；都改完自动出下一版小样再审。"""
    from . import annotations, project
    root = project.resolve_project(raw_path)
    last = latest_draft(root)
    r = review_of(root, version_of(last)) if last else None
    if not r or r["pass"]:
        raise ValueError("这一版没有要改的")
    if not auto:
        d = load(root)
        d["rounds"] = 0
        save(root, d)
        for it in r["issues"]:  # 写成批注：在稿子的「审阅」里也看得到，改完能核销
            rel = str(it.get("file") or "")
            if it.get("quote") and rel.endswith((".md", ".json")) and (root / rel).exists():
                try:
                    annotations.add_item(str(root), rel, quote=str(it["quote"]),
                                         comment=f"{it.get('dim', '')}：{it.get('text')}", author="审片员")
                except ValueError:
                    pass
    plan = rework_plan(root, r)
    d = load(root)
    d["running"] = {"step": "review", "kind": "rework", "queue": [list(x) for x in plan[1:]], "job": "",
                    "v": version_of(last), "at": _now()}
    save(root, d)
    wid, text = plan[0]
    job = await _say(root, wid, text, f"按第 {version_of(last)} 版审片单改")
    d = load(root)
    d["running"]["job"] = job
    d["running"]["wid"] = wid
    save(root, d)
    _changed(str(root))
    return {"ok": True, "job": job}


# ---------- 驻场一轮做完：接着往下走 ----------
async def on_turn_done(kid: dict, main: dict) -> None:
    pp = main.get("project_path") or ""
    if not pp:
        return
    root = Path(pp)
    if not enabled(root):
        return
    d = load(root)
    run = d.get("running") or {}
    if not run or run.get("job") != main.get("id"):
        _changed(pp)  # 「改一下」这类不归流程管的一轮：做完也让流程页刷新，卡片别停在「正在做」
        return
    ok = kid.get("status") == "done"
    sid = run.get("step") or ""
    if run.get("kind") == "fix":  # 修好了：再做一遍出错的那一步
        d["running"] = None
        save(root, d)
        _changed(pp)
        if ok:
            await run_step(pp, sid)
        return
    if not ok:
        d["running"] = None
        if kid.get("status") != "cancelled":
            d.setdefault("errors", {})[sid] = (kid.get("note") or "没做成").removeprefix("出错了：")[:120]
        save(root, d)
        _changed(pp)
        return
    if run.get("kind") == "rework":
        queue = run.get("queue") or []
        if queue:
            wid, text = queue[0]
            job = await _say(root, wid, text, "接着按审片单改")
            d["running"] = {**run, "queue": queue[1:], "job": job, "wid": wid}
            save(root, d)
            _changed(pp)
            return
        d["running"] = None
        now = _now()
        for s in STEPS[:STEPS.index(BY_ID["draft"])]:  # 按审片单改过的稿和镜头，算主人认过的，不再停下来等看
            if _product_mtime(root, s.id):
                d.setdefault("ok", {})[s.id] = now
        save(root, d)
        _changed(pp)
        await start_render(pp, "draft", then_review=True)
        return
    d["running"] = None
    step = BY_ID.get(sid)
    missing = ""
    if step and sid == "review":
        last = latest_draft(root)
        if not last or not review_of(root, version_of(last)):
            missing = f"审片单_v{version_of(last) if last else 1}.md 和 .yip/review_v{version_of(last) if last else 1}.json"
    elif step and sid == "style":
        if not any((root / "style_frames" / f"{c['id']}.html").is_file() for c in _raw_cands(root)):
            missing = f"{CANDS} 和样帧页面 style_frames/<风格>.html"
    elif step and not _matches(root, step, d.get("seeded") or {}):
        missing = "、".join(step.products)
    if missing:  # 说做完了却没写出这一步的产物：停下，不往下走
        d.setdefault("errors", {})[sid] = f"没写出 {missing}"
    save(root, d)
    _changed(pp)
    if not step or missing:
        return
    if sid == "review":
        await _after_review(root)
    elif sid == "style":
        await render_style_frames(root)
    elif step.gate == "auto":
        nxt = _next_todo(root, sid)
        if nxt:
            await run_step(pp, nxt)


async def _after_review(root: Path) -> None:
    """审完：全过清零；在「交给队员改」开的循环里还有轮数就接着改，转满了停下等主人。"""
    last = latest_draft(root)
    r = review_of(root, version_of(last)) if last else None
    d = load(root)
    rounds = int(d.get("rounds") or 0)
    if not r or r["pass"] or rounds == 0:
        if rounds:
            d["rounds"] = 0
            save(root, d)
        return
    if rounds < AUTO_ROUNDS:
        await rework(str(root), auto=True)
        return
    d["rounds"] = 0
    save(root, d)
    events.message(None, "assistant", f"自动改了 {AUTO_ROUNDS} 轮，第 {version_of(last)} 版还有 "
                   f"{len(r['issues'])} 条没过，你看一眼审片单再定", project_path=str(root), kind="pipeline")


# ---------- 渲染 ----------
async def start_render(raw_path: str, tier: str, *, then_review: bool = False) -> dict:
    """出小样 / 出成片：后台渲染，进度推到流程页；小样出完接着审片。"""
    from . import project, render
    root = project.resolve_project(raw_path)
    key = str(root)
    if RENDERS.get(key) and not RENDERS[key].get("error") and not RENDERS[key].get("finished"):
        raise ValueError("正在渲染，等这一版出完")
    sid = "draft" if tier == "draft" else "final"
    RENDERS[key] = {"step": sid, "tier": tier, "done": 0, "total": 0, "scene": "", "scenes": [], "eta": 0}
    d = load(root)
    d.setdefault("errors", {}).pop(sid, None)
    if then_review:
        d["rounds"] = int(d.get("rounds") or 0) + 1
    save(root, d)
    _changed(key)

    last_push = [0.0]

    def progress(p: dict) -> None:
        RENDERS[key].update(p)
        if time.time() - last_push[0] > 0.5:
            last_push[0] = time.time()
            _changed(key)

    async def go() -> None:
        try:
            out = await render.render(root, tier=tier, on_progress=progress)
        except Exception as e:  # noqa: BLE001 — 渲染出错写进这一步，点「交给剪辑师」修
            busy = RENDERS.pop(key, None) or {}
            dd = load(root)
            if isinstance(e, render.RenderError):  # 自己写的原因本来就是一句人话
                why = str(e)[:200]
            else:  # 浏览器、ffmpeg 的原始报错进日志，界面上只说一句
                logging.getLogger("yip.pipeline").warning("渲染失败 %s：%s", key, e)
                why = f"渲染失败：浏览器在 {busy.get('scene') or '某个镜头'} 出错，再试一次通常就好"
            dd.setdefault("errors", {})[sid] = why
            save(root, dd)
            _changed(key)
            return
        RENDERS.pop(key, None)
        _changed(key)
        rel = out.relative_to(root).as_posix()
        events.message(None, "assistant", f"{'小样' if tier == 'draft' else '成片'}出好了：{rel}", project_path=key,
                       kind="pipeline", files=[rel])
        if tier == "draft":
            await run_step(key, "review")

    asyncio.create_task(go())
    return {"ok": True, "render": tier}


async def fix_error(raw_path: str, sid: str) -> dict:
    """渲染或这一步出错：把错误原样交给负责人修，修好再做一遍这一步。"""
    from . import project
    root = project.resolve_project(raw_path)
    d = load(root)
    err = (d.get("errors") or {}).get(sid) or ""
    step = BY_ID[sid]
    wid = owner(d, step)
    text = (f"出片流程第 {STEPS.index(step) + 1} 步「{step.title}」出错了：{err}\n"
            "找到原因修好（多半是某个镜头页面或分镜写得不对），修好说一句改了什么。不要自己出小样。")
    job = await _say(root, wid, text, f"修第 {STEPS.index(step) + 1} 步：{step.title}")
    d.setdefault("errors", {}).pop(sid, None)
    d["running"] = {"step": sid, "job": job, "wid": wid, "kind": "fix", "at": _now()}
    save(root, d)
    _changed(str(root))
    return {"ok": True, "job": job}


# ---------- 对话里说「就按这个」 ----------
async def route_text(text: str, pp: str) -> dict | None:
    if not pp or not GO.match(text.strip()):
        return None
    root = Path(pp)
    if not enabled(root):
        return None
    st = status(pp) or {}
    waiting = next((r for r in st.get("steps") or [] if r["state"] in ("wait", "stale")), None)
    if not waiting or waiting["gate"] == "review":
        return None
    events.message(None, "user", text, project_path=pp)
    await approve(pp, waiting["id"], go_next=False)
    nxt = BY_ID.get(_next_todo(Path(pp), waiting["id"]) or "")
    go = nxt and nxt.id != "final"
    say = f"{waiting['title']}定了" + (f"，接着做{nxt.title}" if go else "")
    events.message(None, "assistant", say, project_path=pp, kind="pipeline")
    if go:
        await run_step(pp, nxt.id, ok_note(waiting["title"], text, style=_chosen_name(Path(pp)) if waiting["id"] == "style" else ""),
                       quiet=True)
    return {"kind": "pipeline", "step": waiting["id"]}

