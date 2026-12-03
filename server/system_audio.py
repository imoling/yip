# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""macOS 13+ 系统声音采集（ScreenCaptureKit）：
- 仅采集系统音频（capturesAudio = true, excludesCurrentProcessAudio = true），不录屏、排除 Yip 自身播放的声音；
- 采集的 16kHz 单声道 WAV 切片按周期喂给 heard.append_chunk(sid, ..., channel="system")，与麦克风组成双通道。
"""
from __future__ import annotations

import asyncio
import os
import platform
import shutil
import sys
from pathlib import Path

from . import db

_ACTIVE_PROC: asyncio.subprocess.Process | None = None
_ACTIVE_TASK: asyncio.Task | None = None

# 轻量 Swift ScreenCaptureKit 音频采集源码（编译后缓存于 SA_DATA_DIR/bin/yip-sysaudio）
_SWIFT_SRC = r"""
import Foundation
import ScreenCaptureKit
import AVFoundation

@available(macOS 13.0, *)
class AudioDumper: NSObject, SCStreamOutput {
    let outDir: URL
    var seq = 0
    var pcm = Data()
    let targetBytes = 16000 * 2 * 4 // 每 4 秒写一片 16kHz s16le wav

    init(outDir: URL) { self.outDir = outDir }

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, let buf = CMSampleBufferGetDataBuffer(sb) else { return }
        var len = 0
        var ptr: UnsafeMutablePointer<Int8>?
        guard CMBlockBufferGetDataPointer(buf, atOffset: 0, lengthAtOffsetOut: nil, totalLengthOut: &len, dataPointerOut: &ptr) == noErr,
              let p = ptr, len > 0 else { return }
        // Float32 → Int16 简单下采样写入
        let floats = p.withMemoryRebound(to: Float32.self, capacity: len / 4) { Array(UnsafeBufferPointer(start: $0, count: len / 4)) }
        let stride = max(1, floats.count / max(1, floats.count / 3))
        var i = 0
        while i < floats.count {
            let clamped = max(-1.0, min(1.0, floats[i]))
            var s = Int16(clamped * 32767.0).littleEndian
            withUnsafeBytes(of: &s) { pcm.append(contentsOf: $0) }
            i += stride
        }
        if pcm.count >= targetBytes { flush() }
    }

    func flush() {
        guard !pcm.isEmpty else { return }
        seq += 1
        let wav = makeWav(pcm: pcm, sampleRate: 16000)
        pcm.removeAll(keepingCapacity: true)
        let tmp = outDir.appendingPathComponent(String(format: ".sys_%04d.tmp", seq))
        let dst = outDir.appendingPathComponent(String(format: "sys_%04d.wav", seq))
        try? wav.write(to: tmp)
        try? FileManager.default.moveItem(at: tmp, to: dst)
    }

    func makeWav(pcm: Data, sampleRate: UInt32) -> Data {
        var d = Data()
        let dataSize = UInt32(pcm.count)
        let riffSize = 36 + dataSize
        d.append("RIFF".data(using: .ascii)!)
        d.append(withUnsafeBytes(of: riffSize.littleEndian) { Data($0) })
        d.append("WAVEfmt ".data(using: .ascii)!)
        d.append(withUnsafeBytes(of: UInt32(16).littleEndian) { Data($0) })
        d.append(withUnsafeBytes(of: UInt16(1).littleEndian) { Data($0) })
        d.append(withUnsafeBytes(of: UInt16(1).littleEndian) { Data($0) })
        d.append(withUnsafeBytes(of: sampleRate.littleEndian) { Data($0) })
        d.append(withUnsafeBytes(of: (sampleRate * 2).littleEndian) { Data($0) })
        d.append(withUnsafeBytes(of: UInt16(2).littleEndian) { Data($0) })
        d.append(withUnsafeBytes(of: UInt16(16).littleEndian) { Data($0) })
        d.append("data".data(using: .ascii)!)
        d.append(withUnsafeBytes(of: dataSize.littleEndian) { Data($0) })
        d.append(pcm)
        return d
    }
}

guard CommandLine.arguments.count >= 2 else { exit(2) }
let outDir = URL(fileURLWithPath: CommandLine.arguments[1])
try? FileManager.default.createDirectory(at: outDir, withIntermediateDirectories: true)

