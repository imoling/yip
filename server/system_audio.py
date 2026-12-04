# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""macOS 13+ 系统声音内录采集（ScreenCaptureKit）：
- 仅采集系统音频（capturesAudio = true, excludesCurrentProcessAudio = true），不录屏、排除 Yip 自身播放的声音；
- 启动时显式等待 ScreenCaptureKit READY 确认，权限不足时立刻返回清晰中文提示；
- 实时输出音量电平（LEVEL:0.xx）推给前端波形条，每 4 秒写出 16kHz 单声道 WAV 切片喂给 heard.append_chunk(..., channel="system")。
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import platform
import shutil
import sys
from pathlib import Path

from . import db, events

_ACTIVE_PROC: asyncio.subprocess.Process | None = None
_ACTIVE_TASK: asyncio.Task | None = None
_LEVEL_TASK: asyncio.Task | None = None

# 轻量 Swift ScreenCaptureKit 音频采集源码（编译后缓存于 SA_DATA_DIR/bin/yip-sysaudio）
_SWIFT_SRC = r"""
import Foundation
import ScreenCaptureKit
import AVFoundation
import CoreMedia

@available(macOS 13.0, *)
final class AudioDumper: NSObject, SCStreamOutput, SCStreamDelegate {
    let outDir: URL
    var seq = 0
    var pcm = Data()
    let targetBytes = 16000 * 2 * 4 // 每 4 秒写一片 16kHz s16le wav
    var lastLevelAt = Date.distantPast
    let lock = NSLock()

    init(outDir: URL) { self.outDir = outDir }

    func stream(_ stream: SCStream, didStopWithError error: Error) {
        fputs("ScreenCaptureKit 中断：\(error.localizedDescription)\n", stderr)
        fflush(stderr)
        flush()
        exit(1)
    }

    func stream(_ stream: SCStream, didOutputSampleBuffer sb: CMSampleBuffer, of type: SCStreamOutputType) {
        guard type == .audio, CMSampleBufferIsValid(sb), CMSampleBufferDataIsReady(sb) else { return }
        guard let fmtDesc = CMSampleBufferGetFormatDescription(sb),
              let asbdPtr = CMAudioFormatDescriptionGetStreamBasicDescription(fmtDesc) else { return }
        let asbd = asbdPtr.pointee
        let srcRate = asbd.mSampleRate > 0 ? asbd.mSampleRate : 48000.0
        let channels = max(1, Int(asbd.mChannelsPerFrame))
        let isFloat = (asbd.mFormatFlags & kAudioFormatFlagIsFloat) != 0
        let isNonInterleaved = (asbd.mFormatFlags & kAudioFormatFlagIsNonInterleaved) != 0

        var blockBuf: CMBlockBuffer?
        var ablSize = 0
        CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sb, bufferListSizeNeededOut: &ablSize, bufferListOut: nil, bufferListSize: 0,
            blockBufferAllocator: nil, blockBufferMemoryAllocator: nil, flags: 0, blockBufferOut: nil
        )
        guard ablSize > 0 else { return }
        let rawABL = UnsafeMutableRawPointer.allocate(byteCount: ablSize, alignment: MemoryLayout<AudioBufferList>.alignment)
        defer { rawABL.deallocate() }
        let ablPtr = rawABL.bindMemory(to: AudioBufferList.self, capacity: 1)
        let status = CMSampleBufferGetAudioBufferListWithRetainedBlockBuffer(
            sb, bufferListSizeNeededOut: nil, bufferListOut: ablPtr, bufferListSize: ablSize,
            blockBufferAllocator: nil, blockBufferMemoryAllocator: nil,
            flags: kCMSampleBufferFlag_AudioBufferList_Assure16ByteAlignment,
            blockBufferOut: &blockBuf
        )
        guard status == noErr else { return }
        let bufs = UnsafeMutableAudioBufferListPointer(ablPtr)
        guard let first = bufs.first, let mData = first.mData, first.mDataByteSize > 0 else { return }

        // 提取单声道 Float32 样本
        var mono: [Float] = []
        if isFloat {
            let count = Int(first.mDataByteSize) / MemoryLayout<Float>.size
            let fPtr = mData.assumingMemoryBound(to: Float.self)
            if isNonInterleaved || channels == 1 {
                mono.reserveCapacity(count)
                if isNonInterleaved && bufs.count >= 2, let mData2 = bufs[1].mData {
                    let fPtr2 = mData2.assumingMemoryBound(to: Float.self)
                    let n = min(count, Int(bufs[1].mDataByteSize) / MemoryLayout<Float>.size)
                    for i in 0..<n { mono.append(0.5 * (fPtr[i] + fPtr2[i])) }
                } else {
                    for i in 0..<count { mono.append(fPtr[i]) }
                }
            } else {
                let frames = count / channels
                mono.reserveCapacity(frames)
                for i in 0..<frames {
                    var sum: Float = 0
                    for c in 0..<channels { sum += fPtr[i * channels + c] }
                    mono.append(sum / Float(channels))
                }
            }
        } else {
            let count = Int(first.mDataByteSize) / MemoryLayout<Int16>.size
            let iPtr = mData.assumingMemoryBound(to: Int16.self)
            let step = isNonInterleaved ? 1 : channels
            let frames = count / step
            mono.reserveCapacity(frames)
            for i in 0..<frames {
                mono.append(Float(iPtr[i * step]) / 32768.0)
            }
        }
        guard !mono.isEmpty else { return }

        // 计算实时音量电平（-52dB ~ -6dB 对数映射，符合人耳响度感知）并节流打印
        let now = Date()
        if now.timeIntervalSince(lastLevelAt) >= 0.12 {
            lastLevelAt = now
            var sq: Float = 0
            for v in mono { sq += v * v }
            let rms = sqrt(sq / Float(mono.count))
            let db = 20.0 * log10(max(rms, 1e-5))
            let lv = max(0.0, min(1.0, (db + 52.0) / 46.0))
            print(String(format: "LEVEL:%.3f", lv))
            fflush(stdout)
        }

        // 线性下采样到 16kHz Int16
        let ratio = srcRate / 16000.0
        let outCount = max(1, Int(Double(mono.count) / ratio))
        var chunk = Data(capacity: outCount * 2)
        for i in 0..<outCount {
            let pos = Double(i) * ratio
            let idx = min(mono.count - 1, Int(pos))
            let clamped = max(-1.0, min(1.0, mono[idx]))
            var s = Int16(clamped * 32767.0).littleEndian
            withUnsafeBytes(of: &s) { chunk.append(contentsOf: $0) }
        }

        lock.lock()
        pcm.append(chunk)
        let shouldFlush = pcm.count >= targetBytes
        lock.unlock()
        if shouldFlush { flush() }
    }

    func flush() {
        lock.lock()
        guard pcm.count >= 16000 * 2 / 3 else { lock.unlock(); return }
        let data = pcm
        pcm.removeAll(keepingCapacity: true)
        seq += 1
        let curSeq = seq
        lock.unlock()

        let wav = makeWav(pcm: data, sampleRate: 16000)
        let tmp = outDir.appendingPathComponent(String(format: ".sys_%04d.tmp", curSeq))
        let dst = outDir.appendingPathComponent(String(format: "sys_%04d.wav", curSeq))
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

var gDumper: AnyObject?
var gStream: AnyObject?

if #available(macOS 13.0, *) {
    let dumper = AudioDumper(outDir: outDir)
    gDumper = dumper

    let sigTermSrc = DispatchSource.makeSignalSource(signal: SIGTERM, queue: .main)
    signal(SIGTERM, SIG_IGN)
    sigTermSrc.setEventHandler {
        dumper.flush()
        exit(0)
    }
    sigTermSrc.resume()

    let sigIntSrc = DispatchSource.makeSignalSource(signal: SIGINT, queue: .main)
    signal(SIGINT, SIG_IGN)
    sigIntSrc.setEventHandler {
        dumper.flush()
        exit(0)
    }
    sigIntSrc.resume()

    Task {
        do {
            let content = try await SCShareableContent.excludingDesktopWindows(false, onScreenWindowsOnly: false)
            guard let display = content.displays.first else {
                fputs("未找到可用显示器，无法初始化系统内录\n", stderr)
                fflush(stderr)
                exit(1)
            }
            let filter = SCContentFilter(display: display, excludingWindows: [])
            let cfg = SCStreamConfiguration()
            cfg.capturesAudio = true
            cfg.excludesCurrentProcessAudio = true
            cfg.sampleRate = 48000
            cfg.channelCount = 2
            cfg.width = 2
            cfg.height = 2
            let stream = SCStream(filter: filter, configuration: cfg, delegate: dumper)
            gStream = stream
            try stream.addStreamOutput(dumper, type: .audio, sampleHandlerQueue: DispatchQueue(label: "yip.sysaudio"))
            try await stream.startCapture()
            print("READY")
            fflush(stdout)
        } catch {
            fputs("ScreenCaptureKit 启动失败（请在系统设置授予「屏幕与系统音频录制」权限）：\(error.localizedDescription)\n", stderr)
            fflush(stderr)
            exit(1)
        }
    }
    dispatchMain()
} else {
    fputs("系统声音内录需要 macOS 13.0 以上\n", stderr)
    fflush(stderr)
    exit(1)
}
"""

