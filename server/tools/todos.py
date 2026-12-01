# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""待办：活比较长时先列步骤，做完一步勾一步。只进右栏「进度」，不进对话。"""
from __future__ import annotations

from .. import events
from . import READ, Ctx, Tool, ToolError


async def write_todos(ctx: Ctx, items: list) -> str:
    rows = []
    for x in items or []:
        if isinstance(x, str):
            rows.append({"text": x.strip()[:120], "done": False})
        elif isinstance(x, dict) and str(x.get("text") or "").strip():
            rows.append({"text": str(x["text"]).strip()[:120], "done": bool(x.get("done"))})
    if not rows:
        raise ToolError("items 是空的")
    rows = rows[:20]
    done = sum(r["done"] for r in rows)
    events.event(ctx.task_id, "todos", f"步骤 {done}/{len(rows)}", items=rows)
    left = [r["text"] for r in rows if not r["done"]]
    return f"记下了，{done}/{len(rows)} 步做完" + (f"；下一步：{left[0]}" if left else "；都做完了，交付吧")


TOOLS = [
    Tool("write_todos", "活有 3 步以上时先列步骤，每做完一步再调一次把它标成 done；整份传，后一次覆盖前一次。",
         {"type": "object", "required": ["items"], "properties": {"items": {"type": "array", "items": {
             "type": "object", "required": ["text"],
             "properties": {"text": {"type": "string"}, "done": {"type": "boolean"}}}}}},
         write_todos, READ, lambda a: "列步骤", "列步骤"),
]
