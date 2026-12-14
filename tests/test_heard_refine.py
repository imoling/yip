"""逐字稿断句与说话人：切片边界不截断句子，整场重转后给说话人起名、认熟人"""
import subprocess
import time

import pytest

from server import heard
from server import heard_refine as hr
from server.caps import builtin

FF = builtin._find_bin("ffmpeg")


def test_tail_touching_slice_end_is_held():
    segs = [{"start": 0.2, "end": 1.5, "text": "完整的一句"}, {"start": 2.0, "end": 3.9, "text": "这个产品的"}]
    emit, hold = heard.split_tail(segs, 4.0)
    assert [s["text"] for s in emit] == ["完整的一句"]
    assert hold == pytest.approx(1.85)
    emit, hold = heard.split_tail(segs[:1], 4.0)  # 最后一句早就说完了
    assert hold is None and len(emit) == 1
    long = [{"start": 0.0, "end": 24.0, "text": "一口气说很久"}]
    assert heard.split_tail(long, 24.0)[1] is None  # 太长了不再往后留


def test_name_speakers_orders_and_recognizes():
    segs = [{"spk": 3}, {"spk": 0}, {"spk": 3}, {"spk": 5}]
    known = {"康 Sir": [1.0, 0.0, 0.0]}
    clusters = {3: [0.0, 1.0, 0.0], 0: [0.98, 0.05, 0.0], 5: [0.0, 0.0, 1.0]}
    names = hr.name_speakers(segs, clusters, known, prefix="说话人", solo="说话人 1")
    assert names == {0: "康 Sir", 3: "说话人 1", 5: "说话人 2"}
    assert hr.name_speakers([{"spk": 2}], {}, {}, prefix="对方", solo="对方") == {2: "对方"}


def test_marks_follow_new_cues():
    old = [{"start": 10.4, "text": "和设计理念", "marked": True, "note": "重点"}]
    new = [{"start": 3.4, "text": "a", "marked": False}, {"start": 10.1, "text": "b", "marked": False}]
    hr.carry_marks(old, new)
    assert new[1]["marked"] and new[1]["note"] == "重点" and not new[0]["marked"]


@pytest.mark.skipif(not FF, reason="本机没有 ffmpeg")
def test_sentence_across_slices_is_joined(fresh_db, tmp_path, monkeypatch):
    """一句话跨两片：第一片先不出，第二片拼上前半句一起转写，时间从前半句开始算"""
    from fastapi.testclient import TestClient
    from server import caps, settings
    from server.main import app
    monkeypatch.setenv("SA_WORKSPACE", str(tmp_path / "ws"))
    settings.save({"yip": {"workspace": str(tmp_path / "ws")}})

    def dur(p):
        import wave
        with wave.open(str(p)) as w:
            return w.getnframes() / w.getframerate()

    async def fake_hear(cap, **k):  # 假转写：只有一句话，从 0.5 秒说到结尾，或者结尾前 1 秒说完
        d = dur(k["audio"])
        end = d if d < 5 else d - 1.0
        return {"segments": [{"start": 0.5, "end": end, "text": f"长{d:.1f}秒"}], "duration": d}
    monkeypatch.setattr(caps, "run", fake_hear)

    src = tmp_path / "a.wav"
    subprocess.run([FF, "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=300:sample_rate=16000:duration=4",
                    "-ac", "1", str(src)], check=True)
    with TestClient(app) as c:
        sid = c.post("/api/heard/start", json={"mode": "mic"}).json()["id"]
        r1 = c.post(f"/api/heard/{sid}/chunk?channel=mic", files={"file": ("s.wav", src.read_bytes())}).json()
        assert r1["added"] == []  # 话没说完，先不出
        r2 = c.post(f"/api/heard/{sid}/chunk?channel=mic", files={"file": ("s.wav", src.read_bytes())}).json()
        assert [x["text"] for x in r2["added"]] == ["长7.7秒"]  # 留下的 3.65 秒 + 这片 4 秒
        assert r2["added"][0]["start"] == pytest.approx(0.8, abs=0.05)  # 0.35 起留的，再加 0.5
        meta = c.get(f"/api/heard/{sid}").json()
        assert set(meta["chunk_at"].values()) == {0.0, 4.0}
        assert c.post(f"/api/heard/{sid}/stop").status_code == 200
        for _ in range(20):
            if not heard._CARRY:
                break
            time.sleep(0.1)
        assert not heard._CARRY
