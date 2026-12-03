# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""帮我听：实时会议听写、导入音视频、边录边落盘防崩恢复、双通道防回声、本地知识库与 search_heard。

存储结构（默认 工作文件夹/听到的/，可在 settings.yip.heard_dir 单独指定，如 ~/Personal/笔记库/听到的）：
  听到的/2026-12-01 周会/
  ├─ 录音.m4a / 录音.wav
  ├─ 逐字稿.md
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
from pathlib import Path

from . import caps, db, events, llm, memory, settings, textsim

# 当前内存中正在进行的实时听写会话 id（同一时间只开一场）
_ACTIVE_ID: str = ""
_CHUNKS_SEQ: dict[str, int] = {}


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
    s = max(0, int(sec))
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


def start_session(title: str = "", *, mode: str = "mic", local_only: bool = False) -> dict:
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
        "mode": mode if mode in ("mic", "both") else "mic",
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
        if abs(now_sec - float(c.get("end") or 0)) > 2.5:
            continue
        b = textsim.grams(str(c.get("text") or ""))
        if b and len(a & b) / min(len(a), len(b)) >= 0.65:
            return True
    return False


async def append_chunk(sid: str, raw: bytes, *, channel: str = "mic", ext: str = ".webm", offset_sec: float | None = None) -> dict:
    """收到一片录音：立即写盘防丢 → 调 SenseVoice 转写 → 双通道防回声 → 实时落盘逐字稿并推字幕事件。"""
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到正在进行的听写会话")
    meta = _load_meta(sdir)
    seq = _CHUNKS_SEQ.get(sid, 0) + 1
    _CHUNKS_SEQ[sid] = seq
    suffix = ext if ext.startswith(".") else f".{ext}"
    chunk_path = sdir / "chunks" / f"{seq:04d}_{channel}{suffix}"
    chunk_path.write_bytes(raw)

    base_offset = float(meta.get("duration") or 0.0) if offset_sec is None else float(offset_sec)
    r = await caps.run("hear", audio=chunk_path, lang="auto")
    segs = r.get("segments") or []
    dur = float(r.get("duration") or 0.0)
    added: list[dict] = []

    for seg in segs:
        tx = str(seg.get("text") or "").strip()
        if not tx:
            continue
        st = round(base_offset + float(seg.get("start") or 0.0), 1)
        ed = round(base_offset + float(seg.get("end") or dur), 1)
        if meta.get("mode") == "both" and channel == "mic" and _is_echo(tx, meta["cues"], st):
            continue
        speaker = "我" if (meta.get("mode") == "both" and channel == "mic") else ("对方" if channel == "system" else "说话人 1")
        cue = {"start": st, "end": ed, "speaker": speaker, "text": tx, "channel": channel, "marked": False}
        meta["cues"].append(cue)
        added.append(cue)

    meta["duration"] = round(max(float(meta.get("duration") or 0.0), base_offset + dur), 1)
    _save_meta(sdir, meta)
    _write_transcript_md(sdir, meta)
    if added:
        _index_session(meta)
        events.publish("heard_cue", {"id": sid, "cues": added, "duration": meta["duration"]})
    return {"ok": True, "added": added, "duration": meta["duration"]}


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
async def _merge_chunks(sdir: Path) -> str:
    chunks_dir = sdir / "chunks"
    files = sorted(p for p in chunks_dir.iterdir() if p.is_file()) if chunks_dir.is_dir() else []
    if not files:
        return ""
    if len(files) == 1:
        dest = sdir / f"录音{files[0].suffix}"
        shutil.copyfile(files[0], dest)
        return dest.name
    ff = shutil.which("ffmpeg")
    if ff:
        lst = sdir / ".concat.txt"
        lst.write_text("\n".join(f"file '{p.resolve()}'" for p in files), "utf-8")
        dest = sdir / "录音.m4a"
        proc = await asyncio.create_subprocess_exec(
            ff, "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", str(lst),
            "-c:a", "aac", "-b:a", "64k", str(dest),
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
        )
        await asyncio.wait_for(proc.communicate(), 120)
        lst.unlink(missing_ok=True)
        if proc.returncode == 0 and dest.is_file():
            return dest.name
    # 无 ffmpeg 兜底保留第一片
    dest = sdir / f"录音{files[0].suffix}"
    shutil.copyfile(files[0], dest)
    return dest.name


