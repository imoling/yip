# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""驻场模式：在目录工作台里选一个队员一直干，每句话直接交给他，不经过 Yip 分流、拆活和插话判断。

一段对话 = 一个主任务（kind=resident）+ 一个子任务（resident=1）。
- 第一句话：建这两个任务，队员开工。
- 后面的话：队员空着就 runner.reopen 接着上一轮的对话；正在干就排队（task_queue），这一轮做完马上带上。
- 每轮做完：队员用自己的名字回一句结论，附这一轮的改动（代码工程按 git 快照比），主任务回到「等你说」。
- 换人：新队员开工前先读交接单（别人在他不在时做了什么、改了哪些文件）；换回来，原来的对话还在。
- /新事、清屏：结束这个目录里的驻场对话，沉淀一次项目上下文。
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from . import codechange, db, events, project
from .workers import registry

YIP = "yip"  # 选择器里的「Yip 派活」


def active(pp: str, wid: str | None = None) -> list[dict]:
    """这个目录里没结束的驻场对话，新的在前；给了 wid 只看这个队员的。"""
    sql = ("SELECT * FROM tasks WHERE parent_id IS NULL AND kind='resident' AND COALESCE(ended,0)=0 "
           "AND COALESCE(project_path,'')=?")
    args: list = [pp]
    if wid:
        sql += " AND worker_id=?"
        args.append(wid)
    return db.q(sql + " ORDER BY created_at DESC", tuple(args))


def kid_of(main: dict) -> dict | None:
    kids = db.children(main["id"])
    return kids[0] if kids else None


def turns(main_id: str) -> list[dict]:
    """这段对话里每一轮：主人说了什么、队员回了什么、改了哪些文件。"""
    out: list[dict] = []
    for m in db.q("SELECT * FROM messages WHERE task_id=? ORDER BY id", (main_id,)):
        meta = m.get("meta") or {}
        if m["role"] == "user" and not meta.get("queued"):
            out.append({"ask": m["content"], "at": m["created_at"], "reply": "", "files": []})
        elif m["role"] == "assistant" and meta.get("kind") == "turn" and out:
            out[-1]["reply"] = m["content"]
            out[-1]["files"] = [f["path"] for f in ((meta.get("changes") or {}).get("files") or [])]
            out[-1]["done_at"] = m["created_at"]
    return out


def _since(pp: str, wid: str, after: int) -> tuple[str, int]:
    """别的队员在 after 之后在这个目录里做的事，写成交接单；返回（交接单，几轮）。"""
    rows = []
    for other in active(pp):
        if other["worker_id"] == wid:
            continue
        card = registry.get(other["worker_id"])
        for t in turns(other["id"]):
            if t["at"] > after and t.get("reply"):
                rows.append((t["at"], card.name if card else other["worker_id"], t))
    rows.sort(key=lambda x: x[0])
    rows = rows[-6:]
    if not rows:
        return "", 0
    lines = []
    for _, who, t in rows:
        files = "、".join(t["files"][:8])
        lines.append(f"- 主人让{who}：{t['ask'][:300]}\n  {who}回：{t['reply'][:400]}" + (f"\n  改了：{files}" if files else ""))
    brief = ("## 交接单：你不在时这个项目里发生的事（接着做，不要推倒重来）\n" + "\n".join(lines))
    return brief, len(rows)


def _last_turn_at(main: dict | None) -> int:
    if not main:
        return 0
    ts = turns(main["id"])
    return max([t.get("done_at") or t["at"] for t in ts], default=main["created_at"])


