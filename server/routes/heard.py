"""「帮我听」会议实时听写、系统音频采集、录音导入与导出路由。"""
# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from .. import apps, artifacts, automation, db, events, goals, graph, llm, memory, project, remote_approval, runner, settings, starters, team, uploads, wechat, worker
from ..router import actions, classify, front
from ..schema import Assign, Interject, NewTask, Override
from ..tools import mail as t_mail, mcp as t_mcp, mcp_presets, skills as t_skills
from ..workers import author, registry

router = APIRouter()


def _404(what: str = "任务"):
    raise HTTPException(404, f"{what}不存在")


# ---------- 帮我听：会议听写、导入录音、本地知识库 ----------
@router.get("/api/heard")
async def api_heard_list(q: str = ""):
    from .. import heard
    return {
        "active": heard.active_session(),
        "interrupted": heard.recover_interrupted(),
        "sessions": heard.list_sessions(),
        "hits": heard.search_heard(q) if q.strip() else [],
        "voiceprints": heard.list_voiceprints(),
        "root": str(heard.heard_root()),
    }


@router.get("/api/heard/devices")
async def api_heard_devices():
    """列出本机可用的音频输入设备与系统声音采集能力。"""
    from .. import mic_audio, system_audio
    devs = await asyncio.to_thread(mic_audio.list_input_devices)
    sys_ok, sys_why = system_audio.supported()
    return {
        "devices": devs,
        "default_name": devs[0]["name"] if devs else "",
        "system_supported": sys_ok,
        "system_reason": sys_why,
    }


@router.post("/api/heard/start")
async def api_heard_start(body: dict | None = None):
    from .. import heard, mic_audio, system_audio
    b = body or {}
    mode = str(b.get("mode") or "mic")
    if mode not in ("mic", "system", "both"):
        mode = "mic"
    mic_device = str(b.get("mic_device") or "default")
    use_mic_backend = bool(b.get("mic_backend")) and mode in ("mic", "both")
    sess = heard.start_session(
        str(b.get("title") or ""),
        mode=mode,
        local_only=bool(b.get("local_only")),
        transcribe=b.get("transcribe") is not False,
    )
    if use_mic_backend:
        ok_mic, why_mic = await mic_audio.start_capture(sess["id"], device_index=mic_device)
        if not ok_mic:
            heard.abort_empty_session(sess["id"])
            raise HTTPException(400, why_mic)
    sys_note = ""
    if mode in ("system", "both"):
        ok, why = await system_audio.start_capture(sess["id"], Path(sess["dir"]), emit_level=True)
        if not ok:
            if mode == "system":
                heard.abort_empty_session(sess["id"])
                raise HTTPException(400, why)
            sys_note = why
    sess = heard.set_mic_source(sess["id"], "none" if mode == "system" else ("backend" if use_mic_backend else "browser"))
    return {**sess, "system_audio_note": sys_note}


@router.post("/api/system/open-privacy")
async def api_open_privacy(body: dict | None = None):
    """打开 macOS 系统隐私设置页（麦克风 / 屏幕与系统音频录制）。"""
    b = body or {}
    kind = str(b.get("kind") or "microphone")
    if sys.platform != "darwin":
        return {"ok": False, "message": "请在系统的隐私设置里允许 Yip 使用麦克风"}
    url = (
        "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"
        if kind == "screen"
        else "x-apple.systempreferences:com.apple.preference.security?Privacy_Microphone"
    )
    try:
        subprocess.Popen(["open", url])
        return {"ok": True}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"无法打开系统设置：{e}") from e


@router.post("/api/heard/{sid}/chunk")
async def api_heard_chunk(sid: str, file: UploadFile, channel: str = "mic"):
    from .. import heard
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "音频片为空")
    ext = Path(file.filename or "chunk.webm").suffix or ".webm"
    try:
        return await heard.append_chunk(sid, raw, channel=channel, ext=ext)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.post("/api/heard/{sid}/mark")
async def api_heard_mark(sid: str, body: dict | None = None):
    from .. import heard
    b = body or {}
    cue = heard.mark_cue(sid, int(b.get("index", -1)), str(b.get("note") or ""))
    return {"ok": cue is not None, "cue": cue}


@router.post("/api/heard/{sid}/transcribe")
async def api_heard_transcribe(sid: str, body: dict | None = None):
    """会中开关转写：关掉照样录音，打开时后台补上关着期间的"""
    from .. import heard
    try:
        meta = await heard.set_transcribe(sid, bool((body or {}).get("on")))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    return {"ok": True, "on": meta["transcribe"], "pending": len(meta.get("pending") or [])}


