"""一句话出片（v19）：搭骨架、按文件推状态、关口、过时、审片不过分给谁改、对话里说「就按这个」、渲染。"""
import asyncio
import json
import shutil
import time
import uuid
from pathlib import Path

import pytest

from server import pipeline, project


def _mk(fresh_db, **kw) -> Path:
    r = project.create_project("做一条抖音科普：合肥今年冬天为什么这么暖", name=f"暖冬{uuid.uuid4().hex[:6]}",
                               pipeline={"aspect": kw.get("aspect", "9:16"), "duration": 60})
    return Path(r["project"]["path"])


def _touch(p: Path, text: str = "x") -> None:
    time.sleep(0.02)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, "utf-8")


def _state(root: Path) -> dict:
    return {r["id"]: r["state"] for r in pipeline.status(str(root))["steps"]}


ran_notes: list[str] = []


@pytest.fixture
def no_run(monkeypatch):
    ran_notes.clear()
    ran = []

    async def fake(pp, sid, note="", quiet=False):
        ran.append(sid)
        ran_notes.append(note)
        return {"ok": True}
    monkeypatch.setattr(pipeline, "run_step", fake)
    return ran


def test_guess_wants_pipeline():
    assert project.guess("做一条抖音科普：合肥今年冬天为什么这么暖")["pipeline"]
    assert not project.guess("把录好的口播素材粗剪一下")["pipeline"]
    assert not project.guess("写一篇公众号文章")["pipeline"]


def test_scaffold_keeps_existing_files(fresh_db, tmp_path):
    (tmp_path / "旁白稿.md").write_text("我自己写的", "utf-8")
    pipeline.scaffold(tmp_path, topic="暖冬")
    assert (tmp_path / "旁白稿.md").read_text("utf-8") == "我自己写的"
    for d in ("scenes", "audio", "drafts", "final"):
        assert (tmp_path / d).is_dir()
    assert "暖冬" in (tmp_path / "brief.md").read_text("utf-8")


def test_new_project_is_media_with_pipeline(fresh_db):
    root = _mk(fresh_db)
    info = project.open_project(str(root))["project"]
    assert info["kind"] == "media"
    assert info["pipeline"]["current"] == "brief", "骨架里的 brief 是模板，还没人动过"
    assert info["pipeline"]["steps"][0]["state"] == "todo"
    assert "video-reviewer" in info["squad"]


def test_gate_states_and_stale(fresh_db, no_run):
    root = _mk(fresh_db)
    _touch(root / "brief.md", "# 立项\n目标：看完想转发")
    assert _state(root)["brief"] == "wait"
    asyncio.run(pipeline.approve(str(root), "brief"))
    assert _state(root)["brief"] == "done"
    assert no_run == ["research"], "定了以后接着做下一步"
    _touch(root / "资料来源.md", "- 要点")
    assert _state(root)["research"] == "done", "查资料不用等你看"
    _touch(root / "拆题.md", "钩子 1")
    asyncio.run(pipeline.approve(str(root), "angles", go_next=False))
    assert _state(root)["angles"] == "done"
    _touch(root / "brief.md", "# 立项\n改了目标")
    assert _state(root)["angles"] == "stale", "上游改过，下游标「过时」"
    asyncio.run(pipeline.approve(str(root), "angles", go_next=False))
    assert _state(root)["angles"] == "done", "主人说就按这个，过时也算数"


def test_review_bad_and_rework_plan(fresh_db):
    root = _mk(fresh_db)
    _touch(root / "drafts" / "v1_720p.mp4", "fake")
    _touch(root / "审片单_v1.md", "# 审片单")
    issues = [{"t": "00:21", "dim": "画面", "text": "字太小", "file": "scenes/scene_04.html"},
              {"t": "00:02", "dim": "钩子", "text": "第一句是铺垫", "file": "旁白稿.md", "quote": "大家好"}]
    _touch(root / ".yip" / "review_v1.json", json.dumps({"version": 1, "pass": False, "issues": issues}))
    st = pipeline.status(str(root))
    row = next(r for r in st["steps"] if r["id"] == "review")
    assert row["state"] == "bad" and len(row["review"]["issues"]) == 2
    assert st["drafts"][0]["review"]["fails"] == 2
    plan = pipeline.rework_plan(root, pipeline.review_of(root, 1))
    assert [w for w, _ in plan] == ["content-writer", "video-editor"], "先改稿，再改镜头"
    assert "scene_04" in plan[1][1] and "大家好" in plan[0][1]


