"""跨对话记忆、Yip 人设/头像/自拍、语音对话与首次欢迎引导路由。"""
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


# ---------- 记忆 ----------
@router.get("/api/memory")
async def list_memory():
    return memory.listing()


@router.post("/api/memory")
async def add_memory(body: dict):
    row = memory.add(str(body.get("kind") or "preference"), str(body.get("content") or ""), source="manual")
    if not row:
        raise HTTPException(400, "写一句完整的话")
    return row


@router.post("/api/memory/import")
async def import_memory(body: dict):
    rows = await memory.import_markdown(str(body.get("text") or ""))
    if not rows:
        raise HTTPException(400, "没提取出可记的内容，贴几行个人资料或偏好试试")
    return {"added": len(rows), "items": rows}


def _avatar_file_for(kind: str | None = None, preset: str | None = None) -> Path | None:
    from .. import selfie as _selfie, soul as _soul
    k = kind if kind in ("mascot", "human") else (_soul.card().get("appearance_kind") or "mascot")
    if k == "human":
        pr = _selfie._active_preset(preset)
        if pr == "custom":
            scoped_custom = db.DATA_DIR / "avatar_human_custom.img"
            if scoped_custom.is_file():
                return scoped_custom
            return _selfie.ref_file_for("front", "human", "custom")
        # 预置真人角色始终返回内置原图，不被自定义覆盖
        return _selfie.ref_file_for("front", "human", pr)
    scoped = db.DATA_DIR / "avatar_mascot.img"
    if scoped.is_file():
        return scoped
    legacy = db.DATA_DIR / "avatar.img"
    if legacy.is_file():
        return legacy
    return None


def _active_avatar_url() -> str:
    from .. import selfie as _selfie, soul as _soul
    c = _soul.card()
    k = c.get("appearance_kind") or "mascot"
    pr = _selfie._active_preset(c.get("human_preset"))
    f = _avatar_file_for(k, pr)
    if not f:
        return ""
    try:
        mt = int(f.stat().st_mtime)
    except OSError:
        mt = 0
    return f"/api/soul/avatar?kind={k}&preset={pr}&v={mt}"


@router.post("/api/soul/avatar")
async def upload_soul_avatar(file: UploadFile, kind: str = "", preset: str = ""):
    from .. import selfie as _selfie, soul as _soul
    data = await file.read()
    if not data or len(data) > 5 * 1024 * 1024:
        raise HTTPException(400, "头像图片不能超过 5 MB")
    if not (file.content_type or "").startswith("image/"):
        raise HTTPException(400, "只能传图片文件")
    k = kind if kind in ("mascot", "human") else (_soul.card().get("appearance_kind") or "mascot")
    if k == "human":
        # 自定义头像只落到 custom 角色，不改动预置角色
        dest = db.DATA_DIR / "avatar_human_custom.img"
        settings.save({"yip": {"soul": {"appearance_kind": "human", "human_preset": "custom"}}})
    else:
        dest = db.DATA_DIR / "avatar_mascot.img"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    url = _active_avatar_url()
    events.publish("settings", {"avatar": url})
    return {"ok": True, "url": url, "human_preset": "custom" if k == "human" else ""}


@router.get("/api/soul/avatar")
async def get_soul_avatar(kind: str = "", preset: str = ""):
    from .. import soul as _soul
    dest = _avatar_file_for(kind or None, preset or None)
    if not dest or not dest.is_file():
        _404("头像")
    cc = "public, max-age=86400" if (kind == "human" and preset in _soul.HUMAN_BUILTIN_PRESET_IDS) else "no-store"
    return FileResponse(dest, headers={"Cache-Control": cc})


@router.delete("/api/soul/avatar")
async def reset_soul_avatar(kind: str = "", preset: str = ""):
    from .. import selfie as _selfie, soul as _soul
    k = kind if kind in ("mascot", "human") else (_soul.card().get("appearance_kind") or "mascot")
    targets: list[Path] = []
    if k == "human":
        pr = _selfie._active_preset(preset or None)
        targets.append(db.DATA_DIR / f"avatar_human_{pr}.img")
        if pr == "gentle":
            targets.append(db.DATA_DIR / "avatar_human.img")
    else:
        targets += [db.DATA_DIR / "avatar_mascot.img", db.DATA_DIR / "avatar.img"]
    for p in targets:
        if p.exists():
            p.unlink()
    events.publish("settings", {"avatar": _active_avatar_url()})
    return {"ok": True}



