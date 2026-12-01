# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""长期目标：一个目录 + 路径 + 复盘节奏（界面稿 docs/视觉对比/v13-长期目标.html）。

- 状态：draft 没定下来 / active 进行中 / paused 已暂停 / done 已完成。一个目录同一时间只挂一个没完成的目标。
- 两种：achieve 达成型（阶段 + 检查点 + 指标）、maintain 维持型（节奏 + 指标 + 规矩）。
- 定目标：在主对话或目录对话里就地问（最多三问，含「放在哪个目录」），出草案，点「就按这个」才生效。
- 指标：source 你报 you / Yip 查 yip；mode 累积 cumulative（按日子插值出「这时计划」）/ 定额 quota（每期固定数）。
- 复盘：在目标目录的对话里放一条分隔线；有「你报」的指标问一次，第二天没回记「这次没报数」；全是「Yip 查」的直接派活。
老目标（没挂目录）照旧：到点起一件事，把前情带进去。
"""
from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
from pathlib import Path

from . import automation, context_file, db, events, llm, memory, settings

STATUSES = ("draft", "active", "paused", "done")
OPEN = ("draft", "active", "paused")  # 占着目录的状态
TICK = 60
MAX_ASKS = 3
DRAFT_TTL = 2 * 3600 * 1000  # 定目标问到一半，两小时没接着说就不再拦主人的话
MISS_AFTER = 24 * 3600 * 1000
GO = re.compile(r"^(?:好|行|可以|就按这个|就这样|就这么办|没问题|ok|OK|好的|开始吧|定了)[吧啊呀！!。.～~]*$")
SIGNAL = re.compile(r"(?:\d+|[一二两三四五六七八九十半])\s*(?:个)?(?:月|周|星期|年)(?:内|之内|以内|里)?.{0,12}"
                    r"(?:做到|达到|考下|考过|减|涨|提高|提升|练到|读完|写完|拿下)|坚持|长期跟进|持续跟进|长期目标|一直盯|每周盯")


# ---------- 读 ----------
def _ms(d: dt.datetime | None) -> int | None:
    return int(d.timestamp() * 1000) if d else None


def _day(s) -> dt.date | None:
    if isinstance(s, dt.date):
        return s
    try:
        return dt.date.fromisoformat(str(s)[:10])
    except (TypeError, ValueError):
        return None


def _today() -> dt.date:
    return dt.date.today()


def _num(x) -> float | None:
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def fmt(v: float | None, unit: str = "") -> str:
    if v is None:
        return "—"
    s = str(int(round(v))) if abs(v - round(v)) < 0.05 or abs(v) >= 100 else f"{v:.1f}"
    if not unit:
        return s
    return f"{s}{unit}" if unit in ("%", "‰") else f"{s} {unit}"


def checkins(gid: str, limit: int = 30) -> list[dict]:
    rows = db.q("SELECT * FROM goal_checkins WHERE goal_id=? ORDER BY id DESC LIMIT ?", (gid, limit))
    for r in rows:
        for k in ("vals", "adjust", "ticks"):
            if isinstance(r.get(k), str):
                try:
                    r[k] = json.loads(r[k])
                except ValueError:
                    r[k] = {} if k == "vals" else []
    return rows


def stage_start(g: dict, i: int) -> dt.date:
    st = g.get("path") or []
    if i > 0:
        prev = _day(st[i - 1].get("until"))
        if prev:
            return prev
    return dt.datetime.fromtimestamp(g["started_at"] / 1000).date()


def current_stage(g: dict) -> int | None:
    """第一个还有没勾的检查点的阶段；都勾完了就是最后一段。"""
    st = g.get("path") or []
    if not st:
        return None
    for i, s in enumerate(st):
        if any(not c.get("done") for c in s.get("checks") or []) or not s.get("checks"):
            if not s.get("done"):
                return i
    return len(st) - 1


def _values(gid: str, name: str) -> list[tuple[dt.date, float]]:
    out = []
    for r in reversed(checkins(gid, 200)):
        v = _num((r.get("vals") or {}).get(name))
        if v is not None:
            out.append((dt.datetime.fromtimestamp(r["created_at"] / 1000).date(), v))
    return out


def plan_value(g: dict, m: dict, today: dt.date | None = None) -> float | None:
    """这时计划多少。定额：每期固定数；累积：本段起点值到本段目标值按日子插值。"""
    today = today or _today()
    if m.get("mode") == "quota":
        return _num(m.get("target"))
    st = g.get("path") or []
    i = current_stage(g)
    vals = _values(g["id"], m["name"])
    if i is None:
        s0 = dt.datetime.fromtimestamp(g["started_at"] / 1000).date()
        e0 = _day(g.get("deadline")) or s0
        tgt, start_v = _num(m.get("target")), _num(m.get("start"))
    else:
        s0, e0 = stage_start(g, i), _day(st[i].get("until"))
        tgts = st[i].get("targets") or {}
        tgt = _num(tgts.get(m["name"]))
        if tgt is None and i == len(st) - 1:
            tgt = _num(m.get("target"))
        start_v = _num((st[i].get("start") or {}).get(m["name"]))
        if start_v is None and i == 0:  # 第一段：从指标起点算
            start_v = _num(m.get("start"))
        if start_v is None:  # 没设本段起点：上一段最后报的数，再不行本段第一次报的数，再不行指标起点
            inside = [v for d, v in vals if d >= s0]
            before = [v for d, v in vals if d < s0]
            start_v = before[-1] if before else (inside[0] if inside else _num(m.get("start")))
    if tgt is None or start_v is None or not e0:
        return None
    span = max(1, (e0 - s0).days)
    frac = min(1.0, max(0.0, (today - s0).days / span))
    return start_v + (tgt - start_v) * frac


def metric_view(g: dict) -> list[dict]:
    out = []
    for m in g.get("metrics") or []:
        vals = _values(g["id"], m["name"])
        last = vals[-1][1] if vals else _num(m.get("start"))
        plan = plan_value(g, m)
        behind = None
        if last is not None and plan is not None:
            up = (_num(m.get("target")) or 0) >= (_num(m.get("start")) or 0)
            behind = (last < plan * 0.97) if up else (last > plan * 1.03)
        out.append({**m, "last": last, "plan": plan, "behind": bool(behind),
                    "last_text": fmt(last, m.get("unit", "")), "plan_text": fmt(plan, m.get("unit", "")),
                    "series": [v for _, v in vals[-12:]]})
    return out


def stage_view(g: dict) -> dict:
    st = g.get("path") or []
    i = current_stage(g)
    if i is None:
        return {"index": None}
    end = _day(st[i].get("until"))
    left = (end - _today()).days if end else None
    segs = []
    for k, s in enumerate(st):
        if k < i:
            segs.append(1.0)
        elif k > i:
            segs.append(0.0)
        else:
            a, b = stage_start(g, k), _day(s.get("until"))
            segs.append(min(1.0, max(0.05, (_today() - a).days / max(1, ((b or a) - a).days))) if b else 0.5)
    return {"index": i, "title": st[i].get("title", ""), "left": left, "segs": segs}


def _parse(r: dict) -> dict:
    for k, dflt in (("path", []), ("metrics", []), ("draft", {}), ("rules", [])):
        v = r.get(k)
        if isinstance(v, str):
            try:
                v = json.loads(v)
            except ValueError:
                v = dflt
        r[k] = v if v is not None else dflt
    return r


def _enrich(r: dict | None) -> dict | None:
    if not r:
        return None
    r = _parse(dict(r))
    rule = r.get("rule") if isinstance(r.get("rule"), dict) else None
    days = max(1, int((db.now() - r["started_at"]) // (86400 * 1000)) + 1)
    jobs = db.q("SELECT id, title, status, updated_at, note FROM tasks WHERE parent_id IS NULL AND goal_id=? ORDER BY created_at DESC LIMIT 10",
                (r["id"],))
    arts = db.q(
        "SELECT a.id, a.name, a.kind, a.path, a.created_at FROM artifacts a "
        "JOIN tasks t ON a.main_id = t.id WHERE t.goal_id=? ORDER BY a.id DESC LIMIT 12",
        (r["id"],),
    )
    mems = db.q("SELECT id, kind, content, created_at FROM memories WHERE goal_id=? ORDER BY id DESC LIMIT 12",
                (r["id"],))
    recent = checkins(r["id"], 8)
    return {
        **r,
        "rule": rule,
        "when": automation.describe(rule) if rule else "",
        "days": days,
        "jobs": jobs,
        "artifacts": arts,
        "memories": mems,
        "job_count": len(jobs),
        "stage": stage_view(r),
        "metric_view": metric_view(r),
        "blocks": [c.get("level") or ("miss" if c.get("missed") else "some") for c in reversed(recent) if c.get("kind") == "review"],
        "last_note": next((c.get("note") for c in recent if c.get("note") and c.get("kind") == "review"), "") or r.get("progress_note") or "",
        "owned": owned_dir(r.get("project_path") or ""),
        "missing": ((r.get("draft") or {}).get("awaiting") or {}).get("q", "") if r.get("status") == "draft" else "",
    }


def listing(status: str = "") -> list[dict]:
    if status in STATUSES:
        rows = db.q("SELECT * FROM goals WHERE status=? ORDER BY updated_at DESC", (status,))
    else:
        rows = db.q("SELECT * FROM goals ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'draft' THEN 1 "
                    "WHEN 'paused' THEN 2 ELSE 3 END, updated_at DESC")
    return [_enrich(r) for r in rows]


def get(gid: str) -> dict | None:
    return _enrich(db.q1("SELECT * FROM goals WHERE id=?", (gid,)))


def for_project(pp: str) -> dict | None:
    """这个目录挂着的、没完成的目标。"""
    if not pp:
        return None
    r = db.q1("SELECT * FROM goals WHERE project_path=? AND status IN ('draft','active','paused') "
              "ORDER BY CASE status WHEN 'active' THEN 0 WHEN 'paused' THEN 1 ELSE 2 END, updated_at DESC LIMIT 1", (pp,))
    return _enrich(r)


def active_id(pp: str) -> str | None:
    r = db.q1("SELECT id FROM goals WHERE project_path=? AND status IN ('active','paused') LIMIT 1", (pp,)) if pp else None
    return r["id"] if r else None


def dir_of(gid: str) -> str:
    r = db.q1("SELECT project_path FROM goals WHERE id=?", (gid,)) or {}
    return r.get("project_path") or ""


def brief(pp: str) -> str:
    """给目录对话、队员看的目标摘要。"""
    g = for_project(pp)
    if not g or g["status"] == "draft":
        return ""
    lines = [f"这个项目挂着长期目标「{g['title']}」：{g['target']}"]
    sv = g["stage"]
    if sv.get("index") is not None:
        s = g["path"][sv["index"]]
        todo = [c["text"] for c in s.get("checks") or [] if not c.get("done")]
        lines.append(f"当前阶段：{s.get('title')}（到 {s.get('until')}）" + (f"；还没做到：{'；'.join(todo)}" if todo else ""))
    for m in g["metric_view"]:
        lines.append(f"指标 {m['name']}：最近 {m['last_text']}，这时计划 {m['plan_text']}")
    if g.get("rules"):
        lines.append("规矩：" + "；".join(g["rules"]))
    return "\n".join(lines)


# ---------- 写 ----------
def _occupied(pp: str, exclude: str = "") -> bool:
    return bool(pp) and bool(db.q1("SELECT id FROM goals WHERE project_path=? AND status IN ('active','paused') AND id<>?",
                                   (pp, exclude)))


def _norm_path(st) -> list[dict]:
    out = []
    for s in st or []:
        if not isinstance(s, dict):
            continue
        checks = []
        for c in s.get("checks") or []:
            if isinstance(c, str):
                checks.append({"text": c, "done": False})
            elif isinstance(c, dict) and c.get("text"):
                checks.append({"text": str(c["text"]), "done": bool(c.get("done"))})
        out.append({"title": str(s.get("title") or "")[:20], "until": str(s.get("until") or "")[:10], "checks": checks,
                    "targets": {k: v for k, v in (s.get("targets") or {}).items() if _num(v) is not None},
                    "start": s.get("start") or {}, "done": bool(s.get("done"))})
    return out


def _norm_metrics(ms) -> list[dict]:
    out = []
    for m in ms or []:
        if not isinstance(m, dict) or not m.get("name"):
            continue
        out.append({"name": str(m["name"])[:16], "unit": str(m.get("unit") or "")[:6],
                    "source": "yip" if m.get("source") == "yip" else "you",
                    "mode": "quota" if m.get("mode") == "quota" else "cumulative",
                    "start": _num(m.get("start")), "target": _num(m.get("target"))})
    return out


def save(body: dict, gid: str | None = None) -> dict:
    title = str(body.get("title") or "").strip()[:32]
    target = str(body.get("target") or "").strip()
    if not target:
        raise ValueError("写清楚要持续跟进什么目标")
    if not title:
        title = target.split("，")[0].split("。")[0][:16].strip() or "长期目标"
    status = str(body.get("status") or "active")
    if status not in STATUSES:
        status = "active"
    raw_rule = body.get("rule")
    rule = automation.validate(raw_rule) if isinstance(raw_rule, dict) and raw_rule.get("type") else None
    nxt = _ms(automation.next_time(rule, dt.datetime.now())) if rule and status == "active" else None
    note = str(body.get("progress_note") or "").strip()[:500]
    pp = str(body.get("project_path") or "")
    if pp and status in ("active", "paused") and _occupied(pp, gid or ""):
        raise ValueError("这个项目已经挂着一个目标了")
    extra = {k: body[k] for k in ("kind", "deadline") if k in body}
    if "path" in body:
        extra["path"] = _norm_path(body["path"])
    if "metrics" in body:
        extra["metrics"] = _norm_metrics(body["metrics"])
    if "rules" in body:
        extra["rules"] = [str(x) for x in body.get("rules") or []][:6]
    now = db.now()
    if gid:
        if not db.q1("SELECT id FROM goals WHERE id=?", (gid,)):
            raise ValueError("目标不存在")
        db.update("goals", gid, title=title, target=target, status=status, rule=rule,
                  progress_note=note, next_review_at=nxt, updated_at=now, **({"project_path": pp} if pp else {}), **extra)
    else:
        gid = db.new_id("g")
        db.insert("goals", id=gid, title=title, target=target, status=status, rule=rule,
                  progress_note=note, started_at=now, last_review_at=None, next_review_at=nxt,
                  last_job=None, updated_at=now, project_path=pp, **extra)
    events.publish("goal", {"id": gid})
    return get(gid)


def set_status(gid: str, status: str) -> dict:
    if status not in STATUSES:
        raise ValueError("状态不对")
    row = db.q1("SELECT * FROM goals WHERE id=?", (gid,))
    if not row:
        raise ValueError("目标不存在")
    rule = row.get("rule") if isinstance(row.get("rule"), dict) else None
    nxt = _ms(automation.next_time(rule, dt.datetime.now())) if rule and status == "active" else None
    db.update("goals", gid, status=status, next_review_at=nxt, updated_at=db.now(),
              **({"review_open": None} if status != "active" else {}))
    events.publish("goal", {"id": gid})
    return get(gid)


def owned_dir(pp: str) -> bool:
    """这个目录是不是 Yip 为目标新建的（工作文件夹/目标/ 下面）。"""
    if not pp:
        return False
    try:
        return Path(pp).resolve().parent == (settings.workspace() / "目标").resolve()
    except OSError:
        return False


def _trash() -> Path:
    import os
    return Path(os.environ.get("SA_TRASH") or Path.home() / ".Trash")


def remove(gid: str) -> dict:
    """删目标。Yip 新建的目录整个清掉（对话、事、目录列表，文件夹移到废纸篓）；主人自己挂的目录只删目标的卡片。
    返回 {"dir": 目录, "trashed": 移到废纸篓的位置或空}；调用方先停掉这个目录里还在跑的事。"""
    import shutil
    row = db.q1("SELECT project_path FROM goals WHERE id=?", (gid,)) or {}
    pp = row.get("project_path") or ""
    db.ex("DELETE FROM goals WHERE id=?", (gid,))
    db.ex("DELETE FROM goal_checkins WHERE goal_id=?", (gid,))
    db.ex("DELETE FROM messages WHERE json_extract(meta,'$.goal_id')=?", (gid,))
    db.ex("UPDATE memories SET goal_id=NULL WHERE goal_id=?", (gid,))
    trashed = ""
    if pp and owned_dir(pp):
        mains = [r["id"] for r in db.q("SELECT id FROM tasks WHERE parent_id IS NULL AND project_path=?", (pp,))]
        for mid in mains:
            for k in db.children(mid):
                for t in ("task_events", "approvals", "task_queue"):
                    db.ex(f"DELETE FROM {t} WHERE task_id=?", (k["id"],))
            db.ex("DELETE FROM task_events WHERE task_id=?", (mid,))
            db.ex("DELETE FROM decisions WHERE task_id=?", (mid,))
            db.ex("DELETE FROM artifacts WHERE main_id=?", (mid,))
            db.ex("DELETE FROM tasks WHERE id=? OR parent_id=?", (mid, mid))
        db.ex("DELETE FROM messages WHERE project_path=?", (pp,))
        db.ex("DELETE FROM projects WHERE path=?", (pp,))
        src = Path(pp)
        if src.is_dir():
            dst = _trash() / src.name
            n = 1
            while dst.exists():
                n += 1
                dst = _trash() / f"{src.name} {n}"
            try:
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
                trashed = str(dst)
            except OSError:
                trashed = ""
    else:
        db.ex("UPDATE tasks SET goal_id=NULL WHERE goal_id=?", (gid,))
    events.publish("goal", {"id": gid, "deleted": True})
    events.publish("project_updated", {"path": pp})
    return {"dir": pp, "trashed": trashed}


def set_check(gid: str, si: int, ci: int, done: bool) -> dict:
    g = get(gid)
    if not g:
        raise ValueError("目标不存在")
    st = g["path"]
    try:
        st[si]["checks"][ci]["done"] = bool(done)
    except (IndexError, KeyError, TypeError) as e:
        raise ValueError("没有这条检查点") from e
    db.update("goals", gid, path=st, updated_at=db.now())
    events.publish("goal", {"id": gid})
    return get(gid)


# ---------- 定目标 ----------
DRAFT_PROMPT = """你在帮主人把一个长期目标定下来。今天是 {today}（{weekday}）。
主人的原话：{text}
已经问过的：
{qa}
还能再问 {left} 个问题（「放在哪个目录」另外问，不用你问）。

