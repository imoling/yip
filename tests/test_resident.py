"""驻场模式：选一个队员一直干，话直接交给他，接着上一轮；干活时说的话排队，这一轮做完马上带上。"""
import asyncio
import subprocess
import time

import httpx
import pytest

from server import db, graph, project, resident, worker_acp
from server.main import app
from server.workers import registry


@pytest.fixture
async def client(fresh_db):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield c


async def wait(pred, timeout=20.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if pred():
            return True
        await asyncio.sleep(0.05)
    return False


def _repo(tmp_path):
    d = tmp_path / "calc"
    d.mkdir()
    (d / "main.py").write_text("print(1)\n")
    (d / "pyproject.toml").write_text("[project]\nname='calc'\n")
    for a in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "i"]):
        subprocess.run(["git", *a], cwd=d, check=True, capture_output=True)
    project.open_project(str(d))
    return str(d.resolve())


def _turn_msgs(mid):
    return [m for m in db.q("SELECT * FROM messages WHERE task_id=? ORDER BY id", (mid,))
            if (m["meta"] or {}).get("kind") == "turn"]


async def test_resident_turns_queue_and_stop(client, tmp_path):
    pp = _repo(tmp_path)
    r = await client.post("/api/say", json={"text": "看一下 main.py", "project_path": pp, "resident": "developer"})
    assert r.status_code == 200 and r.json()["kind"] == "resident"
    mid = r.json()["job"]
    main = db.task(mid)
    assert main["kind"] == "resident" and main["worker_id"] == "developer"
    assert not any((m["meta"] or {}).get("kind") == "plan" for m in db.q("SELECT meta FROM messages WHERE task_id=?", (mid,))), \
        "不经过 Yip 派活"

    # 干活时说的话排队
    r2 = await client.post("/api/say", json={"text": "顺便加个注释", "project_path": pp, "resident": "developer"})
    assert r2.json()["kind"] == "queued" and r2.json()["job"] == mid
    assert await wait(lambda: len(_turn_msgs(mid)) >= 2), "这一轮做完马上带上排队的话再做一轮"
    t = _turn_msgs(mid)[0]
    assert t["meta"]["worker_id"] == "developer" and t["meta"]["who"]
    users = [m for m in db.q("SELECT * FROM messages WHERE task_id=? AND role='user' ORDER BY id", (mid,))]
    assert [u["content"] for u in users] == ["看一下 main.py", "顺便加个注释"]
    assert not any((u["meta"] or {}).get("queued") for u in users), "排队气泡换成正常的话"
    assert db.task(mid)["status"] == "done" and db.task(mid)["note"] == "等你说"

    # 空着时再说：同一段对话、同一个子任务接着来
    kid = resident.kid_of(db.task(mid))
    r3 = await client.post("/api/say", json={"text": "再看看 README", "project_path": pp, "resident": "developer"})
    assert r3.json()["job"] == mid and resident.kid_of(db.task(mid))["id"] == kid["id"]
    await client.post(f"/api/tasks/{mid}/cancel")
    assert await wait(lambda: _turn_msgs(mid)[-1]["content"] == "好，停下了" or len(_turn_msgs(mid)) >= 3)

    # 换人：新队员带上交接单
    await wait(lambda: db.task(mid)["status"] == "done")
    r4 = await client.post("/api/say", json={"text": "写个测试", "project_path": pp, "resident": "tester"})
    other = r4.json()["job"]
    assert other != mid
    hand = [m for m in db.q("SELECT * FROM messages WHERE COALESCE(project_path,'')=? ORDER BY id", (pp,))
            if (m["meta"] or {}).get("kind") == "handoff"]
    assert hand and "带上前面" in hand[-1]["content"]
    assert "交接单" in resident.kid_of(db.task(other))["goal"]
    await wait(lambda: db.task(other)["status"] == "done")

    # /新事 结束这个目录的驻场对话
    r5 = await client.post("/api/say", json={"text": "/新事", "project_path": pp})
    assert r5.json()["kind"] == "fresh"
    assert resident.active(pp) == []


def test_choice_defaults(fresh_db, tmp_path):
    pp = _repo(tmp_path)
    assert resident.choice(pp, "code") == "developer"
    assert resident.choice(pp, "writing") == resident.YIP
    resident.set_choice(pp, resident.YIP)
    assert resident.choice(pp, "code") == resident.YIP


def test_relay_with_external_goes_whole(fresh_db, monkeypatch):
    from types import SimpleNamespace
    ext = SimpleNamespace(id="ext-codex", kind="acp")
    real = registry.get
    monkeypatch.setattr(registry, "get", lambda wid: ext if wid == "ext-codex" else real(wid))
    subs = [{"title": "需求", "goal": "a", "steps": 3, "after": [], "accept": [], "worker_id": "developer", "reason": ""},
            {"title": "写代码", "goal": "b", "steps": 5, "after": [0], "accept": ["x"], "worker_id": ext.id, "reason": ""},
            {"title": "审查", "goal": "c", "steps": 3, "after": [1], "accept": [], "worker_id": "code-reviewer", "reason": ""}]
    one = graph.whole_to_external(subs, "做个小工具")
    assert len(one) == 1 and one[0]["worker_id"] == ext.id and one[0]["goal"] == "做个小工具"
    par = [dict(x, after=[]) for x in subs]
    assert graph.whole_to_external(par, "g") == par, "同时做的几块不合并"


