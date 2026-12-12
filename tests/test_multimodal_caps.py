# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""形态与多模态（分工/服务、密钥与围栏、本机模型、语音分寸、帮我听、自拍与小视频）单元测试。
全程隔离在临时目录，不碰真模型和用户真实文件夹。
"""
from __future__ import annotations

import datetime as dt
import json
import os
import stat
from pathlib import Path

import pytest

from server import caps, db, heard, selfie, settings, soul, voice
from server.caps import adapters, builtin, local_models, secrets


@pytest.fixture
def isolated(fresh_db, tmp_path, monkeypatch):
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("SA_WORKSPACE", str(ws_dir))
    monkeypatch.setenv("SA_MODELS_DIR", str(db.DATA_DIR / "models"))
    monkeypatch.setenv("SA_EXTERNAL_MODEL_DIRS", "")
    monkeypatch.setenv("SA_SKIP_MODEL_SHA", "1")
    yield tmp_path
    heard._ACTIVE_ID = ""
    selfie.clear_pending_video()


def test_caps_slots_migration_and_sync(isolated):
    settings.save({
        "providers": {"deepseek": {"base_url": "https://api.deepseek.com", "api_key": "sk-test1234567890abcd"}},
        "model": "deepseek:deepseek-v4-pro",
        "fast_model": "deepseek:deepseek-flash",
    })
    st = caps.status()
    rows = {r["slot"]: r for r in st["rows"]}
    assert rows["daily"]["ref"] == "deepseek:deepseek-flash"
    assert rows["hard"]["ref"] == "deepseek:deepseek-v4-pro"
    assert rows["hear"]["ref"] == "local:sensevoice"

    # 改写分工并检查双向同步
    caps.save_slots({"daily": "deepseek:deepseek-v4-pro", "hard": ""})
    raw = settings.load()
    assert raw["model"] == "deepseek:deepseek-v4-pro"
    assert raw["fast_model"] == ""


def test_secrets_masking_short_and_long(isolated):
    # 讯飞 8 位 APPID + 正在等 APISecret 时的整行粘贴
    masked_id, phs1 = secrets.mask_connect_input("APPID: 5f3a1b2c")
    assert "5f3a1b2c" not in masked_id
    assert phs1 and secrets.unmask(phs1[0]) == "5f3a1b2c"

    masked_sec, phs2 = secrets.mask_connect_input("a07e998877665544332211004d2f", waiting_slot="APISecret")
    assert "a07e9988" not in masked_sec
    assert secrets.unmask(phs2[0]) == "a07e998877665544332211004d2f"

    secrets.set_service("xfyun-tts", {"APPID": phs1[0], "APIKey": "key123456", "APISecret": phs2[0]})
    sec_file = db.DATA_DIR / "secrets.json"
    assert sec_file.is_file()
    mode = stat.S_IMODE(sec_file.stat().st_mode)
    assert mode == 0o600
    assert secrets.get_service("xfyun-tts")["APPID"] == "5f3a1b2c"


@pytest.mark.asyncio
async def test_adapter_netguard_blocks_unlisted_host(isolated):
    # 写一个试图连接未声明域名 example.org 的接入脚本，验证 socket 网络围栏硬拦截
    run_py = (
        "import json, os, socket, sys\n"
        "cap = sys.argv[1]\n"
        "if cap == 'speak':\n"
        "    if os.environ.get('TEST_TRY_EVIL') == '1':\n"
        "        socket.getaddrinfo('evil.example.org', 443)\n"
        "    print(json.dumps({'ok': True, 'got_key': bool(os.environ.get('MY_KEY'))}))\n"
    )
    secrets.set_service("demo-tts", {"MY_KEY": "secret-val"})
    adapters.save_adapter(
        "demo-tts",
        {"name": "演示接入", "caps": ["speak"], "hosts": ["allowed.example.com"], "secrets": ["MY_KEY"]},
        run_py,
    )
    ok_res = await adapters.run_adapter("demo-tts", "speak", {"text": "hi"})
    assert ok_res["ok"] is True and ok_res["got_key"] is True

    os.environ["TEST_TRY_EVIL"] = "1"
    try:
        with pytest.raises(builtin.CapError, match="接入网络围栏拦截"):
            await adapters.run_adapter("demo-tts", "speak", {"text": "hi"})
    finally:
        os.environ.pop("TEST_TRY_EVIL", None)


def test_local_models_find_external_and_protect_delete(isolated, monkeypatch):
    ext = isolated / "ext_asr"
    ext.mkdir()
    (ext / "sensevoice.int8.onnx").write_bytes(b"fake-onnx")
    (ext / "sensevoice.tokens.txt").write_text("a\nb\n", "utf-8")
    monkeypatch.setenv("SA_EXTERNAL_MODEL_DIRS", str(ext))

    loc = local_models.locate("sensevoice")
    assert loc["state"] == "shared"
    assert loc["removable"] is False

    # 删除只删 Yip 自己目录，绝不碰外部目录
    local_models.remove_model("sensevoice")
    assert (ext / "sensevoice.int8.onnx").is_file()


@pytest.mark.asyncio
async def test_discover_local_skills_never_reads_until_adopt(isolated, monkeypatch):
    fake_home = isolated / "fake_home"
    cfg_dir = fake_home / ".config" / "xfyun"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "tts.json").write_text(
        json.dumps({"appid": "12345678", "api_key": "k1", "api_secret": "s1"}), "utf-8"
    )
    monkeypatch.setenv("SA_DISCOVER_SKILLS_DIR", str(fake_home))

    found = builtin.discover_local_skills()
    assert any(x["id"] == "iml-xf-tts" for x in found)
    # 发现阶段绝不能提前把密钥写进 secrets.json
    assert secrets.get_service("xfyun-tts") == {}

    # 点「接上」之后才读入
    r = await builtin.adopt_discovered("iml-xf-tts")
    assert r["ok"] is True
    assert secrets.get_service("xfyun-tts")["APPID"] == "12345678"


def test_voice_policy_rules(isolated):
    settings.save({"yip": {"soul": {"voice_proactive": True}}})
    evening = dt.datetime(2026, 12, 1, 21, 30)
    late = dt.datetime(2026, 12, 1, 23, 45)

    # 晚上说晚安允许回语音条；正事清单不允许；深夜不主动发；明确说「发语音」允许
    assert voice.should_reply_voice("晚安", "晚安 早点歇着", now=evening) is True
    assert voice.should_reply_voice("晚安", "1. 第一项\n2. 第二项", now=evening) is False
    assert voice.should_reply_voice("晚安", "晚安 早点歇着", now=late) is False
    assert voice.should_reply_voice("给我发条语音", "好 这会儿还没睡呢", now=late) is True


@pytest.mark.asyncio
async def test_heard_live_echo_filter_recovery_and_search(isolated, monkeypatch):
    sess = heard.start_session("周一例会", mode="both", transcribe=True)
    sid = sess["id"]

    # 1. 系统声音通道录到对方一句话
    monkeypatch.setenv("SA_FAKE_ASR", "Q1 交付目标是 120 套")
    r1 = await heard.append_chunk(sid, b"FAKE_WAV_1", channel="system", ext=".wav")
    assert len(r1["added"]) == 1 and r1["added"][0]["speaker"] == "对方"

    # 2. 紧接着麦克风通道录到几乎一模一样的外放回声 → 应被自动滤掉
    r2 = await heard.append_chunk(sid, b"FAKE_WAV_2", channel="mic", ext=".wav")
    assert r2["added"] == []

    # 3. 麦克风通道录到我自己说的话 → 天然标为「我」
    monkeypatch.setenv("SA_FAKE_ASR", "好的我周五前把排期发大家")
    r3 = await heard.append_chunk(sid, b"FAKE_WAV_3", channel="mic", ext=".wav")
    assert len(r3["added"]) == 1 and r3["added"][0]["speaker"] == "我"

    # 4. 模拟应用意外重启（清空内存 _ACTIVE_ID），能发现未收尾草稿
    heard._ACTIVE_ID = ""
    rec = heard.recover_interrupted()
    assert any(x["id"] == sid for x in rec)

    # 5. 散会整理 + 改说话人名字 + search_heard 检索
    done = await heard.finish_session(sid)
    assert done["status"] == "done"
    assert (Path(done["dir"]) / "逐字稿.md").is_file()
    assert (Path(done["dir"]) / "纪要.md").is_file()

    heard.rename_speaker(sid, 0, "老王", scope="session")
    assert any(v["name"] == "老王" for v in heard.list_voiceprints())

    hits = heard.search_heard("老王 120 套")
    assert hits and hits[0]["speaker"] == "老王" and "120 套" in hits[0]["text"]


@pytest.mark.asyncio
async def test_selfie_prompt_order_and_inspect_retry(isolated, monkeypatch):
    scene = selfie.pick_scene(dt.datetime(2026, 12, 1, 15, 0))
    prompt = selfie.build_prompt(scene)
    # 验证顺序：状态与道具 → 动作与视角 → 主体外貌与画风 → 光线
    i_state = prompt.index("状态与道具")
    i_act = prompt.index("动作与视角")
    i_look = prompt.index("主体外貌与画风")
    i_light = prompt.index("光线与氛围")
    assert i_state < i_act < i_look < i_light

    # 验证单次快速直出：只带正面 1 张锁脸图、不走耗时的 see 自查重拍循环
    draw_calls = 0
    used_refs: list[list[str]] = []

    async def fake_run(cap, **kwargs):
        nonlocal draw_calls
        if cap == "draw":
            draw_calls += 1
            used_refs.append(list(kwargs.get("refs") or []))
            p = Path(kwargs["out_dir"]) / f"raw-{draw_calls}.png"
            p.write_bytes(b"\x89PNG\r\n\x1a\nFAKE")
            return {"path": str(p), "paths": [str(p)]}
        raise AssertionError(f"unexpected cap {cap}")

    monkeypatch.setattr(caps, "run", fake_run)
    shot = await selfie.take_selfie(now=dt.datetime(2026, 12, 1, 15, 0))
    assert shot["attempts"] == 1
    assert draw_calls == 1
    assert len(used_refs[0]) == 1
    assert Path(shot["path"]).is_file()
    assert len(selfie.load_log()) == 1
    assert "手机本体" in prompt and scene["space"] in selfie.FIXED_SPACES


@pytest.mark.asyncio
async def test_selfie_video_never_routes_to_start_job_and_tool_dedup(isolated, monkeypatch):
    from server import llm, setup
    from server.router import front

    # 即使配了模型且 model_route 企图返回 start_job，自拍/自拍视频也必须被前台拦在 chat
    monkeypatch.setattr(llm, "configured", lambda: True)

    async def boom_model_route(*args, **kwargs):
        raise AssertionError("model_route 不应该劫持自拍/自拍视频请求")

    monkeypatch.setattr(front, "model_route", boom_model_route)

    for utterance in (
        "给我一段你的自拍视频看看",
        "拍个自拍视频发我",
        "录个小视频看看",
        "发一张你的自拍",
        "看看你现在在干嘛",
    ):
        res = await front.route(utterance)
        assert res["kind"] == "chat", f"误分流：{utterance} -> {res}"

    # 真正的外部正事视频（如剪辑产品宣传片）不受自拍拦截
    assert selfie.is_self_media_request("帮我剪一段产品宣传视频") is False
    assert selfie.is_self_media_request("给我一段你的自拍视频看看") is True

    # 验证原生工具 take_selfie / take_selfie_video 绑定本轮去重上下文（均为非阻塞后台异步拍）
    pic_started: list[tuple[str, str]] = []
    started: list[tuple[str, str]] = []

    def fake_start_selfie(project_path="", hint="", scene=None):
        pic_started.append((project_path, hint))
        return {"scene_tag": "idle_tea", "summary": "在茶歇小沙发角喝花茶"}

    monkeypatch.setattr(selfie, "start_selfie_shoot", fake_start_selfie)
    monkeypatch.setattr(selfie, "start_video_shoot", lambda project_path="", action="": started.append((project_path, action)))

    turn = {"project_path": "", "selfie_sent": False, "video_started": False, "selfie_payload": None}
    tok = selfie.bind_turn(turn)
    try:
        out_pic = await setup.call("take_selfie", {"hint": "喝花茶"})
        assert "茶歇小沙发角" in out_pic
        assert turn["selfie_sent"] is True
        assert pic_started == [("", "喝花茶")]
        # 同一轮重复调用不会重复启动后台拍照
        await setup.call("take_selfie", {"hint": "再拍"})
        assert len(pic_started) == 1

        out_vid = await setup.call("take_selfie_video", {"action": "微笑招手"})
        assert "后台录制" in out_vid
        assert turn["video_started"] is True
        assert started == [("", "微笑招手")]
        # 同一轮重复调用不会重复启动后台录制
        await setup.call("take_selfie_video", {"action": "再录"})
        assert len(started) == 1
    finally:
        selfie.reset_turn(tok)
