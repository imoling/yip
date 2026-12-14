# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""驻场队员的阶段计划：存在项目的 .yip/plan.json，右栏「计划」页签看它。

计划从队员的回复里来：先认【计划】格式（「1. 标题：验收标准」一行一段），没有就认「阶段 1：…」这类标题；
每轮收尾认【做完了】1、2 和【卡住】，做完的段记上这一轮的提交号和跑过的测试。
「替你定的事」也记在这里：做完为止开着时队员的提问按推荐先定，主人回来点「改」排进下一轮。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import codechange, db, events

PLAN_MARK = "【计划】"
DONE_MARK = "【做完了】"
FORMAT = (
    f"- 要分阶段做时，先在回复里写{PLAN_MARK}，下面一段一行：「1. 标题：验收标准」；计划已经列过、没变就不用重列\n"
    f"- 每轮收尾写一行{DONE_MARK}和这一轮做完的阶段号，比如 {DONE_MARK}1、2"
)

KEEP = ("status", "commit", "checks", "rounds", "started_at", "done_at", "did", "tests", "summary")
_ITEM = re.compile(r"^\s*(\d{1,2})[.、．)）]\s*(.+?)\s*$")
_STAGE = re.compile(r"^\s*(?:#+\s*)?\**\s*阶段\s*(\d{1,2})\s*[:：]\s*(.+?)$")
_ACCEPT = re.compile(r"验收(?:标准)?\s*[:：]\s*(.+)")
_NUMS = re.compile(r"\d{1,2}")


# ---------- 纯解析 ----------

def _clean(s: str) -> str:
    return s.replace("**", "").replace("`", "").strip(" ：:-—")


def parse_stages(reply: str) -> list[dict]:
    """从回复里认出阶段：[{id, title, accept}]；认不出返回 []"""
    lines = reply.splitlines()
    if any(PLAN_MARK in ln for ln in lines):
        start = next(i for i, ln in enumerate(lines) if PLAN_MARK in ln)
        out: list[dict] = []
        for ln in lines[start + 1:]:
            m = _ITEM.match(ln)
            if not m:
                if out and not ln.strip():
                    break
                continue
            head, _, acc = _clean(m.group(2)).partition("：")
            if not acc:
                head, _, acc = head.partition(":")
            out.append({"id": m.group(1), "title": head.strip()[:60], "accept": acc.strip()[:200]})
        if out:
            return out
    out = []
    for i, ln in enumerate(lines):
        m = _STAGE.match(ln.replace("**", ""))
        if not m:
            continue
        rest = _clean(m.group(2))
        title = re.split(r"[（(]|\s{2,}|。", rest, maxsplit=1)[0].strip()[:60]
        para = " ".join([rest] + [x for x in lines[i + 1:i + 4] if x.strip() and not _STAGE.match(x.replace("**", ""))])
        acc = _ACCEPT.search(para)
        out.append({"id": m.group(1), "title": title, "accept": (acc.group(1).strip()[:200] if acc else "")})
    seen: set[str] = set()
    return [s for s in out if not (s["id"] in seen or seen.add(s["id"]))]


def parse_done(reply: str) -> list[str]:
    """【做完了】后面的阶段号"""
    out: list[str] = []
    for ln in reply.splitlines():
        if DONE_MARK in ln:
            out += _NUMS.findall(ln.split(DONE_MARK, 1)[1])
    return out


_HEAD = re.compile(r"^\s*(?:#+\s*)?\**\s*(.+?)\s*\**\s*[:：]?\s*\**\s*$")
_DID_HEADS = ("这一段做了什么", "这一轮做了什么", "这段做了什么", "做了什么", "改了什么", "本轮完成", "完成了什么")
_DECIDE_HEADS = ("替主人定的", "替你定的", "我替你定的", "替主人定了", "我定的", "自己定的")
_TESTS = re.compile(r"[^。；，,\n]*?(?:\d+\s*(?:个|项|条)[^。；\n]{0,12}?(?:测试|用例)|测试|tests?)[^。；\n]{0,24}?(?:全部通过|都通过|全过|通过|passed)")


def _bare(line: str) -> str:
    return re.sub(r"^\s*(?:[-*•]|\d+[.、)])\s*", "", line).replace("**", "").replace("`", "").strip()


def _inline_items(line: str, heads: tuple[str, ...]) -> list[str]:
    """「替主人定的：A；B」写在一行：冒号后面就是条目"""
    m = re.match(r"^(.+?)[:：](.*)$", _bare(line))
    if not m or not m.group(2).strip() or not any(m.group(1).strip().startswith(h) for h in heads):
        return []
    return [x.strip() for x in m.group(2).split("；") if x.strip()]