_SWIFT_HASH = hashlib.sha256(_SWIFT_SRC.encode("utf-8")).hexdigest()[:12]


def supported() -> tuple[bool, str]:
    if sys.platform != "darwin":
        return False, "系统声音内录目前仅支持 macOS 13 以上"
    ver = platform.mac_ver()[0]
    try:
        major = int((ver or "0").split(".")[0])
    except ValueError:
        major = 0
    if major < 13:
        return False, "系统声音内录需要 macOS 13 以上"
    if not (_bin_path().is_file() or shutil.which("swiftc")):
        return False, "本机缺少 swiftc，暂无法编译系统声音内录工具（可点「交给 Yip 修复」）"
    return True, ""


def _bin_path() -> Path:
    return db.DATA_DIR / "bin" / "yip-sysaudio"


def _hash_path() -> Path:
    return db.DATA_DIR / "bin" / "yip-sysaudio.sha"


async def _ensure_bin() -> Path:
    bp = _bin_path()
    hp = _hash_path()
    if bp.is_file() and hp.is_file() and hp.read_text("utf-8").strip() == _SWIFT_HASH:
        return bp
    swiftc = shutil.which("swiftc")
    if not swiftc:
        raise RuntimeError("找不到 swiftc，请安装 Xcode Command Line Tools（xcode-select --install）")
    bp.parent.mkdir(parents=True, exist_ok=True)
    src = bp.with_suffix(".swift")
    src.write_text(_SWIFT_SRC, "utf-8")
    proc = await asyncio.create_subprocess_exec(
        swiftc, "-O", str(src), "-o", str(bp),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    _, err = await asyncio.wait_for(proc.communicate(), 90)
    if proc.returncode != 0 or not bp.is_file():
        raise RuntimeError(f"编译系统声音内录工具失败：{err.decode('utf-8', 'ignore').strip()[:180]}")
    hp.write_text(_SWIFT_HASH, "utf-8")
    return bp


async def start_capture(session_id: str, out_dir: Path, *, emit_level: bool = True) -> tuple[bool, str]:
    """后台启动 ScreenCaptureKit 内录系统声音，等待 READY 确认后再返回成功。"""
    global _ACTIVE_PROC, _ACTIVE_TASK, _LEVEL_TASK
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
    proc = await asyncio.create_subprocess_exec(
        str(bp), str(sys_dir),
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )

    # 等待 READY 确认（最多 4 秒）；若权限被拒或启动异常会立刻退出并读出明确中文错误
    assert proc.stdout is not None
    ready = False
    try:
        deadline = asyncio.get_running_loop().time() + 4.0
        while asyncio.get_running_loop().time() < deadline:
            left = max(0.1, deadline - asyncio.get_running_loop().time())
            line = await asyncio.wait_for(proc.stdout.readline(), timeout=left)
            if not line:
                break
            text = line.decode("utf-8", "ignore").strip()
            if text == "READY":
                ready = True
                break
    except asyncio.TimeoutError:
        pass

    if not ready:
        err = ""
        if proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 1.0)
            except Exception:  # noqa: BLE001
                proc.kill()
        if proc.stderr:
            try:
                err = (await asyncio.wait_for(proc.stderr.read(), 1.0)).decode("utf-8", "ignore").strip()
            except Exception:  # noqa: BLE001
                err = ""
        low = err.lower()
        if "permission" in low or "declined" in low or "tcc" in low or "screen" in low or "权限" in err:
            return False, "系统未允许内录电脑声音：请点「打开系统设置」，在「隐私与安全性 → 屏幕与系统音频录制」中开启 Yip 后重开 Yip 再试"
        return False, err[:180] or "系统声音内录启动超时，请检查「屏幕与系统音频录制」权限"

    _ACTIVE_PROC = proc
    _ACTIVE_TASK = asyncio.create_task(_pump_sys_chunks(session_id, sys_dir))
    _LEVEL_TASK = asyncio.create_task(_pump_stdout_levels(session_id, proc, emit_level))
    return True, ""


