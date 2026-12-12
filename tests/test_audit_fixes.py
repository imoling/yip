"""体检修复专项回归测试：鉴权 Origin 防护、产物派生预览令牌、SQLite 索引与原子入队、配置原子写、子树监听、动态并发闸门。"""
from __future__ import annotations

import asyncio
import os
import stat
from pathlib import Path

import httpx
import pytest
from starlette.testclient import TestClient

from server import artifacts, db, project, runner, settings
from server.main import app

TOKEN = "audit-secret-token"


def _client():
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:8770")


async def test_cross_origin_post_blocked_without_token(monkeypatch, fresh_db):
    monkeypatch.delenv("SA_API_TOKEN", raising=False)
    async with _client() as c:
        r_bad = await c.post("/api/tasks", headers={"Origin": "http://evil.example"}, json={"goal": ""})
        assert r_bad.status_code == 403
        r_same = await c.post("/api/tasks", headers={"Origin": "http://127.0.0.1:8770"}, json={"goal": ""})
        assert r_same.status_code == 400
        r_tauri = await c.post("/api/tasks", headers={"Origin": "tauri://localhost"}, json={"goal": ""})
        assert r_tauri.status_code == 400


def test_cross_origin_ws_blocked_without_token(monkeypatch, fresh_db):
    monkeypatch.delenv("SA_API_TOKEN", raising=False)
    with TestClient(app) as tc:
        with pytest.raises(Exception):
            with tc.websocket_connect("/api/projects/terminal?path=/tmp", headers={"Origin": "http://evil.example"}):
                pass


async def test_view_uses_scoped_hmac_token_and_referrer_policy(monkeypatch, fresh_db, tmp_path):
    monkeypatch.setenv("SA_API_TOKEN", TOKEN)
    f = tmp_path / "demo.html"
    f.write_text("<h1>ok</h1>", encoding="utf-8")
    aid = db.insert("artifacts", task_id="t1", main_id="m1", worker_id="w1",
                    path=str(f), name="demo.html", kind="doc", size=11, preview="ok", created_at=db.now())
    scoped = artifacts.view_token(aid)
    assert scoped != TOKEN and scoped != "-"
    async with _client() as c:
        # 全局 SA_API_TOKEN 明文不可再用于 /view/
        r_raw = await c.get(f"/view/{TOKEN}/{aid}/demo.html")
        assert r_raw.status_code == 401
        # 派生只读令牌可用，且带 Referrer-Policy: no-referrer
        r_ok = await c.get(f"/view/{scoped}/{aid}/demo.html")
        assert r_ok.status_code == 200
        assert r_ok.headers.get("referrer-policy") == "no-referrer"
        assert r_ok.headers.get("x-content-type-options") == "nosniff"


def test_db_indexes_and_atomic_enqueue(fresh_db):
    conn = db.connect()
    idx_names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
    for expected in (
        "idx_tasks_parent_created",
        "idx_task_events_task_type_id",
        "idx_messages_project_id",
        "idx_artifacts_main_created",
        "idx_approvals_status_main",
    ):
        assert expected in idx_names
    q1 = db.enqueue("t1", {"subtask_id": "s1"})
    q2 = db.enqueue("t1", {"subtask_id": "s2"})
    rows = db.q("SELECT id, seq FROM task_queue WHERE id IN (?, ?) ORDER BY id", (q1, q2))
    assert [r["seq"] for r in rows] == [1, 2]


def test_settings_atomic_write_and_corrupt_backup(fresh_db):
    settings._write({"providers": {}, "model": "a:b", "fast_model": "", "yip": {}})
    p = settings._path()
    assert p.exists()
    if os.name != "nt":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert settings.load()["model"] == "a:b"
    # 损坏后自动留备份，不丢现场
    p.write_text("{broken json", encoding="utf-8")
    loaded = settings.load()
    assert loaded["model"] == ""
    backups = list(p.parent.glob("settings.json.corrupt.*"))
    assert len(backups) == 1


def test_dir_fingerprint_detects_nested_change(tmp_path: Path):
    sub = tmp_path / "src"
    sub.mkdir()
    target = sub / "app.ts"
    target.write_text("v1", encoding="utf-8")
    fp1 = project.dir_fingerprint(tmp_path)
    target.write_text("v2-updated", encoding="utf-8")
    os.utime(target, (target.stat().st_atime, target.stat().st_mtime + 2))
    fp2 = project.dir_fingerprint(tmp_path)
    assert fp1 != fp2


async def test_dynamic_gate_respects_live_limit():
    limit = [2]
    gate = runner._DynamicGate(lambda: limit[0])
    peak = 0
    cur = 0

    async def worker_task():
        nonlocal peak, cur
        async with gate:
            cur += 1
            peak = max(peak, cur)
            await asyncio.sleep(0.03)
            cur -= 1

    await asyncio.gather(*(worker_task() for _ in range(5)))
    assert peak == 2


