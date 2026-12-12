"""外部队员的安全接法：环境变量白名单、Antigravity 4 倍配额防护、Codex app-server 审批、Claude SDK 放行规则。"""
from __future__ import annotations

import sys
import textwrap
import time
from pathlib import Path

from fastapi.testclient import TestClient

from server import db, external, main, worker_claude


def test_env_whitelist_drops_other_secrets(fresh_db, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-ambient")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-ambient")
    monkeypatch.setenv("GITHUB_TOKEN", "ghp-x")
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:7890")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", "/tmp/cc")

    env = external.runtime_env("ext-claude-code")  # 默认密钥模式，没填密钥：用 shell 里本家的
    assert env["ANTHROPIC_API_KEY"] == "sk-ant-ambient"
    assert "OPENAI_API_KEY" not in env and "GITHUB_TOKEN" not in env
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:7890" and env["CLAUDE_CONFIG_DIR"] == "/tmp/cc"

    external.update("ext-claude-code", {"auth_mode": "cli"})  # 本机登录：本家密钥也不给，免得改走按量计费
    assert "ANTHROPIC_API_KEY" not in external.runtime_env("ext-claude-code")
    blank = worker_claude.options_env("ext-claude-code")
    assert blank["ANTHROPIC_API_KEY"] == "" and blank["GITHUB_TOKEN"] == "" and blank["OPENAI_API_KEY"] == ""

    external.update("ext-claude-code", {"auth_mode": "api_key", "api_key": "sk-ant-yip"})
    assert worker_claude.options_env("ext-claude-code")["ANTHROPIC_API_KEY"] == "sk-ant-yip"
    assert "ANTHROPIC_API_KEY" not in external.runtime_env("ext-codex")


def test_agy_never_runs_custom_agent(fresh_db, tmp_path):
    pr = external.probe("ext-agy", f"{sys.executable} acp --agent mine")
    assert pr["installed"] is False and "4 倍" in pr["reason"]
    assert external.probe("ext-agy", f"{sys.executable} acp")["installed"] is True
    (tmp_path / ".agents" / "agents").mkdir(parents=True)
    (tmp_path / ".agents" / "agents" / "reviewer.md").write_text("---\nname: reviewer\n---\n", "utf-8")
    assert external.agy_custom_agents(tmp_path) == ["reviewer"]


def test_protocol_keeps_old_custom_commands(fresh_db):
    assert external.protocol_of("ext-codex", ["/x/codex", "app-server"]) == "app-server"
    assert external.protocol_of("ext-codex", ["/x/codex", "exec", "-"]) == "cli"
    assert external.protocol_of("ext-claude-code", []) == "sdk"
    assert external.protocol_of("ext-claude-code", ["/x/claude"]) == "sdk"
    assert external.protocol_of("ext-claude-code", ["/x/claude", "-p"]) == "cli"


def test_claude_needs_ask_follows_yip_modes(tmp_path):
    pd = str(tmp_path)
    inside = {"file_path": str(tmp_path / "a.py")}
    outside = {"file_path": "/etc/hosts"}
    assert worker_claude.needs_ask("Read", {}, "auto", [], pd) is False
    assert worker_claude.needs_ask("Edit", inside, "auto", [], pd) is False
    assert worker_claude.needs_ask("Edit", outside, "auto", [], pd) is True
    assert worker_claude.needs_ask("Bash", {"command": "pytest -q"}, "auto", [], pd) is False
    assert worker_claude.needs_ask("Bash", {"command": "rm -rf build"}, "auto", [], pd) is True
    assert worker_claude.needs_ask("Bash", {"command": "pytest -q"}, "ask_writes", [], pd) is True
    assert worker_claude.needs_ask("Bash", {"command": "rm -rf build"}, "auto", ["claude:Bash"], pd) is False
    assert worker_claude.needs_ask("Bash", {"command": "rm -rf build"}, "allow_all", [], pd) is False


