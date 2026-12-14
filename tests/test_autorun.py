# Copyright (c) 2026 imoling. Apache License 2.0, see LICENSE.
"""做完为止：主人说「我去睡了」后驻场队员一段段做下去，每段一个提交，提问按推荐先定，做完报一句。

队员是回放协议消息的假 Codex app-server 进程，项目是真的 git 仓库，不碰真模型。"""
import asyncio
import subprocess
import sys
import textwrap
import time

import httpx
import pytest

from server import autorun, awake, db, plan, project
from server.main import app

MOCK = textwrap.dedent('''
    import json, os, sys
    def send(o):
        sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\\n"); sys.stdout.flush()
    cwd, n = os.getcwd(), 0
    for line in sys.stdin:
        m = json.loads(line)
        meth, rid = m.get("method"), m.get("id")
        if meth == "initialize":
            send({"id": rid, "result": {"userAgent": "mock"}})
        elif meth == "account/read":
            send({"id": rid, "result": {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True}})
        elif meth == "thread/start":
            cwd = m["params"]["cwd"]
            send({"id": rid, "result": {"thread": {"id": "th-1"}}})
        elif meth == "turn/start":
            n += 1
            said = json.dumps(m["params"], ensure_ascii=False)
            send({"id": rid, "result": {"turn": {"id": f"tu-{n}", "status": "inProgress"}}})
            if n == 1:
                send({"id": 900, "method": "item/tool/requestUserInput", "params": {"threadId": "th-1", "turnId": "tu-1",
                      "itemId": "q", "questions": [{"id": "dir", "header": "方向", "question": "先做单机还是联机？",
                      "options": [{"label": "先做单机（推荐）", "description": ""}, {"label": "先做联机", "description": ""}]}]}})
                got = json.loads(sys.stdin.readline())["result"]["answers"]["dir"]["answers"][0]
            else:
                got = ""
            open(os.path.join(cwd, f"stage{n}.js"), "w").write(f"// {n}\\n")
            rule = "做完为止" in said
            plan_txt = "【计划】\\n1. 球员卡：能抽卡\\n2. 体能：会累\\n3. 联机：能对战\\n\\n" if n == 1 else ""
            text = plan_txt + f"第 {n} 段做完了；规矩={rule}；{got}\\n【做完了】{n}" + ("\\n【全部做完】" if n == 3 else "")
            send({"method": "item/completed", "params": {"item": {"type": "agentMessage", "phase": None, "text": text}}})
            send({"method": "turn/completed", "params": {"threadId": "th-1", "turn": {"id": f"tu-{n}", "status": "completed"}}})
        elif rid is not None:
            send({"id": rid, "error": {"code": -32601, "message": "method not found"}})
''')


@pytest.fixture
async def client(fresh_db):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield c


