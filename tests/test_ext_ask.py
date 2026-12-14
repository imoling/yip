# Copyright (c) 2026 imoling. Apache License 2.0, see LICENSE.
"""外部队员驻场时问主人、边出边写的进度：问题进「等你确认」，答案原样回给它；思考和正在写的文件推给界面。

Codex 用回放协议消息的假 app-server 进程，Claude Code 用假的 SDK 客户端吐流事件，不碰真模型。"""
import asyncio
import json
import subprocess
import sys
import textwrap
import time

import claude_agent_sdk as sdk
import httpx
import pytest

from server import db, events, project, worker_claude
from server.live import Live
from server.main import app

MOCK = textwrap.dedent('''
    import json, os, sys
    def send(o):
        sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\\n"); sys.stdout.flush()
    for line in sys.stdin:
        m = json.loads(line)
        meth, rid = m.get("method"), m.get("id")
        if meth == "initialize":
            send({"id": rid, "result": {"userAgent": "mock"}})
        elif meth == "account/read":
            send({"id": rid, "result": {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True}})
        elif meth == "thread/start":
            send({"id": rid, "result": {"thread": {"id": "th-1"}}})
        elif meth == "turn/start":
            send({"id": rid, "result": {"turn": {"id": "tu-1", "status": "inProgress"}}})
            for piece in ["先想想", "选秀怎么排"]:
                send({"method": "item/reasoning/textDelta", "params": {"delta": piece, "itemId": "r1"}})
            send({"id": 700, "method": "item/tool/requestUserInput",
                  "params": {"threadId": "th-1", "turnId": "tu-1", "itemId": "q1", "questions": [
                      {"id": "scope", "header": "范围", "question": "这一轮做到哪一步？",
                       "options": [{"label": "只写方案", "description": "先定再改"},
                                   {"label": "连第一阶段一起做", "description": "直接开工"}]}]}})
            reply = json.loads(sys.stdin.readline())
            got = reply["result"]["answers"]["scope"]["answers"][0]
            send({"method": "item/completed", "params": {"item": {"type": "agentMessage", "phase": None,
                  "text": "主人选了：" + got}}})
            send({"method": "turn/completed", "params": {"threadId": "th-1", "turn": {"id": "tu-1", "status": "completed"}}})
        elif rid is not None:
            send({"id": rid, "error": {"code": -32601, "message": "method not found"}})
''')


@pytest.fixture
async def client(fresh_db):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield c