def test_review_pass_needs_no_issues(fresh_db):
    root = _mk(fresh_db)
    _touch(root / "drafts" / "v1_720p.mp4", "fake")
    _touch(root / "审片单_v1.md", "# 审片单")
    _touch(root / ".yip" / "review_v1.json", json.dumps({"version": 1, "pass": True, "issues": []}))
    assert _state(root)["review"] == "done"
    _touch(root / "drafts" / "v2_720p.mp4", "fake")
    assert _state(root)["review"] == "todo", "新一版小样还没审"


def test_owner_swap(fresh_db):
    root = _mk(fresh_db)
    pipeline.set_owner(str(root), "script", "copyeditor")
    row = next(r for r in pipeline.status(str(root))["steps"] if r["id"] == "script")
    assert row["owner"] == "copyeditor" and row["owner_name"] == "审校编辑"
    with pytest.raises(ValueError):
        pipeline.set_owner(str(root), "script", "nobody")


def test_go_in_chat_approves_waiting_step(fresh_db, no_run):
    root = _mk(fresh_db)
    _touch(root / "brief.md", "# 立项\n好了")
    assert asyncio.run(pipeline.route_text("今天天气不错", str(root))) is None
    got = asyncio.run(pipeline.route_text("就按这个", str(root)))
    assert got and got["step"] == "brief" and _state(root)["brief"] == "done"
    assert "推荐的那个" in ran_notes[-1], "定了以后下一步照推荐的做，不再停下来问"


def test_step_prompt_carries_skill_section(fresh_db):
    root = _mk(fresh_db)
    txt = pipeline.step_prompt(root, pipeline.BY_ID["script"])
    assert "开头 5 秒" in txt and "竖屏 9:16" in txt and "只做这一步" in txt


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="没有 ffmpeg")
def test_render_draft_caches_and_never_overwrites(tmp_path):
    from server import render, verify
    if not verify.browser():
        pytest.skip("没有 Chrome")
    (tmp_path / "scenes").mkdir()
    (tmp_path / "scenes" / "scene_01.html").write_text(
        "<html><body style='margin:0;width:1080px;height:1920px;background:#234'>"
        "<div style='font-size:120px;color:#fff;animation:a 1s both'>暖</div>"
        "<style>@keyframes a{from{opacity:0}to{opacity:1}}</style></body></html>", "utf-8")
    (tmp_path / "storyboard.json").write_text(json.dumps({"scenes": [{"id": "s01", "dur": 0.5}]}), "utf-8")
    (tmp_path / "subtitles.srt").write_text("1\n00:00:00,000 --> 00:00:00,500\n很【暖】\n", "utf-8")
    seen = []
    a = asyncio.run(render.render(tmp_path, tier="draft", on_progress=seen.append))
    assert a.name == "v1_720p.mp4" and seen and seen[-1]["total"] == 12
    seen.clear()
    b = asyncio.run(render.render(tmp_path, tier="draft", on_progress=seen.append))
    assert b.name == "v2_720p.mp4" and a.exists(), "小样另存，不覆盖上一版"
    assert seen[-1]["total"] == 0, "没改过的镜头用缓存"
    assert asyncio.run(verify.check_video(b)) == []


