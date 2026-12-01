"""外部队员的思考：英文的翻成中文再显示，中文、代码片段原样，翻不了用原文。"""
from __future__ import annotations

from server import llm, worker_acp


async def test_to_zh(monkeypatch):
    calls = []

    async def fake_chat(msgs, **kw):
        calls.append(msgs[-1]["content"])
        return "我找到问题了：add 把加法写成了减法。"
    monkeypatch.setattr(llm, "configured", lambda: True)
    monkeypatch.setattr(llm, "chat", fake_chat)
    assert await worker_acp.to_zh("I found the bug: add is subtracting instead of adding.") == "我找到问题了：add 把加法写成了减法。"
    assert await worker_acp.to_zh("先看一下 git status") == "先看一下 git status"
    assert await worker_acp.to_zh("go vet ./...") == "go vet ./..."
    assert len(calls) == 1

    async def broken(msgs, **kw):
        raise llm.LLMError("超时")
    monkeypatch.setattr(llm, "chat", broken)
    assert await worker_acp.to_zh("Now I will write up the report.") == "Now I will write up the report."


async def test_to_zh_without_model(monkeypatch):
    monkeypatch.setattr(llm, "configured", lambda: False)
    assert await worker_acp.to_zh("Now I will write up the report.") == "Now I will write up the report."