MOCK_CODEX = textwrap.dedent('''
    import json, os, sys
    def send(o):
        assert "jsonrpc" not in o
        sys.stdout.write(json.dumps(o, ensure_ascii=False) + "\\n"); sys.stdout.flush()
    cwd = os.getcwd()
    for line in sys.stdin:
        m = json.loads(line)
        assert "jsonrpc" not in m, m
        meth, rid = m.get("method"), m.get("id")
        if meth == "initialize":
            send({"id": rid, "result": {"userAgent": "mock"}})
        elif meth == "account/read":
            send({"id": rid, "result": {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True}})
        elif meth == "thread/start":
            p = m["params"]
            assert p["sandbox"] == "workspace-write", p
            cwd = p["cwd"]
            send({"id": rid, "result": {"thread": {"id": "th-1"}}})
        elif meth == "turn/start":
            send({"id": rid, "result": {"turn": {"id": "tu-1", "status": "inProgress"}}})
            send({"method": "item/started", "params": {"item": {"type": "commandExecution", "command": "npm install left-pad"}}})
            send({"id": 500, "method": "item/commandExecution/requestApproval",
                  "params": {"threadId": "th-1", "turnId": "tu-1", "itemId": "i1", "command": "npm install left-pad",
                             "reason": "需要联网"}})
            reply = json.loads(sys.stdin.readline())
            ok = reply["result"]["decision"] == "accept"
            if ok:
                open(os.path.join(cwd, "codex_out.md"), "w").write("ok\\n")
            send({"method": "item/completed", "params": {"item": {"type": "agentMessage", "phase": "commentary", "text": "看一下"}}})
            send({"method": "item/completed", "params": {"item": {"type": "agentMessage", "phase": None,
                  "text": "装好了" if ok else "没装：主人没允许"}}})
            send({"method": "turn/completed", "params": {"threadId": "th-1", "turn": {"id": "tu-1", "status": "completed"}}})
        elif rid is not None:  # 真的 app-server 对不认识的方法回错误，不会不理
            send({"id": rid, "error": {"code": -32601, "message": "method not found"}})
''')


def _wait(fn, n=120):
    for _ in range(n):
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    return None


def _run_codex(c, tmp_path, decision):
    script = tmp_path / "mock_codex.py"
    script.write_text(MOCK_CODEX, "utf-8")
    c.put("/api/external-agents/ext-codex", json={"enabled": True, "command": f"{sys.executable} {script} app-server"})
    tr = c.post("/api/workers/ext-codex/try", json={"text": "装个依赖"}).json()
    mid, kid = tr["job"], tr["task"]
    row = _wait(lambda: db.q1("SELECT * FROM approvals WHERE task_id=? AND status='pending'", (kid,)))
    assert row, "Codex 的审批请求没进「等你确认」"
    assert "npm install" in row["summary"]
    c.post(f"/api/approvals/{row['id']}", json={"decision": decision})
    st = _wait(lambda: (lambda s: s if s["children"][0]["status"] in ("done", "failed") else None)(
        c.get(f"/api/tasks/{mid}").json()))
    return st


def test_codex_app_server_asks_and_follows_answer(fresh_db, tmp_path):
    with TestClient(main.app) as c:
        st = _run_codex(c, tmp_path, "allow")
        child = st["children"][0]
        assert child["status"] == "done", st
        assert child["result"] == "装好了"  # 取最后的正式回复，不要过程里的 commentary
        assert "codex_out.md" in [a["name"] for a in st["artifacts"]]


def test_codex_app_server_decline(fresh_db, tmp_path):
    with TestClient(main.app) as c:
        st = _run_codex(c, tmp_path, "deny")
        assert "主人没允许" in (st["children"][0]["result"] or "")


def test_codex_check_reads_account_without_turn(fresh_db, tmp_path):
    script = tmp_path / "mock_codex.py"
    script.write_text(MOCK_CODEX, "utf-8")
    with TestClient(main.app) as c:
        c.put("/api/external-agents/ext-codex", json={"command": f"{sys.executable} {script} app-server"})
        r = c.post("/api/external-agents/ext-codex/check", json={}).json()
        assert r["ok"] is True and "app-server" in r["message"], r


def test_icon_theme_setting(fresh_db):
    """图标主题：默认简洁，只认 simple / plush。"""
    from server import settings
    assert settings.yip()["icons"] == "simple"
    settings.save({"yip": {"icons": "plush"}})
    assert settings.yip()["icons"] == "plush"
    settings.save({"yip": {"icons": "neon"}})
    assert settings.yip()["icons"] == "plush"