先看还缺不缺决定路径的关键信息：做到什么样算完成（尽量能量化）、期限、现在的起点、每周能投入多少。话里有的不问。
缺而且还能问：返回 {{"ask": {{"q": "一句短问题，不超过 14 个字", "options": ["2 到 4 个贴合现实的选项"]}}}}
不缺或问够了：返回草案 {{"draft": {{...}}}}，问不到的按稳妥假设填，写进 assumed。
如果主人最新这句话跟定这个目标无关（在说别的事），返回 {{"off_topic": true}}。

草案格式：
{{"title": "不超过 12 个字的目标名", "kind": "achieve 有终点 / maintain 没终点只有节奏",
  "end": "终点一句话，能核对", "deadline": "YYYY-MM-DD，维持型留空",
  "stages": [{{"title": "不超过 6 个字", "until": "YYYY-MM-DD", "checks": ["2 到 3 条能核对的检查点"], "targets": {{"指标名": 本段末的数}}}}],
  "metrics": [{{"name": "指标名", "unit": "单位，如 % / 人 / 篇 / 道 / 斤", "source": "you 要主人报 / yip 你自己能查或能数",
               "mode": "cumulative 越积越多或慢慢变化的量 / quota 每期固定要做的量", "start": 起点数或 null, "target": 终点数或每期定额}}],
  "rule": {{"type": "weekly", "time": "21:00", "days": [7]}},
  "rules": ["维持型才写：查什么、不查什么"],
  "first_step": "今天就能做的一件事，一句话",
  "assumed": ["你替主人定的项，从 end / deadline / rule / metrics 里挑"]}}
