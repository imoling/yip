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

from . import apps, artifacts, automation, db, events, goals, graph, llm, memory, project, remote_approval, runner, settings, starters, team, uploads, wechat, worker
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
        from .tools import browser
        with contextlib.suppress(Exception):
            await browser.B.close()


class TokenGuard:
    """设了 SA_API_TOKEN 时，/api/* 要带 `Authorization: Bearer <令牌>`；GET 也可用 `?token=`（EventSource 带不了请求头）。"""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        token = os.environ.get("SA_API_TOKEN", "")
        if token and scope["type"] in ("http", "websocket") and scope.get("path", "").startswith("/api/"):
            if scope["type"] == "http" and scope["method"] != "OPTIONS" and not _token_ok(scope, token):
                await JSONResponse({"detail": "令牌无效"}, 401)(scope, receive, send)
                return
            if scope["type"] == "websocket" and not _token_ok(scope, token, is_ws=True):
                await send({"type": "websocket.close", "code": 4401})
                return
        await self.app(scope, receive, send)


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
async def task_detail(tid: str):
    t = db.task(tid) or _404()
    main = actions.main_of(t)
    ids = [main["id"]] + [k["id"] for k in db.children(main["id"])]
    ph = ",".join("?" * len(ids))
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


@app.get("/api/state")
async def state(project_path: str = ""):
    """对话页或目录工作台一次拿齐：对应作用域的对话、最近的事（带子任务）、判断、待确认、产物。"""
    pp = str(Path(os.path.expanduser(project_path)).resolve()) if project_path.strip() else ""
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
        "artifacts": [a for a in artifacts.listing() if a["main_id"] in ids or (not pp and not a["main_id"])],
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
        "resident_ctx": (lambda: __import__("server.resident", fromlist=["context_status"]).context_status(pp))() if pp else None,
    }


# ---------- 目录工作台 ----------
@app.get("/api/projects")
async def list_projects():
    return await asyncio.to_thread(project.list_projects, 20)


@app.post("/api/projects/open")
async def open_project(body: dict):
    try:
        res = await asyncio.to_thread(project.open_project, str(body.get("path") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    pp = res["project"]["path"]
    if body.get("refresh"):  # 收到「项目已更新」后的刷新：只读状态，不再起后台的模型活，免得来回触发
        return res
    asyncio.create_task(project.refresh_suggestions_bg(pp))
    if not res["project"].get("context_inited"):
        asyncio.create_task(project.init_context_async(pp))
    return res


@app.post("/api/projects/init")
async def init_project_context(body: dict):
    """主动扫描目录并刷新 .yip/CONTEXT.md（对应 /init 指令与界面重抽按钮）。"""
    try:
        res = await project.init_context_async(
            str(body.get("path") or ""),
            extra_hint=str(body.get("hint") or ""),
            force=True,
        )
        opened = await asyncio.to_thread(project.open_project, res["path"])
        return {**res, "project": opened["project"]}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/projects/pick")
async def pick_native_folder():
    """在 macOS 上调起系统原生访达选文件夹面板（桌面端与浏览器模式通用）。"""
    if sys.platform != "darwin":
        return {"path": None}
    proc = await asyncio.create_subprocess_exec(
        "osascript", "-e", 'POSIX path of (choose folder with prompt "选择工作文件夹")',
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    out, _ = await proc.communicate()
    if proc.returncode != 0:
        return {"path": None}
    chosen = out.decode("utf-8", errors="replace").strip()
    return {"path": str(Path(chosen).resolve()) if chosen else None}


@app.get("/api/projects/profiles")
async def project_profiles():
    """预置工作台模板：名字、一句说明、推荐队员（只列在岗的）。"""
    return project.profiles_catalog()


@app.post("/api/projects/guess")
async def guess_project(body: dict):
    """新建项目：按「要做什么」猜名字和类型，还有默认放哪。"""
    text = str(body.get("text") or "")
    g = project.guess(text)
    if llm.configured() and text.strip() and not re.search(r"https?://|git@", text):
        kinds = "、".join(f"{k}={project.PROFILES[k]['label']}" for k in project.PROFILE_ORDER)
        try:
            got = await llm.chat_json([{"role": "user", "content": (
                f"主人要新建一个项目，他说：{text}\n给这个项目起个名字：不超过 16 个字的名词短语，像文件夹名，"
                f"不要「帮我」「做一个」这类字，英文单词不切断。再从这些类型里选一个：{kinds}。"
                '只返回 JSON：{"name": "...", "kind": "..."}')}], fast=True, timeout=8)
            if str(got.get("name") or "").strip():
                g["name"] = re.sub(r'[\\/:*?"<>|]', "", str(got["name"]).strip())[:24] or g["name"]
            if got.get("kind") in project.PROFILES:
                g["kind"] = got["kind"]
        except Exception:  # noqa: BLE001 — 模型慢或出错就用规则
            pass
    return {**g, "parent": str(settings.workspace() / "项目")}


@app.post("/api/projects/create")
async def create_project_api(body: dict):
    try:
        res = await asyncio.to_thread(project.create_project, str(body.get("text") or ""),
                                      name=str(body.get("name") or ""), kind=str(body.get("kind") or ""),
                                      parent=str(body.get("parent") or ""), git=str(body.get("git") or ""))
    except (ValueError, OSError, subprocess.TimeoutExpired) as e:
        raise HTTPException(400, str(e)) from e
    asyncio.create_task(project.refresh_suggestions_bg(res["project"]["path"]))
    return res


@app.post("/api/projects/configure")
async def configure_project_api(body: dict):
    try:
        proj = project.configure_project(
            str(body.get("path") or ""),
            str(body.get("kind") or "auto"),
            list(body.get("squad") or []),
            str(body.get("rule_note") or ""),
            str(body.get("trace_mode") or ""),
        )
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    asyncio.create_task(project.refresh_suggestions_bg(proj["path"]))
    return proj


@app.put("/api/projects/trace")
async def update_project_trace_mode(body: dict):
    try:
        return project.set_trace_mode(str(body.get("path") or ""), str(body.get("trace_mode") or "detailed"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/projects/capture")
async def capture_prototype_shot(body: dict):
    """「图文标书与原型」工作面：对本地 mock 页面或指定网址截取高清 PNG 存入 shots/ 素材篮。"""
    import time as _time
    from .tools import browser as t_browser
    try:
        root = project.resolve_project(str(body.get("path") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    raw_target = str(body.get("target") or "").strip()
    if not raw_target:
        raise HTTPException(400, "请先指定原型文件或系统网址")
    if re.match(r"^https?://", raw_target, re.I):
        url = raw_target
    else:
        f = project.safe_file(root, raw_target)
        if not f.is_file():
            raise HTTPException(404, "找不到该原型文件")
        url = f.as_uri()
    shots_dir = root / "shots"
    shots_dir.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", str(body.get("name") or "").strip()).strip("-")
    fname = f"{stem or 'shot-' + _time.strftime('%H%M%S')}.png"
    dest = shots_dir / fname
    try:
        p = await t_browser.B.page("proto_shot", notify_open=False)
        await p.set_viewport_size({"width": 1440, "height": 900})
        await p.goto(url, wait_until="domcontentloaded", timeout=20000)
        await asyncio.sleep(0.4)
        await p.screenshot(path=str(dest), full_page=False)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"截图失败：{type(e).__name__}") from e
    events.publish("fs_changed", {"path": str(root), "file": str(dest)})
    return {"rel": f"shots/{fname}", "name": fname}


@app.put("/api/projects/squad")
async def save_project_squad(body: dict):
    try:
        return project.update_squad(str(body.get("path") or ""), list(body.get("squad") or []))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.put("/api/projects/kind")
async def save_project_kind(body: dict):
    try:
        return project.set_project_kind(str(body.get("path") or ""), str(body.get("kind") or "auto"))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/projects/browse")
async def browse_project_dirs(path: str = ""):
    return project.browse_dirs(path)


@app.get("/api/projects/tree")
async def project_tree(path: str, sub: str = ""):
    """sub：只要这个子文件夹的一层（前端展开 partial 文件夹时用）"""
    try:
        root = project.resolve_project(path)
        tree = await asyncio.to_thread(project.scan_tree, root, sub=sub) if sub else await asyncio.to_thread(project.scan_tree, root)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if sub:
        return {"path": str(root), "sub": sub, "tree": tree}
    return {"path": str(root), "tree": tree, "files": project.flat_files(tree)}


@app.get("/api/projects/file")
async def project_read_file(path: str, rel: str):
    try:
        return project.read_text_file(path, rel)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e)) from e
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _change_base(path: str, task: str) -> tuple[Path, str]:
    from . import codechange
    root = project.resolve_project(path)
    base = ((db.task(task) or {}).get("code_base") or "") if task else ""
    if not base:  # 没指定哪件事：和最近一次提交比，就是全部没提交的改动
        base = (codechange._git(root, "rev-parse", "HEAD^{tree}") or "").strip()
    return root, base


@app.put("/api/projects/resident")
async def set_resident(body: dict):
    """输入框选择器：选一个队员驻场，或选回 Yip 派活（yip）。"""
    from . import resident
    try:
        pp = str(project.resolve_project(str(body.get("path") or "")))
        out = {}
        if "worker_id" in body:
            out["resident_worker"] = resident.set_choice(pp, str(body.get("worker_id") or ""))
        if "model" in body:  # 驻场时临时换模型，下一轮生效
            out["resident_model"] = resident.set_model(pp, str(body.get("model") or ""))
        return out
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/projects/compact")
async def project_compact(body: dict):
    """手动触发驻场上下文压缩接力，释放外部队员旧会话并保留摘要。"""
    from . import resident
    try:
        pp = str(project.resolve_project(str(body.get("path") or "")))
        wid = str(body.get("worker_id") or "")
        focus = str(body.get("focus") or "")
        res = await resident.compact(pp, wid=wid, focus=focus)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if res.get("ok"):
        events.message(
            None, "assistant",
            f"已压缩 {res['worker_name']} 的上下文（{res['turns']} 轮 → 新会话接力），下一句轻装接着做。",
            project_path=pp, kind="chat",
        )
    return res


@app.get("/api/projects/changes")
async def project_changes(path: str, task: str = ""):
    """这件事（task）或全部没提交的改动：改了哪些文件、各加减几行。"""
    from . import codechange
    try:
        root, base = await asyncio.to_thread(_change_base, path, task)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    files = await asyncio.to_thread(codechange.changes, root, base) if base else []
    return {"files": files, "repo": bool(base), "task": task}


@app.get("/api/projects/diff")
async def project_diff(path: str, rel: str, task: str = ""):
    from . import codechange
    try:
        root, base = await asyncio.to_thread(_change_base, path, task)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"rel": rel, "diff": await asyncio.to_thread(codechange.file_diff, root, base, rel) if base else ""}


@app.put("/api/projects/file")
async def project_write_file(body: dict):
    try:
        exp = body.get("expected_mtime")
        return project.write_text_file(
            str(body.get("path") or ""),
            str(body.get("rel") or ""),
            str(body.get("content") or ""),
            int(exp) if exp is not None else None,
        )
    except PermissionError:
        raise HTTPException(409, "文件刚刚被队友更新了，请先载入最新版本再保存") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/projects/preview")
async def project_office_preview(path: str, rel: str):
    """目录内 Word / Excel / PPT 转 HTML 预览。"""
    from fastapi.responses import HTMLResponse
    from . import docview
    try:
        root = project.resolve_project(path)
        f = project.safe_file(root, rel)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not f.is_file():
        _404("文件")
    try:
        out = await asyncio.to_thread(docview.render, f)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"打不开：{type(e).__name__}") from e
    if out is None:
        raise HTTPException(415, "这类文件用系统里的应用打开")
    return HTMLResponse(out, headers={"Cache-Control": "no-store"})


@app.get("/api/projects/raw")
async def project_raw_file(path: str, rel: str, request: Request):
    """流式读取目录内图片、PDF、HTML、音视频，原生支持 HTTP Range 分段拖动。"""
    import mimetypes
    try:
        root = project.resolve_project(path)
        f = project.safe_file(root, rel)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not f.is_file():
        _404("文件")
    mime, _ = mimetypes.guess_type(str(f))
    mime = mime or "application/octet-stream"
    rng = request.headers.get("range")
    file_size = f.stat().st_size
    if not rng or not rng.startswith("bytes="):
        return FileResponse(f, media_type=mime, headers={"Accept-Ranges": "bytes", "Cache-Control": "no-store"})
    spec = rng[6:].split(",")[0].strip()
    s_part, _, e_part = spec.partition("-")
    try:
        start = int(s_part) if s_part else max(0, file_size - int(e_part))
        end = int(e_part) if (e_part and s_part) else file_size - 1
    except ValueError:
        raise HTTPException(416, "范围无效") from None
    if start >= file_size or end < start:
        raise HTTPException(416, "范围无效")
    end = min(end, file_size - 1)
    length = end - start + 1

    def iter_chunk():
        with open(f, "rb") as fp:
            fp.seek(start)
            left = length
            while left > 0:
                buf = fp.read(min(65536, left))
                if not buf:
                    break
                left -= len(buf)
                yield buf

    return StreamingResponse(
        iter_chunk(),
        status_code=206,
        media_type=mime,
        headers={
            "Content-Range": f"bytes {start}-{end}/{file_size}",
            "Accept-Ranges": "bytes",
            "Content-Length": str(length),
            "Cache-Control": "no-store",
        },
    )


@app.post("/api/projects/reveal")
async def project_reveal(body: dict):
    try:
        root = project.resolve_project(str(body.get("path") or ""))
        rel = str(body.get("rel") or "").strip()
        target = project.safe_file(root, rel) if rel else root
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not target.exists():
        _404("文件")
    if sys.platform == "darwin":
        if body.get("open"):
            subprocess.Popen(["open", str(target)])
        elif target.is_file():
            subprocess.Popen(["open", "-R", str(target)])
        else:
            subprocess.Popen(["open", str(target)])
    return {"ok": True, "path": str(target)}


@app.post("/api/projects/import")
async def project_import_files(
    path: str = Form(...),
    target_dir: str = Form(""),
    rels: list[str] = Form(default=[]),
    files: list[UploadFile] = File(...),
):
    """拖入或粘贴上传文件/文件夹进项目目录，重名自动编号。"""
    added: list[dict] = []
    try:
        root = project.resolve_project(path)
        for idx, up in enumerate(files):
            rel_name = (rels[idx] if idx < len(rels) and rels[idx] else None) or up.filename or "未命名文件"
            _, dest = project.prepare_upload_dest(str(root), rel_name, target_dir=target_dir)
            size = 0
            with dest.open("wb") as out:
                while True:
                    chunk = await up.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    size += len(chunk)
            await up.close()
            added.append({"rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": False, "size": size})
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"写入文件失败：{e}") from e
    if added:
        events.publish("fs_changed", {"path": str(root)})
    return {"items": added}


@app.post("/api/projects/paste")
async def project_paste_files(body: dict):
    """把本机剪贴板（或显式传入 sources）里的文件/文件夹复制到项目目录。"""
    raw_path = str(body.get("path") or "")
    target_dir = str(body.get("target_dir") or "")
    sources = body.get("sources")
    if sources is None:
        sources = await asyncio.to_thread(project.clipboard_file_paths)
    if not isinstance(sources, list) or not sources:
        return {"items": [], "empty": True}
    try:
        root = project.resolve_project(raw_path)
        added = await asyncio.to_thread(project.copy_paths_into, str(root), [str(x) for x in sources], target_dir=target_dir)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"复制文件失败：{e}") from e
    if added:
        events.publish("fs_changed", {"path": str(root)})
    return {"items": added, "empty": len(added) == 0}