def section(reply: str, heads: tuple[str, ...]) -> list[str]:
    """回复里某个小标题下面的条目（到空行后的下一个标题为止），每条去掉列表符号和加粗"""
    lines = reply.splitlines()
    for i, ln in enumerate(lines):
        m = _HEAD.match(ln)
        if not m or not any(m.group(1).replace("**", "").strip().startswith(h) for h in heads):
            continue
        inline = _inline_items(ln, heads)
        if inline:
            return inline
        out: list[str] = []
        for x in lines[i + 1:]:
            if not x.strip():
                if out:
                    break
                continue
            if not re.match(r"^\s*(?:[-*•]|\d+[.、)])\s", x) and out and _HEAD.match(x) and len(x) < 40:
                break
            out.append(_bare(x))
        return [x for x in out if x]
    return []


def _first(text: str, n: int) -> str:
    t = re.split(r"(?<=[。；])", text, maxsplit=1)[0].rstrip("。；")
    return t if len(t) <= n else t[: n - 1] + "…"


def summary(reply: str) -> str:
    """开头那段话，去掉「阶段 N 做完了」这句，就是这一段的总结"""
    para: list[str] = []
    for x in reply.splitlines():
        if not x.strip():
            if para:
                break
            continue
        if x.lstrip().startswith(("#", "【", "|", "- ", "* ")) or x.strip().startswith("**") and x.strip().endswith("**"):
            if para:
                break
            continue
        para.append(x.strip())
    text = re.sub(r"^[^。]*?(?:做完了|完成了|已完成)[^。]*?。", "", "".join(para).replace("**", "").replace("`", "")).strip()
    return text if len(text) <= 160 else text[:159] + "…"


def did_what(reply: str) -> list[str]:
    """这一段做了什么：「做了什么」小节的条目；没有就取第一组带加粗小标题的条目"""
    items = section(reply, _DID_HEADS)
    if not items:
        lines = reply.splitlines()
        for i, x in enumerate(lines):
            if re.match(r"^\s*[-*•]\s+\*\*[^*]{1,12}\*\*", x):
                for y in lines[i:]:
                    if not re.match(r"^\s*[-*•]\s", y):
                        break
                    items.append(_bare(y))
                break
    return [_first(x, 80) for x in items[:5]]


def reported_tests(reply: str) -> list[str]:
    """队员自己报的测试结果，比如「9 个单元测试全部通过」"""
    out: list[str] = []
    for m in _TESTS.finditer(reply.replace("**", "")):
        t = _bare(m.group(0)).strip("，, ")
        if t and t not in out and len(t) <= 60:
            out.append(t)
    return out[:3]


def decided_in(reply: str) -> list[str]:
    return [_first(x, 120) for x in section(reply, _DECIDE_HEADS)[:6]]


def merge(old: list[dict], new: list[dict]) -> list[dict]:
    """重列计划：同号的段保留状态、提交号和测试，标题和验收按新的"""
    keep = {s["id"]: s for s in old}
    out = []
    for s in new:
        prev = keep.get(s["id"]) or {}
        out.append({**{"status": "todo", "commit": "", "checks": []},
                    **{k: prev[k] for k in KEEP if k in prev}, **s})
    return out


def apply_turn(stages: list[dict], done: list[str], *, stuck: bool, commit: str, checks: list[dict],
               did: list[str], tests: list[str], brief: str, now: int) -> list[dict]:
    """一轮收尾：标做完的段，记下这一轮做了什么、测试和提交；卡住就把在做的那段标卡住"""
    out = [dict(s) for s in stages]
    for s in out:
        if s["id"] in done and s.get("status") != "done":
            s.update(status="done", commit=commit, checks=checks, did=did, tests=tests, summary=brief, done_at=now,
                     rounds=max(1, int(s.get("rounds") or 0)), started_at=int(s.get("started_at") or 0) or now)
    if stuck:
        for s in out:
            if s.get("status") == "doing":
                s["status"] = "stuck"
                break
        return out
    for s in out:
        if s.get("status") == "doing":
            s["status"] = "todo"
    return out


def mark_doing(stages: list[dict], now: int) -> list[dict]:
    """开一轮：第一个没做完、没卡住的段标成在做，记一轮"""
    out = [dict(s) for s in stages]
    cur = next((s for s in out if s.get("status") == "doing"), None) \
        or next((s for s in out if s.get("status") == "todo"), None)
    if cur is None:
        return out
    cur["status"] = "doing"
    cur["rounds"] = int(cur.get("rounds") or 0) + 1
    cur["started_at"] = int(cur.get("started_at") or 0) or now
    return out


def fill_from_turns(d: dict, turns: dict[str, dict]) -> dict:
    """早先做完的段没记总结：按提交号找回那一轮的回复补上；替你定的事也从这些回复里补。turns: 提交号 → {content, at}"""
    stages, decided = [], list(d["decided"])
    known = {x["q"] for x in decided}
    for st in d["stages"]:
        t = turns.get(st.get("commit") or "")
        if st.get("status") != "done" or not t or st.get("summary") or st.get("did"):
            stages.append(st)
            continue
        stages.append({**st, "summary": summary(t["content"]), "did": did_what(t["content"]),
                       "tests": reported_tests(t["content"]), "done_at": int(st.get("done_at") or t["at"])})
        for q in decided_in(t["content"]):
            if q not in known:
                known.add(q)
                decided.append({"q": q, "a": "", "at": t["at"], "revised": ""})
    return {**d, "stages": stages, "decided": decided}


