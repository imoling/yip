# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""外部队员出问题交给 Yip：提示写下一步，Yip 在对话里自己查、自己装。"""
import json

from server import external, llm, setup
from server.router import front


def test_next_step_says_what_to_do(fresh_db):
    agy = external.BY_ID["ext-agy"]
    assert agy.install_cmd.startswith("curl -fsSL https://antigravity.google/cli/install.sh")
    assert external.next_step(agy, external.get_entry("ext-agy")) == "点一键安装，装好后在终端运行 agy login 登录一次"
    hermes = external.BY_ID["ext-hermes"]
    assert "uv" in external.next_step(hermes, external.get_entry("ext-hermes"))
    external.update("ext-grok", {"auth_mode": "api_key"})
    assert "填密钥" in external.next_step(external.BY_ID["ext-grok"], external.get_entry("ext-grok"))


async def test_check_and_install_tools(fresh_db, monkeypatch):
    monkeypatch.setattr(external, "search_path", lambda base="": "/nonexistent")
    out = await setup.call("check_worker", {"id": "ext-codex"})
    assert "还没装 Codex" in out and "npm install -g @openai/codex" in out
    out = await setup.call("check_worker", {"id": "Antigravity"})  # 名字也认
    assert "agy login" in out
    out = await setup.call("install_worker", {"id": "ext-codex"})
    assert "Node.js" in out, "没装 node 说清楚"
    assert "没有" in await setup.call("check_worker", {"id": "ext-nope"})
    out = await setup.call("set_worker_command", {"id": "ext-codex", "command": "/nope/codex app-server"})
    assert "已改" in out and external.get_entry("ext-codex")["command"] == "/nope/codex app-server"


async def test_yip_fixes_it_in_chat(fresh_db, monkeypatch):
    """主人点「交给 Yip」发来情况：Yip 先 check_worker，再 install_worker，最后说结果"""
    called = []

    async def fake_check(aid):
        called.append(("check", aid))
        return "Codex：还没装 Codex" if len(called) == 1 else "Codex：已检测到本机命令\n测试连通：连通正常"

    async def fake_install(aid):
        called.append(("install", aid))
        return "安装完成，已检测到命令"
    monkeypatch.setattr(setup, "check_worker", fake_check)
    monkeypatch.setattr(setup, "install_worker", fake_install)
    plan = iter([("check_worker", {"id": "ext-codex"}), ("install_worker", {"id": "ext-codex"}),
                 ("check_worker", {"id": "ext-codex"}), None])
    sys_seen = []

    async def fake_stream(msgs, tools, **k):
        sys_seen.append(msgs[0]["content"])
        step = next(plan)
        if step is None:
            return {"role": "assistant", "content": "装好了，Codex 已经接上"}
        return {"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{len(called)}", "type": "function", "function": {"name": step[0], "arguments": json.dumps(step[1])}}]}
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "chat_tools_stream", fake_stream)
    out = await front.reply("外部队员 Codex（ext-codex）接不上，帮我在这台电脑上把它装好、接上\n现在的情况：还没装 Codex")
    assert called == [("check", "ext-codex"), ("install", "ext-codex"), ("check", "ext-codex")]
    assert "接上" in out and "check_worker" in sys_seen[0]
