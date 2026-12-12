# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""听到的 · 会议助手：只按到目前为止的逐字稿和笔记回答、标时间点；长会议先压前情；转写暂停过的先补再答。"""
import time
import wave

import pytest
from fastapi.testclient import TestClient

from server import caps, heard, heard_assist, llm, settings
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


def test_recap_split_keeps_recent_words():
    cues = [{"start": i * 10.0, "end": i * 10.0 + 5, "text": "字" * 100} for i in range(10)]
    part, upto = heard_assist.recap_split(cues, 300)
    assert len(part) == 8 and upto == 80.0, "最近约 300 字的原话留着"
    assert heard_assist.recap_split(cues[:2], 300) == ([], 0.0)
    assert heard_assist.parse_refs("预算 [01:02] 定了，见 [01:02] 和 [1:00:05]") == [62.0, 3605.0]


@pytest.fixture
def client(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKSPACE", str(tmp_path / "ws"))
    settings.save({"yip": {"workspace": str(tmp_path / "ws")}})
    said = iter(["老王说预算定 120 万", "下周五交方案", "第三句"] + ["很长的一句话" * 30] * 200)

    async def fake_hear(cap, **k):  # SenseVoice 太重，换成按顺序说话
        return {"segments": [{"start": 0.5, "end": 3.5, "text": next(said)}], "duration": 4.0}
    monkeypatch.setattr(caps, "run", fake_hear)

    prompts: list[str] = []

    async def fake_chat(messages, **k):  # 模型在系统边界换掉，记下它看到了什么
        text = messages[0]["content"]
        prompts.append(text)
        if text.startswith("下面是一场会议的一段逐字稿"):
            return "[00:00] 前情：老王说预算定 120 万"
        return "预算定了 120 万 [00:00]"
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "chat", fake_chat)
    with TestClient(app) as c:
        c.prompts = prompts
        yield c


def _up(c, sid):
    r = c.post(f"/api/heard/{sid}/chunk?channel=mic", files={"file": ("s.wav", _wav(4.0))})
    assert r.status_code == 200, r.text


def _wait_qa(c, sid, qid):
    for _ in range(100):
        meta = c.get(f"/api/heard/{sid}").json()
        item = next(x for x in meta["qa"] if x["id"] == qid)
        if item["status"] != "thinking":
            return meta, item
        time.sleep(0.05)
    raise AssertionError(item)


def test_ask_answers_from_meeting_so_far_with_refs(client):
    c = client
    sid = c.post("/api/heard/start", json={"mode": "mic", "transcribe": False}).json()["id"]
    _up(c, sid)
    c.post(f"/api/heard/{sid}/notes", json={"text": "预算要再确认", "at": 2})
    r = c.post(f"/api/heard/{sid}/ask", json={"question": "预算定了多少", "at": 4})
    assert r.status_code == 200 and r.json()["status"] == "thinking"
    meta, item = _wait_qa(c, sid, r.json()["id"])
    assert item["status"] == "done" and item["refs"] == [0.0]
    p = c.prompts[-1]
    assert "老王说预算定 120 万" in p, "转写暂停过的那段先补出来再答"
    assert "[00:02] 预算要再确认" in p and "现在是会议第 00:04" in p
    md = (heard._find_session_dir(sid) / "问答.md").read_text("utf-8")
    assert "## [00:04] 预算定了多少" in md

    assert c.post(f"/api/heard/{sid}/ask", json={"question": " "}).status_code == 400
    c.delete(f"/api/heard/{sid}/qa/{item['id']}")
    assert c.get(f"/api/heard/{sid}").json()["qa"] == []


def test_long_meeting_compresses_older_part(client, monkeypatch):
    c = client
    monkeypatch.setattr(heard_assist, "RECAP_TRIGGER", 600)
    monkeypatch.setattr(heard_assist, "RECAP_KEEP", 400)
    sid = c.post("/api/heard/start", json={"mode": "mic"}).json()["id"]
    for _ in range(8):
        _up(c, sid)
    qid = c.post(f"/api/heard/{sid}/ask", json={"question": "到现在定了什么"}).json()["id"]
    meta, item = _wait_qa(c, sid, qid)
    assert item["status"] == "done"
    assert meta["recap"]["upto"] > 0 and "前情" in meta["recap"]["text"]
    p = c.prompts[-1]
    assert "前情（早先的内容压缩过）" in p
    assert "老王说预算定 120 万" not in p.split("最近的原话")[1], "压过的原话不再整段塞进去"


def test_ask_without_model_says_so(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKSPACE", str(tmp_path / "ws"))
    settings.save({"yip": {"workspace": str(tmp_path / "ws")}})
    monkeypatch.setattr(llm, "configured", lambda: False)
    with TestClient(app) as c:
        sid = c.post("/api/heard/start", json={"mode": "mic", "transcribe": False}).json()["id"]
        r = c.post(f"/api/heard/{sid}/ask", json={"question": "说了啥"})
        assert r.status_code == 400 and "模型" in r.json()["detail"]
