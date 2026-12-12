"""模型服务设置、微信/飞书/邮箱连接、能力中心、本机模型与对话媒体文件路由。"""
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

from .heard import _copy_files_to_clipboard


# ---------- 模型服务 ----------
@router.get("/api/settings")
async def get_settings():
    s = settings.public()
    s["feishu"] = {**(s.get("feishu") or {}), **remote_approval.BRIDGE.status()}
    s["wechat"] = {**(s.get("wechat") or {}), **wechat.BRIDGE.status()}
    from .. import media, worker_sdk
    why = worker_sdk.why_not()
    if why.startswith("还没测过"):  # 当前服务没测过：后台补测，下次打开设置就有结果
        asyncio.create_task(worker_sdk.probe_current())
    return {**s, "status": llm.status(), "sdk_why": why,
            "media": {k: media.why_off(k) for k in media.KINDS}}


@router.get("/api/mail/presets")
async def mail_presets():
    return [{"id": k, **v} for k, v in t_mail.PRESETS.items()]


@router.post("/api/mail/test")
async def mail_test(body: dict | None = None):
    c = {**t_mail.config(), **{k: v for k, v in (body or {}).items() if v and v != settings.MASK}}
    if not (c.get("address") and c.get("password") and c.get("imap_host")):
        return {"ok": False, "error": "邮箱、授权码、收信服务器都要填"}
    return await t_mail.test(c)


@router.get("/api/settings/defaults")
async def settings_defaults():
    return {"yip": settings.YIP_DEFAULTS}


@router.put("/api/settings")
async def put_settings(body: dict):
    s = settings.save(body)
    llm.STATUS.update(ok=None, error="")
    if "feishu" in body:
        remote_approval.BRIDGE.restart_client()
    if "wechat" in body:
        wechat.BRIDGE.restart_client()
    s["feishu"] = {**(s.get("feishu") or {}), **remote_approval.BRIDGE.status()}
    s["wechat"] = {**(s.get("wechat") or {}), **wechat.BRIDGE.status()}
    from .. import media, worker_sdk
    why = worker_sdk.why_not()
    if why.startswith("还没测过"):  # 当前服务没测过：后台补测，下次打开设置就有结果
        asyncio.create_task(worker_sdk.probe_current())
    return {**s, "status": llm.status(), "sdk_why": why,
            "media": {k: media.why_off(k) for k in media.KINDS}}


@router.post("/api/settings/feishu/test")
async def feishu_test(body: dict | None = None):
    return await remote_approval.BRIDGE.send_test(body or {})


@router.get("/api/settings/wechat/status")
async def wechat_status():
    return wechat.BRIDGE.status()


@router.post("/api/settings/wechat/qr/start")
async def wechat_qr_start():
    return await wechat.BRIDGE.start_qr_login()


@router.post("/api/settings/wechat/test")
async def wechat_test():
    return await wechat.BRIDGE.send_test()


@router.delete("/api/settings/wechat")
async def wechat_disconnect():
    return await wechat.BRIDGE.disconnect_account()