def test_step_without_product_stops_with_error(fresh_db, no_run):
    """队员说做完了却没写出这一步的产物：标出错停下，不自动往下走。"""
    root = _mk(fresh_db)
    d = pipeline.load(root)
    d["running"] = {"step": "research", "job": "m1", "kind": "step"}
    pipeline.save(root, d)
    asyncio.run(pipeline.on_turn_done({"status": "done"}, {"id": "m1", "project_path": str(root)}))
    assert _state(root)["research"] == "error" and no_run == []
    assert "资料来源.md" in pipeline.load(root)["errors"]["research"]
    _touch(root / "资料来源.md", "- 要点")
    d = pipeline.load(root)
    d["errors"] = {}
    d["running"] = {"step": "research", "job": "m2", "kind": "step"}
    pipeline.save(root, d)
    asyncio.run(pipeline.on_turn_done({"status": "done"}, {"id": "m2", "project_path": str(root)}))
    assert no_run == ["angles"], "查资料是自动关口：写出来了就接着拆题"


def test_style_step_candidates_then_choose(fresh_db, no_run):
    """剪辑师写了候选和样帧页面：等主人挑；「就按这个」= 推荐的那个；分镜跟着风格走。"""
    from server import styles
    root = _mk(fresh_db)
    assert len(styles.all_styles()) >= 8 and all(s["frame"] for s in styles.all_styles() if s["builtin"])
    txt = pipeline.step_prompt(root, pipeline.BY_ID["style"])
    assert "thermal-news" in txt and "候选.json" in txt
    _touch(root / "style_frames" / "night-zoom.html", "<html></html>")
    _touch(root / "style_frames" / "候选.json", json.dumps([{"id": "night-zoom", "why": "亲切"}, {"id": "thermal-news"}]))
    _touch(root / "style_frames" / "night-zoom.png", "png")
    row = next(r for r in pipeline.status(str(root))["steps"] if r["id"] == "style")
    assert row["state"] == "wait" and [c["id"] for c in row["candidates"]] == ["night-zoom", "thermal-news"]
    assert row["candidates"][0]["frame"] == "style_frames/night-zoom.png"
    asyncio.run(pipeline.approve(str(root), "style", go_next=False))
    assert styles.chosen(root) == "night-zoom" and _state(root)["style"] == "done"
    _touch(root / "storyboard.json", json.dumps({"scenes": []}))
    asyncio.run(pipeline.approve(str(root), "storyboard", go_next=False))
    asyncio.run(pipeline.choose_style(str(root), "lineart-section", go_next=False))
    assert styles.chosen(root) == "lineart-section"
    assert _state(root)["storyboard"] == "stale", "换了风格，分镜标「上游改过」"
    assert "style.md" in pipeline.step_prompt(root, pipeline.BY_ID["scenes"])


def test_style_turn_without_candidates_is_error(fresh_db, no_run):
    root = _mk(fresh_db)
    d = pipeline.load(root)
    d["running"] = {"step": "style", "job": "m1", "kind": "step"}
    pipeline.save(root, d)
    asyncio.run(pipeline.on_turn_done({"status": "done"}, {"id": "m1", "project_path": str(root)}))
    assert _state(root)["style"] == "error"


def test_asset_ledger_cap_and_mine(fresh_db, monkeypatch):
    """生成有上限，按素材账本数；主人拖进来的记成主人提供；格子上标出 AI 和许可待确认。"""
    from types import SimpleNamespace
    from server.tools import ToolError, media as t_media, video as t_video
    root = _mk(fresh_db)
    d = pipeline.load(root)
    d["gen_cap"] = {"image": 1, "video": 0}
    pipeline.save(root, d)
    monkeypatch.setattr(t_video, "pipeline_root", lambda ctx: root)
    (root / "assets").mkdir(exist_ok=True)
    _touch(root / "assets" / "s01_ai.png", "p")
    t_media._gen_log(SimpleNamespace(), root, [root / "assets" / "s01_ai.png"], "image", "热像城市", "x", [])
    with pytest.raises(ToolError):
        t_media._gen_guard(SimpleNamespace(), "image")
    with pytest.raises(ToolError):
        t_media._gen_guard(SimpleNamespace(), "video")
    _touch(root / "assets" / "s02_湖.jpg", "j")
    t_video.log_asset(root, {"file": "assets/s02_湖.jpg", "ai": False, "shot": "s02", "license": "待确认", "license_ok": False})
    _touch(root / "assets" / "s03_我的.jpg", "j")
    pipeline.asset_mine(str(root), "assets/s03_我的.jpg")
    got = {a["rel"]: a for a in pipeline.asset_list(root)}
    assert got["assets/s01_ai.png"]["ai"] and got["assets/s02_湖.jpg"]["check"] and not got["assets/s03_我的.jpg"]["check"]
    assert "最多生成" in pipeline.step_prompt(root, pipeline.BY_ID["assets"])