async def test_messages_cursor_pagination(fresh_db):
    now = db.now()
    ids = []
    for i in range(5):
        ids.append(db.insert("messages", task_id=None, role="user", content=f"msg-{i}",
                             meta={}, project_path="", created_at=now + i))
    async with _client() as c:
        r1 = await c.get("/api/messages", params={"limit": 2})
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["has_more"] is True
        assert [m["content"] for m in d1["messages"]] == ["msg-3", "msg-4"]
        r2 = await c.get("/api/messages", params={"before_id": d1["messages"][0]["id"], "limit": 2})
        d2 = r2.json()
        assert d2["has_more"] is True
        assert [m["content"] for m in d2["messages"]] == ["msg-1", "msg-2"]
        r3 = await c.get("/api/messages", params={"before_id": d2["messages"][0]["id"], "limit": 2})
        d3 = r3.json()
        assert d3["has_more"] is False
        assert [m["content"] for m in d3["messages"]] == ["msg-0"]


async def test_windows_terminal_graceful_fallback(monkeypatch, tmp_path):
    from server import terminal
    monkeypatch.setattr("builtins.__import__", _block_winpty(__import__))
    with pytest.raises(terminal.TerminalUnavailableError):
        await terminal._run_windows_pty(None, tmp_path, 80, 24)


def _block_winpty(real_import):
    def _imp(name, *a, **k):
        if name == "winpty":
            raise ImportError("no winpty")
        return real_import(name, *a, **k)
    return _imp


async def test_storage_purge_and_cleanup(fresh_db, tmp_path):
    import sqlite3
    from server import storage

    cp = tmp_path / "checkpoints.db"
    conn = sqlite3.connect(str(cp))
    conn.execute("CREATE TABLE checkpoints (thread_id TEXT, data TEXT)")
    conn.execute("CREATE TABLE writes (thread_id TEXT, data TEXT)")
    conn.execute("INSERT INTO checkpoints VALUES ('main:t_old', 'x'), ('task:t_old', 'x'), ('main:t_live', 'y')")
    conn.execute("INSERT INTO writes VALUES ('main:t_old', 'x')")
    conn.commit()
    conn.close()

    # 准备试听临时文件与废弃 office-runtime
    media = tmp_path / "chat_media"
    media.mkdir()
    (media / "try-speak-123.mp3").write_bytes(b"abc123")
    rt = tmp_path / "office-runtime"
    rt.mkdir()
    (rt / "dummy.wasm").write_bytes(b"0" * 1024)

    # 写入一个在跑任务 t_live 防止被误删
    db.insert("tasks", id="t_live", parent_id=None, label="", title="live", goal="g",
              constraints=[], status="running", created_at=db.now(), updated_at=db.now())

    async with _client() as c:
        r_st = await c.get("/api/storage")
        assert r_st.status_code == 200
        assert r_st.json()["office_runtime_bytes"] == 1024
        r_cl = await c.post("/api/storage/cleanup", json={"max_age_days": 7, "remove_office_runtime": True})
        assert r_cl.status_code == 200
        body = r_cl.json()
        assert body["checkpoints_deleted"] == 3
        assert body["temp_audio_deleted"] == 1
        assert body["office_runtime_freed"] == 1024
        assert not rt.exists()
    # t_live 检查点应保留
    conn = sqlite3.connect(str(cp))
    left = [r[0] for r in conn.execute("SELECT thread_id FROM checkpoints").fetchall()]
    conn.close()
    assert left == ["main:t_live"]


async def test_worker_acp_reap_idle_and_shutdown():
    import time
    from server import worker_acp

    closed = []

    class FakeClient:
        def __init__(self, name):
            self.name = name

        async def close(self):
            closed.append(self.name)

    worker_acp._POOL["t_stale"] = FakeClient("stale")
    worker_acp._POOL_AT["t_stale"] = time.monotonic() - 3600
    worker_acp._POOL["t_fresh"] = FakeClient("fresh")
    worker_acp._POOL_AT["t_fresh"] = time.monotonic()

    n = await worker_acp.reap_idle(max_idle_sec=1800)
    assert n == 1 and closed == ["stale"] and "t_fresh" in worker_acp._POOL
    await worker_acp.shutdown()
    assert closed == ["stale", "fresh"] and not worker_acp._POOL


async def test_llm_shared_pool_and_aclose():
    from server import llm

    async with llm._http_client(10.0) as c1:
        async with llm._http_client(20.0) as c2:
            assert c1 is c2
    await llm.aclose()
    assert llm._POOL_CLIENT is None


