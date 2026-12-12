# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""外部队员换模型：队员页存默认，驻场时临时换（换了人清掉），ACP 读出和切换，Codex 每轮带上。"""
from pathlib import Path

from server import db, external, resident, worker_acp, worker_codex


def test_default_model_saved(fresh_db):
    spec = next(s for s in external.SPECS if s.status == "ready")
    assert external.get_entry(spec.id)["model"] == ""
    external.update(spec.id, {"model": " gpt-6.1-sol "})
    assert external.get_entry(spec.id)["model"] == "gpt-6.1-sol"
    assert external.public_item(spec)["model"] == "gpt-6.1-sol"


def test_resident_model_cleared_on_switch(fresh_db, monkeypatch):
    db.ex("INSERT INTO projects (path, name, last_opened_at) VALUES (?, ?, ?)", ("/p", "p", db.now()))
    monkeypatch.setattr(resident.registry, "get", lambda wid: object())
    resident.set_choice("/p", "ext-codex")
    resident.set_model("/p", "gpt-6-luna")
    assert resident.model_choice("/p") == "gpt-6-luna"
    resident.set_choice("/p", "ext-codex")
    assert resident.model_choice("/p") == "gpt-6-luna", "同一个人不清"
    resident.set_choice("/p", "developer")
    assert resident.model_choice("/p") == "", "换了人清掉"


async def test_acp_models_and_switch():
    c = worker_acp.ACPClient(["x"], Path("/tmp"), {})
    sent = []

    async def req(method, params, timeout=0):
        sent.append((method, params))
        return {"sessionId": "s1", "models": {"availableModels": [{"modelId": "a", "name": "A"}, {"modelId": "b"}],
                                              "currentModelId": "a"}} if method == "session/new" else {}
    c.request = req
    await c.new_session()
    assert c.models() == [{"id": "a", "name": "A"}, {"id": "b", "name": "b"}]
    assert await c.use_model("b") and sent[-1] == ("session/set_model", {"sessionId": "s1", "modelId": "b"})


async def test_acp_config_option_model():
    c = worker_acp.ACPClient(["x"], Path("/tmp"), {})
    sent = []

    async def req(method, params, timeout=0):
        sent.append((method, params))
        return {"sessionId": "s1", "configOptions": [{"id": "mdl", "category": "model", "options": [
            {"group": "g", "options": [{"value": "m1", "name": "M1"}]}, {"value": "m2"}]}]} \
            if method == "session/new" else {}
    c.request = req
    await c.new_session()
    assert [m["id"] for m in c.models()] == ["m1", "m2"]
    assert await c.use_model("m2") and sent[-1][1] == {"sessionId": "s1", "configId": "mdl", "value": "m2"}


async def test_acp_without_models():
    c = worker_acp.ACPClient(["x"], Path("/tmp"), {})

    async def req(method, params, timeout=0):
        return {"sessionId": "s1"}
    c.request = req
    await c.new_session()
    assert c.models() == [] and not await c.use_model("x")


def test_codex_carries_model():
    c = worker_codex.CodexClient(["codex"], Path("/tmp"), {}, model="gpt-6-luna", worker_id="ext-codex")
    assert c._thread_params()["model"] == "gpt-6-luna"
    assert "model" not in worker_codex.CodexClient(["codex"], Path("/tmp"), {}, worker_id="ext-codex")._thread_params()
