"""技能库管理、内置队员、AI 捏队员与外部本地 Agent 路由。"""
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

from .. import apps, artifacts, automation, db, events, goals, graph, llm, memory, project, quota, remote_approval, runner, settings, starters, team, uploads, wechat, worker
from ..router import actions, classify, front
from ..schema import Assign, Interject, NewTask, Override
from ..tools import mail as t_mail, mcp as t_mcp, mcp_presets, skills as t_skills
from ..workers import author, registry

router = APIRouter()


def _404(what: str = "任务"):
    raise HTTPException(404, f"{what}不存在")


# ---------- 技能 ----------
@router.get("/api/skills")
async def list_skills():
    """技能库（内置 + 主人的）和导入的队员包里自带的；users 是能用它的队员。"""
    cards = registry.all_cards()
    use: dict[str, list[str]] = {}
    for c in cards:
        if c.enabled:
            for k in t_skills.for_worker(c, registry.prefs(c.id)["skills"]):
                use.setdefault(f"{k.source if k.source in ('builtin', 'global') else 'own'}:{k.id}", []).append(c.id)
    out = [{"id": s.id, "name": s.name, "description": s.description, "source": s.source, "has_script": s.has_script,
            "dir": s.dir, "users": use.get(f"{s.source}:{s.id}", [])} for s in t_skills.library()]
    for c in cards:
        for k in c.skills:
            out.append({"id": k.id, "name": k.name, "description": k.description, "source": c.id,
                        "owner": c.name, "has_script": k.has_script, "dir": k.dir, "users": [c.id]})
    return out


@router.post("/api/skills")
async def new_skill(body: dict):
    name = str(body.get("name", "")).strip()
    if not name:
        raise HTTPException(400, "要有名称")
    s = t_skills.create(name, str(body.get("description", "")).strip() or name, str(body.get("body", "")),
                        str(body.get("id", "")))
    for wid in body.get("give") or []:
        _give(str(wid), s.id, True)
    return {"id": s.id, "name": s.name}


def _give(wid: str, sid: str, on: bool) -> bool:
    c = registry.get(wid)
    if not c:
        return False
    cur = t_skills.picked(wid, registry.prefs(wid)["skills"])
    nxt = [x for x in cur if x != sid] + ([sid] if on else [])
    return registry.set_prefs(wid, skills=nxt)