_REF_SLOTS = ("front", "full", "side")


def _ref_path(slot: str, kind: str | None = None, preset: str | None = None) -> Path:
    from .. import selfie as _selfie, soul as _soul
    if slot not in _REF_SLOTS:
        raise HTTPException(400, "参考图位置只能是 front / full / side")
    k = kind if kind in ("mascot", "human") else (_soul.card().get("appearance_kind") or "mascot")
    if k == "human":
        pr = _selfie._active_preset(preset)
        return db.DATA_DIR / "soul_refs" / f"human_{pr}_{slot}.img"
    return db.DATA_DIR / "soul_refs" / f"mascot_{slot}.img"


@router.get("/api/soul/selfie-sample/{preset}/{idx}")
async def get_soul_selfie_sample(preset: str, idx: int):
    from .. import selfie as _selfie
    target = _selfie.selfie_sample_file(preset, idx)
    if target and target.is_file():
        return FileResponse(target, headers={"Cache-Control": "public, max-age=86400"})
    _404("自拍示例图")


@router.get("/api/soul/refs/{slot}")
async def get_soul_ref(slot: str, kind: str = "", preset: str = ""):
    if slot not in _REF_SLOTS:
        raise HTTPException(400, "参考图位置只能是 front / full / side")
    from .. import selfie as _selfie, soul as _soul
    target = _selfie.ref_file_for(slot, kind or None, preset or None)
    if target and target.is_file():
        cc = "public, max-age=86400" if (kind == "human" and preset in _soul.HUMAN_BUILTIN_PRESET_IDS) else "no-store"
        return FileResponse(target, headers={"Cache-Control": cc})
    _404("形象参考图")


@router.post("/api/soul/refs/{slot}")
async def upload_soul_ref(slot: str, file: UploadFile, kind: str = "", preset: str = ""):
    from .. import soul as _soul
    data = await file.read()
    if not data or len(data) > 8 * 1024 * 1024:
        raise HTTPException(400, "参考图不能超过 8 MB")
    if not (file.content_type or "").startswith("image/"):
        raise HTTPException(400, "只能传图片文件")
    k = kind if kind in ("mascot", "human") else (_soul.card().get("appearance_kind") or "mascot")
    # 真人参考图上传一律写入 custom 槽位，绝不修改预置角色
    target_preset = "custom" if k == "human" else None
    dest = _ref_path(slot, k, target_preset)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    if k == "human":
        settings.save({"yip": {"soul": {"appearance_kind": "human", "human_preset": "custom"}}})
        events.publish("settings", {"avatar": _active_avatar_url()})
    return {"ok": True, "url": f"/api/soul/refs/{slot}", "human_preset": "custom" if k == "human" else ""}


@router.delete("/api/soul/refs/{slot}")
async def reset_soul_ref(slot: str, kind: str = "", preset: str = ""):
    from .. import selfie as _selfie, soul as _soul
    k = kind if kind in ("mascot", "human") else (_soul.card().get("appearance_kind") or "mascot")
    pr = _selfie._active_preset(preset or None)
    dest = _ref_path(slot, k, pr)
    if dest.is_file():
        dest.unlink()
    if k == "human" and pr == "gentle":
        old = db.DATA_DIR / "soul_refs" / f"human_{slot}.img"
        if old.is_file():
            old.unlink()
    elif k == "mascot":
        legacy = db.DATA_DIR / "soul_refs" / f"{slot}.img"
        if legacy.is_file():
            legacy.unlink()
    return {"ok": True}