async def wait(pred, timeout=30.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        v = pred()
        if v:
            return v
        await asyncio.sleep(0.05)
    return None


def _git(d, *a):
    return subprocess.run(["git", *a], cwd=d, capture_output=True, text=True).stdout


async def test_leaving_runs_until_done(client, tmp_path):
    d = tmp_path / "game"
    d.mkdir()
    (d / "engine.js").write_text("// v0\n")
    (d / "package.json").write_text('{"name": "game"}\n')
    project.open_project(str(d))
    pp = str(d.resolve())
    script = tmp_path / "mock_codex.py"
    script.write_text(MOCK, "utf-8")
    await client.put("/api/external-agents/ext-codex", json={"enabled": True, "command": f"{sys.executable} {script} app-server"})

    r = await client.post("/api/say", json={"text": "按部就班，我准备睡觉了，你直接完成所有的开发", "project_path": pp,
                                            "resident": "ext-codex"})
    mid = r.json()["job"]
    assert autorun.is_on(pp) and awake.holding(), "说了要去睡，就开做完为止、不让 Mac 睡"
    end = await wait(lambda: db.q1("SELECT * FROM messages WHERE task_id=? AND json_extract(meta,'$.kind')='autorun'", (mid,)))
    assert end, [m["content"] for m in db.q("SELECT content FROM messages WHERE task_id=?", (mid,))]
    assert "全部做完了" in end["content"] and "跑了 3 轮" in end["content"]
    assert "先做单机还是联机？ → 先做单机（推荐）" in end["content"], "替你定的事要报出来"
    assert not autorun.is_on(pp) and not awake.holding()
    assert not db.q1("SELECT 1 FROM approvals WHERE tool='ask_user'"), "主人不在，不该挂着问题等"

    turns = [m["content"] for m in db.q("SELECT content, meta FROM messages WHERE task_id=? ORDER BY id", (mid,))
             if (m["meta"] or {}).get("kind") == "turn"]
    assert len(turns) == 3 and all("规矩=True" in t for t in turns), turns
    autos = db.q("SELECT meta FROM messages WHERE task_id=? AND json_extract(meta,'$.auto')=1", (mid,))
    assert [a["meta"]["round"] for a in autos] == [2, 3]
    log = _git(d, "log", "--format=%s")
    assert "开跑前的样子" in log and log.count("yip：第") == 3, log
    assert "stage3.js" in _git(d, "show", "--name-only", "--format=", "HEAD")
    last = db.q("SELECT content, meta FROM messages WHERE task_id=? AND json_extract(meta,'$.kind')='turn' ORDER BY id", (mid,))[-1]
    assert "【全部做完】" not in last["content"] and last["meta"].get("commit"), "标记不给主人看；改动卡片标出提交号"

    pl = (await client.get("/api/projects/plan", params={"path": pp})).json()
    assert [(x["title"], x["status"]) for x in pl["stages"]] == [("球员卡", "done"), ("体能", "done"), ("联机", "done")]
    assert all(x["commit"] for x in pl["stages"]) and pl["stages"][0]["accept"] == "能抽卡"
    assert pl["decided"][0]["a"] == "先做单机（推荐）" and pl["worker_id"] == "ext-codex"
    r = await client.post("/api/projects/plan/revise", json={"path": pp, "index": 0, "text": "先做联机"})
    assert r.status_code == 200, r.text
    assert plan.load(pp)["decided"][0]["revised"] == "先做联机"
    said = db.q("SELECT content FROM messages WHERE task_id=? AND role='user' ORDER BY id", (mid,))[-1]["content"]
    assert said == "改一下：先做联机"


async def test_owner_switch_off_reports(client, tmp_path):
    d = tmp_path / "doc"
    d.mkdir()
    project.open_project(str(d))
    pp = str(d.resolve())
    r = await client.put("/api/projects/resident", json={"path": pp, "autorun": True})
    assert r.json()["autorun"] is True and awake.holding()
    st = (await client.get("/api/state", params={"project_path": pp})).json()
    assert st["autorun"]["on"] is True
    r = await client.put("/api/projects/resident", json={"path": pp, "autorun": False})
    assert r.json()["autorun"] is False and not awake.holding()


def test_wants_only_clear_leaving():
    for t in ["我准备睡觉了，你直接完成所有的开发", "我去睡了", "做完为止", "全部做完再叫我", "不用问我，一口气做完"]:
        assert autorun.wants(t), t
    for t in ["直接做吧", "改一下按钮颜色", "先给我方案", "全部"]:
        assert not autorun.wants(t), t


def test_verdict_stops_on_marks_stall_and_caps():
    v = autorun.verdict
    assert v({"rounds": 1}, "收尾\n【全部做完】", 2, 0, 0, True) == "全部做完了"
    assert v({"rounds": 1}, "【卡住】缺数据库密码", 0, 0, 0, True) == "卡住了：缺数据库密码"
    assert "没有改动" in v({"rounds": 3, "stall": 2}, "又看了一遍", 0, 0, 0, True)
    assert v({"rounds": 3, "stall": 2}, "写好了文档", 0, 0, 0, False) == "", "不是代码工程不按改动判卡住"
    assert "30 轮" in v({"rounds": 30}, "继续", 1, 0, 0, True)
    assert "上限" in v({"rounds": 2}, "继续", 1, 500, 400, True)
    assert v({"rounds": 2}, "这段做完了", 1, 10, 400, True) == ""
    assert autorun.pick(["先做联机", "先做单机（推荐）"]) == "先做单机（推荐）"
    assert autorun.pick(["甲", "乙"]) == "甲"


def test_marks_hidden_from_owner():
    assert autorun.strip_marks("第 3 段做完了\n【全部做完】") == "第 3 段做完了"
    assert autorun.strip_marks("【卡住】缺数据库密码") == "卡住了：缺数据库密码"


async def test_switch_on_while_idle_starts_right_away(client, tmp_path):
    """队员停下等主人拍板时点亮开关：马上开跑，不用再说一句；init 过但没提交过的仓库先补一个开跑前的提交"""
    d = tmp_path / "idle"
    d.mkdir()
    (d / "package.json").write_text('{"name": "idle"}\n')
    _git(d, "init", "-q")
    project.open_project(str(d))
    pp = str(d.resolve())
    script = tmp_path / "mock_codex.py"
    script.write_text(MOCK.replace("if n == 1:", "if n == 99:"), "utf-8")
    await client.put("/api/external-agents/ext-codex", json={"enabled": True, "command": f"{sys.executable} {script} app-server"})
    r = await client.post("/api/say", json={"text": "先给我方案", "project_path": pp, "resident": "ext-codex"})
    mid = r.json()["job"]
    assert await wait(lambda: db.q1("SELECT 1 FROM messages WHERE task_id=? AND json_extract(meta,'$.kind')='turn'", (mid,)))
    await wait(lambda: (db.task(mid) or {}).get("status") in db.TERMINAL or None, timeout=5)

    r = await client.put("/api/projects/resident", json={"path": pp, "autorun": True})
    assert r.json()["started"] is True
    end = await wait(lambda: db.q1("SELECT * FROM messages WHERE task_id=? AND json_extract(meta,'$.kind')='autorun'", (mid,)))
    assert end and "全部做完了" in end["content"] and "跑了 2 轮" in end["content"], end
    first = db.q1("SELECT content, meta FROM messages WHERE task_id=? AND json_extract(meta,'$.auto')=1 ORDER BY id", (mid,))
    assert first["content"] == autorun.START and first["meta"]["round"] == 1
    assert "开跑前的样子" in _git(d, "log", "--format=%s")


async def test_switch_off_before_any_round_says_nothing(client, tmp_path):
    d = tmp_path / "quiet"
    d.mkdir()
    project.open_project(str(d))
    pp = str(d.resolve())
    autorun.turn_on(pp, "")
    autorun.stop(pp, "t_none", autorun.OFF)
    assert not autorun.is_on(pp)
    assert not db.q1("SELECT 1 FROM messages WHERE json_extract(meta,'$.kind')='autorun'"), "一轮没跑就关掉：不报"
