# Copyright (c) 2026 imoling. Apache License 2.0, see LICENSE.
"""外部队员的用量与订阅额度：Codex app-server 用录制的消息回放（系统边界），Claude 用假的 SDK 客户端吐 RateLimitEvent。"""
from __future__ import annotations

import json
import sys
import textwrap
import time

import claude_agent_sdk as sdk
from fastapi.testclient import TestClient

from server import db, external, graph, main, quota, worker_claude, worker_codex
from server.workers import registry

HOUR = 3600


# ---------- 纯计算 ----------


def test_codex_read_then_sparse_update_keeps_missing_window():
    reset = int(time.time()) + HOUR
    q = quota.merge_codex(None, {
        "primary": {"usedPercent": 62, "windowDurationMins": 300, "resetsAt": reset},
        "secondary": {"usedPercent": 30, "windowDurationMins": 10080, "resetsAt": reset + 5 * 24 * HOUR},
        "planType": "plus"})
    assert [w["kind"] for w in q["windows"]] == ["five_hour", "seven_day"]
    assert q["windows"][0]["resets_at"] == reset * 1000, "秒换成毫秒"
    q2 = quota.merge_codex(q, {"primary": {"usedPercent": 93, "windowDurationMins": 300, "resetsAt": reset},
                               "secondary": None, "planType": None})
    assert [w["used_pct"] for w in q2["windows"]] == [93, 30], "推送里 null 的窗口沿用上一次"
    assert q2["windows"][0]["state"] == "warn" and q2["plan"] == "plus"


def test_reached_type_marks_out_and_expired_reset_unblocks():
    now = db.now()
    q = quota.merge_codex(None, {"primary": {"usedPercent": 97, "windowDurationMins": 300, "resetsAt": now + 60_000},
                                 "rateLimitReachedType": "rate_limit_reached"})
    assert quota.block_of(q, now) == {"resets_at": now + 60_000}
    assert quota.block_of(q, now + 120_000) is None, "过了重置时间就不挡了"
    assert quota.overall(q["windows"], now + 120_000) == "ok"


def test_claude_events_merge_by_window():
    reset = int(time.time()) + HOUR
    q = quota.merge_claude(None, {"status": "allowed_warning", "rate_limit_type": "seven_day", "utilization": 0.91,
                                  "resets_at": reset})
    q = quota.merge_claude(q, {"status": "rejected", "rate_limit_type": "five_hour", "resets_at": reset})
    assert [w["kind"] for w in q["windows"]] == ["five_hour", "seven_day"]
    assert [w["state"] for w in q["windows"]] == ["out", "warn"]
    assert q["windows"][1]["used_pct"] == 91.0 and q["windows"][0]["used_pct"] is None


def test_token_counting_matches_claude_rule():
    assert worker_codex.tokens_of({"inputTokens": 1000, "cachedInputTokens": 900, "outputTokens": 20}) == 100 + 20 + 90
    from server import worker_acp
    assert worker_acp.acp_tokens({"totalTokens": 500, "cachedReadTokens": 100}) == 410
    assert worker_acp.acp_tokens({}) == 0


# ---------- Codex：录制的 app-server 消息回放 ----------


REPLAY_CODEX = textwrap.dedent('''
    import json, sys, time
    RESET = int(time.time()) + 3600
    def send(o):
        sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\\n"); sys.stdout.flush()
    def win(pct, mins):
        return {"usedPercent": pct, "windowDurationMins": mins, "resetsAt": RESET}
    for line in sys.stdin:
        m = json.loads(line)
        meth, rid = m.get("method"), m.get("id")
        if meth == "initialize":
            send({"id": rid, "result": {}})
        elif meth == "account/read":
            send({"id": rid, "result": {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True}})
        elif meth == "account/rateLimits/read":
            send({"id": rid, "result": {"rateLimits": {"primary": win(62, 300), "secondary": win(30, 10080),
                  "planType": "plus"}, "rateLimitsByLimitId": None, "rateLimitResetCredits": None}})
        elif meth == "thread/start":
            send({"id": rid, "result": {"thread": {"id": "th-1"}}})
        elif meth == "turn/start":
            send({"id": rid, "result": {"turn": {"id": "tu-1", "status": "inProgress"}}})
            usage = {"totalTokens": 1220, "inputTokens": 1000, "cachedInputTokens": 900, "cacheWriteInputTokens": 0,
                     "outputTokens": 220, "reasoningOutputTokens": 100}
            send({"method": "thread/tokenUsage/updated", "params": {"threadId": "th-1", "turnId": "tu-1",
                  "tokenUsage": {"total": usage, "last": usage, "modelContextWindow": 200000}}})
            send({"method": "account/rateLimits/updated", "params": {"rateLimits": {"primary": win(100, 300),
                  "secondary": None, "planType": None, "rateLimitReachedType": "rate_limit_reached"}}})
            send({"method": "item/completed", "params": {"item": {"type": "agentMessage", "phase": None, "text": "做好了"}}})
            send({"method": "turn/completed", "params": {"threadId": "th-1", "turn": {"id": "tu-1", "status": "completed"}}})
        elif rid is not None:
            send({"id": rid, "error": {"code": -32601, "message": "method not found"}})
''')


