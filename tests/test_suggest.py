# Copyright (c) 2026 imoling. Apache License 2.0, see LICENSE.
"""驻场输入框的建议回复和计划里的测试记录：给人看的样子。"""
import json

import httpx
import pytest

from server import codechange, db, llm, plan, suggest
from server.main import app


def test_check_label_keeps_only_the_check():
    assert codechange.check_label('cd "/a b" && cat > .yip/tmp/spec7.js <<\'EOF\'\nmodule.exports=[') == ""
    assert codechange.check_label('cd "/a" && node --test test/ 2>&1 | tail -20') == "node --test test/"
    assert codechange.check_label("cd /x && npx tsc --noEmit && npm run lint") == "npx tsc --noEmit"
    # 写临时文件的输出里一个「ok」不算测试结果
    ev = {"type": "step", "payload": {"tool": "run_shell", "output": "退出码 0\nok\nsyntax-ok",
                                      "text": "执行 cd /p && cat > .yip/tmp/s.js <<'EOF'\nx"}}
    assert codechange._parse_shell_check_event(ev) is None


def test_old_plan_checks_read_back_tidy(fresh_db, tmp_path):
    pp = str(tmp_path)
    plan.save(pp, {"stages": [{"id": "1", "title": "联机", "accept": "", "status": "done", "commit": "abc",
                               "checks": [{"cmd": "cd \"/p\" && cat > .yip/tmp/a.js <<'EOF'\nx", "ok": True},
                                          {"cmd": "cd \"/p\" && node --test 2>&1 | tail -5", "ok": True}]}],
                   "decided": [], "worker_id": "w"})
    assert plan.load(pp)["stages"][0]["checks"] == [{"cmd": "node --test", "ok": True}]


def test_rule_and_tidy():
    assert suggest.rule("方案如上，推荐先做单机，你确认一下？", 0) == "按你推荐的定，开始做"
    assert suggest.rule("阶段 1 做完了。", 3) == "按计划接着做下一段"
    assert suggest.rule("都做完了。", 0) == ""
    assert suggest.tidy("「先提交，再打个包装到本机」。\n多余") == "先提交，再打个包装到本机"
    assert suggest.tidy("无") == ""


@pytest.fixture
async def client(fresh_db):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            yield c


def _say(pp, role, text, kind=""):
    db.insert("messages", task_id="t1", role=role, content=text, project_path=pp, created_at=db.now(),
              meta=json.dumps({"kind": kind} if kind else {}))


async def test_endpoint_uses_model_once_per_message(client, tmp_path, monkeypatch):
    pp = str(tmp_path / "proj")
    (tmp_path / "proj").mkdir()
    _say(pp, "user", "按方案做第一阶段")
    _say(pp, "assistant", "阶段 1 做完了，9 个测试都过了。要不要先提交再往下做？", kind="turn")
    _say(pp, "assistant", "改了 3 个文件", kind="changes")
    seen = []

    async def fake_chat(messages, **k):  # 模型在系统边界换掉
        seen.append(messages[-1]["content"])
        return "先提交，再接着做阶段 2"
    monkeypatch.setattr(llm, "chat", fake_chat)
    monkeypatch.setattr(llm, "configured", lambda: True)
    r = (await client.get("/api/projects/suggest", params={"path": pp})).json()
    assert r["text"] == "先提交，再接着做阶段 2"
    assert "9 个测试都过了" in seen[0] and "按方案做第一阶段" in seen[0]
    await client.get("/api/projects/suggest", params={"path": pp})
    assert len(seen) == 1

    monkeypatch.setattr(llm, "configured", lambda: False)  # 没模型按规则给
    _say(pp, "assistant", "推荐用 4-3-3，你定？", kind="turn")
    _say(pp, "assistant", "已压缩 WinWork 的上下文", kind="chat")
    r = (await client.get("/api/projects/suggest", params={"path": pp})).json()
    assert r["text"] == "按你推荐的定，开始做"
    _say(pp, "user", "好")
    assert (await client.get("/api/projects/suggest", params={"path": pp})).json()["text"] == ""
