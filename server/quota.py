# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""外部队员的订阅额度：Codex 的 5 小时 / 每周窗口、Claude Code 的 RateLimitEvent，统一成一份快照。

快照只放内存并缓存到 data/quota.json，不进设置；不存账号、邮箱和令牌。
额度用完（任一窗口 out 且重置时间还没到）的队员不参与派活，驻场时直接说什么时候重置。
"""
from __future__ import annotations

import json
import threading
import time
from typing import Any

from . import db, events

WARN_PCT = 90.0
STALE_MS = 10 * 60 * 1000
CLAUDE_KINDS = {"five_hour": 300, "seven_day": 10080, "seven_day_opus": 10080, "seven_day_sonnet": 10080, "overage": 0}

_LOCK = threading.Lock()
_MEM: dict[str, dict] = {}
_LOADED = False


# ---------- 纯计算：各家格式 → 统一窗口 ----------


def to_ms(ts: Any) -> int | None:
    """各家的重置时间有秒有毫秒：小于 1e12 的当秒。"""
    try:
        n = float(ts)
    except (TypeError, ValueError):
        return None
    if n <= 0:
        return None
    return int(n if n >= 1e12 else n * 1000)


def pct_state(pct: float | None) -> str:
    if pct is None:
        return "ok"
    if pct >= 100:
        return "out"
    if pct >= WARN_PCT:
        return "warn"
    return "ok"


def codex_kind(mins: int | None) -> str:
    if mins == 300:
        return "five_hour"
    if mins == 10080:
        return "seven_day"
    return f"{mins}m" if mins else "window"


def codex_window(w: dict | None) -> dict | None:
    if not isinstance(w, dict) or w.get("usedPercent") is None:
        return None
    mins = w.get("windowDurationMins")
    mins = int(mins) if isinstance(mins, (int, float)) else None
    pct = round(float(w["usedPercent"]), 1)
    return {"kind": codex_kind(mins), "mins": mins, "used_pct": pct, "resets_at": to_ms(w.get("resetsAt")),
            "state": pct_state(pct)}


def merge_codex(prev: dict | None, snap: dict) -> dict:
    """Codex 的 rateLimits：read 是全量，updated 是稀疏推送，null 的窗口沿用上一次的。"""
    old = {w["slot"]: w for w in (prev or {}).get("windows") or [] if w.get("slot")}
    wins = []
    for slot in ("primary", "secondary"):
        w = codex_window(snap.get(slot))
        if w is None:
            w = old.get(slot)
        if w is not None:
            wins.append({**w, "slot": slot})
    reached = snap.get("rateLimitReachedType")
    if reached and wins and not any(w["state"] == "out" for w in wins):
        worst = max(wins, key=lambda w: w.get("used_pct") or 0)
        worst["state"] = "out"
    plan = snap.get("planType") or (prev or {}).get("plan") or ""
    return {"plan": str(plan), "windows": wins}


def claude_window(info: dict) -> dict | None:
    kind = str(info.get("rate_limit_type") or "")
    if not kind:
        return None
    util = info.get("utilization")
    pct = round(float(util) * 100, 1) if isinstance(util, (int, float)) else None
    st = {"rejected": "out", "allowed_warning": "warn"}.get(str(info.get("status") or ""), "ok")
    return {"kind": kind, "mins": CLAUDE_KINDS.get(kind), "used_pct": pct, "resets_at": to_ms(info.get("resets_at")),
            "state": st, "slot": kind}


def merge_claude(prev: dict | None, info: dict) -> dict:
    """Claude 只在状态切换时推一次、一次一个窗口：按窗口类型合并。"""
    w = claude_window(info)
    wins = [x for x in (prev or {}).get("windows") or [] if not w or x.get("slot") != w["slot"]]
    if w:
        wins.append(w)
    wins.sort(key=lambda x: list(CLAUDE_KINDS).index(x["slot"]) if x.get("slot") in CLAUDE_KINDS else 99)
    return {"plan": (prev or {}).get("plan") or "", "windows": wins}


def overall(windows: list[dict], now_ms: int) -> str:
    """整体状态：过了重置时间的窗口不算数。"""
    live = [w for w in windows if not (w.get("resets_at") and w["resets_at"] <= now_ms)]
    states = {w.get("state") for w in live}
    if "out" in states:
        return "out"
    if "warn" in states:
        return "warn"
    return "ok"


def block_of(q: dict | None, now_ms: int) -> dict | None:
    """额度用完时返回 {resets_at}（拿不到重置时间为 None），没用完返回 None。"""
    if not q:
        return None
    outs = [w for w in q.get("windows") or [] if w.get("state") == "out"
            and not (w.get("resets_at") and w["resets_at"] <= now_ms)]
    if not outs:
        return None
    known = [w["resets_at"] for w in outs if w.get("resets_at")]
    return {"resets_at": max(known) if known else None}


def hm(ms: int | None, now_ms: int) -> str:
    if not ms:
        return ""
    t = time.localtime(ms / 1000)
    if time.strftime("%Y%m%d", t) == time.strftime("%Y%m%d", time.localtime(now_ms / 1000)):
        return time.strftime("%H:%M", t)
    return f"{t.tm_mon} 月 {t.tm_mday} 日 {time.strftime('%H:%M', t)}"


def block_text(name: str, blk: dict, now_ms: int) -> str:
    when = hm(blk.get("resets_at"), now_ms)
    return f"{name} 的额度用完了" + (f"，{when} 重置" if when else "")


# ---------- 存取 ----------


def _path():
    return db.DATA_DIR / "quota.json"


def _load() -> None:
    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    try:
        raw = json.loads(_path().read_text("utf-8"))
    except (OSError, ValueError):
        return
    if isinstance(raw, dict):
        _MEM.update({k: v for k, v in raw.items() if isinstance(v, dict)})


def _save() -> None:
    p = _path()
    tmp = p.with_suffix(".tmp")
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps(_MEM, ensure_ascii=False), "utf-8")
        tmp.replace(p)
    except OSError:
        pass


def get(worker_id: str) -> dict | None:
    with _LOCK:
        _load()
        q = _MEM.get(worker_id)
        return dict(q) if q else None


def public(worker_id: str) -> dict | None:
    q = get(worker_id)
    if not q:
        return None
    now = db.now()
    return {**q, "status": overall(q.get("windows") or [], now), "stale": now - int(q.get("updated_at") or 0) > STALE_MS}


def _put(worker_id: str, merged: dict) -> None:
    if not merged.get("windows"):
        return
    now = db.now()
    with _LOCK:
        _load()
        _MEM[worker_id] = {**merged, "updated_at": now}
        _save()
    events.publish("quota", {"worker_id": worker_id, "status": overall(merged["windows"], now)})


def update_codex(worker_id: str, snap: dict | None) -> None:
    if not isinstance(snap, dict):
        return
    _put(worker_id, merge_codex(get(worker_id), snap))


def update_claude(worker_id: str, info: dict | None) -> None:
    if not isinstance(info, dict):
        return
    _put(worker_id, merge_claude(get(worker_id), info))


def blocked(worker_id: str) -> dict | None:
    return block_of(get(worker_id), db.now())


def reset_for_tests() -> None:
    """清空内存；也不再读盘，免得上一轮测试留下的 quota.json 混进来。"""
    global _LOADED
    with _LOCK:
        _MEM.clear()
        _LOADED = True