def _wait(fn, n=200):
    for _ in range(n):
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    return None


def _done(c, mid):
    return _wait(lambda: (lambda s: s if s["children"][0]["status"] in ("done", "failed") else None)(
        c.get(f"/api/tasks/{mid}").json()))


def test_codex_turn_records_tokens_and_quota_then_blocks(fresh_db, tmp_path):
    script = tmp_path / "replay_codex.py"
    script.write_text(REPLAY_CODEX, "utf-8")
    with TestClient(main.app) as c:
        c.put("/api/external-agents/ext-codex", json={"enabled": True, "auth_mode": "cli",
                                                     "command": f"{sys.executable} {script} app-server"})
        tr = c.post("/api/workers/ext-codex/try", json={"text": "改个 bug"}).json()
        st = _done(c, tr["job"])
        kid = st["children"][0]
        assert kid["status"] == "done", st
        assert kid["tokens_used"] == 100 + 220 + 90, "Codex 的用量记进这件事"

        q = quota.public("ext-codex")
        assert q["status"] == "out" and q["plan"] == "plus"
        assert [w["used_pct"] for w in q["windows"]] == [100, 30], "额度推送合并进读到的快照"
        item = next(x for x in c.get("/api/external-agents").json() if x["id"] == "ext-codex")
        assert item["quota"]["status"] == "out", "队员页拿得到额度"
        assert next(w for w in c.get("/api/workers").json() if w["id"] == "ext-codex")["quota"]["status"] == "out"

        tr2 = c.post("/api/workers/ext-codex/try", json={"text": "再改一个"}).json()
        st2 = _done(c, tr2["job"])
        kid2 = st2["children"][0]
        assert kid2["status"] == "failed"
        assert "额度用完了" in json.dumps(st2, ensure_ascii=False), "驻场和点名时说清楚额度用完、什么时候重置"


def test_dispatch_skips_exhausted_worker(fresh_db):
    external.update("ext-codex", {"enabled": True, "command": f"{sys.executable} codex app-server"})
    registry.reload()
    assert "ext-codex" in [c.id for c in registry.active()]
    now = db.now()
    quota.update_codex("ext-codex", {"primary": {"usedPercent": 100, "windowDurationMins": 300,
                                                 "resetsAt": (now + HOUR * 1000) / 1000}})
    db.insert("tasks", id="m1", parent_id=None, label="", title="t", goal="g", constraints=[], status="running",
              created_at=now, updated_at=now)
    ids = [c.id for c in graph.usable_cards("m1")]
    assert "ext-codex" not in ids and ids, "额度用完的不参与派活，别的照常"
    ev = db.q1("SELECT * FROM task_events WHERE task_id='m1' AND type='quota_exhausted'")
    assert ev and "重置" in ev["payload"]["text"]


# ---------- Claude Code：RateLimitEvent ----------


class RateLimitClient:
    def __init__(self, options):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def query(self, prompt):
        pass

    async def interrupt(self):
        pass

    async def receive_response(self):
        info = sdk.RateLimitInfo(status="allowed_warning", resets_at=int(time.time()) + HOUR,
                                 rate_limit_type="five_hour", utilization=0.92)
        yield sdk.RateLimitEvent(rate_limit_info=info, uuid="u1", session_id="s")
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                session_id="s", result="好")


async def test_claude_rate_limit_event_reaches_quota(monkeypatch):
    monkeypatch.setattr(sdk, "ClaudeSDKClient", RateLimitClient)

    async def step(*a, **k):
        pass
    await worker_claude.session("做", cwd="/tmp", cli_path="", env={}, can_use_tool=None, permission_mode="default",
                                append="", resume="", step=step, thought=step, setting_sources=[],
                                on_rate_limit=lambda info: quota.update_claude("ext-claude", info), live=None)
    q = quota.public("ext-claude")
    assert q["status"] == "warn" and q["windows"][0]["used_pct"] == 92.0