@router.post("/api/settings/test")
async def test_settings(body: dict | None = None):
    b = body or {}
    pid = str(b.get("provider") or "")
    try:
        o = settings.override(b)
        if not o.get("model"):
            # 先尝试 /models 枚举（OpenAI / DeepSeek / 通义 / Switchboard 等）
            try:
                ms = await llm.list_models(o)
            except Exception as e:  # noqa: BLE001
                err_s = str(e)
                if "HTTP 401" in err_s or "HTTP 403" in err_s:
                    return {"ok": False, "error": "密钥不对或没有权限", "detail": err_s[:300]}
                # 火山方舟等不提供标准 /models 接口的媒体服务：发一次空模型探测只验 401/403 鉴权
                if pid == "doubao" and o.get("api_key"):
                    import httpx
                    async with httpx.AsyncClient(timeout=12, trust_env=False) as c:
                        r = await c.post(
                            o["base_url"].rstrip("/") + "/chat/completions",
                            json={"model": "probe", "messages": [{"role": "user", "content": "hi"}]},
                            headers={"Authorization": f"Bearer {o['api_key']}"},
                        )
                    if r.status_code in (401, 403):
                        return {"ok": False, "error": "密钥不对或没有权限", "detail": f"HTTP {r.status_code}: {r.text[:200]}"}
                    return {"ok": True, "text": "密钥有效（生图和生视频可直接用；对话请填对话模型 ID）"}
                return {"ok": False, "error": "先填一个模型名再测", "detail": err_s[:300]}
            if not ms:
                return {"ok": False, "error": "先填一个模型名或推理接入点 ID 再测"}
            o["model"] = ms[0]
        await llm.chat([{"role": "user", "content": "回复 ok"}], json_mode=False, timeout=15, override=o)
        from .. import worker_sdk  # 顺带看这个地址有没有 Anthropic 入口：有就能用 Agent SDK 引擎
        await worker_sdk.probe_and_remember(pid, o.get("base_url") or "",
                                            o.get("api_key") or "", str(o.get("model") or ""))
        return {"ok": True, "model": o.get("model") or "", "text": "已连上"}
    except Exception as e:
        err_s = str(e)
        if pid == "doubao" and not ("HTTP 401" in err_s or "HTTP 403" in err_s):
            return {
                "ok": False,
                "error": "该模型/接入点无法用于对话（若是生图或视频接入点，清空模型名保存即可在分工的画/拍里选用）",
                "detail": err_s[:300],
            }
        return {"ok": False, "error": f"连不上：{llm.human_reason(err_s)}", "detail": err_s[:300]}


@router.get("/api/chat-models")
async def chat_models():
    """给队员选的对话模型：配好的每个服务 + 缓存过的模型名（「设置 · 模型」拉过的）；当前日常 / 难活模型排前面。"""
    data = settings.load()
    out, seen = [], set()

    def add(ref: str, tag: str = "") -> None:
        if not ref or ref in seen or not settings.resolve_ref(ref, data):
            return
        seen.add(ref)
        pid, model = settings.split_ref(ref, data)
        pre = next((x for x in settings.providers.public() if x.get("id") == pid), {})
        out.append({"id": ref, "name": model, "provider": pre.get("name") or pid, "tag": tag})
    add(data.get("fast_model") or data.get("model") or "", "日常")
    add(data.get("model") or "", "难活")
    for pid, prov in data["providers"].items():
        for m in (prov.get("models") or [])[:60]:
            add(f"{pid}:{m}")
    return {"models": out}


@router.post("/api/settings/models")
async def settings_models(body: dict | None = None):
    """设置页模型名下拉：拉这个服务的 /models；拉到后顺手缓存进该服务，供「分工」页直接选。"""
    b = body or {}
    pid = str(b.get("provider") or "")
    try:
        ms = await llm.list_models(settings.override(b))
        if pid and ms:
            from .. import caps
            caps.cache_provider_models(pid, ms)
        return {"models": ms}
    except Exception as e:  # noqa: BLE001
        return {"models": [], "error": llm.human_reason(str(e)), "detail": str(e)[:300]}


@router.post("/api/caps/refresh-models")
async def post_caps_refresh_models():
    """后台刷新已接通但尚未缓存模型列表的 OpenAI 兼容服务，拉完返回最新分工状态。"""
    from .. import caps
    await caps.refresh_all_provider_models()
    return caps.status()


# ---------- 能力中心：分工、服务、本机模型、自主接入 ----------
@router.get("/api/caps")
async def get_caps():
    from .. import caps
    return caps.status()


@router.put("/api/caps/slots")
async def put_caps_slots(body: dict):
    from .. import caps
    llm.STATUS.update(ok=None, error="")
    return caps.save_slots(body or {})


@router.post("/api/caps/try")
async def post_caps_try(body: dict):
    from .. import caps
    return await caps.try_once(str((body or {}).get("target") or ""))


@router.get("/api/caps/services/{sid}")
async def get_caps_service(sid: str):
    from .. import caps
    try:
        return caps.service_detail(sid)
    except caps.CapError as e:
        raise HTTPException(404, str(e)) from e


@router.put("/api/caps/services/{sid}/secrets")
async def put_caps_service_secrets(sid: str, body: dict):
    from .. import caps
    from ..caps import secrets as cap_secrets
    vals = (body or {}).get("secrets") if isinstance((body or {}).get("secrets"), dict) else (body or {})
    cap_secrets.set_service(sid, {str(k): str(v) for k, v in vals.items()})
    return caps.service_detail(sid)


