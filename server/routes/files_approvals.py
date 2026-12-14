"""附件上传、工具放行确认、插话判断改派与产物预览路由。"""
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


# ---------- 附件 ----------
@router.post("/api/uploads")
async def upload(file: UploadFile):
    data = await file.read()
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(413, "单个附件不超过 50 MB")
    return uploads.save(file.filename or "附件", data, file.content_type or "")


@router.get("/api/uploads/{uid}/raw")
async def upload_raw(uid: int):
    u = uploads.get(uid) or _404("附件")
    return FileResponse(u["path"], media_type=u["mime"] or None)


@router.post("/api/workspace/reveal")
async def reveal_workspace():
    ws = settings.workspace()
    ws.mkdir(parents=True, exist_ok=True)
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(ws)])
    return {"ok": True, "path": str(ws)}


# ---------- 放行 ----------
async def resolve_approval(aid: int, choice: str, ans=None) -> dict:
    row = db.q1("SELECT * FROM approvals WHERE id=?", (aid,)) or _404("请求")
    if row["status"] != "pending":
        raise HTTPException(409, "这条已经处理过了")
    if choice not in ("allow", "allow_task", "deny"):
        raise HTTPException(400, "decision 只能是 allow / allow_task / deny")
    from ..tools.risk import ALWAYS_ASK
    if choice == "allow_task" and row["tool"] in ALWAYS_ASK:  # 发信这类每次都要问，不给「都允许」
        choice = "allow"
    if isinstance(ans, list):
        ans = "、".join(str(x).strip() for x in ans if str(x).strip())
    elif ans is not None:
        ans = str(ans).strip()
    db.update("approvals", aid, status="denied" if choice == "deny" else "allowed", decided_at=db.now(),
              **({"answer": ans} if ans is not None else {}))
    if choice == "allow_task" and row["main_id"]:
        main = db.task(row["main_id"]) or {}
        grants = list(main.get("grants") or [])
        from ..tools.risk import COMPUTER, COMPUTER_GRANT
        group = COMPUTER if row["tool"] in COMPUTER else {row["tool"]}  # 电脑操作一组：点、打字、按键、打开应用一起放行
        key = COMPUTER_GRANT if row["tool"] in COMPUTER else row["tool"]
        if key not in grants:
            db.update("tasks", row["main_id"], grants=grants + [key])
        ph = ",".join("?" * len(group))
        for other in db.q(f"SELECT id FROM approvals WHERE main_id=? AND tool IN ({ph}) AND status='pending'",
                          (row["main_id"], *group)):
            db.update("approvals", other["id"], status="allowed", decided_at=db.now())
    if row["tool"] == "ask_user":  # 是在回答问题，不是放行
        said = f"你答：{ans}" if choice != "deny" and ans else "你说：你定吧"
    else:
        said = f"{'允许' if choice != 'deny' else '拒绝'}：{row['summary']}"
    events.event(row["task_id"], "approved" if choice != "deny" else "denied", said)
    events.publish("approval", {"id": aid, "status": choice})
    from .. import worker_acp
    worker_acp.notify_approval(aid, choice)
    tasks = {row["task_id"]} | {r["task_id"] for r in db.q(
        "SELECT DISTINCT task_id FROM approvals WHERE main_id=? AND decided_at>=?", (row["main_id"], db.now() - 2000))}
    for tid in tasks:
        await runner.get().resume(tid)
    return {"ok": True}


async def resolve_decision(did: int, action: str) -> dict:
    dec = db.q1("SELECT * FROM decisions WHERE id=?", (did,)) or _404("判断")
    if dec["status"] != "pending_confirm":
        raise HTTPException(409, "这条已经处理过了")
    if action == "append":
        return await actions.override(did, "append")
    db.update("decisions", did, status="running")
    await actions.execute(did, dec["intent"])
    return db.q1("SELECT * FROM decisions WHERE id=?", (did,)) or {"ok": True}


@router.post("/api/approvals/{aid}")
async def decide_approval(aid: int, body: dict):
    return await resolve_approval(aid, body.get("decision"), body.get("answer"))


# ---------- 产物 ----------
@router.get("/api/artifacts")
async def list_artifacts(job: str | None = None):
    return artifacts.listing(job)


def _artifact(aid: int) -> dict:
    a = db.q1("SELECT * FROM artifacts WHERE id=?", (aid,)) or _404("文件")
    if not Path(a["path"]).exists():
        _404("文件")
    return a


