# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""帮我听：实时会议听写、导入音视频、边录边落盘防崩恢复、双通道防回声、本地知识库与 search_heard。

存储结构（默认 工作文件夹/听到的/，可在 settings.yip.heard_dir 单独指定，如 ~/Personal/笔记库/听到的）：
  听到的/2026-12-01 周会/
  ├─ 录音.m4a / 录音.wav
  ├─ 逐字稿.md
  ├─ 笔记.md          # 会中自己记的，每条带会议时间
  ├─ 纪要.md
  ├─ chunks/          # 实时录音切片（防崩防休眠，散会合并后保留或清理）
  └─ .meta.json       # 会话元数据、字幕列表、标记、说话人
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import re
import shutil
import time
import uuid
import wave
from pathlib import Path

from . import caps, db, events, llm, memory, settings, textsim
from .caps import builtin as _caps_builtin

# 当前内存中正在进行的实时听写会话 id（同一时间只开一场）
_ACTIVE_ID: str = ""
_CHUNKS_SEQ: dict[str, int] = {}
_FINISHING_TASKS: dict[str, asyncio.Task] = {}
_META_LOCKS: dict[str, asyncio.Lock] = {}
_BACKFILL: dict[str, asyncio.Task] = {}
_REFINE: dict[str, asyncio.Task] = {}
_CHAN_LOCKS: dict[tuple[str, str], asyncio.Lock] = {}
# 边录边转写时留到下一片的那句话：(会议里的起点秒, 16k 单声道 PCM)
_CARRY: dict[tuple[str, str], tuple[float, bytes]] = {}
EDGE_SEC = 0.35  # 一句话结束在切片最后这么近的地方，就当它没说完
HOLD_MAX_SEC = 20.0  # 一口气说这么久还没停，就不再往后留，先出字
SLICE_SEC = 4.5  # 浏览器录音切片的长度；读不出时长时按它算


def _lock(sid: str) -> asyncio.Lock:
    """同一场的 .meta.json 同一时间只让一处改：边录边转写、补转写、记笔记会同时来"""
    return _META_LOCKS.setdefault(sid, asyncio.Lock())


def heard_root() -> Path:
    """知识库根目录：默认 工作文件夹/听到的，支持设置里单独指到笔记库。"""
    custom = str(settings.yip().get("heard_dir") or "").strip()
    if custom and "PYTEST_CURRENT_TEST" not in os.environ:
        p = Path(os.path.expanduser(custom)).resolve()
    else:
        p = settings.workspace() / "听到的"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _safe_folder_name(title: str) -> str:
    clean = re.sub(r'[\\/:*?"<>|]+', "-", (title or "").strip()).strip(". -") or "会议记录"
    return f"{dt.datetime.now():%Y-%m-%d} {clean[:30]}"


def _find_session_dir(sid: str) -> Path | None:
    root = heard_root()
    for sub in root.iterdir():
        if not sub.is_dir():
            continue
        mf = sub / ".meta.json"
        if mf.is_file():
            try:
                if json.loads(mf.read_text("utf-8")).get("id") == sid:
                    return sub
            except Exception:  # noqa: BLE001
                continue
    return None


def _load_meta(sdir: Path) -> dict:
    return json.loads((sdir / ".meta.json").read_text("utf-8"))


def _save_meta(sdir: Path, meta: dict) -> None:
    (sdir / ".meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")


def _fmt_ts(sec: float) -> str:
    """一小时以内 mm:ss，过了 h:mm:ss；会议助手引用的时间点和界面显示一致"""
    s = max(0, int(sec))
    if s >= 3600:
        return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"
    return f"{s // 60:02d}:{s % 60:02d}"


def _write_transcript_md(sdir: Path, meta: dict) -> None:
    lines = [
        f"# {meta['title']} · 逐字稿",
        f"- 时间：{meta.get('created_str') or ''}",
        f"- 时长：{max(1, round(float(meta.get('duration') or 0) / 60))} 分钟",
        "",
    ]
    for c in meta.get("cues") or []:
        mark = " ★" if c.get("marked") else ""
        lines.append(f"- **[{_fmt_ts(c.get('start', 0))}] {c.get('speaker') or '说话人 1'}**{mark}：{c.get('text', '')}")
    (sdir / "逐字稿.md").write_text("\n".join(lines) + "\n", "utf-8")


def _index_session(meta: dict) -> None:
    """把一场听到的内容同步进 SQLite 索引（支持关键词与语义混合搜）。"""
    con = db.connect()
    with db._lock:
        con.execute(
            """CREATE TABLE IF NOT EXISTS heard_cues (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT NOT NULL,
                title TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                cue_idx INTEGER NOT NULL,
                start_sec REAL NOT NULL,
                speaker TEXT NOT NULL,
                text TEXT NOT NULL,
                marked INTEGER DEFAULT 0
            )"""
        )
        con.execute("DELETE FROM heard_cues WHERE session_id=?", (meta["id"],))
        rows = [
            (
                meta["id"],
                meta["title"],
                int(meta.get("created_at") or int(time.time() * 1000)),
                i,
                float(c.get("start") or 0),
                str(c.get("speaker") or "说话人 1"),
                str(c.get("text") or ""),
                1 if c.get("marked") else 0,
            )
            for i, c in enumerate(meta.get("cues") or [])
            if str(c.get("text") or "").strip()
        ]
        if rows:
            con.executemany(
                "INSERT INTO heard_cues(session_id, title, created_at, cue_idx, start_sec, speaker, text, marked) "
                "VALUES (?,?,?,?,?,?,?,?)",
                rows,
            )
        con.commit()


# ---------- 1. 实时听写会话（边录边落盘 + 防崩恢复） ----------
def active_session() -> dict | None:
    if not _ACTIVE_ID:
        return None
    sdir = _find_session_dir(_ACTIVE_ID)
    return _load_meta(sdir) if sdir else None


def start_session(title: str = "", *, mode: str = "mic", local_only: bool = False, transcribe: bool) -> dict:
    global _ACTIVE_ID
    sid = uuid.uuid4().hex[:10]
    clean_title = (title or "").strip() or f"会议 {dt.datetime.now():%H:%M}"
    base_name = _safe_folder_name(clean_title)
    sdir = heard_root() / base_name
    if sdir.exists():
        sdir = heard_root() / f"{base_name}-{sid[:4]}"
    (sdir / "chunks").mkdir(parents=True, exist_ok=True)
    now_ms = int(time.time() * 1000)
    meta = {
        "id": sid,
        "title": clean_title,
        "folder": sdir.name,
        "dir": str(sdir),
        "mode": mode if mode in ("mic", "system", "both") else "mic",
        "local_only": bool(local_only),
        "status": "recording",
        "created_at": now_ms,
        "created_str": dt.datetime.now().strftime("%Y-%m-%d %H:%M"),
        "duration": 0.0,
        "audio_file": "",
        "summary": "",
        "todos": [],
        "decisions": [],
        "cues": [],
        "transcribe": bool(transcribe),
        "pending": [],  # 转写关着时录下的切片：{file, offset, channel}，打开转写或停止后补上
        "notes": [],
    }
    _save_meta(sdir, meta)
    _write_transcript_md(sdir, meta)
    _ACTIVE_ID = sid
    _CHUNKS_SEQ[sid] = 0
    events.publish("heard_state", {"active": True, "id": sid, "title": clean_title, "started_at": now_ms, "mode": meta["mode"]})
    return meta


