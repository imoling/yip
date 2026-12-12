"""目标（Goals）、定时自动化（Automations）与快捷开场（Starters）路由。"""
from __future__ import annotations

import contextlib
import re

from fastapi import APIRouter, HTTPException

from .. import automation, db, events, goals, project, runner, settings, starters

router = APIRouter()


def _404(what: str = "任务"):
    raise HTTPException(404, f"{what}不存在")


@router.get("/api/starters")
async def list_starters():
    return starters.listing()


# ---------- 长期跟进（Goals） ----------
@router.get("/api/goals")
async def list_goals(status: str = ""):
    return goals.listing(status)


@router.post("/api/goals")
async def new_goal(body: dict):
    try:
        return goals.save(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.put("/api/goals/{gid}")
async def edit_goal(gid: str, body: dict):
    try:
        if set(body) == {"status"}:
            return goals.set_status(gid, str(body["status"]))
        return goals.save(body, gid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.delete("/api/goals/{gid}")
async def delete_goal(gid: str):
    pp = goals.dir_of(gid)
    if pp and goals.owned_dir(pp):  # 目录要清掉：先停下里面还在跑的事
        for j in db.q("SELECT id, status FROM tasks WHERE parent_id IS NULL AND project_path=?", (pp,)):
            if j["status"] not in db.TERMINAL:
                with contextlib.suppress(Exception):
                    await runner.get().cancel_main(j["id"])
        project._WATCHED.pop(pp, None)
        from .. import terminal
        await terminal.close_project(pp)
    return {"ok": True, **goals.remove(gid)}


@router.post("/api/goals/{gid}/review")
async def review_goal(gid: str):
    from .. import main as _main
    try:
        job = await goals.review(gid, _main.goal_start, manual=True)
        return {"job": job.get("id") or ""}
    except ValueError as e:
        raise HTTPException(404, str(e)) from e


@router.post("/api/goals/start")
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


@router.post("/api/goals/guess")
async def guess_goal(body: dict):
    """新建目标弹窗：猜名字、类型，和默认新建的项目位置。"""
    g = goals.guess(str(body.get("text") or ""))
    return {**g, "parent": str(settings.workspace() / "目标")}


@router.post("/api/goals/{gid}/confirm")
async def confirm_goal(gid: str):
    from .. import main as _main
    try:
        return await goals.confirm(gid, _main.goal_start)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/goals/{gid}/resume")
async def resume_goal(gid: str):
    try:
        g = await goals.resume(gid)
        return {"goal": g, "scope": g["draft"].get("scope") or ""}
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.put("/api/goals/{gid}/check")
async def check_goal(gid: str, body: dict):
    try:
        return goals.set_check(gid, int(body.get("stage", -1)), int(body.get("check", -1)), bool(body.get("done")))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/goals/{gid}/apply")
async def apply_goal(gid: str, body: dict):
    try:
        return goals.apply_card(gid, int(body.get("checkin") or 0), str(body.get("mode") or "skip"))
    except (ValueError, TypeError) as e:
        raise HTTPException(400, str(e)) from e


@router.get("/api/goals/{gid}/checkins")
async def goal_checkins(gid: str):
    return goals.checkins(gid, 60)


# ---------- 定时自动化 ----------
@router.get("/api/automations")
async def list_automations():
    return automation.listing()


@router.post("/api/automations/parse")
async def parse_automation(body: dict):
    try:
        return await automation.parse(str(body.get("text", "")))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.post("/api/automations")
async def new_automation(body: dict):
    try:
        return automation.save(body)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.put("/api/automations/{aid}")
async def edit_automation(aid: int, body: dict):
    automation.get(aid) or _404("自动化")
    try:
        if set(body) == {"enabled"}:
            return automation.toggle(aid, bool(body["enabled"]))
        return automation.save(body, aid)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@router.delete("/api/automations/{aid}")
async def delete_automation(aid: int):
    automation.remove(aid)
    return {"ok": True}


@router.post("/api/automations/{aid}/run")
async def run_automation(aid: int):
    from .. import main as _main
    automation.get(aid) or _404("自动化")
    job = await automation.fire(aid, lambda text, shown: _main.create_main(text, shown=shown, kind="auto"))
    return {"job": job["id"]}
