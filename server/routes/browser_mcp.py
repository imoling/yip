"""聊天历史（含游标分页）、内置浏览器与 MCP 连接器路由。"""
from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import Response

from .. import db
from ..tools import mcp as t_mcp
from ..tools import mcp_presets

router = APIRouter()


def _404(what: str = "任务"):
    raise HTTPException(404, f"{what}不存在")


# ---------- 对话清屏、游标分页与历史搜索 ----------
@router.post("/api/chat/clear")
async def chat_clear():
    """清屏：界面从空白开始，记录不删；这一段压成前情，Yip 照样记得。"""
    from .. import chatlog
    return await chatlog.clear()


@router.get("/api/messages")
async def list_messages(project_path: str = "", before_id: int = 0, limit: int = 100):
    """长对话向上翻页接口：按 before_id 游标拉取更早的消息。"""
    pp = str(Path(os.path.expanduser(project_path)).resolve()) if project_path.strip() else ""
    lim = max(1, min(int(limit or 100), 200))
    if before_id > 0:
        rows = db.q(
            "SELECT * FROM messages WHERE COALESCE(project_path,'')=? AND id<? ORDER BY id DESC LIMIT ?",
            (pp, before_id, lim + 1),
        )
    else:
        rows = db.q(
            "SELECT * FROM messages WHERE COALESCE(project_path,'')=? ORDER BY id DESC LIMIT ?",
            (pp, lim + 1),
        )
    has_more = len(rows) > lim
    msgs = list(reversed(rows[:lim]))
    return {"messages": msgs, "has_more": has_more}


@router.get("/api/history")
async def history(q: str = "", kind: str = "", date: str = "", before: int = 0):
    from .. import chatlog
    try:
        return chatlog.search(q.strip(), kind, date, before)
    except ValueError as e:
        raise HTTPException(400, "日期要写成 2026-11-24") from e


@router.get("/api/history/dates")
async def history_dates(month: str):
    from .. import chatlog
    try:
        return chatlog.dates(month)
    except ValueError as e:
        raise HTTPException(400, "月份要写成 2026-11") from e


# ---------- 浏览器 ----------
@router.get("/api/browser")
async def browser_state():
    """右栏「浏览器」：队员现在在哪一页。"""
    from ..tools import browser
    return browser.B.state()


@router.get("/api/browser/shot")
async def browser_shot():
    from ..tools import browser
    img = await browser.B.shot()
    if not img:
        raise HTTPException(404, "浏览器没开")
    return Response(img, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/api/browser/show")
async def browser_show(body: dict | None = None):
    """主人要自己动手（show=true）：弹出可见窗口；交还给 Yip（show=false）：收回后台。"""
    from ..tools import browser
    await browser.B.ensure(headed=bool((body or {}).get("show", True)))
    if browser.B.active:
        await browser.B.page(browser.B.active, notify_open=False)
    return browser.B.state()


@router.post("/api/browser/open")
async def browser_open_url(body: dict):
    """主人在界面上输入或点一个网址，在内置浏览器里打开。"""
    from ..tools import ToolError, browser
    url = str(body.get("url", "")).strip()
    if not url:
        raise HTTPException(400, "缺少网址")
    try:
        return await browser.B.navigate(url, key=body.get("key"))
    except ToolError as e:
        raise HTTPException(502, str(e)) from e


@router.post("/api/browser/open_external")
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


@router.websocket("/api/browser/ws")
async def browser_ws(ws: WebSocket):
    """实时浏览器画面流 + 鼠标键盘双向操控。"""
    from ..tools import ToolError, browser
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


# ---------- 连接器（MCP） ----------
@router.get("/api/mcp")
async def list_mcp():
    return t_mcp.status()


@router.get("/api/mcp/presets")
async def mcp_presets_list():
    installed = {c.get("preset") for c in t_mcp.load().values()}
    return [p | {"added": p["id"] in installed} for p in mcp_presets.public()]


@router.post("/api/mcp/presets/{pid}")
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


@router.get("/api/mcp/{name}/tools")
async def mcp_tools(name: str):
    cfg = t_mcp.load().get(name) or _404("连接器")
    return await t_mcp.test(name, cfg)


@router.put("/api/mcp/{name}")
async def save_mcp(name: str, body: dict):
    cfg = body.get("config") if isinstance(body.get("config"), dict) else body
    if not (cfg.get("command") or cfg.get("url")):
        raise HTTPException(400, "要填启动命令或服务地址")
    servers = t_mcp.load()
    servers[name] = cfg
    t_mcp.save(servers)
    await t_mcp.disconnect(name)
    return {"ok": True}


@router.post("/api/mcp/import")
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


@router.delete("/api/mcp/{name}")
async def delete_mcp(name: str):
    cur = t_mcp.load()
    cur.pop(name, None)
    t_mcp.save(cur)
    await t_mcp.disconnect(name)
    return {"ok": True}


@router.post("/api/mcp/test")
async def test_mcp(body: dict):
    name = str(body.get("name") or "test")
    cfg = body.get("config") or t_mcp.load().get(name)
    if not cfg:
        raise HTTPException(404, "没有这个连接器")
    return await t_mcp.test(name, cfg)