@router.post("/api/heard/{sid}/notes")
async def api_heard_note_add(sid: str, body: dict | None = None):
    from .. import heard
    b = body or {}
    try:
        return await heard.add_note(sid, str(b.get("text") or ""), at=b.get("at"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.put("/api/heard/{sid}/notes/{nid}")
async def api_heard_note_edit(sid: str, nid: str, body: dict | None = None):
    from .. import heard
    try:
        return await heard.edit_note(sid, nid, str((body or {}).get("text") or ""))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.delete("/api/heard/{sid}/notes/{nid}")
async def api_heard_note_del(sid: str, nid: str):
    from .. import heard
    try:
        return await heard.edit_note(sid, nid, "")
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.post("/api/heard/{sid}/ask")
async def api_heard_ask(sid: str, body: dict | None = None):
    """会议助手：按到目前为止的逐字稿和笔记回答；先返回「正在想」，答好推 heard_qa"""
    from .. import heard_assist
    b = body or {}
    try:
        return await heard_assist.ask(sid, str(b.get("question") or ""), at=b.get("at"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.delete("/api/heard/{sid}/qa/{qid}")
async def api_heard_qa_del(sid: str, qid: str):
    from .. import heard_assist
    try:
        await heard_assist.delete(sid, qid)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    return {"ok": True}


@router.post("/api/heard/{sid}/resume")
async def api_heard_resume(sid: str, body: dict | None = None):
    """在已有听写记录上继续录音，续接时间轴与音频切片。"""
    from .. import heard, mic_audio, system_audio
    b = body or {}
    mode = str(b.get("mode") or "mic")
    if mode not in ("mic", "system", "both"):
        mode = "mic"
    mic_device = str(b.get("mic_device") or "default")
    use_mic_backend = bool(b.get("mic_backend")) and mode in ("mic", "both")
    try:
        sess = heard.resume_session(sid, mode=mode, local_only=b.get("local_only"), transcribe=b.get("transcribe") is not False)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e

    if use_mic_backend:
        ok_mic, why_mic = await mic_audio.start_capture(sess["id"], device_index=mic_device)
        if not ok_mic:
            await heard.stop_session(sess["id"])
            raise HTTPException(400, why_mic)
    sys_note = ""
    if mode in ("system", "both"):
        ok, why = await system_audio.start_capture(sess["id"], Path(sess["dir"]), emit_level=True)
        if not ok:
            if mode == "system":
                await heard.stop_session(sess["id"])
                raise HTTPException(400, why)
            sys_note = why
    sess = heard.set_mic_source(sess["id"], "none" if mode == "system" else ("backend" if use_mic_backend else "browser"))
    return {**sess, "system_audio_note": sys_note}


@router.post("/api/heard/{sid}/stop")
async def api_heard_stop(sid: str):
    """仅停止录音并在后台合并音频，不自动触发大模型整理纪要。"""
    from .. import heard, mic_audio, system_audio
    await asyncio.gather(
        mic_audio.stop_capture(wait_pending=0.6),
        system_audio.stop_capture(),
        return_exceptions=True,
    )
    try:
        return await heard.stop_session(sid)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.post("/api/heard/{sid}/refine")
async def api_heard_refine(sid: str):
    """重新整理逐字稿：整场按连续录音重新断句、分说话人"""
    from .. import heard
    from ..heard_refine import models_ready
    ok, _, why = models_ready()
    if not ok:
        raise HTTPException(400, f"整理不了逐字稿：{why}")
    if heard.active_session() and heard.active_session().get("id") == sid:
        raise HTTPException(400, "先停止录音，再整理逐字稿")
    heard.start_refine(sid)
    return {"ok": True}


@router.post("/api/heard/{sid}/summarize")
async def api_heard_summarize(sid: str, body: dict | None = None):
    """独立整理（或重新整理）该场记录的纪要、决定与待办。"""
    from .. import heard
    b = body or {}
    try:
        return await heard.summarize_session_async(sid, local_only=b.get("local_only"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.post("/api/heard/{sid}/finish")
async def api_heard_finish(sid: str, body: dict | None = None):
    from .. import heard, mic_audio, system_audio
    await asyncio.gather(
        mic_audio.stop_capture(wait_pending=0.6),
        system_audio.stop_capture(),
        return_exceptions=True,
    )
    b = body or {}
    try:
        if b.get("background"):
            return await heard.finish_session_async(sid, local_only=b.get("local_only"))
        return await heard.finish_session(sid, local_only=b.get("local_only"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.post("/api/heard/import")
async def api_heard_import(file: UploadFile, title: str = "", local_only: bool = False):
    from .. import heard
    raw = await file.read()
    if not raw or len(raw) > 200 * 1024 * 1024:
        raise HTTPException(400, "音视频文件为空或超过 200 MB")
    try:
        return await heard.import_media(raw, file.filename or "audio.m4a", title=title, local_only=local_only)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.get("/api/heard/{sid}")
async def api_heard_detail(sid: str):
    from .. import heard
    d = heard.get_session(sid)
    if not d:
        raise HTTPException(404, "找不到这场听写记录")
    return d


@router.get("/api/heard/{sid}/audio")
async def api_heard_audio(sid: str):
    from .. import heard
    p = heard.audio_path_of(sid)
    if not p:
        raise HTTPException(404, "没有保存录音文件")
    return FileResponse(p, headers={"Cache-Control": "no-store"})  # 续录、修复后重新合并过：别放旧的


@router.post("/api/heard/{sid}/reveal")
async def api_heard_reveal(sid: str):
    from .. import heard
    p = heard.audio_path_of(sid)
    if p and p.is_file():
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(p)])
        return {"ok": True, "path": str(p)}
    d = heard.get_session(sid)
    folder = Path(str((d or {}).get("folder") or ""))
    if folder.is_dir():
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(folder)])
        return {"ok": True, "path": str(folder)}
    raise HTTPException(404, "找不到这场听写的本地文件")


def _build_heard_export(sid: str, what: str) -> tuple[str, str, bytes | None, Path | None]:
    """构建听写记录导出内容，返回 (filename, media_type, content_bytes, src_file_path)。"""
    import io
    import zipfile
    from .. import heard

    d = heard.get_session(sid)
    if not d:
        raise HTTPException(404, "找不到这场听写记录")
    safe_title = re.sub(r'[\\/:*?"<>|\s]+', "_", str(d.get("title") or "会议记录")).strip("_") or "会议记录"
    folder = Path(str(d.get("folder") or ""))

    def _notes_md() -> str:
        nf = folder / "纪要.md"
        if nf.is_file():
            return nf.read_text("utf-8")
        lines = [f"# {d['title']} · 会议纪要", "", f"- 时间：{d.get('created_str') or ''}", ""]
        if d.get("summary"):
            lines += ["## 摘要", str(d["summary"]), ""]
        if d.get("decisions"):
            lines += ["## 决定", *[f"- {x}" for x in d["decisions"]], ""]
        if d.get("todos"):
            lines.append("## 待办")
            for t in d["todos"]:
                when_s = f"（{t['when']}）" if t.get("when") else ""
                item = f"{t.get('who') or ''} {t.get('what') or ''} {when_s}".strip()
                lines.append(f"- {item}")
            lines.append("")
        return "\n".join(lines).strip() + "\n"

    def _transcript_md() -> str:
        tf = folder / "逐字稿.md"
        if tf.is_file():
            return tf.read_text("utf-8")
        lines = [f"# {d['title']} · 逐字稿", ""]
        for c in d.get("cues") or []:
            sec = int(float(c.get("start") or 0))
            ts = f"{sec // 60:02d}:{sec % 60:02d}"
            lines.append(f"- [{ts}] **{c.get('speaker') or '说话人'}**：{c.get('text') or ''}")
        return "\n".join(lines).strip() + "\n"

    if what == "notes":
        return f"{safe_title}-纪要.md", "text/markdown; charset=utf-8", _notes_md().encode("utf-8"), None
    if what == "transcript":
        return f"{safe_title}-逐字稿.md", "text/markdown; charset=utf-8", _transcript_md().encode("utf-8"), None
    if what == "audio":
        p = heard.audio_path_of(sid)
        if not p or not p.is_file():
            raise HTTPException(404, "这场记录没有保存录音文件")
        return f"{safe_title}{p.suffix or '.wav'}", "application/octet-stream", None, p

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{safe_title}/纪要.md", _notes_md().encode("utf-8"))
        zf.writestr(f"{safe_title}/逐字稿.md", _transcript_md().encode("utf-8"))
        p = heard.audio_path_of(sid)
        if p and p.is_file():
            zf.write(p, arcname=f"{safe_title}/录音{p.suffix or '.wav'}")
    return f"{safe_title}.zip", "application/zip", buf.getvalue(), None


def _unique_download_path(filename: str) -> Path:
    dl = Path.home() / "Downloads"
    dl.mkdir(parents=True, exist_ok=True)
    base = dl / filename
    if not base.exists():
        return base
    stem, suffix = base.stem, base.suffix
    for i in range(2, 1000):
        cand = dl / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
    return dl / f"{stem}_{int(time.time())}{suffix}"


@router.get("/api/heard/{sid}/export")
async def api_heard_export(sid: str, what: str = "bundle"):
    """导出会议纪要 (.md) / 逐字稿 (.md) / 录音原文件 / 全部打包 (.zip)。"""
    from urllib.parse import quote

    fname, mtype, raw, src_path = _build_heard_export(sid, what)
    if src_path is not None:
        return FileResponse(src_path, filename=fname)
    return Response(
        raw or b"",
        media_type=mtype,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(fname)}"},
    )


def _copy_files_to_clipboard(paths: list[Path]) -> None:
    """把一个或多个本地文件复制到系统剪贴板（macOS 使用原生 NSPasteboard，支持直接 ⌘V 粘贴文件）。"""
    valid = [str(p.resolve()) for p in paths if p and p.is_file()]
    if not valid:
        raise HTTPException(404, "没有可复制的文件")
    if sys.platform != "darwin":
        raise HTTPException(400, "当前系统暂不支持直接复制文件到剪贴板，请点访达打开")
    jxa = (
        'ObjC.import("AppKit");\n'
        'ObjC.import("Foundation");\n'
        'function run(argv) {\n'
        '  const pb = $.NSPasteboard.generalPasteboard;\n'
        '  pb.clearContents;\n'
        '  const urls = $.NSMutableArray.alloc.init;\n'
        '  for (let i = 0; i < argv.length; i++) {\n'
        '    urls.addObject($.NSURL.fileURLWithPath(argv[i]));\n'
        '  }\n'
        '  if (!pb.writeObjects(urls)) throw new Error("writeObjects failed");\n'
        '  return "ok";\n'
        '}\n'
    )
    res = subprocess.run(
        ["osascript", "-l", "JavaScript", "-e", jxa, "--", *valid],
        capture_output=True,
        text=True,
        timeout=8,
    )
    if res.returncode != 0:
        raise HTTPException(500, f"复制到剪贴板失败：{(res.stderr or res.stdout).strip()[:160]}")


@router.post("/api/heard/{sid}/copy")
async def api_heard_copy_files(sid: str, body: dict | None = None):
    """复制会议纪要、逐字稿、录音或全部文件到系统剪贴板。"""
    from .. import heard

    b = body or {}
    what = str(b.get("what") or "all")
    d = heard.get_session(sid)
    if not d:
        raise HTTPException(404, "找不到这场听写记录")
    folder = Path(str(d.get("folder") or ""))
    if not folder.is_dir():
        folder.mkdir(parents=True, exist_ok=True)

    def _ensure_notes() -> Path:
        nf = folder / "纪要.md"
        if not nf.is_file():
            _, _, raw, _ = _build_heard_export(sid, "notes")
            nf.write_bytes(raw or b"")
        return nf

    def _ensure_transcript() -> Path:
        tf = folder / "逐字稿.md"
        if not tf.is_file():
            _, _, raw, _ = _build_heard_export(sid, "transcript")
            tf.write_bytes(raw or b"")
        return tf

    paths: list[Path] = []
    if what == "notes":
        paths = [_ensure_notes()]
    elif what == "transcript":
        paths = [_ensure_transcript()]
    elif what == "audio":
        ap = heard.audio_path_of(sid)
        if not ap or not ap.is_file():
            raise HTTPException(404, "这场记录没有保存录音文件")
        paths = [ap]
    else:
        paths = [_ensure_notes(), _ensure_transcript()]
        ap = heard.audio_path_of(sid)
        if ap and ap.is_file():
            paths.append(ap)

    await asyncio.to_thread(_copy_files_to_clipboard, paths)
    return {"ok": True, "count": len(paths), "files": [p.name for p in paths]}


@router.post("/api/heard/{sid}/export")
async def api_heard_export_save(sid: str, body: dict | None = None):
    """桌面端安全导出：直接写入 ~/Downloads 并在访达中定位选中，避免 WebView 跳页。"""
    import shutil

    b = body or {}
    what = str(b.get("what") or "bundle")
    reveal = bool(b.get("reveal", True))
    fname, _mtype, raw, src_path = _build_heard_export(sid, what)
    dst = _unique_download_path(fname)
    if src_path is not None:
        shutil.copy2(src_path, dst)
    else:
        dst.write_bytes(raw or b"")
    if reveal and sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(dst)])
    return {"ok": True, "name": dst.name, "path": str(dst)}


@router.put("/api/heard/{sid}/speaker")
async def api_heard_rename_speaker(sid: str, body: dict):
    from .. import heard
    b = body or {}
    try:
        return heard.rename_speaker(
            sid,
            int(b.get("cue_index", 0)),
            str(b.get("name") or ""),
            scope=str(b.get("scope") or "session"),
        )
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.delete("/api/heard/{sid}")
async def api_heard_delete(sid: str):
    from .. import heard
    try:
        ok = heard.delete_session(sid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not ok:
        raise HTTPException(404, "找不到这场听写记录")
    return {"ok": True}


@router.delete("/api/heard/voiceprints/{name}")
async def api_heard_delete_vp(name: str):
    from .. import heard
    return {"ok": heard.delete_voiceprint(name)}
