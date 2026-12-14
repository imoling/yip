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

from . import autorun, codechange, db, events, plan, project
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


async def say(text: str, *, pp: str, wid: str, shown: str = "", attachments: list | None = None,
              isolated: bool = False) -> dict:
    """主人在驻场模式下说一句话。isolated：开新会话、不带交接单（审片员这样，不看创作过程）。"""
    card = registry.get(wid)
    if not card:
        raise ValueError(f"找不到队员：{wid}")
    if isolated:
        from . import worker_acp
        for old in active(pp, wid):
            k = kid_of(old)
            if k and k["status"] not in db.TERMINAL:
                await stop(old["id"])
            if k:
                await worker_acp.close_session(k["id"])
            db.update("tasks", old["id"], ended=1)
    cur = (active(pp, wid) or [None])[0]
    kid = kid_of(cur) if cur else None
    leaving = autorun.wants(text) and not autorun.is_on(pp)
    if leaving and cur:
        autorun.turn_on(pp, cur["id"])
    if cur and kid and kid["status"] not in db.TERMINAL:
        m = events.message(cur["id"], "user", shown or text, project_path=pp, attachments=attachments or [], queued=True)
        seq = (db.q1("SELECT MAX(seq) AS s FROM task_queue WHERE task_id=?", (kid["id"],)) or {}).get("s") or 0
        db.insert("task_queue", task_id=kid["id"], payload={"text": text, "msg": m["id"]}, seq=seq + 1, consumed=0)
        return {"kind": "queued", "job": cur["id"]}
    brief, n = ("", 0) if isolated else _since(pp, wid, _last_turn_at(cur))
    if n:
        events.message(cur["id"] if cur else None, "assistant", f"换成{card.name}，带上前面 {n} 轮的要求和改动",
                       project_path=pp, kind="handoff")
    if not cur:
        cur = _create(pp, wid, text)
        kid = kid_of(cur)
        if leaving:
            autorun.turn_on(pp, cur["id"])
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
        base = codechange.snapshot(Path(pp), use_cache=False)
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
        base = await asyncio.to_thread(codechange.snapshot, Path(pp), use_cache=False)
    last_ev = (db.q1("SELECT MAX(id) AS i FROM task_events WHERE task_id=?", (kid["id"],)) or {}).get("i") or 0
    db.update("tasks", kid["id"], turn_base=base, turn_ev=last_ev)
    if pp:
        plan.on_turn_start(pp)
    db.update("tasks", main["id"], status="running", note="在做")
    events.task_changed(main["id"])
    words = (brief + "\n\n## 主人这次说\n" + text) if brief else text
    if autorun.is_on(pp):
        words += "\n\n" + autorun.RULE
    r = runner.get()
    if kid["status"] == "pending":
        db.update("tasks", kid["id"], goal=words)
        await r.start(kid["id"])
    else:
        await r.reopen(kid["id"], words, note="接着做", goal=words)


async def turn_done(kid: dict) -> None:
    """一轮做完（或停下、出错）：队员回一句，附这一轮的改动；有排队的话马上开下一轮。"""
    main = db.task(kid["parent_id"]) or {}
    if not main:
        return
    card = registry.get(kid["worker_id"])
    pp = main.get("project_path") or ""
    extra: dict = {}
    changed: list = []
    ran: list = []
    if kid["status"] == "done":
        say_txt = autorun.strip_marks((kid.get("result") or "").strip()) or "做完了"
        if pp and project.project_kind(pp) == "code" and kid.get("turn_base"):
            root = Path(pp)
            changed = await asyncio.to_thread(codechange.changes, root, kid["turn_base"], use_cache=False)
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
    sha = ""
    if kid["status"] == "done":  # 做完为止：每轮一个存档点
        sha = await asyncio.to_thread(autorun.checkpoint, pp, main["id"], say_txt)
        if sha:
            extra["commit"] = sha
    if kid["status"] != "cancelled":
        said = "\n\n".join((r.get("payload") or {}).get("text") or "" for r in db.q(
            "SELECT payload FROM task_events WHERE task_id=? AND id>? AND type='thought' ORDER BY id",
            (kid["id"], int(kid.get("turn_ev") or 0))))
        plan.on_turn_done(pp, kid["worker_id"], kid.get("result") or kid.get("note") or "", said=said, ok=kid["status"] == "done",
                          commit=sha, checks=ran)
    events.message(main["id"], "assistant", say_txt, project_path=pp, kind="turn", worker_id=kid["worker_id"],
                   who=card.name if card else kid["worker_id"], **extra)
    db.update("tasks", main["id"], status="done", note="等你说", progress=1.0, result=say_txt)
    events.task_changed(main["id"])
    if kid["status"] != "done":
        autorun.stop(pp, main["id"], "你让停下了" if kid["status"] == "cancelled" else say_txt)
    if kid["status"] == "cancelled":  # 停下了：排着的话也不再带上
        db.ex("UPDATE task_queue SET consumed=1 WHERE task_id=?", (kid["id"],))
        await _pipeline_next(kid, main)
        return
    rows = db.q("SELECT * FROM task_queue WHERE task_id=? AND consumed=0 ORDER BY seq", (kid["id"],))
    if not rows:
        if kid["status"] == "done" and await autorun.after_turn(kid, main, len(changed)):
            return
        await _pipeline_next(kid, main)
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