@router.get("/api/caps/adapters/{aid}/code")
async def get_caps_adapter_code(aid: str):
    from ..caps import adapters
    try:
        return adapters.read_code(aid)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(404, str(e)) from e


@router.delete("/api/caps/services/{sid}")
async def delete_caps_service(sid: str):
    from .. import caps
    from ..caps import adapters, secrets as cap_secrets
    if adapters.get_adapter(sid):
        adapters.delete_adapter(sid)
    elif sid == "xfyun-tts":
        cap_secrets.remove_service("xfyun-tts")
    elif sid in providers.BY_ID:
        settings.save({"providers": {sid: None}})
    return caps.status()


@router.post("/api/caps/local/{mid}/install")
async def post_local_install(mid: str):
    from ..caps import local_models
    return await local_models.install_model(mid)


@router.post("/api/caps/local/{mid}/pause")
async def post_local_pause(mid: str):
    from ..caps import local_models
    return local_models.pause_download(mid)


@router.delete("/api/caps/local/{mid}")
async def delete_local_model(mid: str):
    from ..caps import local_models
    return local_models.remove_model(mid)


@router.post("/api/caps/local/ollama/start")
async def post_local_ollama_start():
    from ..caps import local_models
    return await local_models.start_ollama()


@router.post("/api/caps/discover/{item_id}/adopt")
async def post_adopt_discovered(item_id: str):
    from .. import caps
    from ..caps import builtin
    try:
        r = await builtin.adopt_discovered(item_id)
        if r.get("service_id") == "xfyun-tts":
            caps.save_slots({"speak": "xfyun-tts:x6_lingxiaoxuan_pro"})
        return {**r, "caps": caps.status()}
    except caps.CapError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/caps/discover/{item_id}/dismiss")
async def post_dismiss_discovered(item_id: str):
    from .. import caps
    from ..caps import builtin
    builtin.dismiss_discovered(item_id)
    return caps.status()


@router.post("/api/caps/connect/start")
async def post_connect_start(body: dict | None = None):
    from ..caps import onboarding
    return onboarding.start_session(str((body or {}).get("hint_provider") or ""))


@router.post("/api/caps/connect/{sid}/send")
async def post_connect_send(sid: str, body: dict):
    from ..caps import onboarding
    b = body or {}
    return await onboarding.send(
        sid,
        str(b.get("text") or ""),
        image_b64=str(b.get("image_b64") or ""),
        image_mime=str(b.get("image_mime") or "image/png"),
        confirm_expensive=bool(b.get("confirm_expensive")),
    )


@router.get("/api/chat-media/{name}")
async def get_chat_media(name: str):
    """聊天专属媒体（语音条、自拍、小视频）：与工作文件夹产物隔离，存在 SA_DATA_DIR/chat_media/。"""
    safe = Path(name).name
    p = (db.DATA_DIR / "chat_media" / safe).resolve()
    root = (db.DATA_DIR / "chat_media").resolve()
    if not str(p).startswith(str(root)) or not p.is_file():
        raise HTTPException(404, "找不到文件")
    return FileResponse(p)


@router.post("/api/chat-media/{name}/reveal")
async def reveal_chat_media(name: str):
    safe = Path(name).name
    p = (db.DATA_DIR / "chat_media" / safe).resolve()
    root = (db.DATA_DIR / "chat_media").resolve()
    if not str(p).startswith(str(root)) or not p.is_file():
        raise HTTPException(404, "找不到文件")
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(p)])
    return {"ok": True, "path": str(p)}


@router.post("/api/chat-media/{name}/copy")
async def copy_chat_media(name: str):
    safe = Path(name).name
    p = (db.DATA_DIR / "chat_media" / safe).resolve()
    root = (db.DATA_DIR / "chat_media").resolve()
    if not str(p).startswith(str(root)) or not p.is_file():
        raise HTTPException(404, "找不到文件")
    await asyncio.to_thread(_copy_files_to_clipboard, [p])
    return {"ok": True, "name": p.name}
