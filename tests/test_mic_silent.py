# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""后端原生麦克风：系统没给权限时 ffmpeg 不报错、只吐全 0 的数据，要认出来告诉主人"""
import asyncio
import stat
import sys

import pytest

from server import events, mic_audio
from server.caps import builtin


def _fake_ffmpeg(tmp_path, source: str):
    f = tmp_path / "ffmpeg"
    f.write_text(f"#!/bin/sh\n{source}\nsleep 5\n")
    f.chmod(f.stat().st_mode | stat.S_IEXEC)
    return str(f)


@pytest.mark.skipif(sys.platform != "darwin", reason="后端原生麦克风只在 macOS 上用")
@pytest.mark.parametrize("source,silent", [
    ("head -c 200000 /dev/zero", True),
    ("head -c 200000 /dev/urandom", False),
])
def test_all_zero_mic_is_reported(tmp_path, monkeypatch, source, silent):
    monkeypatch.setattr(builtin, "_find_bin", lambda name: _fake_ffmpeg(tmp_path, source))
    monkeypatch.setattr(mic_audio, "_spawn_chunk_task", lambda sid, pcm: None)
    got: list[tuple[str, dict]] = []
    monkeypatch.setattr(events, "publish", lambda t, d: got.append((t, d)))

    async def run():
        ok, why = await mic_audio.start_capture("s1")
        assert ok, why
        await asyncio.sleep(0.6)
        await mic_audio.stop_capture()

    asyncio.run(run())
    alerts = [d for t, d in got if t == "heard_mic_silent"]
    assert alerts == ([{"id": "s1"}] if silent else [])