@router.post("/api/skills/install")
async def install_skill(body: dict):
    """从本机文件夹、zip 路径或 GitHub 链接装技能。"""
    try:
        names = await t_skills.install(str(body.get("source", "")), bool(body.get("replace")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"安装失败：{type(e).__name__}") from e
    return {"ok": True, "skills": names}


@router.post("/api/skills/import")
async def import_skill(file: UploadFile):
    tmp = Path(tempfile.mkdtemp(dir=db.DATA_DIR))
    try:
        zp = tmp / "skill.zip"
        with open(zp, "wb") as out:
            shutil.copyfileobj(file.file, out)
        try:
            return {"ok": True, "skills": t_skills._from_zip(zp, False)}
        except ValueError as e:
            return {"ok": False, "errors": [str(e)]}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


@router.post("/api/skills/{sid}/copy")
async def copy_skill(sid: str):
    try:
        s = t_skills.copy_builtin(sid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"id": s.id, "name": s.name}


@router.get("/api/skills/doc")
async def skill_doc(source: str, id: str):  # noqa: A002
    doc = t_skills.read(source, id)
    if doc is None:
        _404("技能")
    return {"doc": doc, "editable": source == "global"}


@router.put("/api/skills/{sid}")
async def save_skill(sid: str, body: dict):
    try:
        s = t_skills.write(sid, str(body.get("doc", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"id": s.id, "name": s.name}


@router.post("/api/skills/draft")
async def draft_skill(body: dict):
    if not llm.configured():
        raise HTTPException(400, "先配置模型服务")
    try:
        return await author.draft_skill(str(body.get("text", "")))
    except Exception as e:
        raise HTTPException(502, f"起草失败：{type(e).__name__}") from e


@router.delete("/api/skills/{sid}")
async def delete_skill(sid: str):
    if not t_skills.remove(sid):
        raise HTTPException(400, "内置技能删不掉，可以在队员那里不勾")
    return {"ok": True}


@router.get("/api/skills/host")
async def list_host_skills():
    return t_skills.discover_host_skills()


@router.post("/api/skills/host/link")
async def link_host_skill(body: dict):
    try:
        s = t_skills.link_host_skill(str(body.get("dir") or ""), replace=bool(body.get("replace")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    for wid in body.get("give") or []:
        _give(str(wid), s.id, True)
    return {"id": s.id, "name": s.name}



# ---------- 队员 ----------
@router.get("/api/workers")
async def workers():
    return [_member(c) for c in registry.all_cards()]


def _member(c) -> dict:
    p = registry.prefs(c.id)
    mine = t_skills.for_worker(c, p["skills"])
    return {**c.public(), "avatar": p["avatar"], "global_skills": t_skills.picked(c.id, p["skills"]),
            "skills": [{"id": k.id, "name": k.name, "description": k.description, "has_script": k.has_script,
                        "source": k.source} for k in mine], "connectors": p["connectors"], "model": p["model"],
            "quota": quota.public(c.id) if c.source == "external" else None}


@router.put("/api/workers/{wid}/prefs")
async def worker_prefs(wid: str, body: dict):
    """avatar：预置头像 id；global_skills：从技能库勾的技能 id；connectors：null 表示全给，列表表示只给勾选的。"""
    kw = {}
    if "avatar" in body:
        kw["avatar"] = str(body["avatar"] or "")
    if "global_skills" in body:
        kw["skills"] = body["global_skills"]
    if "connectors" in body:
        kw["connectors"] = body["connectors"]
    if "model" in body:  # provider:model，空串跟着设置
        ref = str(body["model"] or "").strip()[:160]
        if ref and not settings.resolve_ref(ref):
            raise HTTPException(400, "这个模型服务还没配好")
        kw["model"] = ref
    if not registry.set_prefs(wid, **kw):
        _404("队员")
    return _member(registry.get(wid))


@router.get("/api/workers/{wid}")
async def worker_detail(wid: str):
    c = registry.get(wid) or _404("队员")
    return {**_member(c), "prompt": c.prompt, "form": author.to_form(c),
            "skill_docs": [{"id": k.id, "name": k.name, "description": k.description, "doc": k.doc, "source": k.source}
                           for k in t_skills.for_worker(c, registry.prefs(c.id)["skills"])]}


@router.put("/api/workers/{wid}")
async def update_worker(wid: str, form: dict):
    rep, card = author.update(wid, form)
    return {"report": rep.dict(), "worker": _member(card) if card else None}


@router.post("/api/workers/{wid}/try")
async def try_worker(wid: str, body: dict):
    """试一下：建一件只派给这个队员的试用活，不经 Yip 拆活、不进对话和记忆。"""
    card = registry.get(wid) or _404("队员")
    text = str(body.get("text") or "").strip() or author.sample(card)
    mid, kid = db.new_id(), db.new_id()
    now = db.now()
    db.insert("tasks", id=mid, parent_id=None, label="", title=f"试用 · {card.name}", goal=text, constraints=[],
              status="running", note="试用中", thread_id=f"main:{mid}", kind="trial", created_at=now, updated_at=now)
    db.insert("tasks", id=kid, parent_id=mid, label="A", title=text[:16], goal=text, constraints=[], status="pending",
              worker_id=wid, assign_reason="试用", thread_id=f"task:{kid}", created_at=now, updated_at=now)
    events.event(mid, "created", f"试用 {card.name}")
    await runner.get().start(kid)
    return {"job": mid, "task": kid}


@router.delete("/api/trials/{mid}")
async def delete_trial(mid: str):
    t = db.task(mid) or _404("试用")
    if t.get("kind") != "trial":
        raise HTTPException(400, "只能删试用")
    await runner.get().cancel_main(mid)
    for k in db.children(mid):
        db.ex("DELETE FROM task_events WHERE task_id=?", (k["id"],))
        db.ex("DELETE FROM approvals WHERE task_id=?", (k["id"],))
    db.ex("DELETE FROM artifacts WHERE main_id=?", (mid,))
    db.ex("DELETE FROM tasks WHERE id=? OR parent_id=?", (mid, mid))
    events.publish("task", {"id": mid, "deleted": True})
    return {"ok": True}


@router.delete("/api/records/{mid}")
async def delete_record(mid: str):
    """删除一条已结束的任务记录（只清记录库，保留工作文件夹里的原文件）。"""
    t = db.task(mid) or _404("记录")
    if t.get("parent_id"):
        raise HTTPException(400, "只能删除主任务记录")
    if t.get("status") not in db.TERMINAL:
        raise HTTPException(400, "这件事还在做，先停下再删")
    kids = db.children(mid)
    for k in kids:
        db.ex("DELETE FROM task_events WHERE task_id=?", (k["id"],))
        db.ex("DELETE FROM approvals WHERE task_id=?", (k["id"],))
    db.ex("DELETE FROM task_events WHERE task_id=?", (mid,))
    db.ex("DELETE FROM approvals WHERE task_id=?", (mid,))
    db.ex("DELETE FROM decisions WHERE task_id=?", (mid,))
    db.ex("DELETE FROM messages WHERE task_id=?", (mid,))
    db.ex("DELETE FROM artifacts WHERE main_id=?", (mid,))
    db.ex("DELETE FROM tasks WHERE id=? OR parent_id=?", (mid, mid))
    from .. import storage
    storage.purge_checkpoints([mid, *[k["id"] for k in kids]])
    events.publish("task", {"id": mid, "deleted": True})
    return {"ok": True}


@router.delete("/api/messages/{mid}")
async def delete_message(mid: int):
    """删除单条聊天记录。"""
    row = db.q1("SELECT id FROM messages WHERE id=?", (mid,))
    if not row:
        _404("消息")
    db.ex("DELETE FROM messages WHERE id=?", (mid,))
    return {"ok": True}


@router.post("/api/workers/{wid}/copy")
async def copy_worker(wid: str):
    rep, card = author.copy(wid)
    if rep is None:
        _404("队员")
    return {"report": rep.dict(), "worker": _member(card) if card else None}


@router.post("/api/workers")
async def save_worker(form: dict):
    rep, card = author.save(form)
    return {"report": rep.dict(), "worker": _member(card) if card else None}


@router.post("/api/workers/draft")
async def draft_worker(body: dict):
    if not llm.configured():
        raise HTTPException(400, "先配置模型服务")
    try:
        return await author.draft(str(body.get("text", "")))
    except Exception as e:
        raise HTTPException(502, f"起草失败：{type(e).__name__}") from e


@router.post("/api/workers/import")
async def import_worker(file: UploadFile):
    tmp_dir = db.DATA_DIR / "uploads" / uuid.uuid4().hex[:10]
    tmp_dir.mkdir(parents=True)
    zp = tmp_dir / "pkg.zip"
    try:
        with open(zp, "wb") as out:
            shutil.copyfileobj(file.file, out)
        rep, card = author.import_zip(zp)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)
    return {"report": rep.dict(), "worker": card.public() if card else None}


@router.post("/api/workers/{wid}/enable")
async def enable_worker(wid: str, body: dict | None = None):
    on = True if body is None else bool(body.get("enabled", True))
    if not registry.set_enabled(wid, on):
        raise HTTPException(400, "内置队员不能停用")
    return registry.get(wid).public()


@router.delete("/api/workers/{wid}")
async def delete_worker(wid: str):
    if not registry.remove(wid):
        raise HTTPException(400, "内置队员不能删除")
    return {"ok": True}


# ---------- 外部队员（第三方本地 Agent） ----------
@router.get("/api/external-agents")
async def list_external_agents():
    """带上订阅额度；Codex 本机登录的额度过了 10 分钟就在后台重读，读完推一条 quota 刷新队员页。"""
    from .. import external, worker_codex
    items = external.list_all()
    for it in items:
        q = quota.public(it["id"])
        it["quota"] = q
        if not (it.get("enabled") and it.get("auth_mode") == "cli") or (q and not q["stale"]):
            continue
        pr = external.probe(it["id"], it.get("command") or "")
        if pr["installed"] and external.protocol_of(it["id"], pr["cmd"]) == "app-server":
            t = asyncio.create_task(worker_codex.refresh_quota(it["id"], pr["cmd"], Path(tempfile.gettempdir())))
            _BG.add(t)  # 留个引用，免得后台任务没跑完就被回收
            t.add_done_callback(_BG.discard)
    return items


_BG: set[asyncio.Task] = set()


@router.put("/api/external-agents/{aid}")
async def update_external_agent(aid: str, body: dict):
    from .. import external
    try:
        item = external.update(aid, body)
    except KeyError:
        _404("外部队员")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    registry.reload()
    return item


@router.get("/api/external-agents/{aid}/models")
async def external_agent_models(aid: str):
    """队员页和输入框的模型下拉：从它自己那里读能用哪些模型；读不到就空着，照样能手填"""
    from .. import external
    if aid not in external.BY_ID:
        _404("外部队员")
    return await external.list_models(aid)


@router.post("/api/external-agents/{aid}/probe")
async def probe_external_agent(aid: str, body: dict | None = None):
    from .. import external
    if aid not in external.BY_ID:
        _404("外部队员")
    cmd = str((body or {}).get("command") or external.get_entry(aid)["command"])
    return external.probe(aid, cmd)


@router.post("/api/external-agents/{aid}/check")
async def check_external_agent(aid: str, body: dict | None = None):
    from .. import external
    try:
        cmd = (body or {}).get("command") if isinstance(body, dict) else None
        return await external.check_connection(aid, custom_cmd=cmd)
    except KeyError:
        _404("外部队员")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/external-agents/{aid}/install")
async def install_external_agent(aid: str):
    from .. import external
    try:
        res = await external.assist_install(aid)
        registry.reload()
        return res
    except KeyError:
        _404("外部队员")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/external-agents/{aid}/open-login")
async def open_external_agent_login(aid: str):
    from .. import external
    try:
        return await external.open_login_in_terminal(aid)
    except KeyError:
        _404("外部队员")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
