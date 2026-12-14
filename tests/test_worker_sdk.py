# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""Agent SDK 引擎：能不能用的判断、模型环境、消息流翻成步骤、改文件记产物。用假的 ClaudeSDKClient，不碰真模型。"""
import json

import claude_agent_sdk as sdk

from server import db, settings, worker_claude, worker_sdk


def _cfg(fresh_db, provider="deepseek", key="sk-x"):
    (fresh_db / "settings.json").write_text(json.dumps({
        "providers": {provider: {"api_key": key}}, "model": f"{provider}:pro-m", "fast_model": f"{provider}:flash-m"}), "utf-8")


def test_why_not(fresh_db):
    _cfg(fresh_db)
    assert worker_sdk.why_not() == ""
    _cfg(fresh_db, "openai")
    assert "还没测过" in worker_sdk.why_not()
    _cfg(fresh_db, key="")
    assert "密钥" in worker_sdk.why_not()


async def test_model_env(fresh_db, monkeypatch):
    _cfg(fresh_db)
    monkeypatch.setenv("OPENAI_API_KEY", "leak")
    env = {**worker_sdk.base_env(), **await worker_sdk.model_env(True)}
    assert env["ANTHROPIC_BASE_URL"] == "https://api.deepseek.com/anthropic"
    assert env["ANTHROPIC_AUTH_TOKEN"] == "sk-x" and env["ANTHROPIC_API_KEY"] == ""
    assert env["ANTHROPIC_MODEL"] == "flash-m" and env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == "pro-m"
    assert env["OPENAI_API_KEY"] == "", "别家的密钥不给子进程"
    assert env["CLAUDE_CONFIG_DIR"].endswith("sdk-claude")


class FakeClient:
    """按顺序吐一轮消息：先跑命令（失败）、读文件、写文件，最后交付。"""
    opts = None

    def __init__(self, options):
        FakeClient.opts = options

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def query(self, prompt):
        self.prompt = prompt

    async def interrupt(self):
        pass

    async def receive_response(self):
        A, U = sdk.AssistantMessage, sdk.UserMessage
        yield A(content=[sdk.ToolUseBlock(id="1", name="Bash", input={"command": "grep x y"})], model="m")
        yield U(content=[sdk.ToolResultBlock(tool_use_id="1", content="Exit code 1\n", is_error=True)])
        yield A(content=[sdk.ToolUseBlock(id="2", name="Read", input={"file_path": "/a/b.md"})], model="m")
        yield U(content=[sdk.ToolResultBlock(tool_use_id="2", content="ok")])
        yield A(content=[sdk.ToolUseBlock(id="3", name="Write", input={"file_path": "out.md", "content": "x"})], model="m")
        yield U(content=[sdk.ToolResultBlock(tool_use_id="3", content="ok")])
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=3,
                                session_id="sess-1", result="写好了 out.md")


async def test_session_maps_steps(monkeypatch):
    monkeypatch.setattr(sdk, "ClaudeSDKClient", FakeClient)
    steps, edits = [], []

    async def step(title, output="", failed=False, *, emit=True, **extra):
        if emit:
            steps.append((title, output, failed, extra))

    async def thought(t):
        pass
    final, sid = await worker_claude.session(
        "做", cwd="/tmp", cli_path="", env={}, can_use_tool=None, permission_mode="acceptEdits", append="",
        resume="old", step=step, thought=thought, on_edit=edits.append, setting_sources=[], on_rate_limit=None, live=None)
    assert (final, sid) == ("写好了 out.md", "sess-1")
    assert FakeClient.opts.resume == "old" and FakeClient.opts.setting_sources == []
    run = steps[0]
    assert run[3]["tool"] == "run_shell" and run[1].startswith("退出码 1") and not run[2]
    assert steps[1][3] == {"acp_kind": "read"}
    assert edits == ["out.md"] and len(steps) == 2, "写文件不单独记一步，交给产物"


class UsageClient(FakeClient):
    """同一次回复拆成两条消息（同一个 message_id），只算一次；再调一次工具，钩子要先过"""
    hooks = None

    def __init__(self, options):
        UsageClient.hooks = options.hooks

    async def receive_response(self):
        A, U = sdk.AssistantMessage, sdk.UserMessage
        u = {"input_tokens": 100, "output_tokens": 20, "cache_read_input_tokens": 900}
        yield A(content=[sdk.TextBlock(text="先看看")], model="m", usage=u, message_id="m1")
        yield A(content=[sdk.ToolUseBlock(id="1", name="Read", input={"file_path": "a"})], model="m", usage=u,
                message_id="m1")
        yield U(content=[sdk.ToolResultBlock(tool_use_id="1", content="ok")])
        yield A(content=[sdk.TextBlock(text="好了")], model="m", usage={"input_tokens": 5, "output_tokens": 5},
                message_id="m2")
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=2,
                                session_id="s", result="好了", usage={"input_tokens": 1000})


async def test_session_counts_usage_once_and_sets_hook(monkeypatch):
    monkeypatch.setattr(sdk, "ClaudeSDKClient", UsageClient)
    got = []

    async def step(*a, **k):
        pass

    async def hook(inp, tid, ctx):
        return {}
    await worker_claude.session("做", cwd="/tmp", cli_path="", env={}, can_use_tool=None, permission_mode="default",
                                append="", resume="", step=step, thought=step, setting_sources=[],
                                on_usage=got.append, pre_tool=hook, on_rate_limit=None, live=None)
    assert got == [210, 10, 780], "缓存读到的按十分之一；同一条回复只算一次；收尾按整轮合计补差额"
    assert UsageClient.hooks["PreToolUse"][0].hooks == [hook] and UsageClient.hooks["PreToolUse"][0].timeout == 86400