def test_scene_cache_follows_its_assets(tmp_path):
    from server import render
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "a.jpg").write_bytes(b"1")
    page = '<img src="../assets/a.jpg">'
    h1 = render._assets_hash(tmp_path, page)
    assert render._assets_hash(tmp_path, "<div></div>") != h1
    time.sleep(0.02)
    (tmp_path / "assets" / "a.jpg").write_bytes(b"22")
    assert render._assets_hash(tmp_path, page) != h1, "换了图，用到它的镜头重渲"


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="没有 ffmpeg")
def test_style_frames_render(tmp_path):
    from server import render, verify
    if not verify.browser():
        pytest.skip("没有 Chrome")
    (tmp_path / "style_frames").mkdir()
    (tmp_path / "style_frames" / "x.html").write_text(
        "<html><body style='margin:0;width:1080px;height:1920px;background:#123'>"
        "<script>window.__yip_key=0.5;window.render=t=>{document.body.dataset.t=t}</script></body></html>", "utf-8")
    got = asyncio.run(render.frames(tmp_path, ["style_frames/x.html"], tmp_path / "style_frames"))
    assert got and got[0].name == "x.png" and got[0].stat().st_size > 100


def test_sources_table_from_ledger(tmp_path):
    """存一张就记一行：素材来源.md 的表由账本生成，表外的说明不动。"""
    from server.tools import video as t_video
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "s01_湖.jpg").write_bytes(b"1")
    (tmp_path / "素材来源.md").write_text("# 素材来源\n\ns04 复用 s01 的湖\n", "utf-8")
    t_video.log_asset(tmp_path, {"file": "assets/s01_湖.jpg", "ai": False, "shot": "s01", "source": "https://x",
                                 "license": "CC BY-SA 4.0", "license_ok": True, "author": "某人"})
    text = (tmp_path / "素材来源.md").read_text("utf-8")
    assert "s01_湖.jpg" in text and "CC BY-SA 4.0" in text and "s04 复用 s01 的湖" in text
    (tmp_path / "assets" / "s02_图.png").write_bytes(b"2")
    t_video.log_asset(tmp_path, {"file": "assets/s02_图.png", "ai": True, "kind": "image", "prompt": "热像城市"})
    text = (tmp_path / "素材来源.md").read_text("utf-8")
    assert text.count(t_video.LEDGER_A) == 1 and "生成图 1 张" in text and "s04 复用" in text


def test_busy_worker_does_not_mark_second_step_running(fresh_db, monkeypatch):
    """剪辑师正在跑镜头时，同归剪辑师管的过时小样不能也被标成 running。"""
    root = _mk(fresh_db)
    _touch(root / "scenes" / "scene_01.html", "<html></html>")
    _touch(root / "drafts" / "v1_720p.mp4", "fake")
    _touch(root / "storyboard.json", json.dumps({"scenes": []}))
    d = pipeline.load(root)
    d["running"] = {"step": "scenes", "job": "m1", "kind": "step"}
    pipeline.save(root, d)
    monkeypatch.setattr(pipeline, "_job_alive", lambda job: True)
    monkeypatch.setattr(pipeline, "_busy_workers", lambda pp: {"video-editor"})
    st = _state(root)
    assert st["scenes"] == "running"
    assert st["draft"] == "stale"