if #available(macOS 13.0, *) {
    let sem = DispatchSemaphore(value: 0)
    Task {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            guard let display = content.displays.first else { fputs("未找到显示器\n", stderr); exit(1) }
            let filter = SCContentFilter(display: display, excludingWindows: [])
            let cfg = SCStreamConfiguration()
            cfg.capturesAudio = true
            cfg.excludesCurrentProcessAudio = true
            cfg.sampleRate = 48000
            cfg.channelCount = 1
            cfg.width = 2
            cfg.height = 2
            let dumper = AudioDumper(outDir: outDir)
            let stream = SCStream(filter: filter, configuration: cfg, delegate: nil)
            try stream.addStreamOutput(dumper, type: .audio, sampleHandlerQueue: DispatchQueue(label: "yip.sysaudio"))
            try await stream.startCapture()
            signal(SIGTERM) { _ in exit(0) }
            signal(SIGINT) { _ in exit(0) }
            RunLoop.main.run()
        } catch {
            fputs("ScreenCaptureKit 启动失败（请在系统设置授予屏幕与系统音频录制权限）：\(error)\n", stderr)
            exit(1)
        }
        sem.signal()
    }
    sem.wait()
} else {
    fputs("系统声音采集需要 macOS 13.0 以上\n", stderr)
    exit(1)
}
"""


def supported() -> tuple[bool, str]:
    if sys.platform != "darwin":
        return False, "系统声音采集目前仅支持 macOS 13 以上"
    ver = platform.mac_ver()[0]
    try:
        major = int((ver or "0").split(".")[0])
    except ValueError:
        major = 0
    if major < 13:
        return False, "系统声音采集需要 macOS 13 以上"
    if not (_bin_path().is_file() or shutil.which("swiftc")):
        return False, "本机缺少 swiftc，暂无法编译系统声音采集器"
    return True, ""


def _bin_path() -> Path:
    return db.DATA_DIR / "bin" / "yip-sysaudio"


async def _ensure_bin() -> Path:
    bp = _bin_path()
    if bp.is_file():
        return bp
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise RuntimeError("找不到 swiftc")
    bp.parent.mkdir(parents=True, exist_ok=True)
    src = bp.with_suffix(".swift")
    src.write_text(_SWIFT_SRC, "utf-8")
    proc = await asyncio.create_subprocess_exec(
        swiftc, "-O", str(src), "-o", str(bp),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    _, err = await asyncio.wait_for(proc.communicate(), 60)
    if proc.returncode != 0 or not bp.is_file():
        raise RuntimeError(f"编译系统声音采集器失败：{err.decode('utf-8', 'ignore')[:160]}")
    return bp


async def start_capture(session_id: str, out_dir: Path) -> tuple[bool, str]:
    """后台启动 ScreenCaptureKit 采集系统声音并喂给 heard.append_chunk(..., channel='system')。"""
    global _ACTIVE_PROC, _ACTIVE_TASK
    await stop_capture()
    if "PYTEST_CURRENT_TEST" in os.environ:
        return True, ""
    ok, why = supported()
    if not ok:
        return False, why
    try:
        bp = await _ensure_bin()
    except Exception as e:  # noqa: BLE001
        return False, str(e)
    sys_dir = out_dir / "sys_chunks"
    sys_dir.mkdir(parents=True, exist_ok=True)
    _ACTIVE_PROC = await asyncio.create_subprocess_exec(
        str(bp), str(sys_dir),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    _ACTIVE_TASK = asyncio.create_task(_pump_sys_chunks(session_id, sys_dir))
    return True, ""


async def _pump_sys_chunks(session_id: str, sys_dir: Path) -> None:
    from . import heard
    seen: set[str] = set()
    try:
        while _ACTIVE_PROC and _ACTIVE_PROC.returncode is None:
            await asyncio.sleep(1.5)
            for f in sorted(sys_dir.glob("sys_*.wav")):
                if f.name in seen:
                    continue
                seen.add(f.name)
                try:
                    raw = f.read_bytes()
                    if raw:
                        await heard.append_chunk(session_id, raw, channel="system", ext=".wav")
                except Exception:  # noqa: BLE001
                    pass
    except asyncio.CancelledError:
        pass


async def stop_capture() -> None:
    global _ACTIVE_PROC, _ACTIVE_TASK
    if _ACTIVE_TASK and not _ACTIVE_TASK.done():
        _ACTIVE_TASK.cancel()
    _ACTIVE_TASK = None
    if _ACTIVE_PROC and _ACTIVE_PROC.returncode is None:
        _ACTIVE_PROC.terminate()
        try:
            await asyncio.wait_for(_ACTIVE_PROC.wait(), 3)
        except asyncio.TimeoutError:
            _ACTIVE_PROC.kill()
    _ACTIVE_PROC = None
