# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""驻场输入框的建议回复：队员一轮停下后，替主人想下一句，界面灰字显示，按 Tab 填进去。

有模型时用日常模型照着队员最后一条回复写；没配模型或出错时按规则给一句。
同一条消息只算一次，结果留在内存里。"""
from __future__ import annotations

import json
import re

from . import db, llm

ASKS = re.compile(r"确认|改一下|你定|要不要|选哪|哪个|哪种|行不行|可以吗|好吗|[？?]\s*$")
SKIP = {"autorun", "relay", "handoff", "clear"}
MAX_LEN = 30

PROMPT = """主人在让一个队员驻场干活，队员刚停下。替主人想他最可能回的下一句话。

规矩：
- 只写要说的话本身，像主人对队员说话，简短直接，不超过 24 个字，不加引号
- 队员在问选择或等确认：按它推荐的选，接一句开始做
- 队员说这一段做完了：给最自然的下一步，比如接着做下一段、先提交、打个包试试、跑一遍测试
- 实在没有合适的就只写：无

主人上一句：{owner}
计划还剩：{left}
这一轮的改动：{commit}
队员最后一条回复（结尾部分）：
{reply}"""

_cache: dict[tuple[str, int], str] = {}


def _meta(m: dict) -> dict:
    v = m.get("meta") or {}
    if isinstance(v, dict):
        return v
    try:
        return json.loads(v) or {}
    except ValueError:
        return {}


def last_pair(msgs: list[dict]) -> tuple[dict | None, str]:
    """msgs 按 id 从新到旧。返回队员最后一条回复和它前面主人说的最后一句；最后说话的是主人时返回 (None, "")"""
    # 队员说的话是 kind=turn；Yip 自己冒的提示（压缩了、停下了）不算
    real = [m for m in msgs if m["role"] == "user" and _meta(m).get("kind") not in SKIP
            or m["role"] == "assistant" and _meta(m).get("kind") == "turn"]
    if not real or real[0]["role"] != "assistant":
        return None, ""
    owner = next((m["content"] for m in real[1:] if m["role"] == "user"), "")
    return real[0], owner


def rule(reply: str, left: int) -> str:
    tail = reply.strip()[-160:]
    if ASKS.search(tail):
        return "按你推荐的定，开始做" if re.search(r"推荐|默认|建议", reply) else "可以，开始做"
    return "按计划接着做下一段" if left > 0 else ""


def tidy(text: str) -> str:
    line = next((x for x in text.strip().splitlines() if x.strip()), "").strip()
    line = line.rstrip("。").strip("「」“”\"' ").rstrip("。")
    if not line or line == "无" or len(line) > MAX_LEN:
        return ""
    return line


async def for_project(pp: str, left: list[str]) -> dict:
    msgs = db.q("SELECT id, role, content, meta FROM messages WHERE COALESCE(project_path,'')=? ORDER BY id DESC LIMIT 40",
                (pp,))
    last, owner = last_pair(msgs)
    if last is None:
        return {"text": "", "msg_id": 0}
    key = (pp, int(last["id"]))
    if key in _cache:
        return {"text": _cache[key], "msg_id": key[1]}
    text = ""
    if llm.configured():
        sha = str(_meta(last).get("commit") or "")
        prompt = PROMPT.format(owner=owner[:200] or "（没有）", left="、".join(left) or "没有了，计划全部做完",
                               commit=f"Yip 已经提交（{sha}），不用再提交" if sha else "没提交",
                               reply=last["content"][-1500:])
        try:
            text = tidy(await llm.chat([{"role": "user", "content": prompt}], fast=True, json_mode=False,
                                       timeout=20, temperature=0.3))
        except Exception:  # noqa: BLE001  模型不通就按规则给，不打扰主人
            text = ""
    text = text or rule(last["content"], len(left))
    _cache[key] = text
    return {"text": text, "msg_id": key[1]}
