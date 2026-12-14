# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""听到的：会中按需开关转写、关着时照样录音并在打开或停止后补上；会中笔记带时间、写进 笔记.md、整理纪要时当重点。"""
import time
import wave

import pytest
from fastapi.testclient import TestClient

from server import caps, heard, llm, settings
from server.main import app


def _wav(secs: float) -> bytes:
    import io
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(b"\0\0" * int(16000 * secs))
    return buf.getvalue()


@pytest.fixture
def client(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKSPACE", str(tmp_path / "ws"))
    settings.save({"yip": {"workspace": str(tmp_path / "ws")}})
    heard_calls: list[str] = []

    async def fake_hear(cap, **k):  # SenseVoice 太重，换成每片一句、句子里带片名
        heard_calls.append(k["audio"].name)
        return {"segments": [{"start": 0.5, "end": 1.5, "text": f"第{len(heard_calls)}句"}], "duration": 4.0}
    monkeypatch.setattr(caps, "run", fake_hear)
    with TestClient(app) as c:
        c.heard_calls = heard_calls
        yield c


def _up(c, sid, secs=4.0, channel="mic"):
    r = c.post(f"/api/heard/{sid}/chunk?channel={channel}", files={"file": ("slice.wav", _wav(secs))})
    assert r.status_code == 200, r.text
    return r.json()


def _wait(c, sid, cond, tries=80):
    for _ in range(tries):
        meta = c.get(f"/api/heard/{sid}").json()
        if cond(meta):
            return meta
        time.sleep(0.05)
    raise AssertionError(meta)


def test_transcribe_off_keeps_recording_then_backfills_in_order(client):
    c = client
    sid = c.post("/api/heard/start", json={"mode": "mic", "transcribe": False}).json()["id"]
    r1 = _up(c, sid)
    r2 = _up(c, sid)
    assert r1["added"] == [] and r2["pending"] == 2
    assert c.heard_calls == [], "关着转写时不调 SenseVoice"
    assert abs(r2["duration"] - 8.0) < 0.1, "时间轴照真实录音长度往前走"

    assert c.post(f"/api/heard/{sid}/transcribe", json={"on": True}).json()["on"] is True
    meta = _wait(c, sid, lambda m: not m.get("pending") and len(m["cues"]) == 2)
    assert [x["start"] for x in meta["cues"]] == [0.5, 4.5], "补上的句子落在各自录音的时间点"

    r3 = _up(c, sid)  # 打开以后新来的片当场转
    assert len(r3["added"]) == 1 and r3["added"][0]["start"] == 8.5


def test_stop_backfills_what_was_recorded_with_transcribe_off(client):
    c = client
    sid = c.post("/api/heard/start", json={"mode": "mic"}).json()["id"]
    _up(c, sid)
    c.post(f"/api/heard/{sid}/transcribe", json={"on": False})
    _up(c, sid)
    assert c.post(f"/api/heard/{sid}/stop").status_code == 200
    meta = _wait(c, sid, lambda m: not m.get("pending") and len(m["cues"]) == 2)
    assert [x["start"] for x in meta["cues"]] == [0.5, 4.5]


def test_both_channels_each_keep_real_time(client):
    """麦克风和系统声音同时在录：两边各按自己的时间排，不首尾相接把时间轴拉成两倍"""
    c = client
    sid = c.post("/api/heard/start", json={"mode": "both"}).json()["id"]
    _up(c, sid, channel="system")
    _up(c, sid, channel="mic")
    meta = c.get(f"/api/heard/{sid}").json()
    assert abs(meta["duration"] - 4.0) < 0.1
    assert sorted(x["start"] for x in meta["cues"]) == [0.5, 0.5]


def test_notes_saved_with_time_and_fed_to_summary(client, monkeypatch):
    c = client
    sid = c.post("/api/heard/start", json={"mode": "mic", "transcribe": False}).json()["id"]
    _up(c, sid)
    n1 = c.post(f"/api/heard/{sid}/notes", json={"text": "预算定 120 万", "at": 62}).json()
    n2 = c.post(f"/api/heard/{sid}/notes", json={"text": "老王下周交方案", "at": 5}).json()
    c.post(f"/api/heard/{sid}/notes", json={"text": "删掉这条", "at": 9})
    assert c.post(f"/api/heard/{sid}/notes", json={"text": "  "}).status_code == 400

    meta = c.get(f"/api/heard/{sid}").json()
    assert [n["text"] for n in meta["notes"]] == ["老王下周交方案", "删掉这条", "预算定 120 万"], "按会议时间排"
    gone = next(n for n in meta["notes"] if n["text"] == "删掉这条")
    assert c.delete(f"/api/heard/{sid}/notes/{gone['id']}").status_code == 200
    c.put(f"/api/heard/{sid}/notes/{n2['id']}", json={"text": "老王周五交方案"})

    md = (heard._find_session_dir(sid) / "笔记.md").read_text("utf-8")
    assert "- [00:05] 老王周五交方案" in md and "- [01:02] 预算定 120 万" in md and "删掉这条" not in md
    assert n1["at"] == 62

    seen: list[str] = []

    async def fake_chat_json(messages, **k):  # 模型在系统边界换掉，看纪要提示里有没有笔记
        seen.append(messages[0]["content"])
        return {"summary": "定了预算", "decisions": ["预算 120 万"], "todos": [], "followups": []}
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "chat_json", fake_chat_json)
    c.post(f"/api/heard/{sid}/stop")
    assert c.post(f"/api/heard/{sid}/summarize").status_code == 200
    meta = _wait(c, sid, lambda m: m.get("status") == "done")
    assert len(meta["cues"]) == 1, "整理纪要前先把关着转写时录的补上"
    assert "主人会中记的笔记" in seen[0] and "[01:02] 预算定 120 万" in seen[0] and "第1句" in seen[0]
    summary_md = (heard._find_session_dir(sid) / "纪要.md").read_text("utf-8")
    assert "## 会中笔记" in summary_md and "[00:05] 老王周五交方案" in summary_md


def test_active_session_says_who_holds_the_mic(client):
    """窗口刷新后录音机没了：前端靠 active 里的 mic_source=browser 认出来，重新打开麦克风接着录"""
    c = client
    sess = c.post("/api/heard/start", json={"mode": "mic", "transcribe": False}).json()
    assert sess["mic_source"] == "browser"
    assert c.get("/api/heard").json()["active"]["mic_source"] == "browser"
    c.post(f"/api/heard/{sess['id']}/stop")
    assert c.get("/api/heard").json()["active"] is None

    again = c.post(f"/api/heard/{sess['id']}/resume", json={"mode": "system"})
    if again.status_code == 200:  # 没有屏幕录制权限的机器上系统声音开不起来，跳过这半段
        assert again.json()["mic_source"] == "none"