async def next_turn(main_id: str, text: str) -> None:
    """Yip 替主人开下一轮（做完为止）：和主人说话一样走 _turn，只是不经过排队"""
    main = db.task(main_id)
    kid = kid_of(main) if main else None
    if main and kid:
        await _turn(main, kid, text)


async def _pipeline_next(kid: dict, main: dict) -> None:
    """出片流程里的一步做完：接着往下走（下一步、返工的下一个人、出小样）。"""
    from . import pipeline
    try:
        await pipeline.on_turn_done(kid, main)
    except Exception as e:  # noqa: BLE001 — 流程推进出错不影响这一轮的回话
        events.message(main["id"], "assistant", f"流程没接上：{e}", project_path=main.get("project_path") or "")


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


# 驻场上下文水位阈值：轮次或 token 任一触发即提示可压缩接力
COMPACT_WARN_TURNS = 10
COMPACT_HIGH_TURNS = 18
COMPACT_WARN_TOKENS = 120_000
COMPACT_HIGH_TOKENS = 220_000


def context_status(pp: str, wid: str = "") -> dict | None:
    """当前项目当前驻场队员的上下文水位，供界面温和提示或触发压缩。"""
    if not pp:
        return None
    target_wid = wid or choice(pp, project.project_kind(pp))
    if not target_wid or target_wid == YIP:
        return None
    card = registry.get(target_wid)
    if not card:
        return None
    cur = (active(pp, target_wid) or [None])[0]
    if not cur:
        return {"worker_id": target_wid, "worker_name": card.name, "turns": 0, "tokens": 0,
                "level": "ok", "can_compact": False, "compacted": False}
    kid = kid_of(cur) or {}
    compact_at = int(kid.get("compact_at") or 0)
    done_turns = [t for t in turns(cur["id"]) if t.get("reply") and int(t.get("done_at") or t["at"]) > compact_at]
    n_turns = len(done_turns)
    tokens = int(kid.get("tokens_used") or 0)
    if n_turns >= COMPACT_HIGH_TURNS or tokens >= COMPACT_HIGH_TOKENS:
        level = "high"
    elif n_turns >= COMPACT_WARN_TURNS or tokens >= COMPACT_WARN_TOKENS:
        level = "warm"
    else:
        level = "ok"
    return {
        "worker_id": target_wid,
        "worker_name": card.name,
        "turns": n_turns,
        "tokens": tokens,
        "level": level,
        "can_compact": n_turns >= 2,
        "compacted": compact_at > 0,
    }


def _fallback_compact_summary(rows: list[dict], *, prev_note: str = "", focus: str = "") -> str:
    """没配日常模型或调用失败时的规则摘要：保留关键轮次与改动文件。"""
    parts: list[str] = []
    if focus:
        parts.append(f"重点保留：{focus}")
    if prev_note:
        parts.append("前序压缩摘要：\n" + prev_note[:600])
    files: list[str] = []
    seen: set[str] = set()
    for t in rows:
        for f in t.get("files") or []:
            if f not in seen:
                seen.add(f)
                files.append(f)
    if files:
        parts.append("涉及改动文件：" + "、".join(files[:20]))
    lines = []
    for t in rows[-8:]:
        lines.append(f"- 主人：{t['ask'].strip()[:220]}\n  结论：{(t.get('reply') or '').strip()[:320]}")
    if lines:
        parts.append("近期轮次要点：\n" + "\n".join(lines))
    return "\n\n".join(parts)[:1800]


