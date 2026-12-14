# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""做完为止：驻场队员一轮做完、计划还没做完时，Yip 替主人说「接着做」，直到做完、卡住或到上限。

- 开关存在项目上（projects.autorun）；主人说「我去睡了」「全部做完」这类话也会打开。
- 开着时每轮给队员加一段规矩：一段一段往下做、不停下等确认、做完写【全部做完】、做不下去写【卡住】。
- 代码工程每轮做完提交一次（存档点），开跑前不是 git 仓库就先 init；出了问题能回到上一段。
- 队员的提问不等主人：按它推荐的先定，攒进「替你定的事」，停下时一起报。
- 开着时不让 Mac 闲置睡眠（awake）。
"""
from __future__ import annotations

import re
from pathlib import Path

from . import awake, codechange, db, events, plan, project, settings

MAX_ROUNDS = 30  # 防止计划写不完时一直转；一段一轮，30 段足够一夜
STALL_ROUNDS = 2  # 连着几轮没改动算卡住
DONE_MARK = "【全部做完】"
OFF = "你关掉了"
STUCK_MARK = "【卡住】"
CONTINUE = "按计划接着做下一段"
START = "开始做，一段一段做到完；之前问我的，按你推荐的定，写进回复里"
RULE = (
    "## 做完为止（主人不在）\n"
    "主人让你一口气做完，这段时间不会回消息：\n"
    "- 按你定的计划一段一段往下做；这一轮做完一段就收尾回复，Yip 会让你接着做下一段，不要停下来等确认\n"
    "- 拿不准的按你推荐的做，在回复里写「替主人定的：…」\n"
    "- 每段做完跑测试，过了再收尾\n"
    f"- 全部做完时，回复最后一行只写{DONE_MARK}；做不下去（缺权限、缺信息、反复失败）时最后一行写{STUCK_MARK}和原因\n"
    + plan.FORMAT
)
# 主人说了这些就当「我不在，做完为止」；只认明确的离开和「全部做完」，不认一句普通的「直接做」
_LEAVING = re.compile(
    r"睡(觉|了)|做完为止|一口气(做|干|写)|(不用|别|不要)(等|问)我|"
    r"(全部|所有|整个)[^，。,.!！?？]{0,6}(做|完成|开发|干|写)|(做|干|写|开发)(完|好)?(全部|所有)"
)

_GIT_ID = {"GIT_AUTHOR_NAME": "Yip", "GIT_AUTHOR_EMAIL": "yip@localhost",
           "GIT_COMMITTER_NAME": "Yip", "GIT_COMMITTER_EMAIL": "yip@localhost"}


def wants(text: str) -> bool:
    return bool(_LEAVING.search(text or ""))


def is_on(pp: str) -> bool:
    if not pp:
        return False
    row = db.q1("SELECT autorun FROM projects WHERE path=?", (pp,)) or {}
    return bool(row.get("autorun"))


def _state(main_id: str) -> dict:
    t = db.task(main_id) or {}
    st = t.get("autorun") or {}
    return st if isinstance(st, dict) else {}


def _save(main_id: str, st: dict) -> None:
    db.update("tasks", main_id, autorun=st)


def public(pp: str, main_id: str) -> dict:
    st = _state(main_id) if main_id else {}
    return {"on": is_on(pp), "rounds": int(st.get("rounds") or 0), "commits": int(st.get("commits") or 0),
            "decided": len(st.get("decided") or [])}


# ---------- 存档点（I/O） ----------

def _git_ready(root: Path) -> bool:
    """代码工程开跑前：不是 git 仓库就 init，并把开跑前的样子提交一次（init 过但一次都没提交的也补一次）"""
    if codechange.is_repo(root) and codechange._git(root, "rev-parse", "-q", "--verify", "HEAD") is not None:
        return True
    if not codechange.is_repo(root) and codechange._git(root, "init", "-q") is None:
        return False
    codechange.ensure_tmp(root)
    _commit(root, "开跑前的样子")
    return codechange.is_repo(root)


def _commit(root: Path, title: str) -> str:
    """有改动就提交一次，返回提交号；没改动返回空串"""
    if codechange._git(root, "add", "-A") is None:
        return ""
    if not (codechange._git(root, "status", "--porcelain") or "").strip():
        return ""
    named = (codechange._git(root, "config", "user.email") or "").strip()
    env = None if named else _GIT_ID
    if codechange._git(root, "commit", "-q", "-m", f"yip：{title[:60]}", env=env) is None:
        return ""
    return (codechange._git(root, "rev-parse", "--short", "HEAD") or "").strip()


def _is_code(pp: str) -> bool:
    return bool(pp) and project.project_kind(pp) == "code"


# ---------- 开关 ----------

def turn_on(pp: str, main_id: str) -> None:
    db.ex("UPDATE projects SET autorun=1 WHERE path=?", (pp,))
    awake.hold(pp)
    if main_id:
        st = _state(main_id)
        st.setdefault("rounds", 0)
        st.setdefault("commits", 0)
        st.setdefault("decided", [])
        st["stall"] = 0
        _save(main_id, st)
    if _is_code(pp):
        _git_ready(Path(pp))
    events.publish("project_updated", {"path": pp})


def turn_off(pp: str) -> None:
    db.ex("UPDATE projects SET autorun=0 WHERE path=?", (pp,))
    awake.release(pp)
    events.publish("project_updated", {"path": pp})


def reset_all() -> None:
    """服务重启：在跑的活都断了，开关一并关掉"""
    db.ex("UPDATE projects SET autorun=0")
    awake.release_all()


# ---------- 队员的提问 ----------

def pick(options: list[str]) -> str:
    """按队员推荐的选：标了「推荐」的那个，没标就第一个（Claude Code 约定推荐项放第一）"""
    for o in options:
        if "推荐" in o or "recommended" in o.lower():
            return o
    return options[0] if options else ""


def decide(pp: str, main_id: str, question: str, options: list[str]) -> str | None:
    """开着时不等主人：按推荐的先定，记一笔；关着返回 None，照常问"""
    if not is_on(pp):
        return None
    choice = pick(options) or "按你的判断"
    st = _state(main_id)
    st.setdefault("decided", []).append({"q": question[:200], "a": choice[:120]})
    _save(main_id, st)
    plan.add_decided(pp, question, choice)
    return choice


# ---------- 一轮做完 ----------

def checkpoint(pp: str, main_id: str, reply: str) -> str:
    """开着时每轮做完提交一次；返回提交号"""
    if not is_on(pp) or not _is_code(pp):
        return ""
    root = Path(pp)
    if not _git_ready(root):
        return ""
    st = _state(main_id)
    first = next((ln.strip(" #*-") for ln in reply.splitlines() if ln.strip(" #*-")), "")
    sha = _commit(root, f"第 {int(st.get('rounds') or 0) + 1} 轮 {first}")
    if sha:
        st["commits"] = int(st.get("commits") or 0) + 1
        _save(main_id, st)
    return sha


def strip_marks(reply: str) -> str:
    """给主人看的回复里去掉【全部做完】【卡住】这类给 Yip 看的标记"""
    out = (reply.replace(DONE_MARK, "").replace(STUCK_MARK, "卡住了：")
           .replace(plan.PLAN_MARK, "计划：").replace(plan.DONE_MARK, "做完了：阶段 ").rstrip())
    return out.removesuffix("卡住了：").rstrip() or reply


def verdict(st: dict, reply: str, changed: int, tokens: int, limit: int, code: bool) -> str:
    """接着做返回空串，停下返回原因（纯判断）"""
    tail = reply.strip().splitlines()[-3:] if reply.strip() else []
    for ln in tail:
        if DONE_MARK in ln:
            return "全部做完了"
        if STUCK_MARK in ln:
            why = ln.split(STUCK_MARK, 1)[1].strip(" ：:")
            return "卡住了" + (f"：{why}" if why else "")
    if code and int(st.get("stall") or 0) >= STALL_ROUNDS:
        return f"连着 {STALL_ROUNDS} 轮没有改动，像是卡住了"
    if int(st.get("rounds") or 0) >= MAX_ROUNDS:
        return f"跑满了 {MAX_ROUNDS} 轮"
    if limit and tokens >= limit:
        return f"这件事用的 Token 到了上限（{limit:,}）"
    return ""


def summary(reason: str, st: dict) -> str:
    lines = [f"做完为止停下了：{reason}；跑了 {int(st.get('rounds') or 0)} 轮"
             + (f"，存了 {int(st['commits'])} 个提交" if st.get("commits") else "")]
    decided = st.get("decided") or []
    if decided:
        lines.append("\n替你定的事：")
        lines += [f"- {d['q']} → {d['a']}" for d in decided]
    return "\n".join(lines)


async def after_turn(kid: dict, main: dict, changed: int) -> bool:
    """一轮正常做完、没有主人排队的话：接着做返回 True；停下就报一句、关开关，返回 False"""
    pp = main.get("project_path") or ""
    if not is_on(pp):
        return False
    st = _state(main["id"])
    st["rounds"] = int(st.get("rounds") or 0) + 1
    st["stall"] = 0 if changed else int(st.get("stall") or 0) + 1
    _save(main["id"], st)
    limit = 0 if settings.yip()["approval"] == "allow_all" else int(settings.yip().get("max_task_tokens") or 0)
    why = verdict(st, kid.get("result") or "", changed, int(kid.get("tokens_used") or 0), limit, _is_code(pp))
    if why:
        stop(pp, main["id"], why)
        return False
    from . import resident
    events.message(main["id"], "user", CONTINUE, project_path=pp, auto=True, round=st["rounds"] + 1)
    await resident.next_turn(main["id"], CONTINUE)
    return True


def stop(pp: str, main_id: str, reason: str) -> None:
    """关掉并报一句：为什么停、跑了几轮、替主人定了什么"""
    if not is_on(pp):
        return
    st = _state(main_id)
    turn_off(pp)
    if int(st.get("rounds") or 0) or st.get("decided") or reason != OFF:  # 一轮没跑就关掉：没什么可报的
        events.message(main_id, "assistant", summary(reason, st), project_path=pp, kind="autorun")
    _save(main_id, {})


async def kick(pp: str, main_id: str) -> bool:
    """队员闲着时点亮开关：马上开第一轮，不等主人再说一句"""
    from . import resident
    main = db.task(main_id) if main_id else None
    kid = resident.kid_of(main) if main else None
    if not kid or kid["status"] not in db.TERMINAL:
        return False
    events.message(main_id, "user", START, project_path=pp, auto=True, round=1)
    await resident.next_turn(main_id, START)
    return True
