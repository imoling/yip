"""FastAPI：REST + SSE + 静态托管 app/dist（先在 app/ 里 npm run build）。

和 Yip 只有一条对话：/api/say 进来先分流（闲聊 / 新的活 / 插话），/api/state 一次拿齐对话、事、待确认、产物。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import secrets
import shutil
import uuid
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from . import apps, artifacts, automation, codechange, db, events, goals, graph, llm, memory, project, remote_approval, runner, settings, starters, team, uploads, wechat, worker
from .router import actions, classify, front
from .tools import mcp as t_mcp
from .tools import mail as t_mail
from .tools import mcp_presets
from .tools import skills as t_skills
from .schema import Assign, Interject, NewTask, Override
from .workers import author, registry

apps.load_private()  # 本机私有扩展（server/private/，不进 git）：有就登记它的模型服务和队员

DIST = db.ROOT / "app" / "dist"
WEB = DIST
# Tauri 页面（macOS / Windows 两种写法）和 Vite 开发地址
ALLOWED_ORIGINS = ["tauri://localhost", "http://tauri.localhost", "http://localhost:1420"]


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    db.connect()
    registry.reload()
    for t in db.q("SELECT id FROM tasks WHERE status IN ('running','pending','waiting')"):
        db.update("tasks", t["id"], status="failed", note="服务重启，已中断")
    db.ex("UPDATE approvals SET status='cancelled' WHERE status='pending'")
    from . import autorun
    autorun.reset_all()
    async with AsyncSqliteSaver.from_conn_string(str(db.DATA_DIR / "checkpoints.db")) as cp:
        runner.RUNNER = runner.Runner(worker.build(cp), graph.build(cp))
        auto = asyncio.create_task(automation.loop(lambda text, shown: create_main(text, shown=shown, kind="auto")))
        goal_loop = asyncio.create_task(goals.loop(goal_start))
        dog = asyncio.create_task(runner.RUNNER.watchdog())
        from . import soul
        nudger = asyncio.create_task(soul.loop())
        watcher = asyncio.create_task(project.watch_loop())
        remote_approval.BRIDGE.configure_handlers(on_approval=resolve_approval, on_decision=resolve_decision)
        await remote_approval.BRIDGE.start()
        wechat.BRIDGE.configure_handlers(on_say=say, on_approval=resolve_approval, on_decision=resolve_decision)
        await wechat.BRIDGE.start()
        yield
        with contextlib.suppress(Exception):
            await _terminal.shutdown()
        await wechat.BRIDGE.stop()
        await remote_approval.BRIDGE.stop()
        watcher.cancel()
        nudger.cancel()
        goal_loop.cancel()
        auto.cancel()
        dog.cancel()
        for tid in list(runner.RUNNER.runs):
            await runner.RUNNER.cancel(tid)
        for job in runner.RUNNER.sups.values():
            job.cancel()
        await t_mcp.shutdown()
        from . import mic_audio, system_audio, worker_acp
        with contextlib.suppress(Exception):
            await worker_acp.shutdown()
        with contextlib.suppress(Exception):
            await system_audio.stop_capture()
        with contextlib.suppress(Exception):
            await mic_audio.stop_capture()
        with contextlib.suppress(Exception):
            await llm.aclose()
        from .tools import browser
        with contextlib.suppress(Exception):
            await browser.B.close()


class TokenGuard:
    """设了 SA_API_TOKEN 时，/api/* 要带 `Authorization: Bearer <令牌>`；GET 也可用 `?token=`（EventSource 带不了请求头）。
    无论是否设令牌，均拦截来自非法 Origin 的 WebSocket 握手与跨站写请求，防止本机跨站调用终端或写盘。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        token = os.environ.get("SA_API_TOKEN", "")
        if scope["type"] in ("http", "websocket") and scope.get("path", "").startswith("/api/"):
            if scope["type"] == "websocket":
                if not _origin_ok(scope):
                    await send({"type": "websocket.close", "code": 4403})
                    return
                if token and not _token_ok(scope, token, is_ws=True):
                    await send({"type": "websocket.close", "code": 4401})
                    return
            elif scope["type"] == "http" and scope["method"] != "OPTIONS":
                if token and not _token_ok(scope, token):
                    await JSONResponse({"detail": "令牌无效"}, 401)(scope, receive, send)
                    return
                if scope["method"] not in ("GET", "HEAD") and not _origin_ok(scope):
                    await JSONResponse({"detail": "非法来源"}, 403)(scope, receive, send)
                    return
        await self.app(scope, receive, send)


def _origin_ok(scope) -> bool:
    origin = ""
    host = ""
    for k, v in scope.get("headers") or []:
        if k == b"origin":
            origin = v.decode("latin-1").strip()
        elif k == b"host":
            host = v.decode("latin-1").strip()
    if not origin:
        return True
    if origin in ALLOWED_ORIGINS:
        return True
    if host and origin in (f"http://{host}", f"https://{host}"):
        return True
    return False


def _token_ok(scope, token: str, *, is_ws: bool = False) -> bool:
    got = ""
    for k, v in scope.get("headers") or []:
        if k == b"authorization":
            auth = v.decode("latin-1")
            if auth[:7].lower() == "bearer ":
                got = auth[7:].strip()
            break
    if not got and (is_ws or scope.get("method") in ("GET", "HEAD")):
        got = (parse_qs(scope.get("query_string", b"").decode("latin-1")).get("token") or [""])[0]
    return bool(got) and secrets.compare_digest(got.encode(), token.encode())


app = FastAPI(title="Yip", lifespan=lifespan)
app.add_middleware(TokenGuard)
app.add_middleware(CORSMiddleware, allow_origins=ALLOWED_ORIGINS, allow_methods=["*"], allow_headers=["*"])

from . import terminal as _terminal
from .routes import (
    browser_mcp as _r_browser_mcp,
    files_approvals as _r_files_approvals,
    goals_auto as _r_goals_auto,
    heard as _r_heard,
    memory_settings as _r_memory_settings,
    models_caps as _r_models_caps,
    projects as _r_projects,
    workers_skills as _r_workers_skills,
)
from .routes.files_approvals import resolve_approval, resolve_decision  # noqa: F401
from .routes.memory_settings import _active_avatar_url, _ollama_models, get_soul_examples  # noqa: F401

app.include_router(_terminal.router)
app.include_router(_r_goals_auto.router)
app.include_router(_r_browser_mcp.router)
app.include_router(_r_projects.router)
app.include_router(_r_files_approvals.router)
app.include_router(_r_workers_skills.router)
app.include_router(_r_memory_settings.router)
app.include_router(_r_models_caps.router)
app.include_router(_r_heard.router)


def _404(what="任务"):
    raise HTTPException(404, f"{what}不存在")


@app.get("/api/health")
async def health():
    return {"ok": True, "pid": os.getpid()}


def _extract_mention(text: str) -> tuple[str | None, str]:
    """解析输入框里的 @队员名（或 @队员id），返回 (worker_id, 去掉 @ 后的任务正文)。"""
    raw = text.strip()
    if not raw.startswith("@"):
        return None, raw
    cards = sorted(registry.active(), key=lambda c: -len(c.name))
    lower = raw[1:].lower()
    for c in cards:
        for token in (c.name, c.id):
            t = token.lower()
            if lower.startswith(t):
                rest = raw[1 + len(token):]
                if not rest or rest[0].isspace() or rest[0] in ("，", ",", "：", ":", "、"):
                    clean = rest.lstrip(" \t，,：:、").strip()
                    return c.id, clean
    return None, raw


# ---------- 任务 ----------
def goal_start(text: str, shown: str, gid: str, pp: str | None = None) -> dict:
    """目标派的活：放进目标挂的目录里做。"""
    return create_main(text, shown=shown, kind="goal", goal_id=gid,
                       project_path=goals.dir_of(gid) if pp is None else pp)


def create_main(goal: str, *, shown: str | None = None, attachments: list | None = None, kind: str = "",
                plan_first: bool = False, goal_id: str | None = None, worker_id: str | None = None,
                project_path: str = "") -> dict:
    tid = db.new_id()
    title = (goal if (kind == "auto" or worker_id) else (shown or goal)).strip().rstrip("。")
    for p in ("帮我", "请", "麻烦"):
        if title.startswith(p):
            title = title[len(p):]
    for p in ("整理一份", "整理一下", "整理", "做一份", "做个", "看一下", "看下", "查一下", "查查", "调研一下", "写一份", "写个"):
        if title.startswith(p):
            title = title[len(p):]
            break
    title = title.split("，")[0].split(",")[0].split("。")[0].replace("的", "", 1)[:16].strip() or "新的事"
    if project_path and not goal_id:  # 目标目录里的事都算这个目标
        goal_id = goals.active_id(project_path)
    db.insert("tasks", id=tid, parent_id=None, label="", title=title, goal=goal, constraints=[], status="running",
              note="正在拆解", thread_id=f"main:{tid}", kind=kind, plan_first=int(plan_first), goal_id=goal_id,
              worker_id=worker_id, project_path=project_path or "", created_at=db.now(), updated_at=db.now())
    events.message(tid, "user", shown or goal, project_path=project_path or "",
                   **({"attachments": attachments} if attachments else {}))
    events.event(tid, "created", "任务创建")
    events.task_changed(tid)
    runner.get().start_main(tid)
    return db.task(tid)


@app.post("/api/tasks")
async def new_task(body: NewTask):
    if not body.goal.strip():
        raise HTTPException(400, "说一下要做什么")
    return create_main(body.goal.strip())


@app.get("/api/tasks")
async def list_tasks():
    out = []
    for m in db.main_tasks():
        m["children"] = db.children(m["id"])
        m["memories"] = db.q1("SELECT COUNT(*) AS n FROM memories WHERE task_id=?", (m["id"],))["n"]
        out.append(m)
    return out




def _delivered(t: dict) -> list[dict]:
    """这件事交给主人的文件：交付那条消息里带的；老数据没有就按交付规则从产物里挑，不算队员笔记。"""
    for m in reversed(db.q("SELECT meta FROM messages WHERE task_id=? AND role='assistant' ORDER BY id", (t["id"],))):
        meta = m.get("meta") or {}
        if isinstance(meta, dict) and meta.get("final"):
            ids = [i for i in [meta.get("artifact_id"), *(meta.get("files") or [])] if isinstance(i, int)]
            if ids:
                ph = ",".join("?" * len(ids))
                got = {a["id"]: a for a in db.q(f"SELECT * FROM artifacts WHERE id IN ({ph})", tuple(ids))}
                return [got[i] for i in dict.fromkeys(ids) if i in got]
    arts = [a for a in artifacts.listing(t["id"]) if not artifacts.is_note(a["name"])]
    return graph.deliverables(arts, t.get("goal") or "")


@app.get("/api/records")
async def records(q: str = "", status: str = "", before: int = 0, limit: int = 40):
    """「记录」页：做完的事，一件事一行。status：空 全部 / done 交付了 / failed 没做成（含取消）；before 往前翻。"""
    where = ["parent_id IS NULL", "COALESCE(kind,'')!='trial'", "status IN ('done','failed','cancelled')"]
    args: list = []
    if status == "done":
        where.append("status='done'")
    elif status == "failed":
        where.append("status IN ('failed','cancelled')")
    if before:
        where.append("updated_at<?")
        args.append(before)
    words = q.strip()
    if words:
        like = f"%{words}%"
        wids = [c.id for c in registry.all_cards() if words in c.name]
        ph = ",".join("?" * len(wids))
        where.append("(title LIKE ? OR goal LIKE ? OR id IN (SELECT main_id FROM artifacts WHERE name LIKE ?)"
                     + (f" OR id IN (SELECT parent_id FROM tasks WHERE worker_id IN ({ph}))" if wids else "") + ")")
        args += [like, like, like] + wids
    rows = db.q(f"SELECT * FROM tasks WHERE {' AND '.join(where)} ORDER BY updated_at DESC LIMIT ?",
                tuple(args) + (min(max(limit, 1), 100),))
    out = []
    for t in rows:
        kids = db.children(t["id"])
        files = _delivered(t)
        bad = t.get("verdict") and not t["verdict"].get("pass", True)
        out.append({
            "id": t["id"], "title": t["title"], "status": t["status"], "kind": t.get("kind") or "",
            "note": t.get("note") or "", "updated_at": t["updated_at"], "created_at": t["created_at"],
            "problems": len(t["verdict"].get("problems") or []) if bad else 0,
            "workers": list(dict.fromkeys(k["worker_id"] for k in kids if k.get("worker_id"))),
            "files": len(files),
            "first_file": next((a["name"] for a in files if not artifacts.is_note(a["name"])), files[0]["name"] if files else ""),
        })
    return out


@app.get("/api/tasks/{tid}")
async def task_detail(tid: str, since: int = 0):
    t = db.task(tid) or _404()
    main = actions.main_of(t)
    ids = [main["id"]] + [k["id"] for k in db.children(main["id"])]
    ph = ",".join("?" * len(ids))
    if since > 0:
        rows = db.q(
            f"SELECT * FROM task_events WHERE task_id IN ({ph}) AND id>? ORDER BY id ASC LIMIT 500",
            (*ids, since),
        )
        return {"id": main["id"], "events": rows}
    main["children"] = db.children(main["id"])
    main["events"] = db.q(f"SELECT * FROM task_events WHERE task_id IN ({ph}) ORDER BY id DESC LIMIT 200", tuple(ids))
    main["decisions"] = db.q("SELECT * FROM decisions WHERE task_id=? ORDER BY id", (main["id"],))
    main["messages"] = db.q("SELECT * FROM messages WHERE task_id=? ORDER BY id", (main["id"],))
    main["memories"] = db.q("SELECT * FROM memories WHERE task_id=? ORDER BY id", (main["id"],))
    main["artifacts"] = artifacts.listing(main["id"])
    main["team"] = team.listing(main["id"])
    main["approvals"] = db.q(f"SELECT * FROM approvals WHERE status='pending' AND task_id IN ({ph}) ORDER BY id", tuple(ids))
    return main


@app.post("/api/tasks/{tid}/cancel")
async def cancel(tid: str):
    t = db.task(tid) or _404()
    r = runner.get()
    if t["parent_id"]:
        await r.cancel(tid)
        db.update("tasks", tid, status="cancelled", note="已取消")
        events.event(tid, "cancelled", "已取消")
        events.task_changed(tid)
        await r.check_parent(t["parent_id"])
    elif t.get("kind") == "resident":  # 驻场：停下这一轮，对话还在，下一句接着来
        from . import resident
        await resident.stop(tid)
    else:
        await r.cancel_main(tid)
        db.update("tasks", tid, status="cancelled", note="已取消")
        events.event(tid, "cancelled", "整件事已取消")
        events.task_changed(tid)
    return db.task(tid)


@app.post("/api/tasks/{tid}/assign")
async def assign(tid: str, body: Assign):
    t = db.task(tid) or _404()
    if not t["parent_id"]:
        raise HTTPException(400, "只能改派子任务")
    if not registry.get(body.worker_id):
        _404("队员")
    if body.mode == "restart" and t["status"] == "running" and t["progress"] > classify.confirm_above() and not body.confirm:
        return {"need_confirm": True, "progress": t["progress"]}
    return await actions.reassign(tid, body.worker_id, mode=body.mode)


@app.get("/api/tasks/{tid}/artifact")
async def artifact(tid: str):
    t = db.task(tid) or _404()
    if not t["artifact"] or not Path(t["artifact"]).exists():
        _404("文档")
    return FileResponse(t["artifact"], media_type="text/plain; charset=utf-8")


# ---------- 插话 ----------
async def interject_job(text: str, main: dict, *, shown: str | None = None, attachments: list | None = None) -> dict:
    events.message(main["id"], "user", shown or text, **({"attachments": attachments} if attachments else {}))
    d = await classify.classify(text, main["id"])
    target = db.task(d.target) if d.target else None
    dec_id = db.insert(
        "decisions", task_id=main["id"], utterance=text, intent=d.intent, target=d.target, reason=d.reason,
        cost=d.cost, confidence=round(d.confidence, 2), detail=d.detail, source=d.source,
        need_confirm=int(d.need_confirm), progress=target["progress"] if target else 0,
        status="pending_confirm" if d.need_confirm else "running", final_action=d.intent, created_at=db.now())
    row = db.q1("SELECT * FROM decisions WHERE id=?", (dec_id,))
    row["unsure"] = d.unsure
    events.publish("decision", row)
    events.message(main["id"], "decision", text, decision_id=dec_id, unsure=d.unsure)
    if not d.need_confirm:
        asyncio.create_task(actions.execute(dec_id))
    return {"decision_id": dec_id, **d.model_dump(),
            "action": "await_confirm" if d.need_confirm else actions.ACTION_NAME[d.intent]}


@app.post("/api/interject")
async def interject(body: Interject):
    text = body.text.strip()
    if not text:
        raise HTTPException(400, "说点什么")
    t = db.task(body.task_id) if body.task_id else None
    main = actions.main_of(t) if t else None
    if main is None or main["status"] in db.TERMINAL:
        m = create_main(text)
        return {"action": "new_task", "task_id": m["id"]}
    return await interject_job(text, main)


# 闲聊连发防抖合并：短时间内连发多条消息（如「穿高跟鞋」+「看看腿」），按通道合并成一次回复，避免重复回话与重复拍图
CHAT_COALESCE_PC_SEC = 1.0
CHAT_COALESCE_WX_SEC = 1.8
_CHAT_BUF: dict[tuple[str, str], dict] = {}


def _schedule_chat(text: str, files: list[dict] | None, *, project_path: str = "", source: str = "") -> None:
    key = (project_path or "", source or "")
    delay = 0.0 if os.environ.get("PYTEST_CURRENT_TEST") else (CHAT_COALESCE_WX_SEC if source == "wechat" else CHAT_COALESCE_PC_SEC)
    if delay <= 0:
        asyncio.create_task(_chat(text, files, project_path=project_path))
        return

    slot = _CHAT_BUF.get(key)
    if slot is None:
        slot = {"texts": [], "files": [], "timer": None}
        _CHAT_BUF[key] = slot
    if text:
        slot["texts"].append(text)
    if files:
        slot["files"].extend(files)

    old_timer = slot.get("timer")
    if old_timer and not old_timer.done():
        old_timer.cancel()

    async def _flush() -> None:
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        cur = _CHAT_BUF.pop(key, None)
        if not cur or (not cur["texts"] and not cur["files"]):
            return
        merged_text = "\n".join(cur["texts"])
        merged_files = cur["files"] or None
        tok = events.set_message_source(source) if source else None
        try:
            await _chat(merged_text, merged_files, project_path=project_path)
        finally:
            if tok is not None:
                events.reset_message_source(tok)

    slot["timer"] = asyncio.create_task(_flush())


async def _chat(text: str, files: list[dict] | None = None, *, project_path: str = "") -> None:
    try:
        await _chat_inner(text, files, project_path=project_path)
    except Exception as e:  # noqa: BLE001
        print(f"[chat] 异常：{e}", flush=True)
        events.message(None, "assistant", f"刚才出了点小岔子：{str(e)[:120]}", project_path=project_path, kind="chat")


async def _chat_inner(text: str, files: list[dict] | None = None, *, project_path: str = "") -> None:
    what = memory.explicit(text) if not files else None
    if what:
        row = memory.add(memory.guess_kind(what), what, source="manual")
        if project_path and row:
            project.evolve_context_rule(project_path, [f"[规矩] {row['content']}"])
        events.message(None, "assistant", f"记住了：{row['content']}" if row else "这句太短，没记",
                       project_path=project_path, kind="memory", memory_id=row["id"] if row else None)
        return
    renamed = memory.quick(text)
    from . import selfie as _selfie, soul as _soul
    want_vid = _selfie.wants_video(text) or _selfie.is_confirm_video(text)
    if want_vid:
        _selfie.clear_pending_video()
        if not llm.configured():
            tone = _soul.card().get("tone") or "steady"
            say_wait = {
                "warm": "好呀 等我一会儿 我去录一段发你",
                "cheeky": "行 别催 等我两分钟给你录一段",
            }.get(tone, "好 等我一会儿 录完发你")
            events.message(None, "assistant", say_wait, project_path=project_path, kind="chat")
            _selfie.start_video_shoot(project_path=project_path)
            return

    turn_media: dict = {
        "project_path": project_path,
        "selfie_sent": False,
        "video_started": False,
        "selfie_payload": None,
    }
    tok = _selfie.bind_turn(turn_media)
    try:
        answer = await front.reply(text, files or [], project_path=project_path)
    finally:
        _selfie.reset_turn(tok)

    extra_meta: dict = {}
    try:
        from . import voice
        if voice.should_reply_voice(text, answer):
            events.publish("activity", {"kind": "speak", "text": "正在说…"})
            try:
                v = await voice.synthesize_chat_voice(answer)
                extra_meta["voice"] = {"url": v["url"], "duration": v["duration"]}
            finally:
                events.publish("activity", {"kind": ""})
    except Exception:  # noqa: BLE001 — 没配语音或合成失败，静默回纯文字
        pass
    events.message(None, "assistant", answer, project_path=project_path, kind="chat", **extra_meta)

    # 工具里拍好的自拍紧跟着文字发出（先说再发、话画一致）
    if turn_media.get("selfie_payload"):
        events.message(None, "assistant", "", project_path=project_path, kind="chat",
                       selfie=turn_media["selfie_payload"])
    # 兜底：主人明确要自拍视频但模型这轮忘了调 take_selfie_video，自动补拉后台录制
    if want_vid and not turn_media.get("video_started"):
        _selfie.start_video_shoot(project_path=project_path)
    # 兜底：主人明确问在干嘛 / 要自拍且开启自拍、模型本轮未调 take_selfie 时自动异步补拍
    elif _selfie.wants_selfie(text) and _soul.card().get("selfie_on_ask", True) and not turn_media.get("selfie_sent"):
        _selfie.start_selfie_shoot(project_path=project_path)
    learned = [renamed] if renamed else await memory.learn_from_chat(text, answer)
    for row in learned:
        if project_path and row.get("kind") in ("preference", "workflow", "lesson"):
            project.evolve_context_rule(project_path, [f"[规矩] {row['content']}"])
        events.message(None, "assistant", f"记住了：{row['content']}", project_path=project_path,
                       kind="memory", memory_id=row["id"])


@app.post("/api/say")
async def say(body: dict):
    """对话框的唯一入口：先分流，再走闲聊 / 新的活 / 插话。可带附件 id 与目录作用域 project_path。"""
    src = str(body.get("_source") or "").strip()
    src_tok = events.set_message_source(src) if src else None
    try:
        return await _say_impl(body)
    finally:
        if src_tok is not None:
            events.reset_message_source(src_tok)


async def _say_impl(body: dict):
    from . import setup
    text, _ = setup.hide_secrets(str(body.get("text", "")).strip())  # key 一进来就打码：库里、模型、记忆都只见占位符
    files = uploads.many(body.get("attachments") or [])
    pp = ""
    if str(body.get("project_path") or "").strip():
        try:
            pp = str(project.resolve_project(str(body.get("project_path"))))
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
    if not text and not files:
        raise HTTPException(400, "说点什么")
    if not text:
        text = "看看这些附件" if len(files) > 1 else f"看看这个{'图片' if files[0]['kind'] == 'image' else '文件'}"
    att = [uploads.public(u) for u in files]
    if text.startswith("/"):
        out = await _slash(text, files, att, project_path=pp)
        if out:
            return out
    got = await goals.route_text(text, pp, att, goal_start)  # 正在定目标、在回复盘：这句话归目标
    if got:
        return got
    if pp and not files:
        from . import pipeline
        got = await pipeline.route_text(text, pp)  # 出片流程等你看时说「就按这个」
        if got:
            return got
    pinned = str(body.get("worker_id") or "").strip() or None
    if pinned and not registry.get(pinned):
        raise HTTPException(400, f"找不到队员：{pinned}")
    mention_id, clean_text = _extract_mention(text)
    if not pinned and mention_id:
        pinned = mention_id
        if not clean_text:
            raise HTTPException(400, f"@{registry.get(pinned).name} 后面写要做什么")
    resident_wid = str(body.get("resident") or "").strip()
    if pp and resident_wid and resident_wid != "yip" and not pinned and not mention_id:
        # 驻场模式：话直接交给选中的队员，接着上一轮，不经过 Yip 分流和插话判断
        from . import resident
        if not registry.get(resident_wid):
            raise HTTPException(400, f"找不到队员：{resident_wid}")
        expanded, _ = project.expand_file_refs(pp, text)
        goal = await _with_attachments(expanded, files)
        return await resident.say(goal, pp=pp, wid=resident_wid, shown=text, attachments=att)
    if pinned:
        raw_goal = clean_text if mention_id else text
        expanded, _ = project.expand_file_refs(pp, raw_goal) if pp else (raw_goal, [])
        goal = await _with_attachments(expanded, files)
        m = create_main(goal, shown=text, attachments=att, worker_id=pinned, project_path=pp)
        return {"kind": "new", "job": m["id"], "source": "mention", "worker_id": pinned}
    waiting = [j for j in db.main_tasks(project_path=pp) if j["status"] == "running" and j.get("note") == "等你点头"]
    if waiting and not re.search(r"[？?]\s*$|吗[。]?$", text):  # 计划模式：拆好了等主人点头
        j = waiting[0]
        events.message(j["id"], "user", text, project_path=pp, attachments=att)
        if GO.match(text.strip()):
            await runner.get().plan_go(j["id"])
            return {"kind": "go", "job": j["id"]}
        events.message(j["id"], "assistant", "好，按这个改，重新拆一下", project_path=pp)
        await runner.get().plan_revise(j["id"], text)
        return {"kind": "revise", "job": j["id"]}
    # 若当前作用域挂着「推翻重来吗？」待确认弹窗，主人直接发了文字回复：先按文字意图消解该弹窗，不再死挂在界面上
    scope_ids = {j["id"] for j in db.main_tasks(project_path=pp)}
    pending_confirms = [
        d for d in db.q("SELECT * FROM decisions WHERE status='pending_confirm' ORDER BY id DESC")
        if d["task_id"] in scope_ids
    ]
    if pending_confirms:
        t_clean = text.strip()
        confirm_go = re.match(r"^(?:推翻重来|推翻|重来|从头重来|从头来|重新来|确认推翻)[吧啊！!。.～~]*$", t_clean)
        confirm_keep = re.match(r"^(?:那你继续|继续|继续吧|接着做|先别推翻|别推翻|不推翻|先继续|照旧|不用推翻)[吧啊！!。.～~]*$", t_clean)
        if confirm_go:
            d0 = pending_confirms[0]
            events.message(d0["task_id"], "user", text, project_path=pp, attachments=att)
            res = await confirm_decision(d0["id"])
            return {"kind": "confirm", "job": d0["task_id"], **res}
        # 无论主人说「那你继续吧」「不用了」还是发了其他话，先清掉过时的待确认弹窗
        for d in pending_confirms:
            db.update("decisions", d["id"], status="cancelled")
            events.publish("decision", {"id": d["id"], "task_id": d["task_id"], "status": "cancelled"})
        if confirm_keep:
            d0 = pending_confirms[0]
            events.message(d0["task_id"], "user", text, project_path=pp, attachments=att)
            events.message(d0["task_id"], "assistant", "好，不推翻，接着把这件事做完", project_path=pp)
            return {"kind": "keep", "job": d0["task_id"]}
    r = await front.route(text, project_path=pp) if not files or len(text) > 6 else {"kind": "chat", "source": "rule"}
    # 听会期间轻量口令拦截：只截「这句记下来 / 标成待办 / 散会」，其余正常聊天与派活并行不耽误
    from . import heard as _heard
    _active_heard = _heard.active_session()
    if _active_heard and text:
        t_h = text.strip()
        if re.match(r"^(?:这句记下来|记下来|标成待办|记成待办|这句标黄)[！!。.～~]*$", t_h):
            events.message(None, "user", text, project_path=pp, attachments=att)
            cue = _heard.mark_cue(_active_heard["id"], note="待办" if "待办" in t_h else "重点")
            reply = f"记了 {cue['speaker']} 说的：{cue['text'][:60]}" if cue else "还没录到句子，说完再跟我说一声"
            events.message(None, "assistant", reply, project_path=pp, kind="chat")
            return {"kind": "heard_mark", "source": "rule"}
        if re.match(r"^(?:散会|散会了|停下听写|结束听写|不用听了)[！!。.～~]*$", t_h):
            events.message(None, "user", text, project_path=pp, attachments=att)
            done = await _heard.finish_session(_active_heard["id"])
            mins = max(1, round(float(done.get("duration") or 0) / 60))
            events.message(None, "assistant", f"听完了，{mins} 分钟，纪要已存进 听到的/{done['folder']}：{done.get('summary') or '已保存完整逐字稿'}",
                           project_path=pp, kind="chat")
            return {"kind": "heard_finish", "session_id": done["id"], "source": "rule"}
    if r["kind"] == "stop":
        live = [j for j in db.main_tasks(project_path=pp) if j["status"] not in db.TERMINAL]
        j = db.task(r["job"]) if r.get("job") else (live[0] if live else None)
        if j and j["status"] not in db.TERMINAL:
            events.message(j["id"], "user", text, project_path=pp, attachments=att)
            await cancel(j["id"])
            events.message(j["id"], "assistant", f"好，「{j['title']}」停下了", project_path=pp)
            return {"kind": "stop", "job": j["id"], "source": r["source"]}
        events.message(None, "user", text, project_path=pp, attachments=att)
        events.message(None, "assistant", "现在没有在做的事", project_path=pp, kind="chat")
        return {"kind": "stop", "job": None, "source": r["source"]}
    if r["kind"] == "chat":
        events.message(None, "user", text, project_path=pp, attachments=att)
        expanded, _ = project.expand_file_refs(pp, text) if pp else (text, [])
        _schedule_chat(expanded, files, project_path=pp, source=events._MSG_SOURCE.get())
        return {"kind": "chat", "source": r["source"]}
    if r["kind"] == "schedule":
        events.message(None, "user", text, project_path=pp, attachments=att)
        try:
            got = r.get("auto") or {}
            try:
                got = {**got, "rule": automation.validate(got.get("rule") or {})}
                if not str(got.get("text") or "").strip():
                    raise ValueError("没写做什么")
            except (ValueError, TypeError):
                got = {**await automation.parse(text), "run_now": got.get("run_now")}
            a = automation.save({"name": got.get("name") or "", "rule": got["rule"], "text": got["text"]})
            events.message(None, "assistant", f"好，{a['when']}我{a['text']}", project_path=pp, kind="automation",
                           automation_id=a["id"])
            if got.get("run_now"):
                await automation.fire(a["id"], lambda t, shown: create_main(t, shown=shown, kind="auto", project_path=pp))
            return {"kind": "schedule", "automation": a["id"], "source": r["source"]}
        except ValueError as e:
            events.message(None, "assistant", f"没建成自动化：{e}", project_path=pp, kind="chat")
            return {"kind": "schedule", "automation": None, "source": r["source"]}
    if r["kind"] == "goal" and not (pp and goals.for_project(pp)):
        events.message(None, "user", text, project_path=pp, attachments=att)
        g = await goals.start_draft(r.get("goal") or text, scope=pp, dir_path=pp)
        return {"kind": "goal", "goal": g["id"], "source": r["source"]}
    if r["kind"] == "run_auto":
        events.message(None, "user", text, project_path=pp, attachments=att)
        a = automation.get(r["automation"])
        job = await automation.fire(a["id"], lambda t, shown: create_main(t, shown=shown, kind="auto", project_path=pp))
        return {"kind": "run_auto", "automation": a["id"], "job": job["id"], "source": r["source"]}
    raw_goal = r.get("goal") or text
    expanded, _ = project.expand_file_refs(pp, raw_goal) if pp else (raw_goal, [])
    goal = await _with_attachments(expanded, files)
    if r["kind"] == "interject" and r.get("job"):
        main = db.task(r["job"])
        if main and main["status"] not in db.TERMINAL:
            out = await interject_job(goal, main, shown=text, attachments=att)
            return {"kind": "interject", "job": main["id"], **out}
    m = create_main(goal, shown=text, attachments=att, project_path=pp)
    return {"kind": "new", "job": m["id"], "source": r["source"]}


GO = re.compile(r"^(?:好|行|可以|开工|开始|开干|干吧|没问题|就这样|就这么办|ok|OK|好的|可以开工|那就开工|开工吧)[吧啊呀！!。.～~]*$")


async def _slash(text: str, files: list[dict], att: list, *, project_path: str = "") -> dict | None:
    """输入框里的斜杠命令：/新事 /自动化 /记住 /停下 /计划。不认识的命令当普通的话处理。"""
    cmd, _, rest = text.partition(" ")
    rest = rest.strip()
    if cmd in ("/init", "/初始化"):
        if not project_path:
            raise HTTPException(400, "请先切到「项目」打开一个文件夹再执行 /init")
        events.message(None, "user", text, project_path=project_path)
        res = await project.init_context_async(project_path, extra_hint=rest, force=True)
        events.message(
            None, "assistant",
            f"已完成项目扫描与上下文提炼（写入 `{res['rel']}`）：{res['summary']}",
            project_path=project_path, kind="chat",
        )
        return {"kind": "init", **res}
    if cmd in ("/compact", "/压缩"):
        if not project_path:
            raise HTTPException(400, "请先切到「项目」打开一个文件夹再执行 /compact")
        from . import resident
        events.message(None, "user", text, project_path=project_path)
        try:
            res = await resident.compact(project_path, focus=rest)
        except ValueError as e:
            events.message(None, "assistant", str(e), project_path=project_path, kind="chat")
            return {"kind": "compact", "ok": False, "reason": str(e)}
        if not res.get("ok"):
            events.message(None, "assistant", str(res.get("reason") or "无需压缩"), project_path=project_path, kind="chat")
            return {"kind": "compact", **res}
        events.message(
            None, "assistant",
            f"已压缩 {res['worker_name']} 的上下文（{res['turns']} 轮 → 新会话接力），下一句轻装接着做。",
            project_path=project_path, kind="chat",
        )
        return {"kind": "compact", **res}
    if cmd == "/清屏":
        from . import chatlog, resident
        if project_path:
            await resident.end(project_path)
        out = await chatlog.clear()
        return {"kind": "clear", **out}
    if cmd in ("/新事", "/计划"):
        if cmd == "/新事" and project_path:
            from . import resident
            await resident.end(project_path)  # 驻场对话到此为止，下一句从头开始
        if not rest:
            if cmd == "/新事" and project_path:
                events.message(None, "user", text, project_path=project_path)
                events.message(None, "assistant", "好，下一句从头开始", project_path=project_path, kind="chat")
                return {"kind": "fresh"}
            raise HTTPException(400, f"{cmd} 后面写要做什么")
        pinned, clean_rest = _extract_mention(rest)
        if pinned and not clean_rest:
            raise HTTPException(400, f"@{registry.get(pinned).name} 后面写要做什么")
        raw_goal = clean_rest if pinned else rest
        expanded, _ = project.expand_file_refs(project_path, raw_goal) if project_path else (raw_goal, [])
        goal = await _with_attachments(expanded, files)
        m = create_main(goal, shown=text, attachments=att, plan_first=cmd == "/计划", worker_id=pinned,
                        project_path=project_path)
        return {"kind": "new", "job": m["id"], "source": "slash", **({"worker_id": pinned} if pinned else {})}
    if cmd == "/记住":
        if not rest:
            raise HTTPException(400, "/记住 后面写要记的事")
        events.message(None, "user", text, project_path=project_path)
        row = memory.add(memory.guess_kind(rest), rest, source="manual")
        events.message(None, "assistant", f"记住了：{row['content']}" if row else "这句太短，没记",
                       project_path=project_path, kind="memory", memory_id=row["id"] if row else None)
        return {"kind": "memory", "memory": row["id"] if row else None}
    if cmd == "/停下":
        live = [j for j in db.main_tasks(project_path=project_path) if j["status"] not in db.TERMINAL]
        events.message(None, "user", text, project_path=project_path)
        if not live:
            events.message(None, "assistant", "现在没有在做的事", project_path=project_path, kind="chat")
            return {"kind": "stop", "job": None}
        j = (front.pick_job(rest, live) if rest else None) or live[0]
        await cancel(j["id"])
        events.message(j["id"], "assistant", f"好，「{j['title']}」停下了", project_path=project_path)
        return {"kind": "stop", "job": j["id"]}
    if cmd == "/自动化":
        if not rest:
            raise HTTPException(400, "/自动化 后面写什么时候做什么，比如每个工作日 9 点整理邮件")
        events.message(None, "user", text, project_path=project_path)
        try:
            got = await automation.parse(rest)
            a = automation.save({"name": got.get("name") or "", "rule": got["rule"], "text": got["text"]})
        except ValueError as e:
            events.message(None, "assistant", f"没建成自动化：{e}", project_path=project_path, kind="chat")
            return {"kind": "schedule", "automation": None, "source": "slash"}
        events.message(None, "assistant", f"好，{a['when']}我{a['text']}", project_path=project_path,
                       kind="automation", automation_id=a["id"])
        return {"kind": "schedule", "automation": a["id"], "source": "slash"}
    return None


async def _with_attachments(text: str, files: list[dict]) -> str:
    """派活时把附件变成文字拼进目标：文件给路径和摘录，图片先读成文字。"""
    if not files:
        return text
    parts = [text]
    block = uploads.text_block(files, 3000)
    if block:
        parts.append(block)
    imgs = [u for u in files if u["kind"] == "image"]
    if imgs:
        desc = await uploads.describe(imgs, text)
        names = "、".join(f"{u['name']}（{uploads.rel(u)}）" for u in imgs)
        parts.append(f"附图 {names}：\n{desc}" if desc else f"附图 {names}：当前模型看不了图，只能按文件处理")
    return "\n\n".join(parts)


def _autorun_view(pp: str) -> dict:
    from . import autorun, resident
    cur = (resident.active(pp) or [None])[0]
    return autorun.public(pp, cur["id"] if cur else "")


@app.get("/api/state")
async def state(project_path: str = ""):
    """对话页或目录工作台一次拿齐：对应作用域的对话、最近的事（带子任务）、判断、待确认、产物。"""
    pp = str(Path(os.path.expanduser(project_path)).resolve()) if project_path.strip() else ""
    if pp:
        db.ex("UPDATE projects SET last_opened_at=? WHERE path=?", (db.now(), pp))
    jobs = db.main_tasks(project_path=pp)[:40]
    skip_ev = ("created", "planned", "dispatched", "summarized", "memorized", "queued", "constraint_added")
    skip_ph = ",".join("?" * len(skip_ev))
    # 子任务一条 SQL 取齐（以前每件事查一次，40 件事就是 40 次）
    kids_by: dict[str, list[dict]] = {}
    if jobs:
        jph = ",".join("?" * len(jobs))
        for k in db.q(f"SELECT * FROM tasks WHERE parent_id IN ({jph}) ORDER BY created_at, label",
                      tuple(j["id"] for j in jobs)):
            kids_by.setdefault(k["parent_id"], []).append(k)
    want_ev: list[tuple[dict, int]] = []
    for idx_j, j in enumerate(jobs):
        j["children"] = kids_by.get(j["id"], [])
        j["team"] = team.listing(j["id"], 3) if len(j["children"]) > 1 else []
        # 目录工作台详细模式下支持对话流内联查看在跑与近期已完成任务的多队员步骤树
        if j["status"] not in db.TERMINAL or (pp and idx_j < 15):
            lim = 10 if pp else 4
            want_ev += [(k, lim) for k in j["children"]]
    if want_ev:
        # 每个子任务最近几条事件：窗口函数一次取完
        lim = max(n for _, n in want_ev)
        kph = ",".join("?" * len(want_ev))
        rows = db.q(
            f"SELECT * FROM (SELECT *, ROW_NUMBER() OVER (PARTITION BY task_id ORDER BY id DESC) AS rn "
            f"FROM task_events WHERE task_id IN ({kph}) AND type NOT IN ({skip_ph})) WHERE rn<=? ORDER BY id",
            (*(k["id"] for k, _ in want_ev), *skip_ev, lim),
        )
        by_task: dict[str, list[dict]] = {}
        for r in rows:
            r.pop("rn", None)
            by_task.setdefault(r["task_id"], []).append(r)
        for k, n in want_ev:
            k["recent_events"] = by_task.get(k["id"], [])[-n:]
    ids = [j["id"] for j in jobs]
    ph = ",".join("?" * len(ids)) or "''"
    msgs = list(reversed(db.q(
        "SELECT * FROM messages WHERE COALESCE(project_path,'')=? ORDER BY id DESC LIMIT 400", (pp,)
    )))
    for m in msgs:
        ch = (m.get("meta") or {}).get("changes") if isinstance(m.get("meta"), dict) else None
        if ch and ch.get("checks"):
            ch["checks"] = codechange.tidy_checks(ch["checks"])
    # 主对话只放主对话里的事要确认的；项目、目标里的在各自工作台问，主对话只给一个「去看看」
    elsewhere: list[dict] = []
    if pp:
        approvals = db.q(f"SELECT * FROM approvals WHERE status='pending' AND main_id IN ({ph}) ORDER BY id", tuple(ids))
    else:
        rows = db.q("SELECT a.*, COALESCE(t.project_path,'') AS pp FROM approvals a LEFT JOIN tasks t ON t.id=a.main_id "
                    "WHERE a.status='pending' ORDER BY a.id")
        approvals = [{k: v for k, v in r.items() if k != "pp"} for r in rows if not r["pp"]]
        for r in rows:
            if not r["pp"]:
                continue
            hit = next((e for e in elsewhere if e["path"] == r["pp"]), None)
            if hit:
                hit["count"] += 1
                continue
            g = goals.for_project(r["pp"])
            elsewhere.append({"path": r["pp"], "count": 1, "goal": bool(g),
                              "title": (g or {}).get("title") or Path(r["pp"]).name})
    return {
        "elsewhere": elsewhere,
        "jobs": jobs,
        "messages": msgs,
        "decisions": db.q(f"SELECT * FROM decisions WHERE task_id IN ({ph}) ORDER BY id", tuple(ids)),
        "approvals": approvals,
        "artifacts": artifacts.listing(main_ids=ids, include_orphan=not pp),
        "workspace": str(settings.workspace()),
        "default_workspace": str(Path(os.path.expanduser(settings.YIP_DEFAULTS["workspace"])).resolve()),
        "recent_workspaces": [
            p for p in (settings.yip().get("recent_workspaces") or [])
            if p and p != str(settings.workspace())
        ][:5],
        "name": memory.assistant_name(),
        "avatar": _active_avatar_url(),
        "goals": goals.listing("active"),
        "connectors": sum(1 for c in t_mcp.load().values() if c.get("enabled", True)),
        "projects": await asyncio.to_thread(project.list_projects, 12),
        "heard_active": bool(__import__("server.heard", fromlist=["active_session"]).active_session()),
        "resident_ctx": (lambda: __import__("server.resident", fromlist=["context_status"]).context_status(pp))() if pp else None,
        "autorun": _autorun_view(pp) if pp else None,
    }


# ---------- SSE ----------
@app.get("/api/stream")
async def stream():
    qu = events.subscribe()

    async def gen():
        try:
            yield "retry: 2000\n\n"
            while True:
                try:
                    msg = await asyncio.wait_for(qu.get(), 15)
                    yield f"data: {msg}\n\n"
                except asyncio.TimeoutError:
                    yield ": ping\n\n"
        finally:
            events.unsubscribe(qu)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache"})


if WEB.is_dir():  # 冻结后两处都没有：页面由 Tauri 自己托管
    app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")