def _task(limit=1000, used=0):
    from server import db as d
    d.insert("tasks", id="m", parent_id=None, label="", title="t", goal="g", status="running",
             created_at=d.now(), updated_at=d.now())
    d.insert("tasks", id="k", parent_id="m", label="A", title="t", goal="g", status="running", run_id="r",
             worker_id="general-assistant", token_limit=limit, tokens_used=used, created_at=d.now(), updated_at=d.now())
    return {"task_id": "k", "run_id": "r", "worker_id": "general-assistant"}, d.task("m")


async def test_budget_pause_finish_and_more(fresh_db, monkeypatch):
    s, main = _task(limit=1000, used=0)
    b = worker_sdk.Budget(s, main)
    b.add(400)
    assert db.task("k")["tokens_used"] == 400 and await b.check() == "ok"
    b.add(700)
    answers = iter(["more", "finish"])

    async def pause(*a):
        return next(answers)
    monkeypatch.setattr(worker_sdk, "pause_for_budget", pause)
    assert await b.check() == "ok" and b.bonus >= 30000, "加额接着做"
    b.add(40000)
    assert await b.check() == "finish" and await b.check() == "finish", "先交以后都拦"


async def test_budget_pause_goes_to_approvals(fresh_db):
    import asyncio
    from server import worker_acp
    s, main = _task()
    job = asyncio.create_task(worker_sdk.pause_for_budget(s, main, 1200, 1000, "到上限了"))
    await asyncio.sleep(0.05)
    row = db.q1("SELECT * FROM approvals WHERE tool='guard_pause'")
    assert row["status"] == "pending" and row["args"]["kind"] == "budget"
    db.update("approvals", row["id"], status="allowed", answer="finish")
    worker_acp.notify_approval(row["id"], "allow")
    assert await job == "finish"


async def test_custom_relay_probed_and_used(fresh_db, monkeypatch):
    """中转站这类自定义服务：测到 Anthropic 入口就能用，地址改了要重测"""
    (fresh_db / "settings.json").write_text(json.dumps({
        "providers": {"custom": {"base_url": "http://relay:30880/v1", "api_key": "k"}},
        "model": "custom:gpt-hard", "fast_model": "custom:gpt-fast"}), "utf-8")
    assert worker_sdk._candidates("http://relay:30880/v1")[0] == "http://relay:30880"
    tried = []

    async def fake_probe(pid, base, key, model):
        tried.append((pid, base, model))
        return "http://relay:30880"
    monkeypatch.setattr(worker_sdk, "probe", fake_probe)
    await worker_sdk.probe_current()
    assert tried == [("custom", "http://relay:30880/v1", "gpt-fast")], "日常和难活同一家只测一次"
    assert worker_sdk.why_not() == ""
    env = await worker_sdk.model_env(True)
    assert env["ANTHROPIC_BASE_URL"] == "http://relay:30880" and env["ANTHROPIC_MODEL"] == "gpt-fast"
    settings.save({"providers": {"custom": {"base_url": "http://other/v1"}}})
    assert "还没测过" in worker_sdk.why_not()


async def test_probe_says_no(fresh_db, monkeypatch):
    (fresh_db / "settings.json").write_text(json.dumps({
        "providers": {"custom": {"base_url": "http://x/v1", "api_key": "k"}}, "model": "custom:m"}), "utf-8")
    await worker_sdk.probe_current()  # conftest 里探测一律没有
    assert worker_sdk.why_not() == "当前模型服务没有 Anthropic 接口"


async def test_switchboard_env(fresh_db, monkeypatch):
    from server import switchboard

    async def ensure():
        return "http://127.0.0.1:18081/v1", "fk.yip"
    monkeypatch.setattr(switchboard, "ensure", ensure)
    (fresh_db / "settings.json").write_text(json.dumps({
        "providers": {"switchboard": {}}, "model": "switchboard:router-high", "fast_model": "switchboard:router-low"}), "utf-8")
    env = await worker_sdk.model_env(True)
    assert env["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:18081" and env["ANTHROPIC_MODEL"] == "router-low"
    assert env["ANTHROPIC_DEFAULT_OPUS_MODEL"] == "router-high" and env["ANTHROPIC_AUTH_TOKEN"] == "fk.yip"


class ZeroUsageClient(FakeClient):
    """中转站逐条报 0，只在整轮合计里给数"""

    async def receive_response(self):
        A = sdk.AssistantMessage
        yield A(content=[sdk.TextBlock(text="好")], model="m", usage={"input_tokens": 0, "output_tokens": 0},
                message_id="m1")
        yield sdk.ResultMessage(subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=1,
                                session_id="s", result="好", usage={"input_tokens": 300, "output_tokens": 50})


async def test_usage_from_result_when_messages_report_zero(monkeypatch):
    monkeypatch.setattr(sdk, "ClaudeSDKClient", ZeroUsageClient)
    got = []

    async def step(*a, **k):
        pass
    await worker_claude.session("做", cwd="/tmp", cli_path="", env={}, can_use_tool=None, permission_mode="default",
                                append="", resume="", step=step, thought=step, setting_sources=[], on_usage=got.append,
                                on_rate_limit=None, live=None)
    assert got == [350]