@router.get("/api/soul/examples")
async def get_soul_examples(kind: str = "", preset: str = ""):
    from .. import caps, selfie as _selfie, soul as _soul
    from ..caps import builtin as _builtin, secrets as _sec
    st = caps.status()
    speak_row = next((r for r in st["rows"] if r["slot"] == "speak"), None)
    xf_sec = _sec.get_service("xfyun-tts")
    c = _soul.card()
    cur_kind = kind if kind in ("mascot", "human") else (c.get("appearance_kind") or "mascot")
    cur_pr = _selfie._active_preset(preset or c.get("human_preset"))
    human_custom_refs = {
        pr: {
            k: _ref_path(k, "human", pr).is_file() if pr == "custom" else False
            for k in _REF_SLOTS
        }
        for pr in _soul.HUMAN_PRESET_IDS
    }
    return {
        "examples": _soul.TONE_EXAMPLES,
        "rules": _soul.rules(),
        "rule_items": [{"id": m["id"], "content": m["content"]} for m in memory.listing("persona")[:20]],
        "speak_who": speak_row["who"] if speak_row else "还没接服务",
        "speak_ref": speak_row["ref"] if speak_row else "",
        "speak_state": speak_row["state"] if speak_row else "off",
        "xfyun_ready": _builtin.xfyun_tts_ready()[0],
        "xfyun_voices": [
            {"id": vcn, "label": label, "note": note, "gender": _builtin.XFYUN_GENDER_BY_VCN.get(vcn, "female")}
            for vcn, label, note in _builtin.XFYUN_VOICES
        ],
        "xfyun_speed": int(xf_sec.get("speed") or 58),
        "human_presets": _soul.HUMAN_PRESETS,
        "has_custom_avatar": {
            "mascot": (db.DATA_DIR / "avatar_mascot.img").is_file() or (db.DATA_DIR / "avatar.img").is_file(),
            "human": cur_pr == "custom" and (db.DATA_DIR / "avatar_human_custom.img").is_file(),
        },
        "custom_refs": {
            "mascot": {k: _ref_path(k, "mascot").is_file() or (db.DATA_DIR / "soul_refs" / f"{k}.img").is_file() for k in _REF_SLOTS},
            "human": human_custom_refs.get(cur_pr, {}),
            "human_by_preset": human_custom_refs,
            **{k: _ref_path(k, cur_kind, cur_pr).is_file() for k in _REF_SLOTS},
        },
        "recent_selfies": _selfie.preview_selfies(cur_kind, cur_pr),
    }