async def say(text: str, *, pp: str, wid: str, shown: str = "", attachments: list | None = None) -> dict:
    """主人在驻场模式下说一句话。"""
    card = registry.get(wid)
    if not card:
        raise ValueError(f"找不到队员：{wid}")
    cur = (active(pp, wid) or [None])[0]
    kid = kid_of(cur) if cur else None
    if cur and kid and kid["status"] not in db.TERMINAL:
        m = events.message(cur["id"], "user", shown or text, project_path=pp, attachments=attachments or [], queued=True)
        seq = (db.q1("SELECT MAX(seq) AS s FROM task_queue WHERE task_id=?", (kid["id"],)) or {}).get("s") or 0
        db.insert("task_queue", task_id=kid["id"], payload={"text": text, "msg": m["id"]}, seq=seq + 1, consumed=0)
        return {"kind": "queued", "job": cur["id"]}
    brief, n = _since(pp, wid, _last_turn_at(cur))
    if n:
        events.message(cur["id"] if cur else None, "assistant", f"换成{card.name}，带上前面 {n} 轮的要求和改动",
                       project_path=pp, kind="handoff")
    if not cur:
        cur = _create(pp, wid, text)
        kid = kid_of(cur)
    events.message(cur["id"], "user", shown or text, project_path=pp, attachments=attachments or [])
    await _turn(cur, kid, text, brief)
    return {"kind": "resident", "job": cur["id"], "worker_id": wid}


def _create(pp: str, wid: str, text: str) -> dict:
    card = registry.get(wid)
    mid, kid = db.new_id(), db.new_id()
    now = db.now()
    title = text.strip().splitlines()[0][:16] if text.strip() else card.name
    db.insert("tasks", id=mid, parent_id=None, label="", title=title, goal=text, constraints=[], status="running",
              note="在做", kind="resident", worker_id=wid, project_path=pp, created_at=now, updated_at=now)
    db.insert("tasks", id=kid, parent_id=mid, label="A", title=card.name, goal=text, constraints=[], status="pending",
              worker_id=wid, resident=1, steps=6, thread_id=f"task:{kid}", created_at=now, updated_at=now)
    if project.project_kind(pp) == "code":
        codechange.ensure_tmp(Path(pp))
        base = codechange.snapshot(Path(pp))
        if base:
            db.update("tasks", mid, code_base=base)
    events.task_changed(mid)
    return db.task(mid)


async def _turn(main: dict, kid: dict, text: str, brief: str = "") -> None:
    """开始新一轮：拍这一轮的改动快照，第一轮开工，之后接着上一轮的对话。"""
    from . import runner
    pp = main.get("project_path") or ""
    base = ""
    if pp and project.project_kind(pp) == "code":
        base = await asyncio.to_thread(codechange.snapshot, Path(pp))
    last_ev = (db.q1("SELECT MAX(id) AS i FROM task_events WHERE task_id=?", (kid["id"],)) or {}).get("i") or 0
    db.update("tasks", kid["id"], turn_base=base, turn_ev=last_ev)
    db.update("tasks", main["id"], status="running", note="在做")
    events.task_changed(main["id"])
    words = (brief + "\n\n## 主人这次说\n" + text) if brief else text
    r = runner.get()
    if kid["status"] == "pending":
        db.update("tasks", kid["id"], goal=words)
        await r.start(kid["id"])
    else:
        await r.reopen(kid["id"], words, note="接着做")


async def turn_done(kid: dict) -> None:
    """一轮做完（或停下、出错）：队员回一句，附这一轮的改动；有排队的话马上开下一轮。"""
    main = db.task(kid["parent_id"]) or {}
    if not main:
        return
    card = registry.get(kid["worker_id"])
    pp = main.get("project_path") or ""
    extra: dict = {}
    if kid["status"] == "done":
        say_txt = (kid.get("result") or "").strip() or "做完了"
        if pp and project.project_kind(pp) == "code" and kid.get("turn_base"):
            root = Path(pp)
            changed = await asyncio.to_thread(codechange.changes, root, kid["turn_base"])
            changed = [c for c in changed if not codechange.is_junk(root / c["path"])]
            codechange.clean_tmp(root)
            ev_from = int(kid.get("turn_ev") or 0)
            ran = codechange.checks([kid], lambda tid: db.q(
                "SELECT type, payload FROM task_events WHERE task_id=? AND id>? ORDER BY id", (tid, ev_from)))
            v = kid.get("verdict") or {}
            gaps = [] if v.get("pass", True) else list(v.get("problems") or [])[:4]
            if changed or ran or gaps:
                extra = {"changes": {"files": changed[:50], "total": len(changed), "checks": ran, "gaps": gaps}}
    elif kid["status"] == "cancelled":
        say_txt = "好，停下了"
    else:
        say_txt = "没做成：" + (kid.get("note") or "").removeprefix("出错了：")
    events.message(main["id"], "assistant", say_txt, project_path=pp, kind="turn", worker_id=kid["worker_id"],
                   who=card.name if card else kid["worker_id"], **extra)
    db.update("tasks", main["id"], status="done", note="等你说", progress=1.0, result=say_txt)
    events.task_changed(main["id"])
    if kid["status"] == "cancelled":  # 停下了：排着的话也不再带上
        db.ex("UPDATE task_queue SET consumed=1 WHERE task_id=?", (kid["id"],))
        return
    rows = db.q("SELECT * FROM task_queue WHERE task_id=? AND consumed=0 ORDER BY seq", (kid["id"],))
    if not rows:
        return
    db.ex("UPDATE task_queue SET consumed=1 WHERE task_id=?", (kid["id"],))
    texts = [(r.get("payload") or {}).get("text") or "" for r in rows]
    for r in rows:  # 排队的气泡换成一句正常的话，放到这一轮回复后面
        mid = (r.get("payload") or {}).get("msg")
        if mid:
            db.ex("DELETE FROM messages WHERE id=?", (mid,))
    joined = "\n".join(t for t in texts if t.strip())
    events.message(main["id"], "user", joined, project_path=pp)
    await _turn(db.task(main["id"]), db.task(kid["id"]), joined)


