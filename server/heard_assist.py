# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""听到的 · 会议助手：会中随时问，只按到目前为止的逐字稿和笔记回答，结论标出时间点。

会开得长时，早先的逐字稿压成一段前情（meta["recap"]），最近的原话保留，提示词长度就不随会议变长。
问答存在 .meta.json 的 qa 里，同时写一份 问答.md。
"""
from __future__ import annotations

import asyncio
import re
import time
import uuid
from pathlib import Path

from . import caps, events, llm
from . import heard

RECAP_TRIGGER = 9000  # 没压过的原话超过这么多字就压一次
RECAP_KEEP = 4000  # 压的时候最近这么多字的原话留着不压
BACKFILL_WAIT = 90.0  # 转写暂停过的场次，问之前最多等这么久把那段补出来

RECAP_PROMPT = """下面是一场会议的一段逐字稿，接在已有前情后面。把「已有前情 + 这段」合成一份新的前情，给之后回答问题用。
要求：按时间顺序，保留谁说了什么、数字、决定、分歧、待办和负责人；每条开头标时间 [mm:ss]；不超过 1200 字；只输出前情正文。
已有前情：
{recap}

这段逐字稿：
{lines}"""

ASK_PROMPT = """你是主人在会上的助手。会议「{title}」正在进行，现在是会议第 {now}。
只依据下面的材料回答主人的问题：
- 引用依据时在句中写时间点，格式 [mm:ss]，要和材料里的时间一致
- 材料里没提到的就直说「会上还没提到」，不要编
- 主人要回应别人时，给一两句能直接说出口的话
- 简短，先给结论，不超过 200 字

