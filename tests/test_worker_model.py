"""给队员单独配模型：只管日常、驻场临时换的优先、连不上这一轮换回日常模型、接口校验。"""
from server import db, events, llm, settings, worker
from server.workers import registry


def _setup():
    settings.save({"providers": {"deepseek": {"api_key": "k1"}, "kimi": {"api_key": "k2"}},
                   "model": "deepseek:deepseek-v4-pro", "fast_model": "deepseek:deepseek-flash"})


def _task(tid="t1", wid="content-writer", **kw):
    db.insert("tasks", id=tid, parent_id=kw.pop("parent_id", None), label="", title="t", goal="g", status="running",
              worker_id=wid, run_id="r", created_at=db.now(), updated_at=db.now(), **kw)


def test_resolve_ref_and_own_model(fresh_db):
    _setup()
    assert settings.resolve_ref("kimi:kimi-k3")["model"] == "kimi-k3"
    assert settings.resolve_ref("nope:x") is None and settings.resolve_ref("") is None
    _task()
    s = {"task_id": "t1", "worker_id": "content-writer"}
    assert worker.own_model(s) is None, "没配就跟着设置"
    registry.set_prefs("content-writer", model="kimi:kimi-k3")
    assert registry.prefs("content-writer")["model"] == "kimi:kimi-k3"
    got = worker.own_model(s)
    assert got["provider"] == "kimi" and got["api_key"] == "k2"


def test_resident_choice_wins(fresh_db, tmp_path):
    from server import resident
    _setup()
    pp = str(tmp_path.resolve())
    db.insert("projects", path=pp, name="p", last_opened_at=db.now())
    _task("m1", wid="content-writer", project_path=pp, kind="resident")
    _task("k1", wid="content-writer", parent_id="m1", resident=1)
    registry.set_prefs("content-writer", model="kimi:kimi-k3")
    resident.set_model(pp, "deepseek:deepseek-v4-pro")
    assert worker.own_model({"task_id": "k1", "worker_id": "content-writer"})["model"] == "deepseek-v4-pro"


async def test_agent_uses_own_model_and_falls_back(fresh_db, monkeypatch):
    _setup()
    _task()
    registry.set_prefs("content-writer", model="kimi:kimi-k3")
    seen = []

    async def fake(msgs, tools, **kw):
        o = kw.get("override")
        seen.append(o["model"] if o else "设置")
        if o:
            raise llm.LLMError("HTTP 503: down")
        return {"role": "assistant", "content": "好了", "_usage": 1}
    monkeypatch.setattr(llm, "chat_tools", fake)
    monkeypatch.setattr(worker, "toolset", lambda card, s: _empty())
    s = {"task_id": "t1", "worker_id": "content-writer", "run_id": "r", "goal": "g", "messages": [], "step": 0,
         "constraints": [], "mode": "agent"}
    out = await worker.agent(s)
    assert seen == ["kimi-k3", "设置"] and out["result"] == "好了"
    ev = db.q1("SELECT * FROM task_events WHERE task_id='t1' AND type='model_fallback'")
    assert ev and "kimi" in ev["payload"]["text"]
    seen.clear()
    db.update("tasks", "t1", hard=1)  # 难活：升级到难活模型，不用单独配的
    seen_kw = []

    async def fake2(msgs, tools, **kw):
        seen_kw.append((kw.get("fast"), kw.get("override")))
        return {"role": "assistant", "content": "好", "_usage": 1}
    monkeypatch.setattr(llm, "chat_tools", fake2)
    await worker.agent({**s, "pro": True})
    assert seen_kw == [(False, None)]


async def _empty():
    return [], []


import httpx
import pytest


@pytest.fixture
async def client(fresh_db):
    from server.main import app
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield c


async def test_prefs_api_validates(client, fresh_db):
    _setup()
    r = await client.put("/api/workers/content-writer/prefs", json={"model": "nope:x"})
    assert r.status_code == 400
    r = await client.put("/api/workers/content-writer/prefs", json={"model": "kimi:kimi-k3"})
    assert r.status_code == 200 and r.json()["model"] == "kimi:kimi-k3"
    r = await client.put("/api/workers/content-writer/prefs", json={"model": ""})
    assert r.json()["model"] == ""
    ms = (await client.get("/api/chat-models")).json()["models"]
    assert ms[0]["tag"] == "日常"