SUMMARY_PROMPT = """把下面的会议/录音逐字稿整理成结构化纪要。今天是 {today}，主题：{title}。
请只输出 JSON：
{{
  "summary": "2 到 4 句说清核心结论与背景",
  "decisions": ["已定下来的决定（写清谁说的、关键数字）"],
  "todos": [{{"who": "负责人或空", "what": "具体要做什么", "when": "截止时间或空"}}],
  "followups": ["还没定下来、待跟进的事项"]
}}
逐字稿：
{transcript}"""


async def _summarize(meta: dict, local_only: bool) -> dict:
    cues = meta.get("cues") or []
    if not cues:
        return {"summary": "没有录到人声内容", "decisions": [], "todos": [], "followups": []}
    tx = "\n".join(f"[{_fmt_ts(c.get('start', 0))}] {c.get('speaker', '说话人')}: {c.get('text', '')}" for c in cues)

    override = None
    if local_only:
        from .caps import local_models
        ol = local_models.ollama_status()
        if not (ol["running"] and ol["models"]):
            return {
                "summary": "已勾选「仅本机整理」，但 Ollama 未启动或未拉取模型，已保留完整逐字稿。",
                "decisions": [], "todos": [], "followups": [],
            }
        override = {"provider": "ollama", "base_url": "http://localhost:11434/v1", "api_key": "", "model": ol["models"][0]}

    if not override and not llm.configured():
        # 无模型兜底：直接摘录标黄句和前几句
        marked = [c["text"] for c in cues if c.get("marked")]
        return {
            "summary": "；".join((marked or [c["text"] for c in cues[:3]])[:3]),
            "decisions": marked[:5],
            "todos": [],
            "followups": [],
        }

    try:
        r = await llm.chat_json(
            [{"role": "user", "content": SUMMARY_PROMPT.format(
                today=dt.datetime.now().strftime("%Y-%m-%d"), title=meta["title"], transcript=tx[:24000]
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
    (sdir / "纪要.md").write_text("\n".join(lines).strip() + "\n", "utf-8")


async def finish_session(sid: str, *, local_only: bool | None = None) -> dict:
    global _ACTIVE_ID
    sdir = _find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    meta = _load_meta(sdir)
    if _ACTIVE_ID == sid:
        _ACTIVE_ID = ""
        events.publish("heard_state", {"active": False, "id": sid})

    if not meta.get("audio_file"):
        meta["audio_file"] = await _merge_chunks(sdir)

    use_local = meta.get("local_only", False) if local_only is None else bool(local_only)
    res = await _summarize(meta, use_local)
    meta["status"] = "done"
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


async def import_media(raw: bytes, filename: str, *, title: str = "", local_only: bool = False) -> dict:
    """导入已有录音或视频文件，一键转写并整理纪要入库。"""
    ext = Path(filename or "audio.m4a").suffix or ".m4a"
    clean_title = (title or "").strip() or Path(filename or "导入录音").stem
    meta = start_session(clean_title, mode="mic", local_only=local_only)
    sid = meta["id"]
    global _ACTIVE_ID
    _ACTIVE_ID = ""  # 导入是离线任务，不占实时听写状态
    events.publish("heard_state", {"active": False, "id": sid})

    sdir = Path(meta["dir"])
    audio_dest = sdir / f"录音{ext}"
    audio_dest.write_bytes(raw)
    meta["audio_file"] = audio_dest.name

    r = await caps.run("hear", audio=audio_dest, lang="auto")
    segs = r.get("segments") or []
    meta["duration"] = float(r.get("duration") or 0.0)
    meta["cues"] = [
        {"start": round(float(s.get("start") or 0), 1), "end": round(float(s.get("end") or 0), 1),
         "speaker": "说话人 1", "text": str(s.get("text") or "").strip(), "channel": "import", "marked": False}
        for s in segs if str(s.get("text") or "").strip()
    ]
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
    meta = _load_meta(sdir)
    if meta.get("status") == "recording":
        raise ValueError("正在听写中，请先散会后再删除")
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
