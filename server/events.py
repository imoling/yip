"""EventBus：落库 + SSE 推送，不做业务。"""
from __future__ import annotations

import asyncio
import contextvars
import json

from . import db

_subs: set[asyncio.Queue] = set()
_MSG_SOURCE: contextvars.ContextVar[str] = contextvars.ContextVar("yip_msg_source", default="")


def set_message_source(source: str) -> contextvars.Token[str]:
    return _MSG_SOURCE.set(source)


def reset_message_source(token: contextvars.Token[str]) -> None:
    _MSG_SOURCE.reset(token)


def subscribe() -> asyncio.Queue:
    qu: asyncio.Queue = asyncio.Queue(maxsize=1000)
    _subs.add(qu)
    return qu


def unsubscribe(qu: asyncio.Queue) -> None:
    _subs.discard(qu)


def publish(kind: str, data: dict) -> None:
    if kind == "fs_changed":
        from . import codechange
        codechange.invalidate_snapshot(str(data.get("file") or data.get("path") or ""))
    msg = json.dumps({"type": kind, "data": data}, ensure_ascii=False)
    for qu in list(_subs):
        try:
            qu.put_nowait(msg)
        except asyncio.QueueFull:
            pass


def event(task_id: str, kind: str, text: str, **extra) -> dict:
    payload = {"text": text, **extra}
    eid = db.insert("task_events", task_id=task_id, type=kind, payload=payload, created_at=db.now())
    row = {"id": eid, "task_id": task_id, "type": kind, "payload": payload, "created_at": db.now()}
    publish("event", row)
    return row


def thought_text(text: str) -> str:
    """进度里只留前 300 字；带【计划】的那段整段留着，收尾时要从这里认计划"""
    from .plan import PLAN_MARK
    text = text.strip()
    return text[:2000] if PLAN_MARK in text else text[:300]


def message(task_id: str | None, role: str, content: str, *, project_path: str | None = None, **meta) -> dict:
    pp = project_path
    if pp is None and task_id:
        t = db.task(task_id)
        if t and t.get("parent_id"):
            t = db.task(t["parent_id"]) or t
        pp = (t or {}).get("project_path") or ""
    pp = pp or ""
    src = _MSG_SOURCE.get()
    if src and "source" not in meta:
        meta["source"] = src
    mid = db.insert("messages", task_id=task_id, role=role, content=content, meta=meta or {},
                    project_path=pp, created_at=db.now())
    row = {"id": mid, "task_id": task_id, "role": role, "content": content, "meta": meta,
           "project_path": pp, "created_at": db.now()}
    publish("message", row)
    return row


THROTTLE = 0.3          # 同一个任务的进度推送，300 毫秒内只推最后一次；状态变了立刻推
_last: dict[str, tuple[float, str]] = {}
_later: set[str] = set()


def task_changed(tid: str) -> None:
    t = db.task(tid)
    if not t:
        return
    loop = None
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        pass
    now = loop.time() if loop else 0.0
    at, status = _last.get(tid, (-1e9, ""))
    if loop is None or status != t["status"] or now - at >= THROTTLE:
        _push(tid, t, now)
    elif tid not in _later:
        _later.add(tid)
        loop.call_later(THROTTLE - (now - at), _flush, tid)


def _flush(tid: str) -> None:
    _later.discard(tid)
    t = db.task(tid)
    if t:
        try:
            now = asyncio.get_running_loop().time()
        except RuntimeError:
            now = 0.0
        _push(tid, t, now)


def _push(tid: str, t: dict, now: float) -> None:
    if len(_last) > 2000:
        _last.clear()
    _last[tid] = (now, t["status"])
    publish("task", t)
    if t.get("parent_id"):
        refresh_parent(t["parent_id"])


def note(tid: str, text: str) -> None:
    """进度那一行写「正在…」"""
    db.update("tasks", tid, note=text[:84])
    task_changed(tid)


def refresh_parent(pid: str) -> None:
    kids = [k for k in db.children(pid) if k["status"] != "cancelled"]
    if kids:
        prog = sum(k["progress"] for k in kids) / len(kids)
        p = db.task(pid)
        if p and p["status"] not in db.TERMINAL:
            db.update("tasks", pid, progress=round(prog, 3))
    p = db.task(pid)
    if p:
        publish("task", p)