{recap}{recent}{notes}{history}主人的问题：{question}"""


# ---------- 纯计算 ----------
def fmt(sec: float) -> str:
    return heard._fmt_ts(sec)


def cue_lines(cues: list[dict]) -> str:
    return "\n".join(f"[{fmt(c.get('start', 0))}] {c.get('speaker') or '说话人'}：{c.get('text', '')}" for c in cues)


def tail_after(cues: list[dict], upto: float) -> list[dict]:
    return [c for c in cues if float(c.get("start") or 0.0) >= upto]


def recap_split(cues: list[dict], keep_chars: int) -> tuple[list[dict], float]:
    """把没压过的原话分成（要压的前一段，留下的后一段从几秒开始）；后一段至少留 keep_chars 字"""
    kept = 0
    cut = len(cues)
    for i in range(len(cues) - 1, -1, -1):
        kept += len(str(cues[i].get("text") or "")) + 12
        if kept > keep_chars:
            break
        cut = i
    if cut == 0:
        return [], float(cues[0].get("start") or 0.0) if cues else 0.0
    return cues[:cut], float(cues[cut].get("start") or 0.0) if cut < len(cues) else float(cues[-1].get("end") or 0.0)


def needs_recap(cues: list[dict], upto: float, trigger: int) -> bool:
    return sum(len(str(c.get("text") or "")) + 12 for c in tail_after(cues, upto)) > trigger


def build_prompt(meta: dict, question: str, now_sec: float) -> str:
    recap = meta.get("recap") or {}
    recent = tail_after(meta.get("cues") or [], float(recap.get("upto") or 0.0))
    notes = meta.get("notes") or []
    done = [q for q in meta.get("qa") or [] if q.get("status") == "done"][-3:]
    return ASK_PROMPT.format(
        title=meta.get("title") or "会议",
        now=fmt(now_sec),
        recap=f"前情（早先的内容压缩过）：\n{recap['text']}\n\n" if recap.get("text") else "",
        recent=f"最近的原话：\n{cue_lines(recent)}\n\n" if recent else "逐字稿：还没有\n\n",
        notes="主人记的笔记：\n" + "\n".join(f"[{fmt(n.get('at', 0))}] {n.get('text', '')}" for n in notes) + "\n\n" if notes else "",
        history="刚才问过：\n" + "\n".join(f"问：{q['q']}\n答：{q['a']}" for q in done) + "\n\n" if done else "",
        question=question,
    )


_REF = re.compile(r"\[(?:(\d{1,2}):)?(\d{1,3}):(\d{2})\]")


def parse_refs(answer: str) -> list[float]:
    """回答里的 [mm:ss] / [h:mm:ss] 时间点，去重保序"""
    out: list[float] = []
    for h, m, s in _REF.findall(answer):
        sec = float(int(h or 0) * 3600 + int(m) * 60 + int(s))
        if sec not in out:
            out.append(sec)
    return out


def qa_md(meta: dict) -> str:
    lines = [f"# {meta['title']} · 问答", ""]
    for q in meta.get("qa") or []:
        if q.get("status") != "done":
            continue
        lines += [f"## [{fmt(q.get('at', 0))}] {q['q']}", q["a"], ""]
    return "\n".join(lines).strip() + "\n"


# ---------- 存取和调模型 ----------
_TASKS: dict[str, asyncio.Task] = {}


def _dir(sid: str) -> Path:
    sdir = heard._find_session_dir(sid)
    if not sdir:
        raise caps.CapError("找不到这场听写记录")
    return sdir


async def ask(sid: str, question: str, *, at: float | None) -> dict:
    """问一句：先记下「正在想」，后台回答，答好推 heard_qa"""
    q = question.strip()
    if not q:
        raise caps.CapError("问题是空的")
    sdir = _dir(sid)
    async with heard._lock(sid):
        meta = heard._load_meta(sdir)
        override, why = heard.local_override(bool(meta.get("local_only")))
        if not why and not override and not llm.configured():
            why = "还没配模型，去「设置 · 模型」配一个"
        if why:
            raise caps.CapError(why)
        item = {"id": uuid.uuid4().hex[:8], "q": q, "a": "", "refs": [], "status": "thinking",
                "at": round(float(meta.get("duration") or 0.0) if at is None else max(0.0, float(at)), 1),
                "created_at": int(time.time() * 1000)}
        meta.setdefault("qa", []).append(item)
        heard._save_meta(sdir, meta)
    events.publish("heard_qa", {"id": sid, "qa": item["id"]})
    t = asyncio.create_task(_answer(sid, item["id"], override))
    _TASKS[item["id"]] = t
    t.add_done_callback(lambda _t: _TASKS.pop(item["id"], None))
    return item


async def _answer(sid: str, qid: str, override: dict | None) -> None:
    sdir = _dir(sid)
    try:
        try:
            await asyncio.wait_for(heard.wait_backfill(sid), BACKFILL_WAIT)
        except asyncio.TimeoutError:
            pass  # 补不完也先答，按已有的
        await _maybe_recap(sid, sdir, override)
        meta = heard._load_meta(sdir)
        item = next(x for x in meta["qa"] if x["id"] == qid)
        prompt = build_prompt(meta, item["q"], item["at"])
        answer = (await llm.chat([{"role": "user", "content": prompt}], fast=True, json_mode=False,
                                 timeout=60, override=override)).strip()
        await _finish(sid, sdir, qid, {"a": answer, "refs": parse_refs(answer), "status": "done"})
    except Exception as e:  # noqa: BLE001
        await _finish(sid, sdir, qid, {"a": f"没答上来：{llm.human_reason(str(e))}", "status": "error"})


async def _finish(sid: str, sdir: Path, qid: str, patch: dict) -> None:
    async with heard._lock(sid):
        meta = heard._load_meta(sdir)
        for x in meta.get("qa") or []:
            if x["id"] == qid:
                x.update(patch)
        heard._save_meta(sdir, meta)
        (sdir / "问答.md").write_text(qa_md(meta), "utf-8")
    events.publish("heard_qa", {"id": sid, "qa": qid})


async def _maybe_recap(sid: str, sdir: Path, override: dict | None) -> None:
    """没压过的原话太长时，把前一段并进前情；压失败就不压，这次照样用原话答"""
    meta = heard._load_meta(sdir)
    recap = meta.get("recap") or {}
    upto = float(recap.get("upto") or 0.0)
    cues = meta.get("cues") or []
    if not needs_recap(cues, upto, RECAP_TRIGGER):
        return
    part, new_upto = recap_split(tail_after(cues, upto), RECAP_KEEP)
    if not part:
        return
    try:
        text = await llm.chat([{"role": "user", "content": RECAP_PROMPT.format(
            recap=recap.get("text") or "（无）", lines=cue_lines(part))}],
            fast=True, json_mode=False, timeout=90, override=override)
    except Exception:  # noqa: BLE001
        return
    async with heard._lock(sid):
        meta = heard._load_meta(sdir)
        meta["recap"] = {"upto": new_upto, "text": text.strip()}
        heard._save_meta(sdir, meta)


async def delete(sid: str, qid: str) -> None:
    sdir = _dir(sid)
    async with heard._lock(sid):
        meta = heard._load_meta(sdir)
        meta["qa"] = [x for x in meta.get("qa") or [] if x["id"] != qid]
        heard._save_meta(sdir, meta)
        (sdir / "问答.md").write_text(qa_md(meta), "utf-8")
    events.publish("heard_qa", {"id": sid, "qa": qid})