达成型 3 到 5 段，维持型 stages 为空。指标 1 到 3 个。只返回 JSON。"""


def _qa_text(d: dict) -> str:
    return "\n".join(f"- 问：{x['q']} 答：{x['a']}" for x in d.get("qa") or []) or "（还没问）"


def _fallback_draft(text: str) -> dict:
    """没配模型：按原话粗排一个一段的路径，主人点开再改。"""
    months = re.search(r"(\d+|[一二两三四五六]|半)\s*个?月", text)
    nmap = {"一": 1, "二": 2, "两": 2, "三": 3, "四": 4, "五": 5, "六": 6, "半": 0.5}
    n = (nmap.get(months.group(1)) or _num(months.group(1)) or 1) if months else 1
    maintain = bool(re.search(r"每周|每天|持续|盯|跟踪", text)) and not months
    until = (_today() + dt.timedelta(days=int(30 * n))).isoformat()
    title = re.sub(r"^(我想|我要|帮我|想要|希望)", "", text).strip("。！ ")[:12] or "长期目标"
    return {"title": title, "kind": "maintain" if maintain else "achieve", "end": text.strip(),
            "deadline": "" if maintain else until,
            "stages": [] if maintain else [{"title": "推进", "until": until, "checks": [text.strip()[:40]], "targets": {}}],
            "metrics": [], "rule": {"type": "weekly", "time": "21:00", "days": [7]}, "rules": [],
            "first_step": f"把「{title}」拆成这周能做的三件事，写进 计划.md", "assumed": ["rule"]}


def _dir_options(text: str, title: str) -> list[dict]:
    """「放在哪」的选项：最近打开的目录里名字像的排前面，已挂目标的不给选；最后是新建。"""
    from . import project
    words = set(re.findall(r"[一-鿿]|[A-Za-z]+", text + title))
    cand = []
    for p in project.list_projects(20):
        if _occupied(p["path"]):
            continue
        score = sum(1 for ch in set(re.findall(r"[一-鿿]|[A-Za-z]+", p["name"])) if ch in words)
        if score >= 2:
            cand.append((score, p))
    cand.sort(key=lambda x: -x[0])
    out = [{"label": _home(p["path"]), "path": p["path"]} for _, p in cand[:2]]
    out.append({"label": f"新建 目标/{_safe(title)}", "path": "new"})
    return out


def _home(p: str) -> str:
    return re.sub(r"^/Users/[^/]+", "~", p)


def _safe(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "", name).strip()[:24] or "长期目标"


def ready(pp: str) -> None:
    """目标用的目录打开并配好：Yip 新建或主人选的目录，按自动识别的类型配，不再弹设定卡。"""
    from . import project
    info = project.open_project(pp)["project"]
    if not info.get("configured"):
        project.configure_project(pp, "auto", info.get("recommended_squad") or [])


def _say(d: dict, content: str, **meta) -> dict:
    return events.message(None, "assistant", content, project_path=d.get("scope") or "", **meta)


def guess(text: str) -> dict:
    """新建目标弹窗：按一句话猜名字和类型（有终点 / 只有节奏）。"""
    t = (text or "").strip()
    name = re.sub(r"^(我想|我要|帮我|想要|希望|争取)", "", t).strip("。！ ")
    name = re.split(r"[，。,!！?？；;]", name)[0][:16] or "长期目标"
    maintain = bool(re.search(r"每周|每天|每月|持续|坚持|一直|盯|跟踪|保持", t)) and not re.search(
        r"(?:\d+|[一二两三四五六七八九十半])\s*个?(?:月|周|年)(?:内|之内|以内)|年底|月底|之前|前考|考下|达到|做到", t)
    return {"name": name, "kind": "maintain" if maintain else "achieve"}


async def start_draft(text: str, *, scope: str = "", dir_path: str = "", from_auto: int | None = None,
                      name: str = "", kind: str = "") -> dict:
    """开始定一个目标：建 draft，问第一句或直接出草案。scope 是对话所在的项目（主对话为空）。
    name、kind 是新建弹窗里主人看过或改过的，草案沿用，不再让模型另起。"""
    now = db.now()
    gid = db.new_id("g")
    title = (name or "").strip()[:16] or re.sub(r"^(我想|我要|帮我|想要|希望)", "", text).strip("。！ ")[:12] or "长期目标"
    d = {"scope": scope, "text": text, "qa": [], "dir": dir_path or "", "awaiting": None, "proposal": None,
         "live": True, "at": now, "from_auto": from_auto, "name": (name or "").strip()[:16],
         "kind": kind if kind in ("achieve", "maintain") else ""}
    db.insert("goals", id=gid, title=title, target=text, status="draft", rule=None, progress_note="", started_at=now,
              last_review_at=None, next_review_at=None, last_job=None, updated_at=now, project_path=dir_path or "",
              draft=d, path=[], metrics=[])
    events.publish("goal", {"id": gid})
    await _step(gid)
    return get(gid)


async def _step(gid: str, latest: str = "") -> bool:
    """往前走一步：还缺信息就问，问够了出草案；返回 False 表示这句话跟目标无关。"""
    g = get(gid)
    d = g["draft"]
    asked = len(d.get("qa") or [])
    left = MAX_ASKS - asked - (0 if d.get("dir") else 1)
    prop = d.get("proposal")
    if not prop:
        got: dict = {}
        if llm.configured():
            try:
                got = await llm.chat_json([{"role": "user", "content": DRAFT_PROMPT.format(
                    today=_today().isoformat(), weekday="周" + "一二三四五六日"[_today().weekday()],
                    text=d["text"], qa=_qa_text(d), left=max(0, left))}], fast=True, timeout=60)
            except Exception:  # noqa: BLE001
                got = {}
        if got.get("off_topic") and latest:
            return False
        if got.get("ask") and left > 0 and isinstance(got["ask"], dict) and got["ask"].get("q"):
            a = got["ask"]
            opts = [str(x)[:30] for x in (a.get("options") or [])][:4]
            d["awaiting"] = {"q": str(a["q"])[:30], "options": opts, "type": "info"}
            _save_draft(gid, d)
            if not asked and not latest and not d.get("scope"):
                _say(d, "这个按长期目标跟，先问几句", kind="chat")
            _say(d, d["awaiting"]["q"], kind="goal_ask", goal_id=gid, options=opts)
            return True
        prop = got.get("draft") if isinstance(got.get("draft"), dict) else _fallback_draft(d["text"])
        if d.get("name"):
            prop["title"] = d["name"]
        if d.get("kind"):
            prop["kind"] = d["kind"]
        d["proposal"] = prop
    if not d.get("dir"):
        opts = _dir_options(d["text"], prop.get("title") or g["title"])
        d["awaiting"] = {"q": "放在哪个项目", "options": [o["label"] for o in opts], "paths": [o["path"] for o in opts],
                         "type": "dir"}
        _save_draft(gid, d)
        _say(d, "放在哪个项目", kind="goal_ask", goal_id=gid, options=d["awaiting"]["options"])
        return True
    d["awaiting"] = None
    _save_draft(gid, d, title=str(prop.get("title") or g["title"])[:16])
    _say(d, str(prop.get("title") or g["title"]), kind="goal_draft", goal_id=gid, proposal=prop,
         dir=_home(d["dir"]) if d["dir"] != "new" else f"新建 目标/{_safe(prop.get('title') or g['title'])}")
    return True


def _save_draft(gid: str, d: dict, **extra) -> None:
    d["at"] = db.now()
    db.update("goals", gid, draft=d, updated_at=db.now(), **extra)
    events.publish("goal", {"id": gid})


def live_draft(scope: str) -> dict | None:
    """这个对话里正在定、还在等主人回话的目标。"""
    for r in db.q("SELECT * FROM goals WHERE status='draft' ORDER BY updated_at DESC LIMIT 5"):
        d = _parse(dict(r)).get("draft") or {}
        if d.get("live") and (d.get("scope") or "") == (scope or "") and db.now() - int(d.get("at") or 0) < DRAFT_TTL:
            return _enrich(r)
    return None


def _pick_option(text: str, options: list[str]) -> int | None:
    t = text.strip().rstrip("。")
    m = re.match(r"^(?:选)?\s*([1-9])\s*$", t)
    if m and int(m.group(1)) <= len(options):
        return int(m.group(1)) - 1
    for i, o in enumerate(options):
        if t == o or (len(t) >= 2 and (t in o or o in t)):
            return i
    return None


async def draft_answer(g: dict, text: str, start) -> bool:
    """主人在定目标时说的话：答问题、改草案、点头；跟目标无关就放手，返回 False。"""
    d = g["draft"]
    aw = d.get("awaiting")
    if aw and aw.get("type") == "dir":
        i = _pick_option(text, aw.get("options") or [])
        path = ""
        if i is not None:
            path = (aw.get("paths") or [])[i]
        elif re.match(r"^[~/]", text.strip()):
            from . import project
            try:
                path = str(project.resolve_project(text.strip()))
            except ValueError:
                _say(d, "这个文件夹找不到，换一个或者选上面的", kind="chat")
                return True
        else:
            _release(g)
            return False
        if path != "new" and _occupied(path, g["id"]):
            _say(d, "这个项目已经挂着一个目标了，换一个", kind="chat")
            return True
        d["dir"] = path
        d["qa"].append({"q": aw["q"], "a": text.strip()})
        _save_draft(g["id"], d)
        await _step(g["id"])
        return True
    if aw:
        d["qa"].append({"q": aw["q"], "a": text.strip()})
        d["awaiting"] = None
        _save_draft(g["id"], d)
        ok = await _step(g["id"], latest=text)
        if not ok:
            d["qa"].pop()
            d["awaiting"] = aw
            _save_draft(g["id"], d)
            _release(g)
        return ok
    if d.get("proposal"):
        if GO.match(text.strip()):
            await confirm(g["id"], start)
            return True
        return await _revise(g, text)
    return False


REVISE_PROMPT = """主人在改一个长期目标的草案。今天是 {today}。
草案：{prop}
主人说：{text}
如果这句话是在改草案，按主人说的改完返回 {{"draft": 改后的完整草案，格式不变}}；跟草案无关返回 {{"off_topic": true}}。只返回 JSON。"""


async def _revise(g: dict, text: str) -> bool:
    d = g["draft"]
    if not llm.configured():
        _release(g)
        return False
    try:
        got = await llm.chat_json([{"role": "user", "content": REVISE_PROMPT.format(
            today=_today().isoformat(), prop=json.dumps(d["proposal"], ensure_ascii=False), text=text)}],
            fast=True, timeout=60)
    except Exception:  # noqa: BLE001
        got = {}
    if not isinstance(got.get("draft"), dict):
        _release(g)
        return False
    d["proposal"] = got["draft"]
    _save_draft(g["id"], d)
    await _step(g["id"])
    return True


def _release(g: dict) -> None:
    d = g["draft"]
    d["live"] = False
    db.update("goals", g["id"], draft=d, updated_at=db.now())
    events.publish("goal", {"id": g["id"]})


async def resume(gid: str) -> dict:
    """看板上点「接着定」：把这个目标重新接到它的对话里，接着问或再出一次草案。"""
    g = get(gid)
    if not g or g["status"] != "draft":
        raise ValueError("这个目标已经定下来了")
    d = g["draft"]
    for other in db.q("SELECT id FROM goals WHERE status='draft' AND id<>?", (gid,)):
        og = get(other["id"])
        if og and (og["draft"].get("scope") or "") == (d.get("scope") or "") and og["draft"].get("live"):
            _release(og)
    d["live"] = True
    aw = d.get("awaiting")
    _save_draft(gid, d)
    if aw:
        _say(d, aw["q"], kind="goal_ask", goal_id=gid, options=aw.get("options") or [])
    else:
        await _step(gid)
    return get(gid)


async def confirm(gid: str, start) -> dict:
    """「就按这个」：建目录、生效、排复盘、派第一步。"""
    from . import project
    g = get(gid)
    if not g or g["status"] != "draft":
        raise ValueError("这个目标已经定下来了")
    d = g["draft"]
    prop = d.get("proposal") or _fallback_draft(d["text"])
    if d.get("name"):
        prop["title"] = d["name"]
    if d.get("kind"):
        prop["kind"] = d["kind"]
    title = str(prop.get("title") or g["title"])[:16]
    pp = d.get("dir") or ""
    if not pp or pp == "new":
        root = settings.workspace() / "目标" / _safe(title)
        root.mkdir(parents=True, exist_ok=True)
        pp = str(root.resolve())
    if _occupied(pp, gid):
        raise ValueError("这个项目已经挂着一个目标了")
    ready(pp)
    try:
        rule = automation.validate(prop.get("rule") or {})
    except (ValueError, TypeError):
        rule = {"type": "weekly", "time": "21:00", "days": [7]}
    kind = "maintain" if prop.get("kind") == "maintain" else "achieve"
    if d.get("from_auto"):  # 定时任务转过来的：它的时间变成复盘节奏，原来那条不再单独存在
        a = automation.get(int(d["from_auto"]))
        if a:
            rule = a["rule"]
            automation.remove(a["id"])
    now = db.now()
    nxt = _ms(automation.next_time(rule, dt.datetime.now()))
    d["live"] = False
    db.update("goals", gid, title=title, target=str(prop.get("end") or d["text"]), status="active", kind=kind,
              deadline=str(prop.get("deadline") or ""), path=_norm_path(prop.get("stages")),
              metrics=_norm_metrics(prop.get("metrics")), rules=[str(x) for x in prop.get("rules") or []][:6],
              rule=rule, project_path=pp, started_at=now, next_review_at=nxt, draft=d, updated_at=now)
    step = str(prop.get("first_step") or "").strip()
    _say(d, "建好了" + ("，第一步派出去了" if step else ""), kind="goal_card", goal_id=gid, dir=pp)
    if step and start:
        job = start(step, f"第一步：{step}", gid, pp)
        db.update("goals", gid, last_job=job["id"])
    events.publish("goal", {"id": gid})
    return get(gid)


# ---------- 复盘 ----------
def context_prompt(g: dict) -> str:
    """老目标（没挂目录）的复盘提示词：首次先对齐出计划，之后基于计划复盘推进。"""
    parts = [f"【长期目标：{g['title']}（已持续第 {g['days']} 天）】\n目标：{g['target']}"]
    if g.get("progress_note"):
        parts.append(f"当前计划与进展：{g['progress_note']}")
    if g.get("memories"):
        parts.append("已记下的条件与进展：\n" + "\n".join(f"- {m['content']}" for m in g["memories"][:6]))
    if g.get("artifacts"):
        names = "、".join(a["name"] for a in g["artifacts"][:4])
        parts.append(f"已有文档：{names}")
    if needs_plan(g):
        parts.append(
            "【阶段：首次规划，先对齐再出容易落地的方案】\n"
            "1. 先检查目标里缺少哪些决定方案能否落地的关键信息（如当前基线、每天/每周可投入时间、作息与现实限制、偏好节奏或底线）；"
            "只要缺关键信息，务必先用 ask_user 向主人追问补充（每次 1 个聚焦问题、2–5 个贴合现实的选项，最多追问 2 轮），不要靠猜直接套通用模板。\n"
            "2. 收集到主人的现实条件后，再给出一份容易落地、今天就能开始的 Markdown 行动方案：现实评估、日常最小可执行动作、阻碍预案、下次复盘要核对的 2–3 个具体指标。"
        )
    else:
        if g.get("jobs"):
            last = g["jobs"][0]
            parts.append(f"上次执行：「{last['title']}」（{last['status']}）")
        parts.append(
            "【阶段：持续跟进与复盘】\n"
            "请对照已定计划与阶段检查点推进下一步：如需向主人核对近期实际进度或卡点，先用 ask_user 简短问一句，"
            "再给出下一阶段最关键的 1–3 个具体动作与微调建议；没有变化就一句话说明。"
        )
    return "\n\n".join(parts)


def needs_plan(g: dict) -> bool:
    if (g.get("progress_note") or "").strip():
        return False
    return not [j for j in (g.get("jobs") or []) if j.get("status") == "done"]


def _yip_prompt(g: dict) -> str:
    yip_m = [m for m in g.get("metrics") or [] if m.get("source") == "yip"]
    parts = [f"长期目标「{g['title']}」到了复盘的时候。目标：{g['target']}", brief(g["project_path"])]
    if yip_m:
        parts.append("这些指标你自己查或数：" + "、".join(m["name"] for m in yip_m))
    parts.append("查完写一段简短的结论：这段时间有什么变化、值不值得主人看。"
                 "最后一行单独写「动静：没有」「动静：有」或「动静：值得看」三选一。")
    return "\n\n".join(p for p in parts if p)


def _when_label() -> str:
    n = dt.datetime.now()
    return f"{n.month}-{n.day:02d} 周{'一二三四五六日'[n.weekday()]} {n:%H:%M}"


async def review(gid: str, start, *, manual: bool = False) -> dict:
    """到点或主人点「现在复盘」。挂了目录的：问你报的数，或派活查；老目标照旧起一件事。"""
    g = get(gid)
    if not g:
        raise ValueError("目标不存在")
    if g["status"] == "draft":
        raise ValueError("目标还没定下来")
    rule = g.get("rule") if isinstance(g.get("rule"), dict) else None
    nxt = _ms(automation.next_time(rule, dt.datetime.now())) if rule and g["status"] == "active" else None
    pp = g.get("project_path") or ""
    if not pp:  # 老目标
        planning = needs_plan(g)
        shown = f"🎯 规划「{g['title']}」：对齐条件并制定落地计划" if planning else f"🎯 跟进「{g['title']}」：检查进展与下一步"
        job = start(context_prompt(g), shown, gid)
        context_file.sync_write(job["id"])
        db.update("goals", gid, last_review_at=db.now(), last_job=job["id"], next_review_at=nxt, updated_at=db.now())
        events.publish("goal", {"id": gid})
        return job
    events.message(None, "assistant", f"{_when_label()} · {'复盘' if manual else '例行复盘'}", project_path=pp,
                   kind="goal_review", goal_id=gid)
    you = [m for m in g.get("metrics") or [] if m.get("source") != "yip"]
    out: dict = {"id": ""}
    if you:
        q = "、".join(m["name"] for m in you) + "现在多少"
        events.message(None, "assistant", q, project_path=pp, kind="goal_ask", goal_id=gid, review=True, options=[])
        db.update("goals", gid, review_open=db.now())
        if not manual:
            events.message(None, "assistant", f"{g['title']}该复盘了：{q}", project_path="", kind="goal_ping",
                           goal_id=gid, dir=pp)
    else:
        job = start(_yip_prompt(g), f"复盘：{g['title']}", gid, pp)
        db.update("goals", gid, last_job=job["id"])
        out = job
    db.update("goals", gid, last_review_at=db.now(), next_review_at=nxt, updated_at=db.now())
    events.publish("goal", {"id": gid})
    return out


ANSWER_PROMPT = """主人在复盘长期目标「{title}」时回了一句话。今天是 {today}。
目标状态：
{brief}
路径（阶段下标从 0 起，检查点下标从 0 起）：{path}
要报的指标：{names}
主人说：{text}