async def wait(pred, timeout=20.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        await asyncio.sleep(0.05)
    return None


def _drain(qu) -> list[dict]:
    out = []
    while not qu.empty():
        out.append(json.loads(qu.get_nowait()))
    return out


async def test_resident_codex_question_goes_to_owner(client, tmp_path):
    d = tmp_path / "game"
    d.mkdir()
    (d / "index.html").write_text("<p>hi</p>\n")
    subprocess.run(["git", "init", "-q"], cwd=d, check=True)
    project.open_project(str(d))
    script = tmp_path / "mock_codex.py"
    script.write_text(MOCK, "utf-8")
    await client.put("/api/external-agents/ext-codex", json={"enabled": True, "command": f"{sys.executable} {script} app-server"})
    qu = events.subscribe()
    try:
        r = await client.post("/api/say", json={"text": "开始做游戏设计", "project_path": str(d.resolve()), "resident": "ext-codex"})
        assert r.status_code == 200 and r.json()["kind"] == "resident"
        ask = await wait(lambda: db.q1("SELECT * FROM approvals WHERE tool='ask_user' AND status='pending'"))
        assert ask, "驻场时它的提问要进「等你确认」"
        assert ask["args"]["question"] == "这一轮做到哪一步？"
        assert ask["args"]["options"] == ["只写方案", "连第一阶段一起做"]
        assert ask["args"]["descs"] == ["先定再改", "直接开工"]
        streams = [m["data"] for m in _drain(qu) if m["type"] == "task_stream"]
        assert any((x.get("text") or "").startswith("正在想：先想想") for x in streams), "思考要边出边推给界面"

        await client.post(f"/api/approvals/{ask['id']}", json={"decision": "allow", "answer": "只写方案"})
        kid = ask["task_id"]
        done = await wait(lambda: (lambda t: t if t and t["status"] in ("done", "failed") else None)(db.task(kid)))
        assert done and "主人选了：只写方案" in (done["result"] or ""), done
        await asyncio.sleep(0.1)
        assert any(m["type"] == "task_stream" and m["data"].get("done") for m in _drain(qu)), "一轮结束要清掉那一行"
    finally:
        events.unsubscribe(qu)


async def test_answer_questions_maps_each_question():
    asked = []

    async def ask_user(q, opts, descs, multi):
        asked.append((q, opts, descs, multi))
        return None if q == "第二个？" else opts[1]
    inp = {"questions": [
        {"question": "第一个？", "options": [{"label": "甲", "description": "a"}, {"label": "乙"}], "multiSelect": True},
        {"question": "第二个？", "options": [{"label": "丙"}]}]}
    assert await worker_claude.answer_questions(inp, ask_user) == {"第一个？": "乙"}
    assert asked[0] == ("第一个？", ["甲", "乙"], ["a", ""], True)

    async def you_decide(*_a):
        return None
    assert await worker_claude.answer_questions(inp, you_decide) is None


class StreamingClient:
    """写一个大文件前，模型先边想边吐参数：流事件里看得到文件名和写了多少"""
    opts = None

    def __init__(self, options):
        StreamingClient.opts = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def query(self, prompt):
        pass

    async def interrupt(self):
        pass

    async def receive_response(self):
        def ev(e):
            return sdk.StreamEvent(uuid="u", session_id="s", event=e)
        yield ev({"type": "content_block_start", "index": 0, "content_block": {"type": "thinking", "thinking": ""}})
        yield ev({"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "先排球员卡"}})
        yield ev({"type": "content_block_start", "index": 1, "content_block": {"type": "tool_use", "name": "Write", "id": "w"}})
        yield ev({"type": "content_block_delta", "index": 1,
                  "delta": {"type": "input_json_delta", "partial_json": '{"file_path": "/p/cards.js", "content": "' + "x" * 3000}})
        yield sdk.AssistantMessage(content=[sdk.ToolUseBlock(id="w", name="Write", input={"file_path": "/p/cards.js", "content": "x"})],
                                   model="m")
        yield sdk.UserMessage(content=[sdk.ToolResultBlock(tool_use_id="w", content="ok")])
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                session_id="s1", result="写好了")


async def test_sdk_stream_shows_thinking_and_file_being_written(fresh_db, monkeypatch):
    monkeypatch.setattr(sdk, "ClaudeSDKClient", StreamingClient)
    qu = events.subscribe()

    async def step(*a, **k):
        pass
    try:
        await worker_claude.session("做", cwd="/tmp", cli_path="", env={}, can_use_tool=None, permission_mode="default",
                                    append="", resume="", step=step, thought=step, setting_sources=[],
                                    on_rate_limit=None, live=Live("t_live", gap=0))
        assert StreamingClient.opts.include_partial_messages is True
        texts = [m["data"].get("text") or "" for m in _drain(qu) if m["type"] == "task_stream"]
        assert any(t.startswith("正在想") and "先排球员卡" in t for t in texts), texts
        assert any(t.startswith("正在写 cards.js，已写约") for t in texts), texts
        assert texts[-1] == "", "整条消息到了以后要清掉"
    finally:
        events.unsubscribe(qu)


async def test_live_flushes_last_piece_after_gap(fresh_db):
    qu = events.subscribe()
    try:
        lv = Live("t_flush", gap=0.05)
        lv.text("第一段")
        lv.text("，第二段")  # 节流期间到的，不能等下一段才显示
        await asyncio.sleep(0.12)
        texts = [m["data"].get("text") for m in _drain(qu) if m["type"] == "task_stream"]
        assert texts[-1] == "第一段，第二段", texts
    finally:
        events.unsubscribe(qu)