async def _pump_stdout_levels(session_id: str, proc: asyncio.subprocess.Process, emit_level: bool) -> None:
    assert proc.stdout is not None
    try:
        while proc.returncode is None:
            line = await proc.stdout.readline()
            if not line:
                break
            if not emit_level:
                continue
            s = line.decode("utf-8", "ignore").strip()
            if s.startswith("LEVEL:"):
                try:
                    lv = float(s[6:])
                    events.publish("heard_level", {"id": session_id, "level": lv, "source": "system"})
                except ValueError:
                    pass
    except asyncio.CancelledError:
        pass


async def _pump_sys_chunks(session_id: str, sys_dir: Path) -> None:
    from . import heard
    seen: set[str] = set()

    async def _scan() -> None:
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

    try:
        while _ACTIVE_PROC and _ACTIVE_PROC.returncode is None:
            await asyncio.sleep(1.0)
            await _scan()
        await asyncio.sleep(0.3)
        await _scan()
    except asyncio.CancelledError:
        await _scan()


async def stop_capture() -> None:
    global _ACTIVE_PROC, _ACTIVE_TASK, _LEVEL_TASK
    proc = _ACTIVE_PROC
    _ACTIVE_PROC = None

    if proc and proc.returncode is None:
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 2.0)
        except asyncio.TimeoutError:
            proc.kill()

    for task in (_LEVEL_TASK, _ACTIVE_TASK):
        if task and not task.done():
            task.cancel()
            try:
                await asyncio.wait_for(task, 1.5)
            except Exception:  # noqa: BLE001
                pass
    _LEVEL_TASK = None
    _ACTIVE_TASK = None