def test_cli_resume_commands(fresh_db):
    me = {"id": "k1", "ext_session": "019a-abcdef12"}
    assert worker_acp._resume_cmd(["codex", "exec", "--skip-git-repo-check", "-"], me, True) == \
        ["codex", "exec", "resume", "019a-abcdef12", "--skip-git-repo-check", "-"]
    assert worker_acp._resume_cmd(["codex", "exec", "-"], {"id": "k1"}, True) == ["codex", "exec", "-"]
    assert worker_acp._resume_cmd(["codex", "exec", "-"], me, False) == ["codex", "exec", "-"]
    assert worker_acp._resume_cmd(["claude", "-p"], me, True) == ["claude", "--resume", "019a-abcdef12", "-p"]
    assert worker_acp.SID_RE.match("session id: 019a2b3c-4d5e").group(1) == "019a2b3c-4d5e"


@pytest.mark.asyncio
async def test_resident_compact_and_context_status(tmp_path, monkeypatch):
    from server import db, events, llm, project, resident, worker_acp
    from server.workers import registry

    monkeypatch.setattr(llm, "configured", lambda: False)
    proj = tmp_path / "demo"
    proj.mkdir()
    pp = str(proj.resolve())
    project.open_project(pp)
    wid = "developer"
    resident.set_choice(pp, wid)

    cur = resident._create(pp, wid, "第一轮目标")
    kid = resident.kid_of(cur)
    db.update("tasks", kid["id"], status="done", ext_session="sess-old-1", tokens_used=150_000)

    for i in range(10):
        events.message(cur["id"], "user", f"问题 {i}", project_path=pp)
        events.message(cur["id"], "assistant", f"结论 {i}", project_path=pp, kind="turn", worker_id=wid)

    st = resident.context_status(pp, wid)
    assert st is not None
    assert st["turns"] == 10 and st["level"] == "warm" and st["can_compact"] is True

    res = await resident.compact(pp, wid=wid, focus="保留接口改动")
    assert res["ok"] is True and res["turns"] == 10
    assert "保留接口改动" in res["summary"]

    kid_after = db.task(kid["id"])
    assert kid_after["ext_session"] == ""
    assert int(kid_after["tokens_used"]) == 0
    assert "保留接口改动" in (kid_after["handoff_note"] or "")

    # 压缩后水位归零
    st2 = resident.context_status(pp, wid)
    assert st2["turns"] == 0 and st2["level"] == "ok" and st2["compacted"] is True

    # 下一轮 fresh prompt 应带上压缩交接摘要
    card = registry.get(wid)
    prompt = worker_acp._resident_prompt(card, {"task_id": kid["id"], "goal": "继续下一步", "inbox": ["继续下一步"]}, proj, fresh=True)
    assert "上下文压缩交接摘要" in prompt and "保留接口改动" in prompt


@pytest.mark.asyncio
async def test_acp_node_auto_compacts_on_context_overflow(tmp_path, monkeypatch):
    from server import db, events, llm, project, resident, worker_acp

    monkeypatch.setattr(llm, "configured", lambda: False)
    proj = tmp_path / "demo2"
    proj.mkdir()
    pp = str(proj.resolve())
    project.open_project(pp)
    wid = "developer"
    cur = resident._create(pp, wid, "长任务")
    kid = resident.kid_of(cur)
    db.update("tasks", kid["id"], status="running", ext_session="sess-full")
    events.message(cur["id"], "user", "之前一轮", project_path=pp)
    events.message(cur["id"], "assistant", "之前结论", project_path=pp, kind="turn", worker_id=wid)

    calls = {"n": 0}

    async def fake_once(s: dict) -> dict:
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("API error: maximum context length exceeded")
        assert (db.task(kid["id"]) or {}).get("ext_session") == ""
        return {"result": "压缩接力后成功", "inbox": []}

    monkeypatch.setattr(worker_acp, "_acp_node_once", fake_once)
    out = await worker_acp.acp_node({"task_id": kid["id"], "worker_id": wid, "goal": "继续"})
    assert calls["n"] == 2
    assert out["result"] == "压缩接力后成功"


def test_plan_listed_before_work_is_kept(fresh_db, tmp_path):
    """队员开工前在边干边说里列【计划】，收尾只报「第 1 段完成」：左栏照样要有计划"""
    from server import events, plan
    pp = _repo(tmp_path)
    main = resident._create(pp, "developer", "加截止日期和导出 CSV")
    kid = db.q("SELECT * FROM tasks WHERE parent_id=?", (main["id"],))[0]
    events.event(kid["id"], "thought", events.thought_text(
        "【计划】\n1. 截止日期：能设能清，逾期标红\n2. 导出 CSV：中文不乱码" + "，带说明" * 120 + "\n\n先看代码"))
    db.update("tasks", kid["id"], status="done", result="第 1 段完成：截止日期能设能清\n【做完了】1")
    asyncio.run(resident.turn_done(db.task(kid["id"])))
    st = plan.load(pp)["stages"]
    assert [s["title"] for s in st] == ["截止日期", "导出 CSV"]
    assert st[0]["status"] == "done" and st[1]["status"] != "done"