def _is_echo(mic_text: str, recent_cues: list[dict], now_sec: float) -> bool:
    """双通道外放回声过滤：麦克风在系统声音播放后 2 秒内录到高度重合句子则判定为回声。"""
    a = textsim.grams(mic_text)
    if not a:
        return False
    for c in reversed(recent_cues[-6:]):
        if c.get("channel") != "system":
            continue
        # 两个声道各按真实时间排，回声和原声在时间上重叠：落在原声开始前 1 秒到结束后 2.5 秒之间才算
        if not (float(c.get("start") or 0) - 1.0 <= now_sec <= float(c.get("end") or 0) + 2.5):
            continue
        b = textsim.grams(str(c.get("text") or ""))
        if b and len(a & b) / min(len(a), len(b)) >= 0.65:
            return True
    return False


def chunk_seconds(path: Path) -> float:
    """一片录音有多长：转写关着时靠它推进时间轴。WAV 读文件头，别的格式问 ffprobe，都不行按切片长度算。"""
    if path.suffix.lower() == ".wav":
        try:
            with wave.open(str(path), "rb") as w:
                return w.getnframes() / float(w.getframerate() or 1)
        except (wave.Error, EOFError, OSError):
            pass
    fp = _caps_builtin._find_bin("ffprobe")
    if fp:
        import subprocess
        try:
            out = subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                                 capture_output=True, text=True, timeout=10).stdout.strip()
            return float(out)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    return SLICE_SEC


def _speaker_of(mode: str, channel: str) -> str:
    if mode == "both" and channel == "mic":
        return "我"
    if mode == "both" and channel == "system":
        return "对方"
    return "说话人 1"


async def _hear(path: Path) -> tuple[list[dict], float]:
    """转写一片：返回（句子 [{start, end, text}]，这片的时长），时间从这片开头算。"""
    r = await caps.run("hear", audio=path, lang="auto")
    dur = float(r.get("duration") or 0.0)
    out = []
    for seg in r.get("segments") or []:
        tx = _caps_builtin.clean_transcript_text(str(seg.get("text") or ""))
        if tx:
            out.append({"start": float(seg.get("start") or 0.0), "end": float(seg.get("end") or dur), "text": tx})
    return out, dur


def _add_cues(meta: dict, segs: list[dict], base: float, channel: str) -> list[dict]:
    """把一片的句子按会议时间加进逐字稿；双通道时去掉麦克风录到的外放回声"""
    added = []
    for seg in segs:
        st = round(base + seg["start"], 1)
        if meta.get("mode") == "both" and channel == "mic" and _is_echo(seg["text"], meta["cues"], st):
            continue
        cue = {"start": st, "end": round(base + seg["end"], 1), "speaker": _speaker_of(meta.get("mode") or "", channel),
               "text": seg["text"], "channel": channel, "marked": False}
        meta["cues"].append(cue)
        added.append(cue)
    return added


def split_tail(segs: list[dict], total: float) -> tuple[list[dict], float | None]:
    """切片最后一句碰到了切片结尾，多半话没说完：先不出这句，返回它的起点，拼到下一片再转写"""
    if not segs:
        return segs, None
    last = segs[-1]
    if float(last["end"]) >= total - EDGE_SEC and total - float(last["start"]) < HOLD_MAX_SEC:
        return segs[:-1], max(0.0, float(last["start"]) - 0.15)
    return segs, None


async def _hear_pcm(sdir: Path, pcm: bytes, stem: str) -> list[dict]:
    from .heard_refine import write_wav
    live = sdir / ".live"
    live.mkdir(exist_ok=True)
    wav = live / f"{stem}_{uuid.uuid4().hex[:6]}.wav"
    try:
        write_wav(pcm, wav)
        segs, _ = await _hear(wav)
        return segs
    finally:
        wav.unlink(missing_ok=True)


async def _hear_live(sid: str, sdir: Path, channel: str, chunk: Path, base: float) -> list[tuple[float, list[dict]]]:
    """转写一片并接上上一片留下的半句话；返回一组（起点，句子），句子的时间从各自的起点算"""
    key = (sid, channel)
    ff = _caps_builtin._find_bin("ffmpeg")
    raw = sdir / ".live" / f"{chunk.stem}.pcm"
    raw.parent.mkdir(exist_ok=True)
    if not ff or not await _decode_one(ff, chunk, raw):
        segs, _ = await _hear(chunk)
        return [(base, segs)]
    pcm = raw.read_bytes()
    raw.unlink(missing_ok=True)
    out: list[tuple[float, list[dict]]] = []
    carry = _CARRY.pop(key, None)
    start = base
    if carry:
        c_start, c_pcm = carry
        if abs(c_start + len(c_pcm) / 32000 - base) <= 0.1:
            start, pcm = c_start, c_pcm + pcm
        else:  # 中间关过转写或续录过，接不上：留着的那句单独出
            out.append((c_start, await _hear_pcm(sdir, c_pcm, chunk.stem)))
    segs = await _hear_pcm(sdir, pcm, chunk.stem)
    emit, hold = split_tail(segs, len(pcm) / 32000)
    if hold is not None:
        cut = int(hold * 16000) * 2
        _CARRY[key] = (start + hold, pcm[cut:])
    out.append((start, emit))
    return out


async def flush_live(sid: str) -> None:
    """停录时把各声道留着的半句话转写出来"""
    sdir = _find_session_dir(sid)
    for key in [k for k in _CARRY if k[0] == sid]:
        c_start, c_pcm = _CARRY.pop(key)
        if not sdir:
            continue
        async with _chan_lock(sid, key[1]):
            segs = await _hear_pcm(sdir, c_pcm, f"tail_{key[1]}")
            async with _lock(sid):
                meta = _load_meta(sdir)
                added = _add_cues(meta, segs, c_start, key[1])
                meta["cues"].sort(key=lambda c: float(c.get("start") or 0.0))
                _save_meta(sdir, meta)
                _write_transcript_md(sdir, meta)
            if added:
                events.publish("heard_cue", {"id": sid, "cues": added, "duration": meta["duration"]})


