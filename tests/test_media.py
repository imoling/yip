# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""生图、生视频：按设置选后端，Switchboard 的回话里捞出文件，视频按任务号等，OpenAI 兼容接口落盘。"""
import base64
import json
from pathlib import Path

import pytest

from server import media


def _set(fresh_db, **kw):
    (fresh_db / "settings.json").write_text(json.dumps({"providers": {"openai": {"api_key": "k"}}, **kw}), "utf-8")


def test_backend_choice(fresh_db, monkeypatch):
    monkeypatch.setattr(media, "sb_available", lambda: True)
    _set(fresh_db)
    assert media.backend("image") == ("switchboard", "switchboard", "")  # 默认自动
    _set(fresh_db, image_model="", video_model="openai:sora")
    assert media.backend("image") is None and media.why_off("image") == "已关"
    assert media.backend("video") is None and "Switchboard" in media.why_off("video")
    _set(fresh_db, image_model="openai:gpt-image-1")
    assert media.backend("image") == ("openai", "openai", "gpt-image-1")
    monkeypatch.setattr(media, "sb_available", lambda: False)
    _set(fresh_db)
    assert not media.enabled("image") and "没装" in media.why_off("image")


async def test_switchboard_image_and_video(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setattr(media, "sb_available", lambda: True)
    _set(fresh_db)
    calls = []

    async def fake(tool, args, timeout):
        calls.append(tool)
        out = Path(args.get("out_dir") or tmp_path)
        if tool == "generate_image":
            (out / "a.png").write_bytes(b"x")
            return f"已保存 {out / 'a.png'}，费用 ¥0.20"
        if tool == "generate_video":
            return "还没做完，任务号 job_123456"
        (tmp_path / "v.mp4").write_bytes(b"v")
        return f"完成：{tmp_path / 'v.mp4'}"
    monkeypatch.setattr(media, "_sb", fake)
    monkeypatch.setattr(media.asyncio, "sleep", lambda s: _noop())
    got, how = await media.image("一只草原犬鼠", tmp_path)
    assert got == [tmp_path / "a.png"] and "¥0.20" in how
    got, _ = await media.video("它在跳", tmp_path, on_wait=lambda s: None)
    assert got == [tmp_path / "v.mp4"] and calls == ["generate_image", "generate_video", "get_job"]


async def _noop():
    return None


async def test_openai_image(fresh_db, tmp_path, monkeypatch):
    _set(fresh_db, image_model="openai:dall-e-3")
    seen = {}

    class R:
        status_code = 200
        text = ""

        def json(self):
            return {"data": [{"b64_json": base64.b64encode(b"png").decode()}]}

    class C:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json, headers):
            seen.update(url=url, body=json)
            return R()
    monkeypatch.setattr(media.httpx, "AsyncClient", C)
    got, _ = await media.image("海报", tmp_path / "assets", size="1024x1024")
    assert got[0].read_bytes() == b"png" and seen["url"].endswith("/images/generations")
    assert seen["body"]["response_format"] == "b64_json"


async def test_off_raises(fresh_db, tmp_path):
    _set(fresh_db, image_model="")
    with pytest.raises(media.MediaError):
        await media.image("x", tmp_path)
