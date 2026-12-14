# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""原生麦克风采集兜底（macOS avfoundation via ffmpeg）：
解决打包版 Tauri WKWebView 下 navigator.mediaDevices.getUserMedia 受上下文或权限弹窗限制无法打开麦克风的问题。
- 采集 16kHz 单声道 s16le PCM 流；
- 每 150ms 计算音量电平推给前端（heard_level），让界面直观看到「确实在录、有声音进来」；
- 每 4 秒打包一片 WAV 喂给 heard.append_chunk(sid, ..., channel="mic")，停止时自动刷出最后一段尾音。
"""
from __future__ import annotations

import asyncio
import math
import re
import struct
import subprocess
import sys

from . import events
from .caps import builtin

_ACTIVE_PROC: asyncio.subprocess.Process | None = None
_ACTIVE_TASK: asyncio.Task | None = None
_ACTIVE_SID: str = ""
_PENDING_CHUNKS: set[asyncio.Task] = set()
# 真麦克风哪怕没人说话也有底噪；连着 3 秒每个采样都是 0，是系统没给权限、只给了空数据
SILENT_BYTES = 16000 * 2 * 3


_DEV_CACHE: tuple[float, list[dict[str, str]]] = (0.0, [])


def list_input_devices(max_age: float = 30.0) -> list[dict[str, str]]:
    """枚举本机音频输入设备；起一次 ffmpeg 要 0.4 秒，30 秒内复用上次的结果"""
    import time
    global _DEV_CACHE
    ts, devs = _DEV_CACHE
    if devs and time.monotonic() - ts < max_age:
        return [dict(d) for d in devs]
    devs = _list_input_devices()
    _DEV_CACHE = (time.monotonic(), devs)
    return [dict(d) for d in devs]


def _list_input_devices() -> list[dict[str, str]]:
    """枚举本机音频输入设备（macOS 通过 ffmpeg avfoundation 获取真实设备名与索引）。"""
    if sys.platform != "darwin":
        return []
    ff = builtin._find_bin("ffmpeg")
    if not ff:
        return []
    try:
        r = subprocess.run(
            [ff, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=5,
            check=False,
        )
        out = r.stderr.decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return []

    devices: list[dict[str, str]] = []
    in_audio = False
    for line in out.splitlines():
        if "AVFoundation audio devices:" in line:
            in_audio = True
            continue
        if in_audio:
            m = re.search(r"\[(\d+)\]\s+(.+)$", line)
            if m:
                idx, name = m.group(1), m.group(2).strip()
                devices.append({"id": idx, "name": name})
            elif "Error opening input" in line:
                break
    return devices


def _make_wav(pcm: bytes, sample_rate: int = 16000) -> bytes:
    data_size = len(pcm)
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + data_size,
        b"WAVE",
        b"fmt ",
        16,
        1,  # PCM
        1,  # mono
        sample_rate,
        sample_rate * 2,
        2,
        16,
        b"data",
        data_size,
    )
    return header + pcm


def _rms_level(pcm: bytes) -> float:
    n = len(pcm) // 2
    if n <= 0:
        return 0.0
    samples = struct.unpack(f"<{n}h", pcm[: n * 2])
    mean_sq = sum(s * s for s in samples) / n
    rms = math.sqrt(mean_sq) / 32768.0
    # -52dB ~ -6dB 对数映射，轻声视频与正常说话都能灵敏跳动
    db = 20.0 * math.log10(max(rms, 1e-5))
    return round(max(0.0, min(1.0, (db + 52.0) / 46.0)), 3)


def _spawn_chunk_task(sid: str, pcm: bytes) -> None:
    if len(pcm) < 16000 * 2 * 0.35:  # 少于 0.35 秒不送转写
        return
    wav = _make_wav(pcm)

    async def _send() -> None:
        from . import heard
        try:
            await heard.append_chunk(sid, wav, channel="mic", ext=".wav")
        except Exception:  # noqa: BLE001
            pass

    t = asyncio.create_task(_send())
    _PENDING_CHUNKS.add(t)
    t.add_done_callback(_PENDING_CHUNKS.discard)


async def start_capture(sid: str, *, device_index: str = "default") -> tuple[bool, str]:
    global _ACTIVE_PROC, _ACTIVE_TASK, _ACTIVE_SID
    await stop_capture()

    if sys.platform != "darwin":
        return False, "当前系统暂不支持后端原生麦克风兜底，请检查浏览器或系统麦克风权限"

    ff = builtin._find_bin("ffmpeg")
    if not ff:
        return False, "本机缺少 ffmpeg，无法启用原生麦克风采集（可点「交给 Yip」自动安装）"

    dev_spec = f":{device_index}" if (device_index and device_index != "default") else ":default"
    try:
        proc = await asyncio.create_subprocess_exec(
            ff,
            "-hide_banner",
            "-loglevel",
            "error",
            "-f",
            "avfoundation",
            "-i",
            dev_spec,
            "-ac",
            "1",
            "-ar",
            "16000",
            "-f",
            "s16le",
            "pipe:1",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
    except Exception as e:  # noqa: BLE001
        return False, f"启动原生麦克风采集失败：{e}"

    # 短暂等待确认设备成功打开、未因权限被拒立刻退出
    await asyncio.sleep(0.35)
    if proc.returncode is not None:
        err = ""
        if proc.stderr:
            try:
                err = (await proc.stderr.read()).decode("utf-8", "ignore").strip()
            except Exception:  # noqa: BLE001
                err = ""
        low = err.lower()
        if "permission" in low or "denied" in low or "not authorized" in low or "input/output error" in low:
            return False, "系统未允许 Yip 使用麦克风：请点「打开系统设置」在「隐私与安全性 → 麦克风」中勾选 Yip 后重试"
        return False, f"打不开麦克风：{err[:140] or '请检查麦克风设备与系统权限'}"

    _ACTIVE_PROC = proc
    _ACTIVE_SID = sid

    async def _pump() -> None:
        buf = bytearray()
        heard_bytes, any_sound = 0, False
        slice_bytes = 16000 * 2 * 4  # 每 4 秒切一片
        step_bytes = 16000 * 2 // 7  # 约 140ms 读一次推音量电平
        assert proc.stdout is not None
        try:
            while True:
                chunk = await proc.stdout.read(step_bytes)
                if not chunk:
                    break
                buf.extend(chunk)
                events.publish("heard_level", {"id": sid, "level": _rms_level(chunk)})
                if not any_sound:
                    any_sound = any(chunk)
                    heard_bytes += len(chunk)
                    if not any_sound and heard_bytes >= SILENT_BYTES:
                        any_sound = True  # 只报一次
                        events.publish("heard_mic_silent", {"id": sid})
                if len(buf) >= slice_bytes:
                    piece = bytes(buf[:slice_bytes])
                    del buf[:slice_bytes]
                    _spawn_chunk_task(sid, piece)
        except asyncio.CancelledError:
            pass
        finally:
            if buf:
                _spawn_chunk_task(sid, bytes(buf))
            events.publish("heard_level", {"id": sid, "level": 0.0})

    _ACTIVE_TASK = asyncio.create_task(_pump())
    return True, ""


async def stop_capture(wait_pending: float = 0.0) -> None:
    global _ACTIVE_PROC, _ACTIVE_TASK, _ACTIVE_SID
    proc, task = _ACTIVE_PROC, _ACTIVE_TASK
    _ACTIVE_PROC = None
    _ACTIVE_TASK = None
    _ACTIVE_SID = ""

    if proc and proc.returncode is None:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), 1.5)
        except Exception:  # noqa: BLE001
            try:
                proc.kill()
            except Exception:  # noqa: BLE001
                pass
    if task and not task.done():
        task.cancel()
        try:
            await asyncio.wait_for(task, 1.0)
        except Exception:  # noqa: BLE001
            pass
    if wait_pending > 0 and _PENDING_CHUNKS:
        try:
            await asyncio.wait_for(asyncio.gather(*list(_PENDING_CHUNKS), return_exceptions=True), wait_pending)
        except Exception:  # noqa: BLE001
            pass