def _chan_lock(sid: str, channel: str) -> asyncio.Lock:
    """同一声道的切片按到达顺序一片片转写：后一片要接前一片留下的半句话"""
    return _CHAN_LOCKS.setdefault((sid, channel), asyncio.Lock())


async def append_chunk(sid: str, raw: bytes, *, channel: str = "mic", ext: str = ".webm", offset_sec: float | None = None) -> dict:
    """收到一片录音：立即写盘防丢。转写开着就转写、防回声、落盘逐字稿并推字幕；关着就只记下来，等打开或停止后补。"""
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到正在进行的听写会话")
    seq = _CHUNKS_SEQ.get(sid, 0) + 1
    _CHUNKS_SEQ[sid] = seq
    suffix = ext if ext.startswith(".") else f".{ext}"
    chunk_path = sdir / "chunks" / f"{seq:04d}_{channel}{suffix}"
    chunk_path.write_bytes(raw)
    async with _chan_lock(sid, channel):
        return await _append_chunk(sid, sdir, chunk_path, channel, offset_sec)


async def _append_chunk(sid: str, sdir: Path, chunk_path: Path, channel: str, offset_sec: float | None) -> dict:
    secs = await asyncio.to_thread(chunk_seconds, chunk_path)

    # 每个声道各记各的位置：转写要几秒，期间同声道的下一片、另一声道的同时段片进来，起点都不会算错
    async with _lock(sid):
        meta = _load_meta(sdir)
        ends = meta.setdefault("chan_end", {})
        base = float(ends.get(channel, meta.get("run_start") or 0.0)) if offset_sec is None else float(offset_sec)
        ends[channel] = round(base + secs, 2)
        meta["duration"] = round(max(float(meta.get("duration") or 0.0), base + secs), 1)
        meta.setdefault("chunk_at", {})[chunk_path.name] = round(base, 2)
        on = meta.get("transcribe", True)
        if not on:
            meta.setdefault("pending", []).append({"file": chunk_path.name, "offset": round(base, 2), "channel": channel})
        _save_meta(sdir, meta)
    if not on:
        return {"ok": True, "added": [], "duration": meta["duration"], "pending": len(meta["pending"])}

    parts = await _hear_live(sid, sdir, channel, chunk_path, base)
    async with _lock(sid):
        meta = _load_meta(sdir)
        added = [c for st, segs in parts for c in _add_cues(meta, segs, st, channel)]
        meta["cues"].sort(key=lambda c: float(c.get("start") or 0.0))
        _save_meta(sdir, meta)
        _write_transcript_md(sdir, meta)
    if added:
        _index_session(meta)
        events.publish("heard_cue", {"id": sid, "cues": added, "duration": meta["duration"]})
    return {"ok": True, "added": added, "duration": meta["duration"]}


async def set_transcribe(sid: str, on: bool) -> dict:
    """会中随时开关转写：关掉只停转写不停录音；打开时把关着期间录的补上。"""
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    async with _lock(sid):
        meta = _load_meta(sdir)
        meta["transcribe"] = bool(on)
        _save_meta(sdir, meta)
    events.publish("heard_transcribe", {"id": sid, "on": bool(on), "pending": len(meta.get("pending") or [])})
    if on:
        start_backfill(sid)
    return meta


def start_backfill(sid: str) -> asyncio.Task | None:
    """后台补转写；同一场同一时间只跑一个"""
    t = _BACKFILL.get(sid)
    if t and not t.done():
        return t
    sdir = _find_session_dir(sid)
    if not sdir or not (_load_meta(sdir).get("pending")):
        return None
    t = asyncio.create_task(_backfill(sid))
    _BACKFILL[sid] = t
    return t


async def wait_backfill(sid: str) -> None:
    """整理纪要前等补转写做完：纪要要用全的逐字稿"""
    t = start_backfill(sid)
    if t:
        await t


async def _backfill(sid: str) -> None:
    sdir = _find_session_dir(sid)
    try:
        while sdir:
            async with _lock(sid):
                pend = list(_load_meta(sdir).get("pending") or [])
            if not pend:
                break
            item = pend[0]
            segs: list[dict] = []
            f = sdir / "chunks" / str(item.get("file") or "")
            if f.is_file():
                try:
                    segs, _ = await _hear(f)
                except Exception:  # noqa: BLE001 — 一片转不出来不拖垮整场，跳过
                    segs = []
            async with _lock(sid):
                meta = _load_meta(sdir)
                _add_cues(meta, segs, float(item.get("offset") or 0.0), str(item.get("channel") or "mic"))
                meta["cues"].sort(key=lambda c: float(c.get("start") or 0.0))
                meta["pending"] = [x for x in meta.get("pending") or [] if x.get("file") != item.get("file")]
                _save_meta(sdir, meta)
                _write_transcript_md(sdir, meta)
                left = len(meta["pending"])
            _index_session(meta)
            events.publish("heard_backfill", {"id": sid, "left": left})
    finally:
        _BACKFILL.pop(sid, None)


def mark_cue(sid: str, index: int = -1, note: str = "") -> dict | None:
    """开会中途说「这句记下来」：标黄最新一句（或指定句）。"""
    sdir = _find_session_dir(sid)
    if not sdir:
        return None
    meta = _load_meta(sdir)
    cues = meta.get("cues") or []
    if not cues:
        return None
    idx = index if 0 <= index < len(cues) else len(cues) - 1
    cues[idx]["marked"] = True
    if note:
        cues[idx]["mark_note"] = note
    _save_meta(sdir, meta)
    _write_transcript_md(sdir, meta)
    _index_session(meta)
    events.publish("heard_mark", {"id": sid, "index": idx, "cue": cues[idx]})
    return cues[idx]


def _write_notes_md(sdir: Path, meta: dict) -> None:
    notes = meta.get("notes") or []
    f = sdir / "笔记.md"
    if not notes:
        f.unlink(missing_ok=True)
        return
    lines = [f"# {meta['title']} · 笔记", f"- 时间：{meta.get('created_str') or ''}", ""]
    lines += [f"- [{_fmt_ts(n.get('at', 0))}] {n.get('text', '')}" for n in notes]
    f.write_text("\n".join(lines) + "\n", "utf-8")


async def add_note(sid: str, text: str, *, at: float | None) -> dict:
    """会中记一笔：带会议时间（前端按录音计时传，没传就按已录到的长度），存进 笔记.md，整理纪要时当重点"""
    tx = text.strip()
    if not tx:
        raise caps.CapError("笔记是空的")
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    async with _lock(sid):
        meta = _load_meta(sdir)
        sec = float(meta.get("duration") or 0.0) if at is None else max(0.0, float(at))
        note = {"id": uuid.uuid4().hex[:8], "at": round(sec, 1), "text": tx, "created_at": int(time.time() * 1000)}
        meta.setdefault("notes", []).append(note)
        meta["notes"].sort(key=lambda n: float(n.get("at") or 0.0))
        _save_meta(sdir, meta)
        _write_notes_md(sdir, meta)
    events.publish("heard_note", {"id": sid})
    return note