TEXT_SUFFIX = {".js", ".mjs", ".ts", ".tsx", ".jsx", ".css", ".py", ".sh", ".yaml", ".yml", ".toml", ".xml", ".svg",
               ".log", ".ini", ".sql", ".go", ".rs", ".java", ".c", ".h", ".cpp", ".swift", ".kt", ".rb", ".php", ".vue"}


@router.get("/api/artifacts/{aid}/content")
async def artifact_content(aid: int):
    a = _artifact(aid)
    suf = Path(a["path"]).suffix.lower()
    if (a["kind"] not in ("doc", "sheet") and suf not in TEXT_SUFFIX) or suf in (".docx", ".pdf", ".xlsx", ".xls"):
        raise HTTPException(415, "这类文件用系统里的应用打开")
    return FileResponse(a["path"], media_type="text/plain; charset=utf-8")


@router.get("/api/artifacts/{aid}/preview")
async def artifact_preview(aid: int):
    """Word / Excel 转成 HTML，右栏里直接看。"""
    from fastapi.responses import HTMLResponse
    from .. import docview
    a = _artifact(aid)
    try:
        out = await asyncio.to_thread(docview.render, Path(a["path"]))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"打不开：{type(e).__name__}") from e
    if out is None:
        raise HTTPException(415, "这类文件用系统里的应用打开")
    return HTMLResponse(out, headers={"Cache-Control": "no-store"})


@router.get("/view/{tok}/{aid}/{rel:path}")
async def view_artifact(tok: str, aid: int, rel: str):
    """右栏里直接跑网页产物：使用按产物派生的只读签名令牌放路径里，既支持相对路径资源加载，又不泄露全局 SA_API_TOKEN。
    只给这个产物所在文件夹里的文件。"""
    token = os.environ.get("SA_API_TOKEN", "")
    if token:
        expected = artifacts.view_token(aid)
        if not secrets.compare_digest(tok.encode(), expected.encode()):
            raise HTTPException(401, "令牌不对")
    a = _artifact(aid)
    base = Path(a["path"]).parent.resolve()
    f = (base / (rel or Path(a["path"]).name)).resolve()
    if not f.is_relative_to(base) or not f.is_file():
        raise HTTPException(404, "文件不见了")
    return FileResponse(f, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "X-Content-Type-Options": "nosniff",
    })


@router.post("/api/artifacts/{aid}/reveal")
async def reveal_artifact(aid: int, body: dict | None = None):
    a = _artifact(aid)
    if sys.platform == "darwin":
        args = ["open", a["path"]] if (body or {}).get("open") else ["open", "-R", a["path"]]
        subprocess.Popen(args)
    return {"ok": True, "path": a["path"]}



@router.post("/api/decisions/{did}/override")
async def override(did: int, body: Override):
    dec = db.q1("SELECT * FROM decisions WHERE id=?", (did,)) or _404("判断")
    main = db.task(dec["task_id"]) if dec["task_id"] else None
    if dec["status"] != "pending_confirm":  # 只有最近一句、事情还在做时改判断才有意义；旧判断重放会把做完的事推倒重来
        if not main or main["status"] in db.TERMINAL:
            raise HTTPException(409, "这件事已经结束了，改判断不会生效；有新要求直接说")
        if db.q1("SELECT id FROM decisions WHERE task_id=? AND id>? LIMIT 1", (dec["task_id"], did)):
            raise HTTPException(409, "后来又说过话了，只能改最近一句的判断")
    if dec["status"] == "running":
        await asyncio.sleep(0.3)
    row = await actions.override(did, body.intent)
    return {"ok": True, "decision_id": did, "intent": body.intent, "action": actions.ACTION_NAME[body.intent],
            "decision": row}


@router.post("/api/decisions/{did}/confirm")
async def confirm(did: int):
    dec = db.q1("SELECT * FROM decisions WHERE id=?", (did,)) or _404("判断")
    if dec["status"] != "pending_confirm":
        raise HTTPException(409, "这条判断不需要确认")
    db.update("decisions", did, status="running")
    await actions.execute(did, "overturn")
    return {"ok": True, "decision": db.q1("SELECT * FROM decisions WHERE id=?", (did,))}


@router.get("/api/stats")
async def stats():
    rows = db.q("SELECT intent, final_action, overridden FROM decisions WHERE status != 'pending_confirm'")
    judged = len(rows)
    kept = sum(1 for r in rows if not r["overridden"])
    return {"judged": judged, "kept": kept, "overridden": judged - kept,
            "accuracy": round(kept / judged, 3) if judged else None}