@app.post("/api/projects/mkdir")
async def project_mkdir(body: dict):
    try:
        root = project.resolve_project(str(body.get("path") or ""))
        res = project.create_folder(str(root), str(body.get("name") or ""), parent=str(body.get("parent") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"新建文件夹失败：{e}") from e
    events.publish("fs_changed", {"path": str(root)})
    return res


@app.post("/api/projects/rename")
async def project_rename(body: dict):
    try:
        root = project.resolve_project(str(body.get("path") or ""))
        res = project.rename_entry(str(root), str(body.get("rel") or ""), str(body.get("name") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"重命名失败：{e}") from e
    events.publish("fs_changed", {"path": str(root)})
    return res


@app.post("/api/projects/delete")
async def project_delete(body: dict):
    try:
        root = project.resolve_project(str(body.get("path") or ""))
        res = project.trash_entry(str(root), str(body.get("rel") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except OSError as e:
        raise HTTPException(500, f"移到废纸篓失败：{e}") from e
    events.publish("fs_changed", {"path": str(root)})
    return res


@app.get("/api/projects/annotations")
async def project_list_annotations(path: str, rel: str = ""):
    from . import annotations
    try:
        return {"items": annotations.list_items(path, rel)}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/projects/annotations")
async def project_add_annotation(body: dict):
    from . import annotations
    try:
        item = annotations.add_item(
            str(body.get("path") or ""),
            str(body.get("rel") or ""),
            quote=str(body.get("quote") or ""),
            comment=str(body.get("comment") or ""),
            anchor=str(body.get("anchor") or ""),
            before=str(body.get("before") or ""),
            after=str(body.get("after") or ""),
        )
        return {"item": item}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.patch("/api/projects/annotations/{aid}")
async def project_update_annotation(aid: str, body: dict):
    from . import annotations
    try:
        item = annotations.update_item(
            str(body.get("path") or ""),
            str(body.get("rel") or ""),
            aid,
            comment=body.get("comment") if "comment" in body else None,
            status=body.get("status") if "status" in body else None,
        )
        return {"item": item}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.delete("/api/projects/annotations/{aid}")
async def project_delete_annotation(aid: str, path: str, rel: str):
    from . import annotations
    try:
        ok = annotations.delete_item(path, rel, aid)
        return {"ok": ok}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/projects/annotations/handoff")
async def project_handoff_annotations(body: dict):
    """把当前文件所有待处理批注打包成结构化修改指令，并标为 sent（已交办）。"""
    from . import annotations
    raw_path = str(body.get("path") or "")
    rel = str(body.get("rel") or "")
    ids = body.get("ids") if isinstance(body.get("ids"), list) else None
    try:
        changed = annotations.mark_sent(raw_path, rel, ids)
        if not changed:
            raise ValueError("没有待处理的批注")
        prompt = annotations.build_handoff_prompt(rel, changed)
        return {"count": len(changed), "prompt": prompt, "items": changed}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/projects/annotations/clear")
async def project_clear_annotations(body: dict):
    from . import annotations
    try:
        n = annotations.clear_items(
            str(body.get("path") or ""),
            str(body.get("rel") or ""),
            mode=str(body.get("mode") or "resolved"),
        )
        return {"count": n}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


def _office_target(body_or_path, rel: str | None = None, *, pdf: bool = False) -> tuple[Path, Path]:
    """pdf=True 的接口（看原件、看大纲）也收 PDF；改字、批注写回这些只认 Office"""
    raw = body_or_path if rel is not None else str(body_or_path.get("path") or "")
    r = rel if rel is not None else str(body_or_path.get("rel") or "")
    try:
        root = project.resolve_project(raw)
        f = project.safe_file(root, r)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not f.is_file():
        _404("文件")
    from . import officetext
    if f.suffix.lower() not in officetext.OFFICE_EXT and not (pdf and f.suffix.lower() == ".pdf"):
        raise HTTPException(400, "只支持 Word / PPT / Excel" + (" / PDF" if pdf else ""))
    return root, f


@app.get("/api/projects/office/raw")
async def project_office_raw(path: str, rel: str):
    """原件字节，给前端的 docx-preview / pptx-renderer 渲染；带 mtime 让前端判断要不要重渲"""
    from fastapi.responses import Response
    _root, f = _office_target(path, rel, pdf=True)
    data = await asyncio.to_thread(f.read_bytes)
    return Response(data, media_type="application/octet-stream",
                    headers={"Cache-Control": "no-store", "X-Mtime": str(int(f.stat().st_mtime * 1000))})


@app.post("/api/projects/office/edit")
async def project_office_edit(body: dict):
    """人在预览里双击改字：按原文定位，只换这几个字，样式不动；文件被别人改过就不写"""
    from . import officetext
    root, f = _office_target(body)
    expected = body.get("expected_mtime")
    cur = int(f.stat().st_mtime * 1000)
    if expected is not None and abs(cur - int(expected)) > 50:
        return {"conflict": True, "mtime": cur, "results": [], "changed": 0}
    edits = [e for e in (body.get("edits") or []) if isinstance(e, dict)]
    if not edits:
        raise HTTPException(400, "没有要改的内容")
    busy = project.mark_write_start(f, "owner", None)
    if busy:
        raise HTTPException(409, busy.split("，")[0] + "，等他写完再改")
    try:
        res = await asyncio.to_thread(officetext.edit_file, f, edits)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(500, f"保存失败：{type(e).__name__}") from e
    finally:
        project.mark_write_end(f, "owner")
    events.publish("fs_changed", {"path": str(root), "file": str(f)})
    return {**res, "conflict": False, "mtime": int(f.stat().st_mtime * 1000)}


@app.get("/api/projects/office/comments")
async def project_office_comments(path: str, rel: str):
    """Word 里用 Word / WPS 写的原生批注"""
    from . import officetext
    _root, f = _office_target(path, rel)
    if f.suffix.lower() != ".docx":
        return {"items": []}
    try:
        return {"items": await asyncio.to_thread(officetext.word_comments, f)}
    except Exception:  # noqa: BLE001  读不出来不挡预览
        return {"items": []}


@app.get("/api/projects/office/grid")
async def project_office_grid(path: str, rel: str):
    """Excel 表格视图：显示计算后的值，没缓存的公式标出来"""
    from . import officetext
    _root, f = _office_target(path, rel)
    if f.suffix.lower() not in (".xlsx", ".xlsm"):
        raise HTTPException(400, "只有 Excel 有表格视图")
    try:
        return {"sheets": await asyncio.to_thread(officetext.xlsx_grid, f), "mtime": int(f.stat().st_mtime * 1000)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"打不开：{type(e).__name__}") from e


@app.post("/api/projects/office/comments/import")
async def project_office_import_comments(body: dict):
    """把 Word / WPS 里别人写的批注收进批注栏，一起交给队员改"""
    from . import annotations, officetext
    root, f = _office_target(body)
    if f.suffix.lower() != ".docx":
        return {"count": 0}
    try:
        items = await asyncio.to_thread(officetext.word_comments, f)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"读不出批注：{type(e).__name__}") from e
    return {"count": annotations.import_word(str(root), str(body.get("rel") or ""), items)}


@app.post("/api/projects/office/comments/export")
async def project_office_export_comments(body: dict):
    """把 Yip 里的批注写成 Word 原生批注，发给别人用 Word / WPS 打开能看到"""
    from . import annotations, officetext, soul
    root, f = _office_target(body)
    if f.suffix.lower() != ".docx":
        raise HTTPException(400, "只有 Word 能写原生批注")
    items = [x for x in annotations.list_items(str(root), str(body.get("rel") or "")) if x.get("status") != "resolved"]
    ids = body.get("ids")
    if isinstance(ids, list) and ids:
        items = [x for x in items if x.get("id") in ids]
    items = [x for x in items if not x.get("word_id")]
    if not items:
        raise HTTPException(400, "没有要写进 Word 的批注")
    author = str(soul.card().get("call_me") or "").strip() or "Yip"
    busy = project.mark_write_start(f, "owner", None)
    if busy:
        raise HTTPException(409, busy.split("，")[0] + "，等他写完再导出")
    try:
        res = await asyncio.to_thread(officetext.add_word_comments, f, [
            {"quote": x.get("quote") or "", "comment": x.get("comment") or "", "where": x.get("anchor") or "",
             "before": x.get("before") or "", "after": x.get("after") or ""} for x in items], author)
    finally:
        project.mark_write_end(f, "owner")
    for x, r in zip(items, res):
        if r.get("ok"):
            annotations.set_word_id(str(root), str(body.get("rel") or ""), x["id"], r["word_id"])
    events.publish("fs_changed", {"path": str(root), "file": str(f)})
    ok = sum(1 for r in res if r.get("ok"))
    return {"count": ok, "failed": [{"comment": x.get("comment", "")[:40], "error": r.get("error")}
                                    for x, r in zip(items, res) if not r.get("ok")]}


@app.get("/api/projects/office/outline")
async def project_office_outline(path: str, rel: str):
    """每段文字和位置：前端拿它把划选的字对回原文，给批注配位置"""
    from . import officetext
    _root, f = _office_target(path, rel, pdf=True)
    fn = officetext.pdf_outline if f.suffix.lower() == ".pdf" else officetext.outline
    try:
        return {"items": await asyncio.to_thread(fn, f, 5000),
                "mtime": int(f.stat().st_mtime * 1000)}
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"打不开：{type(e).__name__}") from e


@app.websocket("/api/projects/terminal")
async def project_terminal_ws(ws: WebSocket, path: str = "", sub: str = "", cols: int = 100, rows: int = 24):
    """目录工作台集成终端：基于本机 PTY 驱动真实登录 shell，cwd 锁在当前项目目录或指定子目录。"""
    import codecs
    import fcntl
    import pty
    import signal
    import struct
    import termios
    from .tools import shell as t_shell

    try:
        root = project.resolve_project(path)
        cwd = project.safe_dir(root, sub) if sub else root
    except ValueError as e:
        await ws.close(code=4400, reason=str(e))
        return

    await ws.accept()
    master_fd, slave_fd = pty.openpty()
    init_cols = max(20, min(int(cols or 100), 300))
    init_rows = max(5, min(int(rows or 24), 120))
    with contextlib.suppress(OSError):
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", init_rows, init_cols, 0, 0))

    shell_bin = os.environ.get("SHELL") or "/bin/zsh"
    lang = os.environ.get("LANG") or "en_US.UTF-8"
    env = {
        **os.environ,
        "PATH": t_shell.login_path(),
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "LANG": lang,
        "LC_CTYPE": os.environ.get("LC_CTYPE") or lang,
    }

    def _preexec():
        os.setsid()
        fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(
        [shell_bin, "-l"],
        cwd=str(cwd),
        env=env,
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        preexec_fn=_preexec,
        close_fds=True,
    )
    os.close(slave_fd)
    os.set_blocking(master_fd, False)

    loop = asyncio.get_running_loop()
    out_q: asyncio.Queue[str | None] = asyncio.Queue()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def _on_read():
        try:
            data = os.read(master_fd, 4096)
            if not data:
                tail = decoder.decode(b"", final=True)
                if tail:
                    out_q.put_nowait(tail)
                out_q.put_nowait(None)
            else:
                text = decoder.decode(data, final=False)
                if text:
                    out_q.put_nowait(text)
        except OSError:
            out_q.put_nowait(None)

    loop.add_reader(master_fd, _on_read)

    async def sender():
        while True:
            chunk = await out_q.get()
            if chunk is None:
                break
            await ws.send_json({"type": "output", "data": chunk})

    async def receiver():
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "input":
                raw = str(msg.get("data") or "").encode("utf-8")
                if raw:
                    os.write(master_fd, raw)
            elif kind == "resize":
                cols = max(20, min(int(msg.get("cols") or 100), 300))
                rows = max(5, min(int(msg.get("rows") or 24), 120))
                with contextlib.suppress(OSError):
                    fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    send_t = asyncio.create_task(sender())
    recv_t = asyncio.create_task(receiver())
    try:
        _, pending = await asyncio.wait({send_t, recv_t}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
    except WebSocketDisconnect:
        pass
    finally:
        loop.remove_reader(master_fd)
        with contextlib.suppress(OSError):
            os.close(master_fd)
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(os.getpgid(proc.pid), signal.SIGHUP)
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=1.5)
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.kill()


@app.get("/api/starters")
async def list_starters():
    return starters.listing()


# ---------- 长期跟进（Goals） ----------
@app.get("/api/goals")
async def list_goals(status: str = ""):
    return goals.listing(status)


@app.post("/api/goals")
async def new_goal(body: dict):
    try:
        return goals.save(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.put("/api/goals/{gid}")
async def edit_goal(gid: str, body: dict):
    try:
        if set(body) == {"status"}:
            return goals.set_status(gid, str(body["status"]))
        return goals.save(body, gid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.delete("/api/goals/{gid}")
async def delete_goal(gid: str):
    pp = goals.dir_of(gid)
    if pp and goals.owned_dir(pp):  # 目录要清掉：先停下里面还在跑的事
        for j in db.q("SELECT id, status FROM tasks WHERE parent_id IS NULL AND project_path=?", (pp,)):
            if j["status"] not in db.TERMINAL:
                with contextlib.suppress(Exception):
                    await runner.get().cancel_main(j["id"])
        project._WATCHED.pop(pp, None)
    return {"ok": True, **goals.remove(gid)}


@app.post("/api/goals/{gid}/review")
async def review_goal(gid: str):
    try:
        job = await goals.review(gid, goal_start, manual=True)
        return {"job": job.get("id") or ""}
    except ValueError as e:
        raise HTTPException(404, str(e)) from e


@app.post("/api/goals/start")
async def start_goal(body: dict):
    """看板上新建：一句话 + 放在哪（已有目录的路径，或 new 新建）；在那个目录的对话里接着问。"""
    text = str(body.get("text") or "").strip()
    if not text:
        raise HTTPException(400, "写一句想达成什么")
    where = str(body.get("dir") or "new")
    try:
        if where == "new":
            name = goals._safe(str(body.get("name") or "") or re.sub(r"^(我想|我要|帮我|想要|希望)", "", text).strip("。！ ")[:12])
            root = settings.workspace() / "目标" / name
            root.mkdir(parents=True, exist_ok=True)
            pp = str(root.resolve())
        else:
            pp = str(project.resolve_project(where))
        if goals.for_project(pp):
            raise ValueError("这个项目已经挂着一个目标了")
        goals.ready(pp)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    events.message(None, "user", text, project_path=pp)
    fa = body.get("from_auto")
    g = await goals.start_draft(text, scope=pp, dir_path=pp, from_auto=int(fa) if fa else None,
                                name=str(body.get("name") or ""), kind=str(body.get("kind") or ""))
    return {"goal": g, "path": pp}


@app.post("/api/goals/guess")
async def guess_goal(body: dict):
    """新建目标弹窗：猜名字、类型，和默认新建的项目位置。"""
    g = goals.guess(str(body.get("text") or ""))
    return {**g, "parent": str(settings.workspace() / "目标")}


@app.post("/api/goals/{gid}/confirm")
async def confirm_goal(gid: str):
    try:
        return await goals.confirm(gid, goal_start)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/goals/{gid}/resume")
async def resume_goal(gid: str):
    try:
        g = await goals.resume(gid)
        return {"goal": g, "scope": g["draft"].get("scope") or ""}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.put("/api/goals/{gid}/check")
async def check_goal(gid: str, body: dict):
    try:
        return goals.set_check(gid, int(body.get("stage", -1)), int(body.get("check", -1)), bool(body.get("done")))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/goals/{gid}/apply")
async def apply_goal(gid: str, body: dict):
    try:
        return goals.apply_card(gid, int(body.get("checkin") or 0), str(body.get("mode") or "skip"))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@app.get("/api/goals/{gid}/checkins")
async def goal_checkins(gid: str):
    return goals.checkins(gid, 60)


# ---------- 定时自动化 ----------
@app.get("/api/automations")
async def list_automations():
    return automation.listing()


@app.post("/api/automations/parse")
async def parse_automation(body: dict):
    try:
        return await automation.parse(str(body.get("text", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/automations")
async def new_automation(body: dict):
    try:
        return automation.save(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.put("/api/automations/{aid}")
async def edit_automation(aid: int, body: dict):
    automation.get(aid) or _404("自动化")
    try:
        if set(body) == {"enabled"}:
            return automation.toggle(aid, bool(body["enabled"]))
        return automation.save(body, aid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.delete("/api/automations/{aid}")
async def delete_automation(aid: int):
    automation.remove(aid)
    return {"ok": True}


@app.post("/api/automations/{aid}/run")
async def run_automation(aid: int):
    automation.get(aid) or _404("自动化")
    job = await automation.fire(aid, lambda text, shown: create_main(text, shown=shown, kind="auto"))
    return {"job": job["id"]}


# ---------- 附件 ----------
@app.post("/api/uploads")
async def upload(file: UploadFile):
    data = await file.read()
    if len(data) > 50 * 1024 * 1024:
        raise HTTPException(413, "单个附件不超过 50 MB")
    return uploads.save(file.filename or "附件", data, file.content_type or "")


@app.get("/api/uploads/{uid}/raw")
async def upload_raw(uid: int):
    u = uploads.get(uid) or _404("附件")
    return FileResponse(u["path"], media_type=u["mime"] or None)


@app.post("/api/workspace/reveal")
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
    from .tools.risk import ALWAYS_ASK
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
        from .tools.risk import COMPUTER, COMPUTER_GRANT
        group = COMPUTER if row["tool"] in COMPUTER else {row["tool"]}  # 电脑操作一组：点、打字、按键、打开应用一起放行
        key = COMPUTER_GRANT if row["tool"] in COMPUTER else row["tool"]
        if key not in grants:
            db.update("tasks", row["main_id"], grants=grants + [key])
        ph = ",".join("?" * len(group))
        for other in db.q(f"SELECT id FROM approvals WHERE main_id=? AND tool IN ({ph}) AND status='pending'",
                          (row["main_id"], *group)):
            db.update("approvals", other["id"], status="allowed", decided_at=db.now())
    events.event(row["task_id"], "approved" if choice != "deny" else "denied",
                 f"{'允许' if choice != 'deny' else '拒绝'}：{row['summary']}")
    events.publish("approval", {"id": aid, "status": choice})
    from . import worker_acp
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


@app.post("/api/approvals/{aid}")
async def decide_approval(aid: int, body: dict):
    return await resolve_approval(aid, body.get("decision"), body.get("answer"))


# ---------- 产物 ----------
@app.get("/api/artifacts")
async def list_artifacts(job: str | None = None):
    return artifacts.listing(job)


def _artifact(aid: int) -> dict:
    a = db.q1("SELECT * FROM artifacts WHERE id=?", (aid,)) or _404("文件")
    if not Path(a["path"]).exists():
        _404("文件")
    return a


TEXT_SUFFIX = {".js", ".mjs", ".ts", ".tsx", ".jsx", ".css", ".py", ".sh", ".yaml", ".yml", ".toml", ".xml", ".svg",
               ".log", ".ini", ".sql", ".go", ".rs", ".java", ".c", ".h", ".cpp", ".swift", ".kt", ".rb", ".php", ".vue"}


@app.get("/api/artifacts/{aid}/content")
async def artifact_content(aid: int):
    a = _artifact(aid)
    suf = Path(a["path"]).suffix.lower()
    if (a["kind"] not in ("doc", "sheet") and suf not in TEXT_SUFFIX) or suf in (".docx", ".pdf", ".xlsx", ".xls"):
        raise HTTPException(415, "这类文件用系统里的应用打开")
    return FileResponse(a["path"], media_type="text/plain; charset=utf-8")


@app.get("/api/artifacts/{aid}/preview")
async def artifact_preview(aid: int):
    """Word / Excel 转成 HTML，右栏里直接看。"""
    from fastapi.responses import HTMLResponse
    from . import docview
    a = _artifact(aid)
    try:
        out = await asyncio.to_thread(docview.render, Path(a["path"]))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, f"打不开：{type(e).__name__}") from e
    if out is None:
        raise HTTPException(415, "这类文件用系统里的应用打开")
    return HTMLResponse(out, headers={"Cache-Control": "no-store"})


@app.get("/view/{tok}/{aid}/{rel:path}")
async def view_artifact(tok: str, aid: int, rel: str):
    """右栏里直接跑网页产物：令牌放在路径里，网页里相对路径引用的 js / css / 图片也带得上。
    只给这个产物所在文件夹里的文件。"""
    token = os.environ.get("SA_API_TOKEN", "")
    if token and not secrets.compare_digest(tok.encode(), token.encode()):
        raise HTTPException(401, "令牌不对")
    a = _artifact(aid)
    base = Path(a["path"]).parent.resolve()
    f = (base / (rel or Path(a["path"]).name)).resolve()
    if not f.is_relative_to(base) or not f.is_file():
        raise HTTPException(404, "文件不见了")
    return FileResponse(f, headers={"Cache-Control": "no-store"})


@app.post("/api/artifacts/{aid}/reveal")
async def reveal_artifact(aid: int, body: dict | None = None):
    a = _artifact(aid)
    if sys.platform == "darwin":
        args = ["open", a["path"]] if (body or {}).get("open") else ["open", "-R", a["path"]]
        subprocess.Popen(args)
    return {"ok": True, "path": a["path"]}


# ---------- 技能 ----------
@app.get("/api/skills")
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


@app.post("/api/skills")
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


@app.post("/api/skills/install")
async def install_skill(body: dict):
    """从本机文件夹、zip 路径或 GitHub 链接装技能。"""
    try:
        names = await t_skills.install(str(body.get("source", "")), bool(body.get("replace")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"安装失败：{type(e).__name__}") from e
    return {"ok": True, "skills": names}


@app.post("/api/skills/import")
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


@app.post("/api/skills/{sid}/copy")
async def copy_skill(sid: str):
    try:
        s = t_skills.copy_builtin(sid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"id": s.id, "name": s.name}


@app.get("/api/skills/doc")
async def skill_doc(source: str, id: str):  # noqa: A002
    doc = t_skills.read(source, id)
    if doc is None:
        _404("技能")
    return {"doc": doc, "editable": source == "global"}


@app.put("/api/skills/{sid}")
async def save_skill(sid: str, body: dict):
    try:
        s = t_skills.write(sid, str(body.get("doc", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"id": s.id, "name": s.name}


@app.post("/api/skills/draft")
async def draft_skill(body: dict):
    if not llm.configured():
        raise HTTPException(400, "先配置模型服务")
    try:
        return await author.draft_skill(str(body.get("text", "")))
    except Exception as e:
        raise HTTPException(502, f"起草失败：{type(e).__name__}") from e


@app.delete("/api/skills/{sid}")
async def delete_skill(sid: str):
    if not t_skills.remove(sid):
        raise HTTPException(400, "内置技能删不掉，可以在队员那里不勾")
    return {"ok": True}


@app.get("/api/skills/host")
async def list_host_skills():
    return t_skills.discover_host_skills()


@app.post("/api/skills/host/link")
async def link_host_skill(body: dict):
    try:
        s = t_skills.link_host_skill(str(body.get("dir") or ""), replace=bool(body.get("replace")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    for wid in body.get("give") or []:
        _give(str(wid), s.id, True)
    return {"id": s.id, "name": s.name}


# ---------- 连接器 ----------
@app.post("/api/chat/clear")
async def chat_clear():
    """清屏：界面从空白开始，记录不删；这一段压成前情，Yip 照样记得。"""
    from . import chatlog
    return await chatlog.clear()


@app.get("/api/history")
async def history(q: str = "", kind: str = "", date: str = "", before: int = 0):
    from . import chatlog
    try:
        return chatlog.search(q.strip(), kind, date, before)
    except ValueError as e:
        raise HTTPException(400, "日期要写成 2026-11-24") from e


@app.get("/api/history/dates")
async def history_dates(month: str):
    from . import chatlog
    try:
        return chatlog.dates(month)
    except ValueError as e:
        raise HTTPException(400, "月份要写成 2026-11") from e


@app.get("/api/browser")
async def browser_state():
    """右栏「浏览器」：队员现在在哪一页。"""
    from .tools import browser
    return browser.B.state()


@app.get("/api/browser/shot")
async def browser_shot():
    from fastapi.responses import Response
    from .tools import browser
    img = await browser.B.shot()
    if not img:
        raise HTTPException(404, "浏览器没开")
    return Response(img, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@app.post("/api/browser/show")
async def browser_show(body: dict | None = None):
    """主人要自己动手（show=true）：弹出可见窗口；交还给 Yip（show=false）：收回后台。"""
    from .tools import browser
    await browser.B.ensure(headed=bool((body or {}).get("show", True)))
    if browser.B.active:
        await browser.B.page(browser.B.active, notify_open=False)
    return browser.B.state()


@app.post("/api/browser/open")
async def browser_open_url(body: dict):
    """主人在界面上输入或点一个网址，在内置浏览器里打开。"""
    from .tools import ToolError, browser
    url = str(body.get("url", "")).strip()
    if not url:
        raise HTTPException(400, "缺少网址")
    try:
        return await browser.B.navigate(url, key=body.get("key"))
    except ToolError as e:
        raise HTTPException(502, str(e)) from e


@app.post("/api/browser/open_external")
async def browser_open_external(body: dict):
    """用本机系统默认浏览器打开当前网址（遇到风控或想用自己的日常浏览器时点一下转出去）。"""
    import webbrowser
    url = str(body.get("url", "")).strip()
    if not re.match(r"^https?://", url, re.I):
        raise HTTPException(400, "只支持 http / https 网址")
    if sys.platform == "darwin":
        subprocess.Popen(["open", url])
    else:
        webbrowser.open(url)
    return {"ok": True, "url": url}


@app.websocket("/api/browser/ws")
async def browser_ws(ws: WebSocket):
    """实时浏览器画面流 + 鼠标键盘双向操控。"""
    from .tools import ToolError, browser
    await ws.accept()
    q = await browser.B.subscribe()

    async def sender():
        await ws.send_json({"type": "state", "data": browser.B.state()})
        await browser.B.push_frame(q)
        while True:
            msg = await q.get()
            await ws.send_json(msg)

    async def receiver():
        while True:
            msg = await ws.receive_json()
            t = msg.get("type")
            try:
                if t == "navigate":
                    await browser.B.navigate(str(msg.get("url", "")), key=msg.get("key"))
                elif t in ("back", "forward", "reload"):
                    await browser.B.nav_action(t)
                elif t == "new_tab":
                    await browser.B.new_tab(str(msg.get("url", "")))
                elif t == "switch_tab":
                    await browser.B.switch_tab(str(msg.get("key", "")))
                elif t == "close_tab":
                    await browser.B.close_tab(str(msg.get("key", "")))
                elif t == "resize":
                    await browser.B.resize(int(msg.get("w", 1280)), int(msg.get("h", 800)))
                elif t == "mouse":
                    await browser.B.mouse(
                        str(msg.get("kind", "click")), float(msg.get("x", 0)), float(msg.get("y", 0)),
                        button=str(msg.get("button", "left")),
                        delta_x=float(msg.get("dx", 0)), delta_y=float(msg.get("dy", 0)),
                    )
                elif t == "key":
                    await browser.B.keyboard("press", key=str(msg.get("key", "")))
                elif t == "text":
                    await browser.B.keyboard("text", text=str(msg.get("text", "")))
                elif t == "stop":
                    browser.B.stop_ai()
            except ToolError as e:
                await ws.send_json({"type": "error", "message": str(e)})
            except Exception as e:  # noqa: BLE001
                await ws.send_json({"type": "error", "message": f"操作失败：{type(e).__name__}"})

    send_task = asyncio.create_task(sender())
    recv_task = asyncio.create_task(receiver())
    try:
        _, pending = await asyncio.wait({send_task, recv_task}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
    except WebSocketDisconnect:
        pass
    finally:
        send_task.cancel()
        recv_task.cancel()
        await browser.B.unsubscribe(q)


@app.get("/api/mcp")
async def list_mcp():
    return t_mcp.status()


@app.get("/api/mcp/presets")
async def mcp_presets_list():
    installed = {c.get("preset") for c in t_mcp.load().values()}
    return [p | {"added": p["id"] in installed} for p in mcp_presets.public()]


@app.post("/api/mcp/presets/{pid}")
async def mcp_from_preset(pid: str, body: dict):
    if pid not in mcp_presets.BY_ID:
        _404("预置")
    try:
        cfg = mcp_presets.build(pid, body.get("values") or {})
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    name = str(body.get("name") or mcp_presets.BY_ID[pid]["name"]).strip()
    servers = t_mcp.load()
    servers[name] = cfg
    t_mcp.save(servers)
    await t_mcp.disconnect(name)
    return {"ok": True, "name": name, "test": await t_mcp.test(name, cfg) if body.get("test") else None}


@app.get("/api/mcp/{name}/tools")
async def mcp_tools(name: str):
    cfg = t_mcp.load().get(name) or _404("连接器")
    return await t_mcp.test(name, cfg)


@app.put("/api/mcp/{name}")
async def save_mcp(name: str, body: dict):
    cfg = body.get("config") if isinstance(body.get("config"), dict) else body
    if not (cfg.get("command") or cfg.get("url")):
        raise HTTPException(400, "要填启动命令或服务地址")
    servers = t_mcp.load()
    servers[name] = cfg
    t_mcp.save(servers)
    await t_mcp.disconnect(name)
    return {"ok": True}


@app.post("/api/mcp/import")
async def import_mcp(body: dict):
    """粘贴 Claude Desktop / Cursor 的 {"mcpServers": {...}} 或直接 {...}。"""
    raw = body.get("json", "")
    try:
        data = json.loads(raw) if isinstance(raw, str) else raw
    except json.JSONDecodeError:
        raise HTTPException(400, "不是合法的 JSON") from None
    servers = data.get("mcpServers", data) if isinstance(data, dict) else {}
    good = {k: v for k, v in servers.items() if isinstance(v, dict) and (v.get("command") or v.get("url"))}
    if not good:
        raise HTTPException(400, "没找到能用的连接器配置")
    cur = t_mcp.load()
    cur.update(good)
    t_mcp.save(cur)
    return {"ok": True, "added": list(good)}


@app.delete("/api/mcp/{name}")
async def delete_mcp(name: str):
    cur = t_mcp.load()
    cur.pop(name, None)
    t_mcp.save(cur)
    await t_mcp.disconnect(name)
    return {"ok": True}


@app.post("/api/mcp/test")
async def test_mcp(body: dict):
    name = str(body.get("name") or "test")
    cfg = body.get("config") or t_mcp.load().get(name)
    if not cfg:
        raise HTTPException(404, "没有这个连接器")
    return await t_mcp.test(name, cfg)


@app.post("/api/decisions/{did}/override")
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


@app.post("/api/decisions/{did}/confirm")
async def confirm(did: int):
    dec = db.q1("SELECT * FROM decisions WHERE id=?", (did,)) or _404("判断")
    if dec["status"] != "pending_confirm":
        raise HTTPException(409, "这条判断不需要确认")
    db.update("decisions", did, status="running")
    await actions.execute(did, "overturn")
    return {"ok": True, "decision": db.q1("SELECT * FROM decisions WHERE id=?", (did,))}


@app.get("/api/stats")
async def stats():
    rows = db.q("SELECT intent, final_action, overridden FROM decisions WHERE status != 'pending_confirm'")
    judged = len(rows)
    kept = sum(1 for r in rows if not r["overridden"])
    return {"judged": judged, "kept": kept, "overridden": judged - kept,
            "accuracy": round(kept / judged, 3) if judged else None}


# ---------- 记忆 ----------
@app.get("/api/memory")
async def list_memory():
    return memory.listing()


@app.post("/api/memory")
async def add_memory(body: dict):
    row = memory.add(str(body.get("kind") or "preference"), str(body.get("content") or ""), source="manual")
    if not row:
        raise HTTPException(400, "写一句完整的话")
    return row


@app.post("/api/memory/import")
async def import_memory(body: dict):
    rows = await memory.import_markdown(str(body.get("text") or ""))
    if not rows:
        raise HTTPException(400, "没提取出可记的内容，贴几行个人资料或偏好试试")
    return {"added": len(rows), "items": rows}


def _avatar_file_for(kind: str | None = None, preset: str | None = None) -> Path | None:
    from . import selfie as _selfie, soul as _soul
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
    from . import selfie as _selfie, soul as _soul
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


@app.post("/api/soul/avatar")
async def upload_soul_avatar(file: UploadFile, kind: str = "", preset: str = ""):
    from . import selfie as _selfie, soul as _soul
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


@app.get("/api/soul/avatar")
async def get_soul_avatar(kind: str = "", preset: str = ""):
    from . import soul as _soul
    dest = _avatar_file_for(kind or None, preset or None)
    if not dest or not dest.is_file():
        _404("头像")
    cc = "public, max-age=86400" if (kind == "human" and preset in _soul.HUMAN_BUILTIN_PRESET_IDS) else "no-store"
    return FileResponse(dest, headers={"Cache-Control": cc})


@app.delete("/api/soul/avatar")
async def reset_soul_avatar(kind: str = "", preset: str = ""):
    from . import selfie as _selfie, soul as _soul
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
    from . import selfie as _selfie, soul as _soul
    if slot not in _REF_SLOTS:
        raise HTTPException(400, "参考图位置只能是 front / full / side")
    k = kind if kind in ("mascot", "human") else (_soul.card().get("appearance_kind") or "mascot")
    if k == "human":
        pr = _selfie._active_preset(preset)
        return db.DATA_DIR / "soul_refs" / f"human_{pr}_{slot}.img"
    return db.DATA_DIR / "soul_refs" / f"mascot_{slot}.img"


@app.get("/api/soul/selfie-sample/{preset}/{idx}")
async def get_soul_selfie_sample(preset: str, idx: int):
    from . import selfie as _selfie
    target = _selfie.selfie_sample_file(preset, idx)
    if target and target.is_file():
        return FileResponse(target, headers={"Cache-Control": "public, max-age=86400"})
    _404("自拍示例图")


@app.get("/api/soul/refs/{slot}")
async def get_soul_ref(slot: str, kind: str = "", preset: str = ""):
    if slot not in _REF_SLOTS:
        raise HTTPException(400, "参考图位置只能是 front / full / side")
    from . import selfie as _selfie, soul as _soul
    target = _selfie.ref_file_for(slot, kind or None, preset or None)
    if target and target.is_file():
        cc = "public, max-age=86400" if (kind == "human" and preset in _soul.HUMAN_BUILTIN_PRESET_IDS) else "no-store"
        return FileResponse(target, headers={"Cache-Control": cc})
    _404("形象参考图")


@app.post("/api/soul/refs/{slot}")
async def upload_soul_ref(slot: str, file: UploadFile, kind: str = "", preset: str = ""):
    from . import soul as _soul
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


@app.delete("/api/soul/refs/{slot}")
async def reset_soul_ref(slot: str, kind: str = "", preset: str = ""):
    from . import selfie as _selfie, soul as _soul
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


@app.get("/api/soul/examples")
async def get_soul_examples(kind: str = "", preset: str = ""):
    from . import caps, selfie as _selfie, soul as _soul
    from .caps import builtin as _builtin, secrets as _sec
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


@app.post("/api/soul/human/generate")
async def post_soul_human_generate(body: dict | None = None):
    from . import selfie as _selfie, soul as _soul
    b = body or {}
    desc = str(b.get("appearance_desc") or _soul.card().get("appearance_desc") or _soul.DEFAULT_HUMAN_DESC).strip()
    try:
        settings.save({"yip": {"soul": {"appearance_kind": "human", "human_preset": "custom", "appearance_desc": desc}}})
        await _selfie.generate_human_refs(desc, preset="custom")
        events.publish("settings", {"avatar": _active_avatar_url()})
        return {"ok": True, "avatar": _active_avatar_url(), "human_preset": "custom"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


@app.post("/api/soul/selfie/try")
async def post_soul_selfie_try():
    from . import selfie as _selfie
    try:
        shot = await _selfie.take_selfie()
        return {"ok": True, "url": shot["url"], "attempts": shot["attempts"]}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": str(e)}


@app.post("/api/chat/voice")
async def post_chat_voice(file: UploadFile, project_path: str = ""):
    """用户发一条语音消息：存 chat_media/ → 本机 SenseVoice 转文字 → 落带语音条+转写小字的用户消息并正常回复。"""
    from . import voice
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
        asyncio.create_task(_chat(res["text"], [], project_path=pp))
    return {"ok": True, "text": text, "voice": {"url": res["url"], "duration": res["duration"]}}


@app.post("/api/chat/speak")
async def post_chat_speak(body: dict):
    """点一下消息旁的喇叭：现场把文字念出来。"""
    from . import voice
    text = str((body or {}).get("text") or "").strip()
    if not text:
        raise HTTPException(400, "没有可朗读的文字")
    try:
        return await voice.synthesize_chat_voice(text)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@app.put("/api/memory/{mid}")
async def edit_memory(mid: int, body: dict):
    return memory.update(mid, kind=body.get("kind"), content=body.get("content"), confirmed=body.get("confirmed")) or _404("记忆")


@app.delete("/api/memory/{mid}")
async def delete_memory(mid: int):
    memory.remove(mid)
    return {"ok": True}

@app.post("/api/memories/{mid}/confirm")
async def confirm_memory(mid: int):
    db.update("memories", mid, confirmed=1)
    row = db.q1("SELECT * FROM memories WHERE id=?", (mid,)) or _404("记忆")
    events.publish("memory", row)
    return row


@app.delete("/api/memories/{mid}")
async def drop_memory(mid: int):
    db.ex("DELETE FROM memories WHERE id=?", (mid,))
    return {"ok": True}


# ---------- 队员 ----------
@app.get("/api/workers")
async def workers():
    return [_member(c) for c in registry.all_cards()]


def _member(c) -> dict:
    p = registry.prefs(c.id)
    mine = t_skills.for_worker(c, p["skills"])
    return {**c.public(), "avatar": p["avatar"], "global_skills": t_skills.picked(c.id, p["skills"]),
            "skills": [{"id": k.id, "name": k.name, "description": k.description, "has_script": k.has_script,
                        "source": k.source} for k in mine], "connectors": p["connectors"]}


@app.put("/api/workers/{wid}/prefs")
async def worker_prefs(wid: str, body: dict):
    """avatar：预置头像 id；global_skills：从技能库勾的技能 id；connectors：null 表示全给，列表表示只给勾选的。"""
    kw = {}
    if "avatar" in body:
        kw["avatar"] = str(body["avatar"] or "")
    if "global_skills" in body:
        kw["skills"] = body["global_skills"]
    if "connectors" in body:
        kw["connectors"] = body["connectors"]
    if not registry.set_prefs(wid, **kw):
        _404("队员")
    return _member(registry.get(wid))


@app.get("/api/workers/{wid}")
async def worker_detail(wid: str):
    c = registry.get(wid) or _404("队员")
    return {**_member(c), "prompt": c.prompt, "form": author.to_form(c),
            "skill_docs": [{"id": k.id, "name": k.name, "description": k.description, "doc": k.doc, "source": k.source}
                           for k in t_skills.for_worker(c, registry.prefs(c.id)["skills"])]}


@app.put("/api/workers/{wid}")
async def update_worker(wid: str, form: dict):
    rep, card = author.update(wid, form)
    return {"report": rep.dict(), "worker": _member(card) if card else None}


@app.post("/api/workers/{wid}/try")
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


@app.delete("/api/trials/{mid}")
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


@app.delete("/api/records/{mid}")
async def delete_record(mid: str):
    """删除一条已结束的任务记录（只清记录库，保留工作文件夹里的原文件）。"""
    t = db.task(mid) or _404("记录")
    if t.get("parent_id"):
        raise HTTPException(400, "只能删除主任务记录")
    if t.get("status") not in db.TERMINAL:
        raise HTTPException(400, "这件事还在做，先停下再删")
    for k in db.children(mid):
        db.ex("DELETE FROM task_events WHERE task_id=?", (k["id"],))
        db.ex("DELETE FROM approvals WHERE task_id=?", (k["id"],))
    db.ex("DELETE FROM task_events WHERE task_id=?", (mid,))
    db.ex("DELETE FROM approvals WHERE task_id=?", (mid,))
    db.ex("DELETE FROM decisions WHERE task_id=?", (mid,))
    db.ex("DELETE FROM messages WHERE task_id=?", (mid,))
    db.ex("DELETE FROM artifacts WHERE main_id=?", (mid,))
    db.ex("DELETE FROM tasks WHERE id=? OR parent_id=?", (mid, mid))
    events.publish("task", {"id": mid, "deleted": True})
    return {"ok": True}


@app.delete("/api/messages/{mid}")
async def delete_message(mid: int):
    """删除单条聊天记录。"""
    row = db.q1("SELECT id FROM messages WHERE id=?", (mid,))
    if not row:
        _404("消息")
    db.ex("DELETE FROM messages WHERE id=?", (mid,))
    return {"ok": True}


@app.post("/api/workers/{wid}/copy")
async def copy_worker(wid: str):
    rep, card = author.copy(wid)
    if rep is None:
        _404("队员")
    return {"report": rep.dict(), "worker": _member(card) if card else None}


@app.post("/api/workers")
async def save_worker(form: dict):
    rep, card = author.save(form)
    return {"report": rep.dict(), "worker": _member(card) if card else None}


@app.post("/api/workers/draft")
async def draft_worker(body: dict):
    if not llm.configured():
        raise HTTPException(400, "先配置模型服务")
    try:
        return await author.draft(str(body.get("text", "")))
    except Exception as e:
        raise HTTPException(502, f"起草失败：{type(e).__name__}") from e


@app.post("/api/workers/import")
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


@app.post("/api/workers/{wid}/enable")
async def enable_worker(wid: str, body: dict | None = None):
    on = True if body is None else bool(body.get("enabled", True))
    if not registry.set_enabled(wid, on):
        raise HTTPException(400, "内置队员不能停用")
    return registry.get(wid).public()


@app.delete("/api/workers/{wid}")
async def delete_worker(wid: str):
    if not registry.remove(wid):
        raise HTTPException(400, "内置队员不能删除")
    return {"ok": True}


# ---------- 外部队员（第三方本地 Agent） ----------
@app.get("/api/external-agents")
async def list_external_agents():
    from . import external
    return external.list_all()


@app.put("/api/external-agents/{aid}")
async def update_external_agent(aid: str, body: dict):
    from . import external
    try:
        item = external.update(aid, body)
    except KeyError:
        _404("外部队员")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    registry.reload()
    return item


@app.get("/api/external-agents/{aid}/models")
async def external_agent_models(aid: str):
    """队员页和输入框的模型下拉：从它自己那里读能用哪些模型；读不到就空着，照样能手填"""
    from . import external
    if aid not in external.BY_ID:
        _404("外部队员")
    return await external.list_models(aid)


@app.post("/api/external-agents/{aid}/probe")
async def probe_external_agent(aid: str, body: dict | None = None):
    from . import external
    if aid not in external.BY_ID:
        _404("外部队员")
    cmd = str((body or {}).get("command") or external.get_entry(aid)["command"])
    return external.probe(aid, cmd)


@app.post("/api/external-agents/{aid}/check")
async def check_external_agent(aid: str, body: dict | None = None):
    from . import external
    try:
        cmd = (body or {}).get("command") if isinstance(body, dict) else None
        return await external.check_connection(aid, custom_cmd=cmd)
    except KeyError:
        _404("外部队员")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/external-agents/{aid}/install")
async def install_external_agent(aid: str):
    from . import external
    try:
        res = await external.assist_install(aid)
        registry.reload()
        return res
    except KeyError:
        _404("外部队员")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/external-agents/{aid}/open-login")
async def open_external_agent_login(aid: str):
    from . import external
    try:
        return await external.open_login_in_terminal(aid)
    except KeyError:
        _404("外部队员")
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


# ---------- 模型服务 ----------
@app.get("/api/settings")
async def get_settings():
    s = settings.public()
    s["feishu"] = {**(s.get("feishu") or {}), **remote_approval.BRIDGE.status()}
    s["wechat"] = {**(s.get("wechat") or {}), **wechat.BRIDGE.status()}
    from . import media, worker_sdk
    why = worker_sdk.why_not()
    if why.startswith("还没测过"):  # 当前服务没测过：后台补测，下次打开设置就有结果
        asyncio.create_task(worker_sdk.probe_current())
    return {**s, "status": llm.status(), "sdk_why": why,
            "media": {k: media.why_off(k) for k in media.KINDS}}


@app.get("/api/mail/presets")
async def mail_presets():
    return [{"id": k, **v} for k, v in t_mail.PRESETS.items()]


@app.post("/api/mail/test")
async def mail_test(body: dict | None = None):
    c = {**t_mail.config(), **{k: v for k, v in (body or {}).items() if v and v != settings.MASK}}
    if not (c.get("address") and c.get("password") and c.get("imap_host")):
        return {"ok": False, "error": "邮箱、授权码、收信服务器都要填"}
    return await t_mail.test(c)


@app.get("/api/settings/defaults")
async def settings_defaults():
    return {"yip": settings.YIP_DEFAULTS}


@app.put("/api/settings")
async def put_settings(body: dict):
    s = settings.save(body)
    llm.STATUS.update(ok=None, error="")
    if "feishu" in body:
        remote_approval.BRIDGE.restart_client()
    if "wechat" in body:
        wechat.BRIDGE.restart_client()
    s["feishu"] = {**(s.get("feishu") or {}), **remote_approval.BRIDGE.status()}
    s["wechat"] = {**(s.get("wechat") or {}), **wechat.BRIDGE.status()}
    from . import media, worker_sdk
    why = worker_sdk.why_not()
    if why.startswith("还没测过"):  # 当前服务没测过：后台补测，下次打开设置就有结果
        asyncio.create_task(worker_sdk.probe_current())
    return {**s, "status": llm.status(), "sdk_why": why,
            "media": {k: media.why_off(k) for k in media.KINDS}}


@app.post("/api/settings/feishu/test")
async def feishu_test(body: dict | None = None):
    return await remote_approval.BRIDGE.send_test(body or {})


@app.get("/api/settings/wechat/status")
async def wechat_status():
    return wechat.BRIDGE.status()


@app.post("/api/settings/wechat/qr/start")
async def wechat_qr_start():
    return await wechat.BRIDGE.start_qr_login()


@app.post("/api/settings/wechat/test")
async def wechat_test():
    return await wechat.BRIDGE.send_test()


@app.delete("/api/settings/wechat")
async def wechat_disconnect():
    return await wechat.BRIDGE.disconnect_account()


@app.post("/api/settings/test")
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
        from . import worker_sdk  # 顺带看这个地址有没有 Anthropic 入口：有就能用 Agent SDK 引擎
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


@app.post("/api/settings/models")
async def settings_models(body: dict | None = None):
    """设置页模型名下拉：拉这个服务的 /models；拉到后顺手缓存进该服务，供「分工」页直接选。"""
    b = body or {}
    pid = str(b.get("provider") or "")
    try:
        ms = await llm.list_models(settings.override(b))
        if pid and ms:
            from . import caps
            caps.cache_provider_models(pid, ms)
        return {"models": ms}
    except Exception as e:  # noqa: BLE001
        return {"models": [], "error": llm.human_reason(str(e)), "detail": str(e)[:300]}


@app.post("/api/caps/refresh-models")
async def post_caps_refresh_models():
    """后台刷新已接通但尚未缓存模型列表的 OpenAI 兼容服务，拉完返回最新分工状态。"""
    from . import caps
    await caps.refresh_all_provider_models()
    return caps.status()


# ---------- 能力中心：分工、服务、本机模型、自主接入 ----------
@app.get("/api/caps")
async def get_caps():
    from . import caps
    return caps.status()


@app.put("/api/caps/slots")
async def put_caps_slots(body: dict):
    from . import caps
    llm.STATUS.update(ok=None, error="")
    return caps.save_slots(body or {})


@app.post("/api/caps/try")
async def post_caps_try(body: dict):
    from . import caps
    return await caps.try_once(str((body or {}).get("target") or ""))


@app.get("/api/caps/services/{sid}")
async def get_caps_service(sid: str):
    from . import caps
    try:
        return caps.service_detail(sid)
    except caps.CapError as e:
        raise HTTPException(404, str(e)) from e


@app.put("/api/caps/services/{sid}/secrets")
async def put_caps_service_secrets(sid: str, body: dict):
    from . import caps
    from .caps import secrets as cap_secrets
    vals = (body or {}).get("secrets") if isinstance((body or {}).get("secrets"), dict) else (body or {})
    cap_secrets.set_service(sid, {str(k): str(v) for k, v in vals.items()})
    return caps.service_detail(sid)


@app.get("/api/caps/adapters/{aid}/code")
async def get_caps_adapter_code(aid: str):
    from .caps import adapters
    try:
        return adapters.read_code(aid)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(404, str(e)) from e


@app.delete("/api/caps/services/{sid}")
async def delete_caps_service(sid: str):
    from . import caps
    from .caps import adapters, secrets as cap_secrets
    if adapters.get_adapter(sid):
        adapters.delete_adapter(sid)
    elif sid == "xfyun-tts":
        cap_secrets.remove_service("xfyun-tts")
    elif sid in providers.BY_ID:
        settings.save({"providers": {sid: None}})
    return caps.status()


@app.post("/api/caps/local/{mid}/install")
async def post_local_install(mid: str):
    from .caps import local_models
    return await local_models.install_model(mid)


@app.post("/api/caps/local/{mid}/pause")
async def post_local_pause(mid: str):
    from .caps import local_models
    return local_models.pause_download(mid)


@app.delete("/api/caps/local/{mid}")
async def delete_local_model(mid: str):
    from .caps import local_models
    return local_models.remove_model(mid)


@app.post("/api/caps/local/ollama/start")
async def post_local_ollama_start():
    from .caps import local_models
    return await local_models.start_ollama()


@app.post("/api/caps/discover/{item_id}/adopt")
async def post_adopt_discovered(item_id: str):
    from . import caps
    from .caps import builtin
    try:
        r = await builtin.adopt_discovered(item_id)
        if r.get("service_id") == "xfyun-tts":
            caps.save_slots({"speak": "xfyun-tts:x6_lingxiaoxuan_pro"})
        return {**r, "caps": caps.status()}
    except caps.CapError as e:
        raise HTTPException(400, str(e)) from e


@app.post("/api/caps/discover/{item_id}/dismiss")
async def post_dismiss_discovered(item_id: str):
    from . import caps
    from .caps import builtin
    builtin.dismiss_discovered(item_id)
    return caps.status()


@app.post("/api/caps/connect/start")
async def post_connect_start(body: dict | None = None):
    from .caps import onboarding
    return onboarding.start_session(str((body or {}).get("hint_provider") or ""))


@app.post("/api/caps/connect/{sid}/send")
async def post_connect_send(sid: str, body: dict):
    from .caps import onboarding
    b = body or {}
    return await onboarding.send(
        sid,
        str(b.get("text") or ""),
        image_b64=str(b.get("image_b64") or ""),
        image_mime=str(b.get("image_mime") or "image/png"),
        confirm_expensive=bool(b.get("confirm_expensive")),
    )


@app.get("/api/chat-media/{name}")
async def get_chat_media(name: str):
    """聊天专属媒体（语音条、自拍、小视频）：与工作文件夹产物隔离，存在 SA_DATA_DIR/chat_media/。"""
    safe = Path(name).name
    p = (db.DATA_DIR / "chat_media" / safe).resolve()
    root = (db.DATA_DIR / "chat_media").resolve()
    if not str(p).startswith(str(root)) or not p.is_file():
        raise HTTPException(404, "找不到文件")
    return FileResponse(p)


@app.post("/api/chat-media/{name}/reveal")
async def reveal_chat_media(name: str):
    safe = Path(name).name
    p = (db.DATA_DIR / "chat_media" / safe).resolve()
    root = (db.DATA_DIR / "chat_media").resolve()
    if not str(p).startswith(str(root)) or not p.is_file():
        raise HTTPException(404, "找不到文件")
    if sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(p)])
    return {"ok": True, "path": str(p)}


@app.post("/api/chat-media/{name}/copy")
async def copy_chat_media(name: str):
    safe = Path(name).name
    p = (db.DATA_DIR / "chat_media" / safe).resolve()
    root = (db.DATA_DIR / "chat_media").resolve()
    if not str(p).startswith(str(root)) or not p.is_file():
        raise HTTPException(404, "找不到文件")
    await asyncio.to_thread(_copy_files_to_clipboard, [p])
    return {"ok": True, "name": p.name}


# ---------- 帮我听：会议听写、导入录音、本地知识库 ----------
@app.get("/api/heard")
async def api_heard_list(q: str = ""):
    from . import heard
    return {
        "active": heard.active_session(),
        "interrupted": heard.recover_interrupted(),
        "sessions": heard.list_sessions(),
        "hits": heard.search_heard(q) if q.strip() else [],
        "voiceprints": heard.list_voiceprints(),
        "root": str(heard.heard_root()),
    }


@app.get("/api/heard/devices")
async def api_heard_devices():
    """列出本机可用的音频输入设备与系统声音采集能力。"""
    from . import mic_audio, system_audio
    devs = await asyncio.to_thread(mic_audio.list_input_devices)
    sys_ok, sys_why = system_audio.supported()
    return {
        "devices": devs,
        "default_name": devs[0]["name"] if devs else "",
        "system_supported": sys_ok,
        "system_reason": sys_why,
    }


@app.post("/api/heard/start")
async def api_heard_start(body: dict | None = None):
    from . import heard, mic_audio, system_audio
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
    return {
        **sess,
        "system_audio_note": sys_note,
        "mic_source": "none" if mode == "system" else ("backend" if use_mic_backend else "browser"),
    }


@app.post("/api/system/open-privacy")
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


@app.post("/api/heard/{sid}/chunk")
async def api_heard_chunk(sid: str, file: UploadFile, channel: str = "mic"):
    from . import heard
    raw = await file.read()
    if not raw:
        raise HTTPException(400, "音频片为空")
    ext = Path(file.filename or "chunk.webm").suffix or ".webm"
    try:
        return await heard.append_chunk(sid, raw, channel=channel, ext=ext)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@app.post("/api/heard/{sid}/mark")
async def api_heard_mark(sid: str, body: dict | None = None):
    from . import heard
    b = body or {}
    cue = heard.mark_cue(sid, int(b.get("index", -1)), str(b.get("note") or ""))
    return {"ok": cue is not None, "cue": cue}


@app.post("/api/heard/{sid}/resume")
async def api_heard_resume(sid: str, body: dict | None = None):
    """在已有听写记录上继续录音，续接时间轴与音频切片。"""
    from . import heard, mic_audio, system_audio
    b = body or {}
    mode = str(b.get("mode") or "mic")
    if mode not in ("mic", "system", "both"):
        mode = "mic"
    mic_device = str(b.get("mic_device") or "default")
    use_mic_backend = bool(b.get("mic_backend")) and mode in ("mic", "both")
    try:
        sess = heard.resume_session(sid, mode=mode, local_only=b.get("local_only"))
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
    return {
        **sess,
        "system_audio_note": sys_note,
        "mic_source": "none" if mode == "system" else ("backend" if use_mic_backend else "browser"),
    }


@app.post("/api/heard/{sid}/stop")
async def api_heard_stop(sid: str):
    """仅停止录音并在后台合并音频，不自动触发大模型整理纪要。"""
    from . import heard, mic_audio, system_audio
    await asyncio.gather(
        mic_audio.stop_capture(wait_pending=0.6),
        system_audio.stop_capture(),
        return_exceptions=True,
    )
    try:
        return await heard.stop_session(sid)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@app.post("/api/heard/{sid}/summarize")
async def api_heard_summarize(sid: str, body: dict | None = None):
    """独立整理（或重新整理）该场记录的纪要、决定与待办。"""
    from . import heard
    b = body or {}
    try:
        return await heard.summarize_session_async(sid, local_only=b.get("local_only"))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@app.post("/api/heard/{sid}/finish")
async def api_heard_finish(sid: str, body: dict | None = None):
    from . import heard, mic_audio, system_audio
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


@app.post("/api/heard/import")
async def api_heard_import(file: UploadFile, title: str = "", local_only: bool = False):
    from . import heard
    raw = await file.read()
    if not raw or len(raw) > 200 * 1024 * 1024:
        raise HTTPException(400, "音视频文件为空或超过 200 MB")
    try:
        return await heard.import_media(raw, file.filename or "audio.m4a", title=title, local_only=local_only)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, str(e)) from e


@app.get("/api/heard/{sid}")
async def api_heard_detail(sid: str):
    from . import heard
    d = heard.get_session(sid)
    if not d:
        raise HTTPException(404, "找不到这场听写记录")
    return d


@app.get("/api/heard/{sid}/audio")
async def api_heard_audio(sid: str):
    from . import heard
    p = heard.audio_path_of(sid)
    if not p:
        raise HTTPException(404, "没有保存录音文件")
    return FileResponse(p, headers={"Cache-Control": "no-store"})  # 续录、修复后重新合并过：别放旧的


@app.post("/api/heard/{sid}/reveal")
async def api_heard_reveal(sid: str):
    from . import heard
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
    from . import heard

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


@app.get("/api/heard/{sid}/export")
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


@app.post("/api/heard/{sid}/copy")
async def api_heard_copy_files(sid: str, body: dict | None = None):
    """复制会议纪要、逐字稿、录音或全部文件到系统剪贴板。"""
    from . import heard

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


@app.post("/api/heard/{sid}/export")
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


@app.put("/api/heard/{sid}/speaker")
async def api_heard_rename_speaker(sid: str, body: dict):
    from . import heard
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


@app.delete("/api/heard/{sid}")
async def api_heard_delete(sid: str):
    from . import heard
    try:
        ok = heard.delete_session(sid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    if not ok:
        raise HTTPException(404, "找不到这场听写记录")
    return {"ok": True}


@app.delete("/api/heard/voiceprints/{name}")
async def api_heard_delete_vp(name: str):
    from . import heard
    return {"ok": heard.delete_voiceprint(name)}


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


# ---------- 第一次见面：欢迎浮层（app/src/components/Welcome.tsx） ----------
async def _ollama_models() -> list[str]:
    import httpx
    try:
        async with httpx.AsyncClient(timeout=1.5, trust_env=False) as c:
            r = await c.get("http://127.0.0.1:11434/api/tags")
            return [m["name"] for m in (r.json().get("models") or []) if m.get("name")][:8]
    except Exception:  # noqa: BLE001 — 没装、没开都当没有
        return []


@app.get("/api/welcome")
async def welcome_state():
    from . import caps, external, soul, switchboard, wechat as _wx
    from .caps import builtin as _builtin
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
        "local": {"switchboard": bool(switchboard.key()), "ollama": await _ollama_models()},
        "externals": ext,
        "human_presets": soul.HUMAN_PRESETS,
        "xfyun_ready": _builtin.xfyun_tts_ready()[0],
        "wechat_connected": bool(_wx.BRIDGE.status().get("connected")),
        "caps_ready": [{"slot": r["slot"], "title": r["title"], "ok": r["state"] == "ok", "who": r["who"]} for r in cap_rows],
    }


@app.post("/api/welcome/model")
async def welcome_model(body: dict):
    """一键用本机的模型服务：switchboard 让它分档；ollama 用拉好的第一个模型"""
    use = str(body.get("use") or "")
    if use == "switchboard":
        settings.save({"model": "switchboard:router-high", "fast_model": "switchboard:router-low"})
    elif use == "ollama":
        names = await _ollama_models()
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


@app.post("/api/welcome/done")
async def welcome_done(body: dict | None = None):
    """chat=true：关掉浮层，Yip 在对话里接着问没配的；否则就是走完或跳过"""
    from . import soul
    chat = bool((body or {}).get("chat"))
    settings.save({"yip": {"welcomed": True, "welcome_chat": chat}})
    if chat:
        first = ("好，那我们聊着配。先说说，你想叫我什么，我又该怎么称呼你" if not soul.named()
                 else f"好，那我们聊着配。工作文件夹先用 {settings.workspace()}，你看行吗")
        events.message(None, "assistant", first)
    return {"ok": True}


if WEB.is_dir():  # 冻结后两处都没有：页面由 Tauri 自己托管
    app.mount("/", StaticFiles(directory=str(WEB), html=True), name="web")