_KID_STATUS = {"done": "done", "failed": "stuck", "running": "doing", "waiting": "doing", "active": "doing"}


def from_dispatch(main: dict, kids: list[dict], names: dict[str, str]) -> dict:
    """Yip 派活拆出的几块当计划看：一块一段，验收标准、谁做的、退回几次、做完写了什么。撤掉的块不列。"""
    stages = []
    for i, k in enumerate(x for x in kids if x["status"] != "cancelled"):
        acc = k.get("accept") or []
        if isinstance(acc, str):
            try:
                acc = json.loads(acc or "[]")
            except ValueError:
                acc = [acc]
        status = _KID_STATUS.get(k["status"], "todo")
        result = str(k.get("result") or "")
        stages.append({
            "id": str(i + 1), "title": k["title"], "accept": "；".join(str(a) for a in acc)[:400],
            "status": status, "who": names.get(k.get("worker_id") or "", ""), "kid": k["id"],
            "sent_back": int(k.get("bounces") or 0),
            "started_at": int(k.get("created_at") or 0), "done_at": int(k.get("updated_at") or 0) if status == "done" else 0,
            "summary": summary(result) if status == "done" else "", "did": did_what(result) if status == "done" else [],
            "tests": reported_tests(result) if status == "done" else [],
        })
    return {"source": "dispatch", "title": main["title"], "stages": stages, "decided": [], "worker_id": "",
            "updated_at": int(main.get("updated_at") or 0)}


# ---------- 存取（I/O） ----------

def _file(pp: str) -> Path:
    return Path(pp) / ".yip" / "plan.json"


def load(pp: str) -> dict:
    f = _file(pp)
    try:
        d = json.loads(f.read_text("utf-8"))
    except (OSError, ValueError):
        d = {}
    stages = [{**st, "checks": codechange.tidy_checks(st.get("checks") or [])} for st in d.get("stages") or []]
    return {"source": "resident", "title": "", "stages": stages, "decided": list(d.get("decided") or []),
            "worker_id": str(d.get("worker_id") or ""), "updated_at": int(d.get("updated_at") or 0)}


def save(pp: str, d: dict) -> None:
    f = _file(pp)
    f.parent.mkdir(parents=True, exist_ok=True)
    d = {**d, "updated_at": db.now()}
    f.write_text(json.dumps(d, ensure_ascii=False, indent=2), "utf-8")
    events.publish("project_updated", {"path": pp})


def on_turn_start(pp: str) -> None:
    d = load(pp)
    if d["stages"]:
        d["stages"] = mark_doing(d["stages"], db.now())
        save(pp, d)


def on_turn_done(pp: str, wid: str, reply: str, *, said: str, ok: bool, commit: str, checks: list[dict]) -> None:
    """一轮做完：回复里有新计划就换上，再按【做完了】【卡住】标状态。
    said 是这一轮边干边说的话：队员常在开工前列【计划】，收尾回复里只报做完了哪段"""
    if not pp:
        return
    d = load(pp)
    new = parse_stages(reply) or parse_stages(said)
    if new:
        d["stages"] = merge(d["stages"], new)
        d["worker_id"] = wid
    if not d["stages"]:
        return
    from .autorun import STUCK_MARK
    d["stages"] = apply_turn(d["stages"], parse_done(reply), stuck=(not ok) or STUCK_MARK in reply,
                             commit=commit, checks=checks, did=did_what(reply), tests=reported_tests(reply),
                             brief=summary(reply), now=db.now())
    known = {x["q"] for x in d["decided"]}
    for q in decided_in(reply):  # 队员没走提问、直接写在回复里的「替主人定的」
        if q not in known:
            d["decided"].append({"q": q, "a": "", "at": db.now(), "revised": ""})
    save(pp, d)


def add_decided(pp: str, question: str, answer: str) -> None:
    d = load(pp)
    d["decided"].append({"q": question[:200], "a": answer[:120], "at": db.now(), "revised": ""})
    save(pp, d)


def revise(pp: str, index: int, text: str) -> str:
    """主人改一条替他定的事：记下改成什么，返回要交给队员的那句话"""
    d = load(pp)
    if not 0 <= index < len(d["decided"]):
        raise ValueError("没有这一条")
    item = d["decided"][index]
    item["revised"] = text.strip()[:200]
    save(pp, d)
    was = f"之前「{item['q']}」你按推荐选了「{item['a']}」" if item["a"] else f"之前你定的「{item['q']}」"
    return f"{was}，我改成：{item['revised']}。按这个调整，已经做了的相应改过来"
