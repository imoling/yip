# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""第一次见面：什么时候弹、聊着配时 Yip 问什么、外部队员默认上岗。"""
import httpx

from server import db, external, settings, soul
from server.main import app


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


async def test_show_only_for_new_owner(fresh_db, monkeypatch):
    monkeypatch.delenv("SA_API_TOKEN", raising=False)
    import server.main as m
    monkeypatch.setattr(m, "_ollama_models", _none)
    async with _client() as c:
        r = (await c.get("/api/welcome")).json()
        assert r["show"] and not r["configured"]
        await c.post("/api/welcome/done", json={})
        assert not (await c.get("/api/welcome")).json()["show"], "走过一次就不再弹"


async def _none():
    return []


async def test_chat_mode_hint_and_first_question(fresh_db, monkeypatch):
    monkeypatch.delenv("SA_API_TOKEN", raising=False)
    import server.main as m
    monkeypatch.setattr(m, "_ollama_models", _none)
    async with _client() as c:
        await c.post("/api/welcome/done", json={"chat": True})
    assert settings.yip()["welcome_chat"]
    hint = soul.onboarding_hint()
    assert "set_persona" in hint and "set_workspace" in hint and "finish_welcome" in hint
    msg = db.q1("SELECT content FROM messages ORDER BY id DESC LIMIT 1")["content"]
    assert "叫我什么" in msg
    from server import setup
    await setup.call("finish_welcome", {})
    assert not settings.yip()["welcome_chat"] and "set_workspace" not in soul.onboarding_hint()


def test_default_on_external(fresh_db, monkeypatch):
    import dataclasses
    spec = dataclasses.replace(external.SPECS[0], default_on=True)
    monkeypatch.setitem(external.BY_ID, spec.id, spec)
    monkeypatch.setattr(external, "_found", lambda sid: sid == spec.id)
    assert external.get_entry(spec.id)["enabled"] is (spec.status == "ready")
    external.update(spec.id, {"enabled": False})
    assert not external.get_entry(spec.id)["enabled"], "主人关过就按主人的"