async def edit_note(sid: str, nid: str, text: str) -> dict:
    """改一条笔记；改成空的就是删掉"""
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    async with _lock(sid):
        meta = _load_meta(sdir)
        notes = meta.get("notes") or []
        hit = next((n for n in notes if n.get("id") == nid), None)
        if not hit:
            raise caps.CapError("这条笔记已经不在了")
        if text.strip():
            hit["text"] = text.strip()
        else:
            notes.remove(hit)
        meta["notes"] = notes
        _save_meta(sdir, meta)
        _write_notes_md(sdir, meta)
    events.publish("heard_note", {"id": sid})
    return {"ok": True, "notes": notes}


def recover_interrupted() -> list[dict]:
    """扫描异常中断（闪退、合盖休眠）留下的未收尾听写草稿。"""
    out: list[dict] = []
    for sub in sorted(heard_root().iterdir(), reverse=True):
        if not sub.is_dir():
            continue
        mf = sub / ".meta.json"
        if not mf.is_file():
            continue
        try:
            meta = json.loads(mf.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        if meta.get("status") == "recording" and meta.get("id") != _ACTIVE_ID:
            out.append({
                "id": meta["id"],
                "title": meta["title"],
                "duration": float(meta.get("duration") or 0.0),
                "cues_count": len(meta.get("cues") or []),
                "created_str": meta.get("created_str") or "",
            })
    return out


# ---------- 2. 合并录音 + 整理纪要/待办/决定 ----------
MERGE_RATE = 16000  # 合并后的采样率：和转写用的一致，人声足够，文件小


def _chunk_files(sdir: Path) -> list[Path]:
    """按序号排的切片；只收音频（.concat.txt 这类临时文件不算）"""
    d = sdir / "chunks"
    if not d.is_dir():
        return []
    return sorted((p for p in d.iterdir() if p.is_file() and re.match(r"^\d+_", p.name)
                   and p.suffix.lower() in (".webm", ".wav", ".m4a", ".mp4", ".ogg", ".mp3", ".aac", ".caf")),
                  key=lambda p: (int(p.name.split("_", 1)[0]), p.name))


async def _decode_one(ff: str, src: Path, dst: Path) -> bool:
    proc = await asyncio.create_subprocess_exec(
        ff, "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", str(MERGE_RATE),
        "-f", "s16le", str(dst), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    try:
        await asyncio.wait_for(proc.wait(), 30)
    except asyncio.TimeoutError:
        proc.kill()
        return False
    return proc.returncode == 0 and dst.is_file()


_MERGE_LOCKS: dict[str, asyncio.Lock] = {}


async def _merge_chunks(sdir: Path) -> str:
    """同一场同一时间只合并一次：停止后台在合、紧接着又点了整理纪要，后一个等前一个合完再合"""
    lock = _MERGE_LOCKS.setdefault(str(sdir), asyncio.Lock())
    async with lock:
        return await _merge_chunks_now(sdir)


async def _merge_chunks_now(sdir: Path) -> str:
    """把切片拼成一个完整录音。
    每一片先单独解码成同一种 PCM（16 kHz 单声道）再首尾相接，最后编一次 AAC。
    以前直接把切片丢给 ffmpeg 的 concat：同一场里混着麦克风的 48 kHz AAC 和系统声音的 16 kHz WAV，
    或者浏览器给的分片 MP4（文件名是 .webm），concat 会把后面的片按第一片的参数硬读，出来全是电流声，
    时长也对不上（一个小时的会议拼成三个多小时）。转写是逐片做的，所以逐字稿一直是对的。
    解码失败的片跳过，不拖垮整场。"""
    files = _chunk_files(sdir)
    if not files:
        return ""
    ff = _caps_builtin._find_bin("ffmpeg")
    if not ff:
        dest = sdir / f"录音{files[0].suffix}"
        shutil.copyfile(files[0], dest)
        return dest.name
    tmp = sdir / ".merge"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    pcm = tmp / "all.pcm"
    dest = sdir / "录音.m4a"
    part = sdir / ".录音.part.m4a"
    try:
        sem = asyncio.Semaphore(6)

        async def one(i: int, f: Path) -> Path | None:
            out = tmp / f"{i:05d}.pcm"
            async with sem:
                return out if await _decode_one(ff, f, out) else None

        outs = await asyncio.gather(*(one(i, f) for i, f in enumerate(files)))
        good = [o for o in outs if o]
        if not good:
            return ""
        with pcm.open("wb") as w:
            for o in good:
                with o.open("rb") as r:
                    shutil.copyfileobj(r, w, 1 << 20)
                o.unlink(missing_ok=True)
        proc = await asyncio.create_subprocess_exec(
            ff, "-v", "error", "-y", "-f", "s16le", "-ar", str(MERGE_RATE), "-ac", "1", "-i", str(pcm),
            "-c:a", "aac", "-b:a", "48k", "-movflags", "+faststart", str(part),
            stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
        secs = pcm.stat().st_size / (MERGE_RATE * 2)
        _, err = await asyncio.wait_for(proc.communicate(), max(120.0, secs / 4))
        if proc.returncode != 0 or not part.is_file():
            return ""
        part.replace(dest)  # 先写临时文件再换名：合到一半出错，旧录音还在
        return dest.name
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        part.unlink(missing_ok=True)


SUMMARY_PROMPT = """把下面的会议/录音逐字稿整理成结构化纪要（请自动忽略口语语气词、重复或环境杂音）。今天是 {today}，主题：{title}。
请只输出 JSON：
{{
  "summary": "2 到 4 句说清核心结论与背景",
  "decisions": ["已定下来的决定（写清谁说的、关键数字）"],
  "todos": [{{"who": "负责人或空", "what": "具体要做什么", "when": "截止时间或空"}}],
  "followups": ["还没定下来、待跟进的事项"]
}}
{notes}逐字稿：
{transcript}"""


def local_override(local_only: bool) -> tuple[dict | None, str]:
    """勾了「只在本机」就只用本机 Ollama：返回（模型覆盖，用不了的原因）"""
    if not local_only:
        return None, ""
    from .caps import local_models
    ol = local_models.ollama_status()
    if not (ol["running"] and ol["models"]):
        return None, "已勾选「仅本机整理」，但 Ollama 未启动或未拉取模型"
    return {"provider": "ollama", "base_url": "http://localhost:11434/v1", "api_key": "", "model": ol["models"][0]}, ""


async def _summarize(meta: dict, local_only: bool) -> dict:
    cues = meta.get("cues") or []
    if not cues and not meta.get("notes"):
        return {"summary": "没有录到人声内容", "decisions": [], "todos": [], "followups": []}
    tx = "\n".join(f"[{_fmt_ts(c.get('start', 0))}] {c.get('speaker', '说话人')}: {c.get('text', '')}" for c in cues)
    note_lines = [f"[{_fmt_ts(n.get('at', 0))}] {n.get('text', '')}" for n in meta.get("notes") or []]
    # 主人会中自己记的是他认为要紧的：纪要优先覆盖，逐字稿里对应时间点附近的话用来补全细节
    notes_block = ("主人会中记的笔记（这些是重点，纪要必须覆盖，对照逐字稿同一时间点补全细节）：\n" + "\n".join(note_lines) + "\n\n") if note_lines else ""

    override, why = local_override(local_only)
    if why:
        return {"summary": f"{why}，已保留完整逐字稿。", "decisions": [], "todos": [], "followups": []}

    if not override and not llm.configured():
        # 无模型兜底：直接摘录标黄句和前几句
        marked = [n["text"] for n in meta.get("notes") or []] + [c["text"] for c in cues if c.get("marked")]
        return {
            "summary": "；".join((marked or [c["text"] for c in cues[:3]])[:3]),
            "decisions": marked[:5],
            "todos": [],
            "followups": [],
        }

    try:
        r = await llm.chat_json(
            [{"role": "user", "content": SUMMARY_PROMPT.format(
                today=dt.datetime.now().strftime("%Y-%m-%d"), title=meta["title"], transcript=tx[:24000], notes=notes_block
            )}],
            fast=True, timeout=90, override=override,
        )
        return {
            "summary": str(r.get("summary") or "").strip(),
            "decisions": [str(x) for x in (r.get("decisions") or []) if str(x).strip()],
            "todos": [x for x in (r.get("todos") or []) if isinstance(x, dict) and x.get("what")],
            "followups": [str(x) for x in (r.get("followups") or []) if str(x).strip()],
        }
    except Exception:  # noqa: BLE001
        return {
            "summary": " ".join(c["text"] for c in cues[:3])[:200],
            "decisions": [c["text"] for c in cues if c.get("marked")],
            "todos": [],
            "followups": [],
        }


def _write_summary_md(sdir: Path, meta: dict, res: dict) -> None:
    lines = [f"# {meta['title']} · 纪要", f"- 时间：{meta.get('created_str') or ''}", ""]
    if res.get("summary"):
        lines += ["## 概要", res["summary"], ""]
    if res.get("decisions"):
        lines += ["## 决定", *[f"- {d}" for d in res["decisions"]], ""]
    if res.get("todos"):
        lines += [
            "## 待办",
            *[f"- [ ] {('**' + t['who'] + '** ') if t.get('who') else ''}{t['what']}{('（' + t['when'] + '）') if t.get('when') else ''}"
              for t in res["todos"]],
            "",
        ]
    if res.get("followups"):
        lines += ["## 待跟进", *[f"- {f}" for f in res["followups"]], ""]
    if meta.get("notes"):
        lines += ["## 会中笔记", *[f"- [{_fmt_ts(n.get('at', 0))}] {n.get('text', '')}" for n in meta["notes"]], ""]
    (sdir / "纪要.md").write_text("\n".join(lines).strip() + "\n", "utf-8")


def _audio_stale(sdir: Path, meta: dict) -> bool:
    """录音文件比最新的切片旧：停了以后又继续录过，得重新合并"""
    af = sdir / str(meta.get("audio_file") or "")
    if not af.is_file():
        return True
    files = _chunk_files(sdir)
    return bool(files) and max(p.stat().st_mtime for p in files) > af.stat().st_mtime


def _chunk_channel(p: Path) -> str:
    ch = p.stem.split("_", 1)[1] if "_" in p.stem else "mic"
    return "mic" if ch == "import" else ch


async def _channel_pcm(sdir: Path, meta: dict) -> dict[str, bytes]:
    """每个声道按会议时间铺成一条完整的 PCM；中间没录的地方补静音"""
    ff = _caps_builtin._find_bin("ffmpeg")
    if not ff:
        return {}
    files = _chunk_files(sdir)
    tmp = sdir / ".refine"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    try:
        if not files and meta.get("audio_file") and (sdir / str(meta["audio_file"])).is_file():
            out = tmp / "import.pcm"
            ok = await _decode_one_long(ff, sdir / str(meta["audio_file"]), out)
            return {"mic": out.read_bytes()} if ok else {}
        at = meta.get("chunk_at") or {}
        bufs: dict[str, bytearray] = {}
        for i, f in enumerate(files):
            out = tmp / f"{i:05d}.pcm"
            if not await _decode_one(ff, f, out):
                continue
            buf = bufs.setdefault(_chunk_channel(f), bytearray())
            pos = int(float(at[f.name]) * MERGE_RATE) * 2 if f.name in at else len(buf)
            if pos > len(buf):
                buf.extend(bytes(pos - len(buf)))
            buf.extend(out.read_bytes())
            out.unlink(missing_ok=True)
        return {k: bytes(v) for k, v in bufs.items()}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def _decode_one_long(ff: str, src: Path, dst: Path) -> bool:
    proc = await asyncio.create_subprocess_exec(
        ff, "-v", "error", "-y", "-i", str(src), "-vn", "-ac", "1", "-ar", str(MERGE_RATE),
        "-f", "s16le", str(dst), stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
    await proc.wait()
    return proc.returncode == 0 and dst.is_file()


def _voiceprint_embs() -> dict[str, list[float]]:
    p = _voiceprints_path()
    try:
        raw = json.loads(p.read_text("utf-8")) if p.is_file() else {}
    except Exception:  # noqa: BLE001
        return {}
    return {k: v["emb"] for k, v in raw.items() if isinstance(v, dict) and v.get("emb")}


async def _refine(sid: str) -> str:
    """整场重转：按连续录音重新断句、分说话人，换掉边录边出的逐字稿。返回 done / skipped / busy"""
    from . import heard_refine as hr
    sdir = _find_session_dir(sid)
    if not sdir:
        return "skipped"
    ok, diar, _ = hr.models_ready()
    if not ok:
        return "skipped"
    if not diar:
        diar = await hr.ensure_speaker_model(180)
    meta = _load_meta(sdir)
    mode = meta.get("mode") or "mic"
    chans = await _channel_pcm(sdir, meta)
    if not chans:
        return "skipped"
    vps = _voiceprint_embs()
    new: list[dict] = []
    embs: dict[str, list[float]] = {}
    for channel in sorted(chans, key=lambda c: c != "system"):  # 先系统声音：去麦克风回声要对着它比
        pcm = chans[channel]
        if len(pcm) < MERGE_RATE:  # 不到半秒
            continue
        wav = sdir / f".refine_{channel}.wav"
        hr.write_wav(pcm, wav)
        try:
            r = await hr.transcribe_full(wav, diarize=diar and not (mode == "both" and channel == "mic"), threshold=hr.CLUSTER_THRESHOLD)
        finally:
            wav.unlink(missing_ok=True)
        if mode == "both" and channel == "mic":
            names = {s["spk"]: "我" for s in r["segments"]}
        elif mode == "both":
            names = hr.name_speakers(r["segments"], r["clusters"], vps, prefix="对方", solo="对方")
        else:
            names = hr.name_speakers(r["segments"], r["clusters"], vps, prefix="说话人", solo="说话人 1")
        for spk, nm in names.items():
            if r["clusters"].get(spk) and nm != "我":
                embs[nm] = r["clusters"][spk]
        for seg in r["segments"]:
            st = round(seg["start"], 1)
            if mode == "both" and channel == "mic" and _is_echo(seg["text"], new, st):
                continue
            new.append({"start": st, "end": round(seg["end"], 1), "speaker": names.get(seg["spk"], "说话人 1"),
                        "text": seg["text"], "channel": channel, "marked": False})
    async with _lock(sid):
        meta = _load_meta(sdir)
        if _ACTIVE_ID == sid:  # 整理途中又开录了，这次的结果作废
            return "busy"
        if new or not meta.get("cues"):
            new.sort(key=lambda c: c["start"])
            hr.carry_marks(meta.get("cues") or [], new)
            meta["cues"] = new
            meta["speaker_emb"] = embs
            meta["pending"] = []
        meta["duration"] = round(max(float(meta.get("duration") or 0.0), max(len(v) for v in chans.values()) / 32000), 1)
        meta["refined_at"] = int(time.time())
        _save_meta(sdir, meta)
        _write_transcript_md(sdir, meta)
    _index_session(meta)
    return "done"


def start_refine(sid: str) -> asyncio.Task:
    """后台整场重转；同一场同一时间只跑一个"""
    t = _REFINE.get(sid)
    if t and not t.done():
        return t

    async def run() -> None:
        sdir = _find_session_dir(sid)
        if sdir:
            async with _lock(sid):
                m = _load_meta(sdir)
                m["refining"] = True
                _save_meta(sdir, m)
        events.publish("heard_refine", {"id": sid, "state": "running"})
        state, err = "error", ""
        try:
            state = await _refine(sid)
        except Exception as e:  # noqa: BLE001 — 重转失败不影响已有的逐字稿
            err = str(e)[:200]
        finally:
            if sdir:
                async with _lock(sid):
                    m = _load_meta(sdir)
                    m["refining"] = False
                    _save_meta(sdir, m)
            _REFINE.pop(sid, None)
        if state == "skipped":
            start_backfill(sid)
        events.publish("heard_refine", {"id": sid, "state": state, "error": err})

    t = asyncio.create_task(run())
    _REFINE[sid] = t
    return t


async def wait_refine(sid: str) -> None:
    t = _REFINE.get(sid)
    if t:
        await t


def _next_chunk_seq(sdir: Path) -> int:
    """扫描 chunks/ 已有最大序号，续录时接着往后排，不覆盖旧切片。"""
    chunks_dir = sdir / "chunks"
    if not chunks_dir.is_dir():
        return 0
    best = 0
    for p in chunks_dir.iterdir():
        m = re.match(r"^(\d+)_", p.name)
        if m:
            best = max(best, int(m.group(1)))
    return best


def set_mic_source(sid: str, source: str) -> dict:
    """记下麦克风是谁在采：browser 的话窗口一刷新录音机就没了，前端靠它发现并接着录"""
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    meta = _load_meta(sdir)
    meta["mic_source"] = source
    _save_meta(sdir, meta)
    return meta


def resume_session(sid: str, *, mode: str = "mic", local_only: bool | None = None, transcribe: bool) -> dict:
    """在同一场记录上继续录音：续接时间轴与切片序号，保留已有逐字稿与纪要。"""
    global _ACTIVE_ID
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    meta = _load_meta(sdir)
    chunks_dir = sdir / "chunks"
    chunks_dir.mkdir(parents=True, exist_ok=True)
    # 若原记录是导入录音（有 audio_file 但 chunks 为空），先把原音频存为 0000 切片便于合并
    existing_chunks = [p for p in chunks_dir.iterdir() if p.is_file()]
    if not existing_chunks and meta.get("audio_file"):
        src_audio = sdir / str(meta["audio_file"])
        if src_audio.is_file():
            shutil.copyfile(src_audio, chunks_dir / f"0000_import{src_audio.suffix or '.m4a'}")

    if mode in ("mic", "system", "both"):
        meta["mode"] = mode
    if local_only is not None:
        meta["local_only"] = bool(local_only)
    meta["status"] = "recording"
    meta["transcribe"] = bool(transcribe)
    meta["chan_end"] = {}
    meta["run_start"] = float(meta.get("duration") or 0.0)  # 续录的片各声道都从现在的总时长接着排
    _save_meta(sdir, meta)
    _ACTIVE_ID = sid
    _CHUNKS_SEQ[sid] = _next_chunk_seq(sdir)
    events.publish("heard_state", {"active": True, "id": sid, "title": meta["title"], "started_at": int(time.time() * 1000), "mode": meta["mode"], "resumed": True})
    return meta


async def stop_session(sid: str) -> dict:
    """仅停止录音并在后台合并音频，不自动跑大模型整理纪要（整理纪要由用户按需触发）。"""
    global _ACTIVE_ID
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    meta = _load_meta(sdir)
    if _ACTIVE_ID == sid:
        _ACTIVE_ID = ""
    meta["status"] = "stopped"
    _save_meta(sdir, meta)
    _write_transcript_md(sdir, meta)
    _index_session(meta)
    events.publish("heard_state", {"active": False, "id": sid, "stopped": True})

    async def _merge_bg() -> None:
        try:
            await asyncio.sleep(0.45)
            await flush_live(sid)
            cur = _load_meta(sdir)
            merged = await _merge_chunks(sdir)
            if merged:
                cur["audio_file"] = merged
                _save_meta(sdir, cur)
            _write_transcript_md(sdir, cur)
            _index_session(cur)
            events.publish("heard_stopped", {"id": sid, "audio_file": cur.get("audio_file") or ""})
            start_refine(sid)  # 整场重新断句、分说话人；本机转写用不了时退回只补转写关过的那几段
        except Exception:  # noqa: BLE001
            events.publish("heard_stopped", {"id": sid})

    asyncio.create_task(_merge_bg())
    return meta


async def summarize_session_async(sid: str, *, local_only: bool | None = None) -> dict:
    """独立的整理纪要动作：随时可触发或重新整理，后台异步跑模型，不阻塞界面。"""
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    meta = _load_meta(sdir)
    if meta.get("status") == "recording":
        if _ACTIVE_ID == sid:
            raise caps.CapError("请先停止录音，再整理纪要")
        # 中断的场次（闪退、合盖）：没人在录，直接当已停止处理，不然这场永远整理不了
        meta["status"] = "stopped"
    meta["summarizing"] = True
    _save_meta(sdir, meta)

    key = f"sum:{sid}"
    if key not in _FINISHING_TASKS or _FINISHING_TASKS[key].done():
        async def _bg() -> None:
            try:
                await wait_refine(sid)
                await wait_backfill(sid)
                cur = _load_meta(sdir)
                # 以前只在还没合并过时合并：续录过的场次，后来录的部分永远进不了录音文件
                if not cur.get("audio_file") or _audio_stale(sdir, cur):
                    merged = await _merge_chunks(sdir)
                    if merged:
                        cur["audio_file"] = merged
                use_local = cur.get("local_only", False) if local_only is None else bool(local_only)
                res = await _summarize(cur, use_local)
                cur["status"] = "done"
                cur["summarizing"] = False
                cur["summary"] = res["summary"]
                cur["decisions"] = res["decisions"]
                cur["todos"] = res["todos"]
                cur["followups"] = res["followups"]
                _save_meta(sdir, cur)
                _write_transcript_md(sdir, cur)
                _write_summary_md(sdir, cur, res)
                _index_session(cur)
                for dec in res["decisions"][:5]:
                    memory.add("fact", f"（{cur['title']}）{dec}", source="heard")
                events.publish("heard_summarized", {"id": sid, "status": "done", "title": cur.get("title", "")})
            except Exception as e:  # noqa: BLE001
                try:
                    cur = _load_meta(sdir)
                    cur["summarizing"] = False
                    _save_meta(sdir, cur)
                except Exception:  # noqa: BLE001
                    pass
                events.publish("heard_summarized", {"id": sid, "status": "error", "error": str(e)})
            finally:
                _FINISHING_TASKS.pop(key, None)

        _FINISHING_TASKS[key] = asyncio.create_task(_bg())
    return meta


async def finish_session(sid: str, *, local_only: bool | None = None) -> dict:
    global _ACTIVE_ID
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    meta = _load_meta(sdir)
    if _ACTIVE_ID == sid:
        _ACTIVE_ID = ""
        events.publish("heard_state", {"active": False, "id": sid})

    await flush_live(sid)
    await start_refine(sid)
    await wait_backfill(sid)
    meta = _load_meta(sdir)
    merged = await _merge_chunks(sdir)
    if merged:
        meta["audio_file"] = merged

    use_local = meta.get("local_only", False) if local_only is None else bool(local_only)
    res = await _summarize(meta, use_local)
    meta["status"] = "done"
    meta["summarizing"] = False
    meta["summary"] = res["summary"]
    meta["decisions"] = res["decisions"]
    meta["todos"] = res["todos"]
    meta["followups"] = res["followups"]
    _save_meta(sdir, meta)
    _write_transcript_md(sdir, meta)
    _write_summary_md(sdir, meta, res)
    _index_session(meta)

    # 决定沉淀进记忆，带出处
    for dec in res["decisions"][:5]:
        memory.add("fact", f"（{meta['title']}）{dec}", source="heard")

    return meta


def abort_empty_session(sid: str) -> None:
    """启动麦克风失败时立刻回滚空会话，不留空记录。"""
    global _ACTIVE_ID
    if _ACTIVE_ID == sid:
        _ACTIVE_ID = ""
        events.publish("heard_state", {"active": False, "id": sid})
    sdir = _find_session_dir(sid)
    if sdir:
        shutil.rmtree(sdir, ignore_errors=True)


async def finish_session_async(sid: str, *, local_only: bool | None = None) -> dict:
    """立即结束录音态并返回，把合并录音与大模型整理纪要放到后台异步完成，避免停止卡顿。"""
    global _ACTIVE_ID
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    meta = _load_meta(sdir)
    if _ACTIVE_ID == sid:
        _ACTIVE_ID = ""
    meta["status"] = "finishing"
    _save_meta(sdir, meta)
    events.publish("heard_state", {"active": False, "id": sid, "finishing": True})

    if sid not in _FINISHING_TASKS or _FINISHING_TASKS[sid].done():
        async def _bg() -> None:
            try:
                # 给最后一片录音上传/落盘留极短缓冲，避免截断最后一句话
                await asyncio.sleep(0.45)
                done = await finish_session(sid, local_only=local_only)
                events.publish("heard_finished", {"id": sid, "status": "done", "title": done.get("title", "")})
            except Exception as e:  # noqa: BLE001
                events.publish("heard_finished", {"id": sid, "status": "error", "error": str(e)})
            finally:
                _FINISHING_TASKS.pop(sid, None)

        _FINISHING_TASKS[sid] = asyncio.create_task(_bg())
    return meta


async def import_media(raw: bytes, filename: str, *, title: str = "", local_only: bool = False) -> dict:
    """导入已有录音或视频文件，一键转写并整理纪要入库。"""
    ext = Path(filename or "audio.m4a").suffix or ".m4a"
    clean_title = (title or "").strip() or Path(filename or "导入录音").stem
    meta = start_session(clean_title, mode="mic", local_only=local_only, transcribe=True)
    sid = meta["id"]
    global _ACTIVE_ID
    _ACTIVE_ID = ""  # 导入是离线任务，不占实时听写状态
    events.publish("heard_state", {"active": False, "id": sid})

    sdir = Path(meta["dir"])
    audio_dest = sdir / f"录音{ext}"
    audio_dest.write_bytes(raw)
    meta["audio_file"] = audio_dest.name

    from .heard_refine import models_ready
    if models_ready()[0]:  # 收尾时会整场重转、分说话人，这里不用先转一遍
        r = {"duration": await asyncio.to_thread(chunk_seconds, audio_dest), "segments": []}
    else:
        r = await caps.run("hear", audio=audio_dest, lang="auto")
    segs = r.get("segments") or []
    meta["duration"] = float(r.get("duration") or 0.0)
    cues = []
    for s in segs:
        tx = _caps_builtin.clean_transcript_text(str(s.get("text") or ""))
        if not tx:
            continue
        cues.append({
            "start": round(float(s.get("start") or 0), 1),
            "end": round(float(s.get("end") or 0), 1),
            "speaker": "说话人 1",
            "text": tx,
            "channel": "import",
            "marked": False,
        })
    meta["cues"] = cues
    _save_meta(sdir, meta)
    return await finish_session(sid, local_only=local_only)


# ---------- 3. 声纹库与说话人改名纠错 ----------
def _voiceprints_path() -> Path:
    return db.DATA_DIR / "voiceprints.json"


def list_voiceprints() -> list[dict]:
    p = _voiceprints_path()
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text("utf-8"))
        return [{"name": k, "samples": int(v.get("samples") or 1), "updated_at": v.get("updated_at") or ""}
                for k, v in raw.items() if isinstance(v, dict)]
    except Exception:  # noqa: BLE001
        return []


def delete_voiceprint(name: str) -> bool:
    p = _voiceprints_path()
    if not p.is_file():
        return False
    raw = json.loads(p.read_text("utf-8"))
    if name in raw:
        raw.pop(name, None)
        p.write_text(json.dumps(raw, ensure_ascii=False, indent=2), "utf-8")
        return True
    return False


def delete_session(sid: str) -> bool:
    """删除一场听写记录（含本场录音/逐字稿/纪要目录与检索索引）。"""
    import shutil
    sdir = _find_session_dir(sid)
    if not sdir:
        return False
    if sid == _ACTIVE_ID:
        raise ValueError("正在录音中，请先停止录音后再删除")
    con = db.connect()
    with db._lock:
        try:
            con.execute("DELETE FROM heard_cues WHERE session_id=?", (sid,))
            con.commit()
        except Exception:  # noqa: BLE001
            pass
    shutil.rmtree(sdir, ignore_errors=True)
    return True


def rename_speaker(sid: str, cue_index: int, new_name: str, *, scope: str = "session") -> dict:
    """说话人纠错：scope='single' 只改这一句；scope='session' 这场里该原说话人都改成新名字并记入声纹库。"""
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场记录")
    meta = _load_meta(sdir)
    cues = meta.get("cues") or []
    if not (0 <= cue_index < len(cues)):
        raise caps.CapError("句子序号超出范围")
    nm = (new_name or "").strip()[:20]
    if not nm:
        raise caps.CapError("名字不能为空")
    old_name = cues[cue_index].get("speaker") or "说话人 1"
    if scope == "single":
        cues[cue_index]["speaker"] = nm
    else:
        for c in cues:
            if c.get("speaker") == old_name:
                c["speaker"] = nm
        # 记录声纹档案（供后续自动认人）
        vp_path = _voiceprints_path()
        raw = json.loads(vp_path.read_text("utf-8")) if vp_path.is_file() else {}
        cur = raw.get(nm) or {"samples": 0}
        emb = (meta.get("speaker_emb") or {}).pop(old_name, None)
        if emb:  # 有这个人的声纹就记下，下次开会认得出；记过的按次数取平均
            n = int(cur.get("samples") or 0) if cur.get("emb") else 0
            prev = cur.get("emb") or [0.0] * len(emb)
            cur["emb"] = [round((a * n + b) / (n + 1), 5) for a, b in zip(prev, emb)]
            meta.setdefault("speaker_emb", {})[nm] = emb
        cur["samples"] = int(cur.get("samples") or 0) + 1
        cur["updated_at"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
        raw[nm] = cur
        vp_path.parent.mkdir(parents=True, exist_ok=True)
        vp_path.write_text(json.dumps(raw, ensure_ascii=False, indent=2), "utf-8")

    _save_meta(sdir, meta)
    _write_transcript_md(sdir, meta)
    _index_session(meta)
    return meta


# ---------- 4. 列表、详情与 search_heard 检索 ----------
def list_sessions(limit: int = 50) -> list[dict]:
    out: list[dict] = []
    for sub in heard_root().iterdir():
        if not sub.is_dir():
            continue
        mf = sub / ".meta.json"
        if not mf.is_file():
            continue
        try:
            m = json.loads(mf.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        speakers = sorted({str(c.get("speaker") or "说话人 1") for c in (m.get("cues") or [])})
        out.append({
            "id": m["id"],
            "title": m["title"],
            "mode": m.get("mode", "mic"),
            "status": m.get("status", "done"),
            "created_at": int(m.get("created_at") or 0),
            "created_str": m.get("created_str") or "",
            "duration": float(m.get("duration") or 0.0),
            "speakers_count": len(speakers),
            "summary": m.get("summary") or "",
            "todos_count": len(m.get("todos") or []),
            "cues_count": len(m.get("cues") or []),
            "notes_count": len(m.get("notes") or []),
            "folder": m.get("folder") or sub.name,
        })
    out.sort(key=lambda x: x["created_at"], reverse=True)
    return out[:limit]


def get_session(sid: str) -> dict | None:
    sdir = _find_session_dir(sid)
    return _load_meta(sdir) if sdir else None


def audio_path_of(sid: str) -> Path | None:
    sdir = _find_session_dir(sid)
    if not sdir:
        return None
    meta = _load_meta(sdir)
    af = meta.get("audio_file")
    if af and (sdir / af).is_file():
        return sdir / af
    return None


def search_heard(query: str, limit: int = 8) -> list[dict]:
    """在所有听过的会议和录音里搜原话，返回场次、第几分钟、说话人与原话摘录。"""
    q = (query or "").strip()
    if not q:
        return []
    q_grams = textsim.grams(q)
    terms = [t for t in re.split(r"[\s，。！？、]+", q) if t]
    hits: list[tuple[float, dict]] = []

    for sub in heard_root().iterdir():
        if not sub.is_dir() or not (sub / ".meta.json").is_file():
            continue
        try:
            m = json.loads((sub / ".meta.json").read_text("utf-8"))
        except Exception:  # noqa: BLE001
            continue
        for idx, c in enumerate(m.get("cues") or []):
            tx = str(c.get("text") or "")
            sp = str(c.get("speaker") or "说话人 1")
            hay = f"{m['title']} {sp} {tx}"
            score = 0.0
            if q.lower() in hay.lower():
                score += 10.0
            for t in terms:
                if t.lower() in hay.lower():
                    score += 3.0
            if q_grams:
                overlap = len(q_grams & textsim.grams(hay))
                score += overlap / max(1, len(q_grams)) * 4.0
            if score >= 1.2:
                hits.append((score, {
                    "session_id": m["id"],
                    "title": m["title"],
                    "created_str": m.get("created_str") or "",
                    "cue_index": idx,
                    "start_sec": float(c.get("start") or 0),
                    "time_str": _fmt_ts(float(c.get("start") or 0)),
                    "speaker": sp,
                    "text": tx,
                    "score": round(score, 2),
                }))

    hits.sort(key=lambda x: x[0], reverse=True)
    return [h for _, h in hits[:limit]]
