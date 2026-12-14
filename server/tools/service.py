# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""队员管项目服务：要一直开着的进程（node 服务、前端 dev、后端 API）走这里起，不用 run_shell 在后台自己起。
起的服务跟主人左栏「服务」是同一份，主人看得到、停得掉；新的启动方式登记进清单。"""
from __future__ import annotations

import asyncio
from pathlib import Path

from .. import db, services
from . import EXEC, Ctx, Tool, ToolError, obj


def _pp(ctx: Ctx) -> str:
    main = db.task(ctx.main_id) or {}
    pp = (main.get("project_path") or "").strip()
    if not pp:
        raise ToolError("这件事不在项目里，没有服务可管")
    return str(Path(pp).resolve())


def _line(s: dict) -> str:
    ports = "、".join(f"http://localhost:{p}" for p in s["ports"]) or (f"端口 {s['port']}" if s.get("port") else "")
    tail = f"；出错：{s['error']}" if s.get("error") else ""
    if s.get("lan_url"):  # 别的电脑、手机测联机要用这个，不要写死 localhost
        tail += f"；局域网：{s['lan_url']}"
    elif s.get("local_only"):
        tail += "；只听本机，局域网连不上"
    status = {"running": "在跑", "stopped": "停着", "error": "挂了"}[s["status"]]
    return f"- {s['id']}（{s['name']}）：{status}，`{s['cmd']}`" + (f"，{ports}" if ports else "") + tail


async def service(ctx: Ctx, action: str, id: str = "", name: str = "", cmd: str = "", cwd: str = "",
                  port: int = 0, lines: int = 40) -> str:
    pp = _pp(ctx)
    try:
        if action == "list":
            items = await asyncio.to_thread(services.overview, pp)
            return "\n".join(_line(s) for s in items) or "清单是空的；要起服务先用 action=add 登记启动命令"
        if action == "add":
            s = await asyncio.to_thread(services.upsert, pp, {"id": id, "name": name, "cmd": cmd, "cwd": cwd, "port": port})
            return f"登记了：{s['id']}（{s['name']}），`{s['cmd']}`"
        if not id:
            raise ToolError("要说是哪个服务（id），先 action=list 看看")
        if action in ("start", "restart"):
            r = await (services.start(pp, id) if action == "start" else services.restart(pp, id))
            if r.get("busy"):
                b = r["busy"]
                return f"没起来：端口 {b['port']} 被 {b['name']}（pid {b['pid']}）占着；告诉主人，或者换个端口"
            return _line(r) + ("\n最近的输出：\n" + services.log_tail(pp, id, 20) if r["status"] == "error" else "")
        if action == "stop":
            return _line(await services.stop(pp, id))
        if action == "log":
            return await asyncio.to_thread(services.log_tail, pp, id, max(1, min(int(lines or 40), 200))) or "还没起过，没有输出"
    except ValueError as e:
        raise ToolError(str(e)) from e
    raise ToolError("action 只能是 list / add / start / stop / restart / log")


TOOLS = [
    Tool("service",
         "管项目里要一直开着的服务（node 服务、前端 dev、后端 API）：list 看有哪些、在不在跑、端口；"
         "add 登记新的启动命令（name、cmd、cwd 子目录、port）；start / stop / restart 起停；log 看最近输出。"
         "要一直开着的进程都用它起，别用 run_shell 在后台起，主人在左栏能看到、能停。",
         obj({"action": {"type": "string", "enum": ["list", "add", "start", "stop", "restart", "log"]},
              "id": {"type": "string", "description": "服务 id，list 里能看到"},
              "name": {"type": "string"}, "cmd": {"type": "string", "description": "启动命令"},
              "cwd": {"type": "string", "description": "在项目哪个子目录里跑，根目录留空"},
              "port": {"type": "integer"}, "lines": {"type": "integer", "description": "log 看几行"}}, ["action"]),
         service, EXEC, lambda a: f"服务 {a.get('action', '')} {a.get('id') or a.get('cmd') or ''}".strip(), "管服务"),
]


def tools_for_task(task_id: str) -> list[Tool]:
    t = db.task(task_id) or {}
    main = db.task(t.get("parent_id") or "") or t
    return TOOLS if (main.get("project_path") or "").strip() else []
