# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""听到的：合并录音。混着系统声音 16 kHz WAV 和麦克风 48 kHz AAC（浏览器给的分片 MP4，名字叫 .webm）也要拼对；
续录过的场次，整理纪要时要把后面录的也合进去。"""
import asyncio
import json
import shutil
import subprocess

import pytest

from server import heard
from server.caps import builtin

FF = builtin._find_bin("ffmpeg")
pytestmark = pytest.mark.skipif(not FF, reason="本机没有 ffmpeg")


def _tone(path, secs, rate, fmt):
    args = [FF, "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=440:sample_rate={rate}:duration={secs}", "-ac", "1"]
    if fmt == "frag":  # 浏览器 MediaRecorder 那种分片 MP4
        args += ["-c:a", "aac", "-f", "mp4", "-movflags", "frag_keyframe+empty_moov"]
    subprocess.run(args + [str(path)], check=True)


def _dur(p):
    fp = builtin._find_bin("ffprobe")
    return float(subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                                capture_output=True, text=True).stdout.strip())


def test_merge_mixed_formats_keeps_length(tmp_path):
    d = tmp_path / "场"
    (d / "chunks").mkdir(parents=True)
    _tone(d / "chunks" / "0001_system.wav", 4, 16000, "wav")
    for i in range(2, 6):
        _tone(d / "chunks" / f"{i:04d}_mic.webm", 4.5, 48000, "frag")
    (d / "chunks" / ".concat.txt").write_text("不是音频")
    name = asyncio.run(heard._merge_chunks(d))
    assert name == "录音.m4a"
    assert abs(_dur(d / name) - (4 + 4.5 * 4)) < 0.6, "时长要等于各片之和（以前拼成好几倍长、全是电流声）"
    assert not (d / ".merge").exists() and not list(d.glob(".录音.part*"))


def test_stale_audio_is_remerged(tmp_path):
    d = tmp_path / "场"
    (d / "chunks").mkdir(parents=True)
    _tone(d / "chunks" / "0001_mic.webm", 3, 48000, "frag")
    asyncio.run(heard._merge_chunks(d))
    meta = {"audio_file": "录音.m4a"}
    assert not heard._audio_stale(d, meta)
    import os
    import time
    time.sleep(0.05)
    _tone(d / "chunks" / "0002_mic.webm", 3, 48000, "frag")  # 停了又继续录
    os.utime(d / "chunks" / "0002_mic.webm", None)
    assert heard._audio_stale(d, meta)
    asyncio.run(heard._merge_chunks(d))
    assert abs(_dur(d / "录音.m4a") - 6) < 0.6


def test_full_flow_mixed_stop_resume_summarize(fresh_db, tmp_path, monkeypatch):
    """按真实用法走一遍：新开 → 系统声音片 + 麦克风片混着录 → 停 → 继续录 → 再停 → 整理纪要。
    最后的录音长度要等于所有片之和，不能是电流声那种几倍长；续录的部分要在里面"""
    import time as _t
    from fastapi.testclient import TestClient
    from server import caps, settings
    from server.main import app
    monkeypatch.setenv("SA_WORKSPACE", str(tmp_path / "ws"))
    settings.save({"yip": {"workspace": str(tmp_path / "ws")}})

    async def fake_hear(cap, **k):  # 不真跑 SenseVoice：每片给一句话，时长按文件算
        # 两个声道按真实时间并排，同一时刻说同一句会被当成外放回声滤掉，所以两边给不同的话
        text = "对方说一句" if "_system" in k["audio"].name else "测试一句"
        return {"segments": [{"start": 0.1, "end": 1.0, "text": text}], "duration": _dur(k["audio"])}
    monkeypatch.setattr(caps, "run", fake_hear)

    async def no_sum(meta, local_only):
        return {"summary": "好", "decisions": [], "todos": [], "followups": []}
    monkeypatch.setattr(heard, "_summarize", no_sum)

    src = tmp_path / "src"
    src.mkdir()
    _tone(src / "sys.wav", 4, 16000, "wav")
    _tone(src / "mic.m4a", 4.5, 48000, "frag")
    with TestClient(app) as c:

        def up(sid, f, channel, name):
            r = c.post(f"/api/heard/{sid}/chunk?channel={channel}", files={"file": (name, f.read_bytes())})
            assert r.status_code == 200, r.text

        sid = c.post("/api/heard/start", json={"mode": "both"}).json()["id"]
        up(sid, src / "sys.wav", "system", "a.wav")
        for _ in range(3):
            up(sid, src / "mic.m4a", "mic", "slice.webm")  # 老前端的名字
        assert c.post(f"/api/heard/{sid}/stop").status_code == 200
        _t.sleep(1.5)  # 停止后后台在合并

        assert c.post(f"/api/heard/{sid}/resume", json={"mode": "mic"}).status_code == 200
        for _ in range(2):
            up(sid, src / "mic.m4a", "mic", "slice.m4a")  # 新前端的名字
        assert c.post(f"/api/heard/{sid}/stop").status_code == 200
        assert c.post(f"/api/heard/{sid}/summarize").status_code == 200  # 紧接着点整理纪要：和后台合并撞上
        for _ in range(60):
            meta = c.get(f"/api/heard/{sid}").json()
            if meta.get("status") == "done":
                break
            _t.sleep(0.25)
        assert meta["status"] == "done"
        audio = c.get(f"/api/heard/{sid}/audio")
        assert audio.status_code == 200 and audio.headers.get("cache-control") == "no-store"
        p = tmp_path / "out.m4a"
        p.write_bytes(audio.content)
        assert abs(_dur(p) - (4 + 4.5 * 5)) < 1.0, _dur(p)
        assert len(meta["cues"]) == 6
