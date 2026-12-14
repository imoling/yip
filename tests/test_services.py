# Copyright (c) 2026 imoling. Apache License 2.0, see LICENSE.
"""服务管理：从项目文件认启动命令；真起一个 http.server，看端口、停下、出错、端口被占。"""
import asyncio
import json
import socket
import time

import httpx
import pytest

from server import services
from server.main import app


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_detect_from_files(tmp_path):
    (tmp_path / "package.json").write_text(json.dumps({"scripts": {"dev": "vite", "build": "vite build", "start": "node x"}}))
    (tmp_path / "pnpm-lock.yaml").write_text("")
    (tmp_path / "CLAUDE.md").write_text("- 联机：`node server.js [端口]`，默认 8080\n- 测试：`node --test`\n")
    api = tmp_path / "server"
    api.mkdir()
    (api / "__init__.py").write_text("")
    (api / "main.py").write_text("from fastapi import FastAPI\napp = FastAPI()\n")
    (tmp_path / ".venv").mkdir()
    got = services.detect(tmp_path)
    assert {"name": "联机服务", "cmd": "node server.js", "cwd": "", "port": 8080} in got
    assert {"name": "开发服务", "cmd": "pnpm run dev", "cwd": "", "port": 5173} in got
    assert {"name": "server API", "cmd": ".venv/bin/uvicorn server.main:app --reload", "cwd": "", "port": 8000} in got
    assert not any("--test" in x["cmd"] for x in got)


def test_last_run_and_error_line():
    out = "$ printf …\n[yip] 启动\nold\n[yip] 服务退出，退出码 0\n[yip] 启动\nlistening on localhost:4321\nError: boom\n[yip] 服务退出，退出码 3\n"
    seg, code = services.last_run(out)
    assert code == 3 and "old" not in seg and services.parse_ports(seg) == [4321]
    assert services.error_line(seg) == "Error: boom"
    assert services.last_run("[yip] 启动\nrunning\n")[1] is None


@pytest.fixture
async def client(fresh_db):
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t", timeout=30) as c:
            yield c