async def _summarize_turns(rows: list[dict], *, prev_note: str = "", focus: str = "") -> str:
    """把多轮驻场对话浓缩成接力摘要，供新会话轻装接着做。"""
    from . import llm

    if not llm.configured():
        return _fallback_compact_summary(rows, prev_note=prev_note, focus=focus)
    transcript_lines = []
    for idx, t in enumerate(rows[-20:], 1):
        files = "、".join((t.get("files") or [])[:10])
        transcript_lines.append(
            f"第 {idx} 轮\n主人：{t['ask'].strip()[:400]}\n队员：{(t.get('reply') or '').strip()[:600]}"
            + (f"\n改动文件：{files}" if files else "")
        )
    prompt = "\n\n".join(filter(None, [
        f"此前已压缩过一次的摘要：\n{prev_note[:800]}" if prev_note else "",
        "最近对话记录：\n" + "\n\n".join(transcript_lines),
        f"主人特别指定要保留的重点：{focus}" if focus else "",
    ]))
    sys_msg = (
        "把上面这段项目驻场对话浓缩成一份给下一段新会话接力的简体中文交接摘要，控制在 800 字以内。"
        "分四小点：1) 当前目标与背景；2) 已完成与已确认结论；3) 涉及的关键文件与路径；4) 约束条件与未完成的下一步。"
        "只保留事实、路径、命令和结论，不要寒暄。"
    )
    try:
        out = await llm.chat(
            [{"role": "system", "content": sys_msg}, {"role": "user", "content": prompt}],
            fast=True, json_mode=False, timeout=18,
        )
        cleaned = (out or "").strip()
        if cleaned:
            return cleaned[:1800]
    except Exception:  # noqa: BLE001
        pass
    return _fallback_compact_summary(rows, prev_note=prev_note, focus=focus)


async def compact(pp: str, *, wid: str = "", focus: str = "", auto: bool = False) -> dict:
    """压缩驻场上下文：把历史提炼成交接摘要，关掉外部队员旧会话，下一轮用干净新会话无感接力。"""
    from . import worker_acp

    if not pp:
        raise ValueError("请先打开一个项目")
    target_wid = wid or choice(pp, project.project_kind(pp))
    if not target_wid or target_wid == YIP:
        raise ValueError("当前是 Yip 派活模式，请先选一个驻场队员再压缩")
    card = registry.get(target_wid)
    who = card.name if card else target_wid
    cur = (active(pp, target_wid) or [None])[0]
    kid = kid_of(cur) if cur else None
    if not cur or not kid:
        return {"ok": False, "reason": f"{who} 还没有开始驻场对话，无需压缩"}
    if not auto and kid["status"] not in db.TERMINAL:
        raise ValueError(f"{who} 正在干活，等这一轮做完再压缩")

    compact_at = int(kid.get("compact_at") or 0)
    recent = [t for t in turns(cur["id"]) if t.get("reply") and int(t.get("done_at") or t["at"]) > compact_at]
    if not recent and not kid.get("ext_session") and not auto:
        return {"ok": False, "reason": "当前上下文很轻，还不需要压缩"}

    prev_note = str(kid.get("handoff_note") or "").strip()
    summary = await _summarize_turns(recent, prev_note=prev_note, focus=focus) if (recent or prev_note) else ""
    await worker_acp.close_session(kid["id"])
    now = db.now()
    db.update("tasks", kid["id"], ext_session="", tokens_used=0, handoff_note=summary, compact_at=now)
    events.task_changed(cur["id"])

    if recent:
        asyncio.create_task(project.evolve_context_bg(
            pp,
            goal="\n".join(t["ask"][:200] for t in recent[-6:]),
            result=summary[:800],
            decisions=[],
        ))

    return {"ok": True, "worker_id": target_wid, "worker_name": who, "turns": len(recent), "summary": summary}