@router.post("/api/soul/human/generate")
async def post_soul_human_generate(body: dict | None = None):
    from .. import selfie as _selfie, soul as _soul
    b = body or {}
    desc = str(b.get("appearance_desc") or _soul.card().get("appearance_desc") or _soul.DEFAULT_HUMAN_DESC).strip()
    try:
        settings.save({"yip": {"soul": {"appearance_kind": "human", "human_preset": "custom", "appearance_desc": desc}}})
        await _selfie.generate_human_refs(desc, preset="custom")
        events.publish("settings", {"avatar": _active_avatar_url()})
        return {"ok": True, "avatar": _active_avatar_url(), "human_preset": "custom"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


@router.post("/api/soul/selfie/try")
async def post_soul_selfie_try():
    from .. import selfie as _selfie
    try:
        shot = await _selfie.take_selfie()
        return {"ok": True, "url": shot["url"], "attempts": shot["attempts"]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


@router.post("/api/chat/voice")
async def post_chat_voice(file: UploadFile, project_path: str = ""):
    """用户发一条语音消息：存 chat_media/ → 本机 SenseVoice 转文字 → 落带语音条+转写小字的用户消息并正常回复。"""
    from .. import voice
    raw = await file.read()
    if not raw or len(raw) > 25 * 1024 * 1024:
        raise HTTPException(400, "语音文件为空或超过 25 MB")
    ext = Path(file.filename or "voice.webm").suffix or ".webm"
    try:
        res = await voice.transcribe_user_voice(raw, ext)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e
    text = res["text"] or "（没听清说了什么）"
    pp = project.norm(project_path) if project_path else ""
    events.message(None, "user", text, project_path=pp, voice={"url": res["url"], "duration": res["duration"]})
    if res["text"]:
        from .. import main as _main
        asyncio.create_task(_main._chat(res["text"], [], project_path=pp))
    return {"ok": True, "text": text, "voice": {"url": res["url"], "duration": res["duration"]}}


@router.post("/api/chat/speak")
async def post_chat_speak(body: dict):
    """点一下消息旁的喇叭：现场把文字念出来。"""
    from .. import voice
    text = str((body or {}).get("text") or "").strip()
    if not text:
        raise HTTPException(400, "没有可朗读的文字")
    try:
        return await voice.synthesize_chat_voice(text)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@router.put("/api/memory/{mid}")
async def edit_memory(mid: int, body: dict):
    return memory.update(mid, kind=body.get("kind"), content=body.get("content"), confirmed=body.get("confirmed")) or _404("记忆")


@router.delete("/api/memory/{mid}")
async def delete_memory(mid: int):
    memory.remove(mid)
    return {"ok": True}


@router.post("/api/memories/{mid}/confirm")
async def confirm_memory(mid: int):
    db.update("memories", mid, confirmed=1)
    row = db.q1("SELECT * FROM memories WHERE id=?", (mid,)) or _404("记忆")
    events.publish("memory", row)
    return row


@router.delete("/api/memories/{mid}")
async def drop_memory(mid: int):
    db.ex("DELETE FROM memories WHERE id=?", (mid,))
    return {"ok": True}




# ---------- 第一次见面：欢迎浮层（app/src/components/Welcome.tsx） ----------
async def _ollama_models() -> list[str]:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=1.5, trust_env=False) as c:
            r = await c.get("http://127.0.0.1:11434/api/tags")
            return [m["name"] for m in (r.json().get("models") or []) if m.get("name")][:8]
    except Exception:  # noqa: BLE001 — 没装、没开都当没有
        return []


@router.get("/api/welcome")
async def welcome_state():
    from .. import caps, external, main as _main, soul, switchboard, wechat as _wx
    from ..caps import builtin as _builtin
    y = settings.yip()
    named = soul.named()
    ext = [{"id": e["id"], "name": e["name"], "avatar": e["avatar"], "enabled": e["enabled"],
            "introduction": e["introduction"], "default_on": external.BY_ID[e["id"]].default_on}
           for e in external.list_all() if e["status"] == "ready" and e["installed"]]
    ext.sort(key=lambda e: (not e["default_on"], e["name"]))  # 默认上岗的排前面
    cap_rows = caps.status().get("rows") or []
    return {
        "show": not y.get("welcomed") and (not settings.configured() or not named),
        "configured": settings.configured(), "named": named, "soul": y["soul"],
        "workspace": str(settings.workspace()), "approval": y["approval"],
        "local": {"switchboard": bool(switchboard.key()), "ollama": await _main._ollama_models()},
        "externals": ext,
        "human_presets": soul.HUMAN_PRESETS,
        "xfyun_ready": _builtin.xfyun_tts_ready()[0],
        "wechat_connected": bool(_wx.BRIDGE.status().get("connected")),
        "caps_ready": [{"slot": r["slot"], "title": r["title"], "ok": r["state"] == "ok", "who": r["who"]} for r in cap_rows],
    }


@router.post("/api/welcome/model")
async def welcome_model(body: dict):
    """一键用本机的模型服务：switchboard 让它分档；ollama 用拉好的第一个模型"""
    use = str(body.get("use") or "")
    if use == "switchboard":
        settings.save({"model": "switchboard:router-high", "fast_model": "switchboard:router-low"})
    elif use == "ollama":
        from .. import main as _main
        names = await _main._ollama_models()
        name = str(body.get("model") or "") or (names[0] if names else "")
        if not name:
            raise HTTPException(400, "Ollama 里还没有模型")
        settings.save({"providers": {"ollama": {"base_url": "http://localhost:11434/v1"}},
                       "model": f"ollama:{name}", "fast_model": f"ollama:{name}"})
    else:
        raise HTTPException(400, "use 只能是 switchboard / ollama")
    try:
        await llm.chat([{"role": "user", "content": "回一个字：好"}], fast=True, json_mode=False, timeout=30)
        err = ""
    except llm.LLMError as e:
        err = llm.human_reason(str(e))
    return {"ok": not err, "error": err}


@router.post("/api/welcome/done")
async def welcome_done(body: dict | None = None):
    """chat=true：关掉浮层，Yip 在对话里接着问没配的；否则就是走完或跳过"""
    from .. import soul
    chat = bool((body or {}).get("chat"))
    settings.save({"yip": {"welcomed": True, "welcome_chat": chat}})
    if chat:
        first = ("好，那我们聊着配。先说说，你想叫我什么，我又该怎么称呼你" if not soul.named()
                 else f"好，那我们聊着配。工作文件夹先用 {settings.workspace()}，你看行吗")
        events.message(None, "assistant", first)
    return {"ok": True}



@router.get("/api/storage")
async def get_storage_stats():
    from .. import storage
    return await asyncio.to_thread(storage.stats)


@router.post("/api/storage/cleanup")
async def post_storage_cleanup(body: dict | None = None):
    from .. import storage
    b = body or {}
    return await asyncio.to_thread(
        storage.cleanup,
        max_age_days=int(b.get("max_age_days", 7)),
        remove_office_runtime=bool(b.get("remove_office_runtime", False)),
    )