async def _wait(client, pp, sid, want, timeout=15.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        svc = next(s for s in (await client.get("/api/projects/services", params={"path": pp})).json()["services"] if s["id"] == sid)
        if want(svc):
            return svc
        await asyncio.sleep(0.2)
    return svc


async def test_start_stop_error_and_busy_port(client, tmp_path):
    pp = str(tmp_path)
    port = _free_port()
    (tmp_path / "README.md").write_text(f"本地起服务：`python3 -m http.server {port} --bind 127.0.0.1`\n")
    lst = (await client.get("/api/projects/services", params={"path": pp})).json()["services"]
    assert [(s["cmd"], s["port"], s["status"]) for s in lst] == [(f"python3 -m http.server {port} --bind 127.0.0.1", port, "stopped")]
    sid = lst[0]["id"]
    assert (tmp_path / ".yip" / "services.json").is_file()

    r = (await client.post("/api/projects/services/start", json={"path": pp, "id": sid})).json()
    assert r["ok"]
    svc = await _wait(client, pp, sid, lambda s: port in s["ports"])
    assert svc["status"] == "running" and port in svc["ports"] and svc["session"] == f"svc-{sid}"
    # 端口被自己占着时再起一次：照样说在跑，不报占用
    assert (await client.post("/api/projects/services/start", json={"path": pp, "id": sid})).json()["status"] == "running"
    log = (await client.get("/api/projects/services/log", params={"path": pp, "id": sid})).json()["log"]
    assert "Serving HTTP" in log

    # 另一个服务要同一个端口：说清是谁占着
    other = (await client.post("/api/projects/services/save", json={"path": pp, "name": "抢端口", "cmd": "python3 -m http.server", "port": port})).json()
    r = (await client.post("/api/projects/services/start", json={"path": pp, "id": other["id"]})).json()
    assert not r["ok"] and r["busy"]["port"] == port and r["busy"]["pid"] > 0

    r = (await client.post("/api/projects/services/stop", json={"path": pp, "id": sid})).json()
    assert r["status"] == "stopped"
    with socket.socket() as s:
        assert s.connect_ex(("127.0.0.1", port)) != 0

    bad = (await client.post("/api/projects/services/save", json={
        "path": pp, "name": "会挂", "cmd": "python3 -c \"import sys; print('Error: config missing'); sys.exit(3)\""})).json()
    await client.post("/api/projects/services/start", json={"path": pp, "id": bad["id"]})
    svc = await _wait(client, pp, bad["id"], lambda s: s["status"] == "error")
    assert svc["status"] == "error" and svc["error"] == "Error: config missing"

    await client.post("/api/projects/services/remove", json={"path": pp, "id": sid})
    left = (await client.get("/api/projects/services", params={"path": pp})).json()["services"]
    assert sid not in [s["id"] for s in left]  # 删掉的自动识别项不会再被认回来


async def test_worker_tool_registers_and_runs(fresh_db, tmp_path):
    from server import db, terminal
    from server.tools import Ctx, service as t_service
    port = _free_port()
    db.insert("tasks", id="m1", parent_id=None, title="起服务", status="running", project_path=str(tmp_path),
              created_at=db.now(), updated_at=db.now())
    ctx = Ctx(task_id="m1", main_id="m1", worker_id="w", workspace=tmp_path)
    assert t_service.tools_for_task("m1") == t_service.TOOLS
    out = await t_service.service(ctx, "add", name="静态", cmd=f"python3 -m http.server {port} --bind 127.0.0.1", port=port)
    sid = out.split("：", 1)[1].split("（")[0]
    out = await t_service.service(ctx, "start", id=sid)
    assert "在跑" in out
    assert "在跑" in await t_service.service(ctx, "list")
    assert "停着" in await t_service.service(ctx, "stop", id=sid)
    await terminal.shutdown()


def test_lan_cmd_rules():
    assert services.lan_cmd("npm run dev", "vite") == "npm run dev -- --host"
    assert services.lan_cmd("pnpm run dev", "vite --port 3000") == "pnpm run dev --host"
    assert services.lan_cmd("uvicorn a:app --host 127.0.0.1 --port 1", "") == "uvicorn a:app --host 0.0.0.0 --port 1"
    assert services.lan_cmd(".venv/bin/uvicorn a:app", "") == ".venv/bin/uvicorn a:app --host 0.0.0.0"
    assert services.lan_cmd("python3 manage.py runserver 8001", "") == "python3 manage.py runserver 0.0.0.0:8001"
    assert services.lan_cmd("python3 -m http.server 80 --bind 127.0.0.1", "") == "python3 -m http.server 80 --bind 0.0.0.0"
    assert services.lan_cmd("node server.js", "") == ""
    assert services._private("192.168.1.5") and services._private("10.0.0.2") and services._private("172.20.1.1")
    assert not services._private("28.0.0.1") and not services._private("198.18.0.1") and not services._private("127.0.0.1")


async def test_lan_switch_rebinds(client, tmp_path):
    pp = str(tmp_path)
    port = _free_port()
    sv = (await client.post("/api/projects/services/save", json={
        "path": pp, "name": "静态", "cmd": f"python3 -m http.server {port} --bind 127.0.0.1", "port": port})).json()
    await client.post("/api/projects/services/start", json={"path": pp, "id": sv["id"]})
    svc = await _wait(client, pp, sv["id"], lambda s: port in s["ports"])
    assert svc["local_only"] and not svc["lan_url"] and svc["can_lan"]
    r = (await client.post("/api/projects/services/lan", json={"path": pp, "id": sv["id"], "on": True})).json()
    assert r["lan"] is True
    svc = await _wait(client, pp, sv["id"], lambda s: port in s["ports"] and not s["local_only"])
    assert not svc["local_only"]
    if services.lan_ip():
        assert svc["lan_url"] == f"http://{services.lan_ip()}:{port}"
    saved = json.loads((tmp_path / ".yip" / "services.json").read_text())
    assert saved["services"][0]["cmd"].endswith("--bind 127.0.0.1")  # 原命令不动，起的时候才换
    await client.post("/api/projects/services/lan", json={"path": pp, "id": sv["id"], "on": False})
    svc = await _wait(client, pp, sv["id"], lambda s: port in s["ports"] and s["local_only"])
    assert svc["local_only"]
    await client.post("/api/projects/services/stop", json={"path": pp, "id": sv["id"]})
    r = await client.post("/api/projects/services/save", json={"path": pp, "name": "node", "cmd": "node x.js"})
    r = await client.post("/api/projects/services/lan", json={"path": pp, "id": r.json()["id"], "on": True})
    assert r.status_code == 400 and "0.0.0.0" in r.json()["detail"]