def test_empty_media_folder_gets_pipeline(fresh_db, tmp_path):
    """音视频项目、文件夹里没有录好的素材：打开或改成音视频时直接搭上出片流程；有素材的照旧用剪辑工作台。"""
    empty = tmp_path / "02_严打的真相"
    empty.mkdir()
    project.open_project(str(empty))
    info = project.configure_project(str(empty), "media", [])
    assert info["pipeline"] and (empty / "brief.md").is_file()
    assert "严打的真相" in (empty / "brief.md").read_text("utf-8"), "文件夹名去掉编号当选题"
    raw = tmp_path / "口播素材"
    raw.mkdir()
    (raw / "录好的.mp4").write_bytes(b"x")
    info = project.configure_project(str(raw), "media", [])
    assert not info["pipeline"] and not (raw / ".yip" / "pipeline.json").exists()
    doc = tmp_path / "资料"
    doc.mkdir()
    (doc / "a.docx").write_bytes(b"x")
    assert not project.configure_project(str(doc), "auto", [])["pipeline"], "别的类型不动"
    k = tmp_path / "改类型"
    k.mkdir()
    project.open_project(str(k))
    assert project.set_project_kind(str(k), "media")["pipeline"]


def test_guess_pipeline_wider_words():
    assert project.guess("严打的真相，做个视频讲清楚")["pipeline"]
    assert project.guess("做个视频科普一下厄尔尼诺")["pipeline"]
    assert not project.guess("把录好的口播素材粗剪一下")["pipeline"]


def test_genre_guess_and_brief(fresh_db, tmp_path):
    """片型：发布 / 演示 / 科普；发布片和演示片也走出片流程，brief 里多两行产品和录屏。"""
    assert pipeline.guess_genre("做一条新功能发布视频") == "launch"
    assert pipeline.guess_genre("把下单录屏做成实操教程") == "demo"
    assert pipeline.guess_genre("合肥冬天为什么这么暖") == "explain"
    g = project.guess("给 Yip 的新功能做个发布视频")
    assert g["kind"] == "media" and g["pipeline"] and g["genre"] == "launch"
    g = project.guess("把录好的录屏剪成使用教程")
    assert g["pipeline"] and g["genre"] == "demo"
    pipeline.scaffold(tmp_path, topic="新功能发布视频")
    text = (tmp_path / "brief.md").read_text("utf-8")
    assert "片型：发布" in text and "产品：" in text and "录屏：" in text
    assert pipeline.load(tmp_path)["genre"] == "launch"
    assert "发布片" in pipeline.step_prompt(tmp_path, pipeline.BY_ID["script"])


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="没有 ffmpeg")
def test_recording_scan_and_trim(tmp_path, monkeypatch):
    import subprocess
    from server.tools import Ctx, video as t_video
    rec = tmp_path / "rec.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "color=c=white:s=320x568:d=4", "-vf",
                    "drawbox=x=200:y=30:w=80:h=30:color=blue:t=fill:enable='between(t,2,4)'",
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", str(rec)], check=True)
    monkeypatch.setattr(t_video, "pipeline_root", lambda ctx: tmp_path)

    async def no_hear(*a, **k):
        raise RuntimeError("测试里不转写")
    from server import caps
    monkeypatch.setattr(caps, "run", no_hear)
    ctx = Ctx("t", "m", "video-editor", tmp_path)
    rep = asyncio.run(t_video.scan_recording(ctx, "rec.mp4"))
    assert "小地方变了" in rep and "00:02" in rep
    out = asyncio.run(t_video.trim_recording(ctx, "rec.mp4", [[0, 1], [1.8, 3]], "s04_新建.mp4", "s04", speed=2))
    assert "assets/s04_新建.mp4" in out and (tmp_path / "assets" / "s04_新建.mp4").is_file()
    row = next(r for r in t_video.ledger(tmp_path) if r["file"] == "assets/s04_新建.mp4")
    assert row["license"] == "主人提供" and "rec.mp4" in row["source"]