从话里取出各指标的数（没说的不写），再给建议。返回 JSON：
{{"vals": {{"指标名": 数}}, "note": "一句话结论，不超过 20 个字",
  "ticks": [[阶段下标, 检查点下标]]（主人话里已经做到、但还没勾的检查点）,
  "adjust": [{{"stage": 阶段下标, "until": "YYYY-MM-DD", "text": "一句话说改了什么"}}]（落后、按现在的速度到不了时才调，否则空）,
  "focus": "这周最该做的一件事，一句话"}}
只返回 JSON。"""


def _rule_vals(text: str, names: list[str]) -> dict:
    nums = re.findall(r"-?\d+(?:\.\d+)?", text)
    return {n: float(v) for n, v in zip(names, nums)}


async def review_answer(g: dict, text: str) -> dict:
    you = [m for m in g.get("metrics") or [] if m.get("source") != "yip"]
    names = [m["name"] for m in you]
    got: dict = {}
    if llm.configured():
        try:
            got = await llm.chat_json([{"role": "user", "content": ANSWER_PROMPT.format(
                title=g["title"], today=_today().isoformat(), brief=brief(g["project_path"]),
                path=json.dumps(g.get("path") or [], ensure_ascii=False), names="、".join(names), text=text)}],
                fast=True, timeout=60)
        except Exception:  # noqa: BLE001
            got = {}
    vals = {k: v for k, v in (got.get("vals") or {}).items() if k in names and _num(v) is not None} or _rule_vals(text, names)
    vals = {k: float(v) for k, v in vals.items()}
    stg = g["stage"]
    ticks = []
    for t in got.get("ticks") or []:
        try:
            si, ci = int(t[0]), int(t[1])
            c = g["path"][si]["checks"][ci]
            if not c.get("done"):
                ticks.append({"stage": si, "check": ci, "text": c["text"]})
        except (IndexError, KeyError, TypeError, ValueError):
            continue
    adjust = []
    for a in got.get("adjust") or []:
        try:
            si = int(a["stage"])
            if 0 <= si < len(g["path"]) and _day(a.get("until")):
                adjust.append({"stage": si, "until": str(a["until"])[:10], "text": str(a.get("text") or "")[:60]})
        except (KeyError, TypeError, ValueError):
            continue
    cid = db.insert("goal_checkins", goal_id=g["id"], kind="review", stage=stg.get("index"), vals=vals, missed=0,
                    note=str(got.get("note") or "")[:60], level="", job="", adjust=adjust, ticks=ticks,
                    created_at=db.now())
    db.update("goals", g["id"], review_open=None, updated_at=db.now())
    g2 = get(g["id"])
    head = _headline(g2)
    events.message(None, "assistant", head, project_path=g["project_path"], kind="goal_review_card", goal_id=g["id"],
                   checkin=cid, ticks=ticks, adjust=adjust, focus=str(got.get("focus") or "")[:60])
    if got.get("note"):
        memory.add("state", f"目标「{g['title']}」复盘：{got['note']}", source="job", task_id="", goal_id=g["id"])
    events.publish("goal", {"id": g["id"]})
    return {"checkin": cid}


def _headline(g: dict) -> str:
    """建议卡标题：只写算得出来的——这时计划、实际、本段还剩几天。"""
    bits = []
    for m in g["metric_view"]:
        if m["last"] is None:
            continue
        if m.get("mode") == "quota":
            bits.append(f"{m['name']} {m['last_text']} / {m['plan_text']}")
        elif m["plan"] is not None:
            bits.append(f"这时计划 {m['plan_text']}，实际 {m['last_text']}")
        if len(bits) >= 2:
            break
    left = (g.get("stage") or {}).get("left")
    if left is not None:
        bits.append(f"本段还剩 {left} 天" if left >= 0 else f"超期 {-left} 天")
    return "，".join(bits) or "记下了"


def apply_card(gid: str, cid: int, mode: str) -> dict:
    """建议卡的按钮：adjust 就这么调（勾 + 调），tick 只勾不调，skip 先不动。"""
    g = get(gid)
    row = next((c for c in checkins(gid, 100) if c["id"] == cid), None)
    if not g or not row:
        raise ValueError("找不到这次复盘")
    if mode in ("adjust", "tick"):
        st = g["path"]
        for t in row.get("ticks") or []:
            try:
                st[t["stage"]]["checks"][t["check"]]["done"] = True
            except (IndexError, KeyError, TypeError):
                pass
        if mode == "adjust" and row.get("adjust"):
            for a in row["adjust"]:
                try:
                    st[a["stage"]]["until"] = a["until"]
                except (IndexError, KeyError, TypeError):
                    pass
            db.insert("goal_checkins", goal_id=gid, kind="adjust", stage=g["stage"].get("index"), vals={}, missed=0,
                      note="；".join(a["text"] for a in row["adjust"] if a.get("text"))[:120] or "改了路径",
                      level="", job="", adjust=row["adjust"], ticks=[], created_at=db.now())
        db.update("goals", gid, path=st, updated_at=db.now())
    db.ex("UPDATE goal_checkins SET applied=? WHERE id=?", (mode, cid))
    events.publish("goal", {"id": gid})
    return get(gid)


def record_progress(gid: str, summary: str, *, task_id: str | None = None) -> None:
    """关联目标的事交付后：写进展；挂了目录的复盘活还要记一条复盘记录，有动静在主对话冒一句。"""
    row = db.q1("SELECT * FROM goals WHERE id=?", (gid,))
    text = (summary or "").strip()
    if not row or not text:
        return
    lines = [x.strip() for x in text.splitlines() if x.strip()]
    level = ""
    m = re.search(r"动静[：:]\s*(没有|值得看|有)", text)
    if m:
        level = {"没有": "none", "有": "some", "值得看": "notable"}[m.group(1)]
        lines = [x for x in lines if not x.startswith("动静")]
    note = (lines[0] if lines else text)[:480]
    db.update("goals", gid, progress_note=note, updated_at=db.now())
    memory.add("state", f"目标「{row['title']}」进展：{note[:180]}", source="job", task_id=task_id or "", goal_id=gid)
    if row.get("project_path") and task_id and row.get("last_job") == task_id and level:
        db.insert("goal_checkins", goal_id=gid, kind="review", stage=None, vals={}, missed=0, note=note[:60],
                  level=level, job=task_id, adjust=[], ticks=[], created_at=db.now())
        if level != "none":
            events.message(None, "assistant", f"{row['title']}：{note[:60]}", project_path="", kind="goal_ping",
                           goal_id=gid, dir=row["project_path"])
    events.publish("goal", {"id": gid})


async def tick(start) -> int:
    n = 0
    now = db.now()
    for r in db.q("SELECT id, title, project_path FROM goals WHERE status='active' AND review_open IS NOT NULL AND review_open<=?",
                  (now - MISS_AFTER,)):
        db.insert("goal_checkins", goal_id=r["id"], kind="review", stage=None, vals={}, missed=1, note="这次没报数",
                  level="miss", job="", adjust=[], ticks=[], created_at=now)
        db.update("goals", r["id"], review_open=None)
        events.publish("goal", {"id": r["id"]})
    for r in db.q("SELECT id FROM goals WHERE status='active' AND next_review_at IS NOT NULL AND next_review_at<=?",
                  (now,)):
        try:
            await review(r["id"], start)
            n += 1
        except Exception:  # noqa: BLE001
            pass
    return n


async def loop(start) -> None:
    while True:
        try:
            await tick(start)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            pass
        await asyncio.sleep(TICK)


# ---------- 对话入口 ----------
_LOCKS: dict[str, asyncio.Lock] = {}


def _repeat(g: dict, text: str) -> bool:
    """刚答过的同一句两分钟内又来了：当成连点或重发。下一问的选项里正好有这句时不算，那是在答下一问。"""
    d = g.get("draft") or {}
    qa = d.get("qa") or []
    t = text.strip()
    if not qa or qa[-1].get("a") != t or db.now() - int(d.get("at") or 0) >= 120_000:
        return False
    return t not in ((d.get("awaiting") or {}).get("options") or [])
async def route_text(text: str, pp: str, att: list, start) -> dict | None:
    """主人的一句话先看是不是在定目标、在回复盘；是就接走，返回结果，不是返回 None。"""
    g = live_draft(pp)
    if g:
        # 同一个目标的回话排队一句一句来：上一句还在等模型时又来一句，不能各出一张草案
        async with _LOCKS.setdefault(g["id"], asyncio.Lock()):
            g = live_draft(pp) or g
            if _repeat(g, text):  # 连点或重发的同一句：已经收过，不再出一张草案
                return {"kind": "goal", "goal": g["id"]}
            m = events.message(None, "user", text, project_path=pp, attachments=att)
            if await draft_answer(g, text, start):
                return {"kind": "goal", "goal": g["id"]}
            db.ex("DELETE FROM messages WHERE id=?", (m["id"],))  # 跟目标无关：放手，这句话交回正常分流
            return None
    if pp:
        r = db.q1("SELECT * FROM goals WHERE project_path=? AND status='active' AND review_open IS NOT NULL", (pp,))
        if r and re.search(r"\d", text):
            events.message(None, "user", text, project_path=pp, attachments=att)
            await review_answer(get(r["id"]), text)
            return {"kind": "goal_review", "goal": r["id"]}
        gid = active_id(pp)
        if gid and EDIT.search(text) and llm.configured():
            m = events.message(None, "user", text, project_path=pp, attachments=att)
            if await edit_by_text(get(gid), text):
                return {"kind": "goal_edit", "goal": gid}
            db.ex("DELETE FROM messages WHERE id=?", (m["id"],))
    return None


EDIT = re.compile(r"(?:路径|阶段|第.段|截止|期限|复盘|指标|检查点|节奏).{0,16}(?:改|延|推迟|放宽|提前|加|删|换|调)"
                  r"|(?:改|延|推迟|放宽|提前|调).{0,10}(?:路径|阶段|第.段|截止|期限|复盘|指标|检查点|节奏)")
EDIT_PROMPT = """主人要改长期目标「{title}」的设定。今天是 {today}。
现在的设定：{cur}
主人说：{text}
按主人说的改，返回 {{"stages": [...], "metrics": [...], "rule": {{...}}, "summary": "一句话说改了什么，不超过 24 个字"}}，
格式和现在的设定一样，没改的原样带上。跟改设定无关返回 {{"off_topic": true}}。只返回 JSON。"""


async def edit_by_text(g: dict, text: str) -> bool:
    """在目标页里说「第二段放宽两周」「复盘改到周日晚上」：直接改，记一条改动。"""
    if not llm.configured():
        return False
    cur = {"stages": g.get("path") or [], "metrics": g.get("metrics") or [], "rule": g.get("rule")}
    try:
        got = await llm.chat_json([{"role": "user", "content": EDIT_PROMPT.format(
            title=g["title"], today=_today().isoformat(), cur=json.dumps(cur, ensure_ascii=False), text=text)}],
            fast=True, timeout=60)
    except Exception:  # noqa: BLE001
        return False
    if got.get("off_topic") or not isinstance(got.get("stages"), list):
        return False
    done = {(s.get("title"), c.get("text")) for s in g.get("path") or [] for c in s.get("checks") or [] if c.get("done")}
    st = _norm_path(got["stages"])
    for s in st:
        for c in s["checks"]:
            c["done"] = c["done"] or (s["title"], c["text"]) in done
    cols: dict = {"path": st}
    if isinstance(got.get("metrics"), list):
        cols["metrics"] = _norm_metrics(got["metrics"])
    if isinstance(got.get("rule"), dict):
        try:
            cols["rule"] = automation.validate(got["rule"])
            cols["next_review_at"] = _ms(automation.next_time(cols["rule"], dt.datetime.now()))
        except (ValueError, TypeError):
            pass
    db.update("goals", g["id"], updated_at=db.now(), **cols)
    summary = str(got.get("summary") or "改好了")[:60]
    db.insert("goal_checkins", goal_id=g["id"], kind="adjust", stage=g["stage"].get("index"), vals={}, missed=0,
              note=summary, level="", job="", adjust=[], ticks=[], created_at=db.now())
    events.message(None, "assistant", f"改好了：{summary}", project_path=g["project_path"], kind="chat")
    events.publish("goal", {"id": g["id"]})
    return True


def looks_like_goal(text: str) -> bool:
    return bool(SIGNAL.search(text))