async def stop(main_id: str) -> None:
    from . import runner
    main = db.task(main_id) or {}
    kid = kid_of(main) if main else None
    if not kid or kid["status"] in db.TERMINAL:
        return
    await runner.get().cancel(kid["id"])
    db.update("tasks", kid["id"], status="cancelled", note="已停下")
    events.task_changed(kid["id"])
    await turn_done(db.task(kid["id"]))


async def end(pp: str) -> int:
    """/新事、清屏：结束这个目录里的驻场对话，外部队员的会话关掉，项目上下文沉淀一次。"""
    from . import worker_acp
    n = 0
    for main in active(pp):
        kid = kid_of(main)
        if kid and kid["status"] not in db.TERMINAL:
            await stop(main["id"])
        if kid:
            await worker_acp.close_session(kid["id"])
        db.update("tasks", main["id"], ended=1)
        n += 1
        ts = turns(main["id"])
        if pp and ts:
            asyncio.create_task(project.evolve_context_bg(
                pp, goal="\n".join(t["ask"][:200] for t in ts[-6:]),
                result="\n".join(t["reply"][:300] for t in ts[-6:]), decisions=[]))
    return n


def choice(pp: str, kind: str) -> str:
    """输入框选择器当前选谁：存过就用存的；代码工程第一次用开发工程师，其他类型用 Yip 派活。"""
    row = db.q1("SELECT resident_worker FROM projects WHERE path=?", (pp,)) or {}
    saved = str(row.get("resident_worker") or "")
    if saved == YIP or (saved and registry.get(saved)):
        return saved
    if kind == "code" and registry.get("developer"):
        return "developer"
    return YIP


def set_choice(pp: str, wid: str) -> str:
    if wid != YIP and not registry.get(wid):
        raise ValueError(f"找不到队员：{wid}")
    row = db.q1("SELECT resident_worker FROM projects WHERE path=?", (pp,)) or {}
    if str(row.get("resident_worker") or "") != wid:  # 换了人：临时选的模型跟着清掉
        db.ex("UPDATE projects SET resident_model='' WHERE path=?", (pp,))
    db.ex("UPDATE projects SET resident_worker=? WHERE path=?", (wid, pp))
    events.publish("project_updated", {"path": pp})
    return wid


def model_choice(pp: str) -> str:
    """驻场这会儿临时选的模型；空串是用队员页配的默认"""
    row = db.q1("SELECT resident_model FROM projects WHERE path=?", (pp,)) or {}
    return str(row.get("resident_model") or "")


def set_model(pp: str, model: str) -> str:
    """换模型从下一轮生效；正在跑的这一轮不动"""
    db.ex("UPDATE projects SET resident_model=? WHERE path=?", (model.strip()[:120], pp))
    events.publish("project_updated", {"path": pp})
    return model.strip()
