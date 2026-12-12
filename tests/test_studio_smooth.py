# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""工作台流畅度第一批专项测试：真 PTY 会话保活与清理、快照 1.5s 缓存与 fs_changed 作废、增量事件接口、项目切换器状态。"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import codechange, db, events, project, terminal
from server.main import app


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # Linux/macOS 下若进程已变 zombie 也视为已退出
    if sys.platform == "darwin":
        r = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
        st = (r.stdout or "").strip()
        if not st or st.startswith("Z"):
            return False
    return True


def _wait_dead(pid: int, timeout: float = 2.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not _pid_alive(pid):
            return True
        time.sleep(0.04)
    return not _pid_alive(pid)


def _recv_until(ws, pattern: str, max_frames: int = 200) -> str:
    """在单线程测试 WebSocket 上接收输出直到命中正则（避免多线程争抢 Starlette portal）。"""
    acc: list[str] = []
    for _ in range(max_frames):
        msg = ws.receive_json()
        if msg.get("type") == "output":
            acc.append(str(msg.get("data") or ""))
            joined = "".join(acc)
            if re.search(pattern, joined):
                return joined
        elif msg.get("type") == "exit":
            break
    return "".join(acc)


def _init_git_repo(tmp: Path) -> Path:
    repo = tmp / "code_proj"
    repo.mkdir(parents=True, exist_ok=True)
    for args in (
        ["init", "-q"],
        ["config", "user.email", "t@yip.local"],
        ["config", "user.name", "Tester"],
    ):
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True, capture_output=True)
    return repo


# ---------- 一、终端保活（真 PTY，无 mock） ----------


@pytest.mark.skipif(sys.platform == "win32", reason="Unix PTY 测试")
def test_pty_reconnect_replays_buffer_and_keeps_process(fresh_db, tmp_path):
    proj = tmp_path / "p_term"
    proj.mkdir()
    with TestClient(app) as tc:
        url = f"/api/projects/terminal?path={proj}&sid=tab_keep_1&cols=100&rows=24"
        with tc.websocket_connect(url) as ws1:
            ws1.send_json({"type": "input", "data": "printf 'SHELL_PID=%s FIRST_OUT_%s\\n' \"$$\" '901'\n"})
            out1 = _recv_until(ws1, r"SHELL_PID=\d+ FIRST_OUT_901")
            m = re.search(r"SHELL_PID=(\d+) FIRST_OUT_901", out1)
            assert m, f"未拿到真实 shell PID: {out1!r}"
            shell_pid = int(m.group(1))
            # 触发一段在断开连接期间才打印的后台输出
            ws1.send_json({"type": "input", "data": "(sleep 0.2; printf 'BACKGROUND_OUT_%s\\n' '902') &\n"})
            time.sleep(0.05)

        # WebSocket 已断开：进程必须依然活着，且会话池能查到
        time.sleep(0.35)
        assert _pid_alive(shell_pid), "WebSocket 断开后 PTY 进程不应被杀"
        listed = tc.get("/api/projects/terminals", params={"path": str(proj)}).json()["sessions"]
        assert [s["session_id"] for s in listed] == ["tab_keep_1"]

        # 重连同一个会话：先收到缓冲回放（含断开前与断开期间的输出），再继续实时交互
        with tc.websocket_connect(url) as ws2:
            ws2.send_json({"type": "input", "data": "printf 'RECONNECTED_%s_%s\\n' '903' \"$$\"\n"})
            out2 = _recv_until(ws2, rf"RECONNECTED_903_{shell_pid}")
            assert "FIRST_OUT_901" in out2
            assert "BACKGROUND_OUT_902" in out2
            assert f"RECONNECTED_903_{shell_pid}" in out2


@pytest.mark.skipif(sys.platform == "win32", reason="Unix PTY 测试")
def test_pty_close_tab_and_delete_project_kill_process_group(fresh_db, tmp_path):
    proj1 = tmp_path / "p_close"
    proj1.mkdir()
    proj2 = tmp_path / "p_del"
    proj2.mkdir()
    with TestClient(app) as tc:
        # 1. 关闭页签：shell 及其拉起的后台子进程必须一并退出
        tc.post("/api/projects/open", json={"path": str(proj1)})
        with tc.websocket_connect(f"/api/projects/terminal?path={proj1}&sid=tab_c1") as ws:
            ws.send_json({"type": "input", "data": "python3 -c 'import time; time.sleep(60)' & echo PIDS=$$:$!\n"})
            out = _recv_until(ws, r"PIDS=\d+:\d+")
            m = re.search(r"PIDS=(\d+):(\d+)", out)
            assert m, out
            sh_pid, child_pid = int(m.group(1)), int(m.group(2))

        assert _pid_alive(sh_pid) and _pid_alive(child_pid)
        res = tc.post("/api/projects/terminal/close", json={"path": str(proj1), "session_id": "tab_c1"})
        assert res.status_code == 200 and res.json()["closed"] is True
        assert _wait_dead(sh_pid) and _wait_dead(child_pid)
        assert tc.get("/api/projects/terminals", params={"path": str(proj1)}).json()["sessions"] == []

        # 2. 删除项目：该项目下的保活终端会话也必须一并清理
        tc.post("/api/projects/open", json={"path": str(proj2)})
        with tc.websocket_connect(f"/api/projects/terminal?path={proj2}&sid=tab_d1") as ws:
            ws.send_json({"type": "input", "data": "python3 -c 'import time; time.sleep(60)' & echo PIDS2=$$:$!\n"})
            out2 = _recv_until(ws, r"PIDS2=\d+:\d+")
            m2 = re.search(r"PIDS2=(\d+):(\d+)", out2)
            assert m2, out2
            sh_pid2, child_pid2 = int(m2.group(1)), int(m2.group(2))

        del_res = tc.post("/api/projects/remove", json={"path": str(proj2), "trash": False})
        assert del_res.status_code == 200
        assert _wait_dead(sh_pid2) and _wait_dead(child_pid2)


@pytest.mark.skipif(sys.platform == "win32", reason="Unix PTY 测试")
def test_pty_lifespan_shutdown_leaves_no_orphan_and_enforces_4_limit(fresh_db, tmp_path):
    proj = tmp_path / "p_life"
    proj.mkdir()
    pids: list[int] = []
    with TestClient(app) as tc:
        for i in range(1, 5):
            with tc.websocket_connect(f"/api/projects/terminal?path={proj}&sid=s_{i}") as ws:
                ws.send_json({"type": "input", "data": "python3 -c 'import time; time.sleep(60)' & echo LP=$$:$!\n"})
                out = _recv_until(ws, r"LP=\d+:\d+")
                m = re.search(r"LP=(\d+):(\d+)", out)
                assert m, out
                pids.extend([int(m.group(1)), int(m.group(2))])

        # 第 5 个会话超出单项目 4 个上限，被拒绝且不新增会话
        with tc.websocket_connect(f"/api/projects/terminal?path={proj}&sid=s_5") as ws5:
            msg = ws5.receive_json()
            assert "最多开 4 个终端" in msg.get("data", "")
        assert len(tc.get("/api/projects/terminals", params={"path": str(proj)}).json()["sessions"]) == 4

    # 退出 TestClient 上下文触发 FastAPI lifespan shutdown，所有 shell 与子进程必须全部清零
    for pid in pids:
        assert _wait_dead(pid), f"后端退出后仍残留进程 {pid}"


def test_terminal_buffer_limits_and_origin_guard(monkeypatch, fresh_db, tmp_path):
    # 1. 环形缓冲按行数（2000 行）与字节数双上限裁剪
    buf = terminal.new_output_buffer()
    for i in range(2500):
        terminal.append_output(buf, f"line-{i}\n", terminal.MAX_BUF_BYTES, terminal.MAX_BUF_LINES)
    dumped = terminal.dump_output(buf)
    assert buf.total_lines <= terminal.MAX_BUF_LINES
    assert "line-2499\n" in dumped and "line-0\n" not in dumped

    # 2. 重连与关闭接口同样走 TokenGuard 的 Origin 与令牌校验
    proj = tmp_path / "p_guard"
    proj.mkdir()
    monkeypatch.delenv("SA_API_TOKEN", raising=False)
    with TestClient(app) as tc:
        with pytest.raises(Exception):
            with tc.websocket_connect(
                f"/api/projects/terminal?path={proj}&sid=s1",
                headers={"Origin": "http://evil.example"},
            ):
                pass
        r_bad = tc.post(
            "/api/projects/terminal/close",
            headers={"Origin": "http://evil.example"},
            json={"path": str(proj), "session_id": "s1"},
        )
        assert r_bad.status_code == 403


# ---------- 二、减少重复请求（快照缓存作废 & 任务增量事件） ----------


def test_codechange_cache_shared_and_invalidated_on_fs_changed(tmp_path):
    repo = _init_git_repo(tmp_path)
    # 1. 开工基准快照不走缓存
    base = codechange.snapshot(repo, use_cache=False)
    assert base

    # 2. 第一次 changes(use_cache=True) 建立 1.5s 缓存
    (repo / "app.py").write_text("x = 2\n", encoding="utf-8")
    c1 = codechange.changes(repo, base, use_cache=True)
    assert [c["path"] for c in c1] == ["app.py"]

    # 3. 1.5s 窗口内偷偷改盘且未发 fs_changed：changes 与 file_diff 均命中同一份缓存树哈希
    (repo / "app.py").write_text("x = 3\n", encoding="utf-8")
    (repo / "extra.py").write_text("y = 1\n", encoding="utf-8")
    c_cached = codechange.changes(repo, base, use_cache=True)
    diff_cached = codechange.file_diff(repo, base, "app.py", use_cache=True)
    assert [c["path"] for c in c_cached] == ["app.py"], "1.5s 缓存有效期内应复用已缓存的 now 树哈希"
    assert "+x = 2" in diff_cached and "+x = 3" not in diff_cached

    # 4. 收尾结算（use_cache=False）不走缓存，立即读到真实最新工作区
    c_fresh = codechange.changes(repo, base, use_cache=False)
    assert {c["path"] for c in c_fresh} == {"app.py", "extra.py"}

    # 5. 重新填充缓存后，收到该项目的 fs_changed 必须立即作废缓存
    _ = codechange.changes(repo, base, use_cache=True)
    (repo / "third.py").write_text("z = 9\n", encoding="utf-8")
    assert "third.py" not in {c["path"] for c in codechange.changes(repo, base, use_cache=True)}
    events.publish("fs_changed", {"path": str(repo / "third.py")})
    assert "third.py" in {c["path"] for c in codechange.changes(repo, base, use_cache=True)}


def test_task_events_incremental_since_query(fresh_db):
    now = db.now()
    db.insert("tasks", id="m_inc", parent_id=None, label="", title="并行测试", goal="g",
              status="running", created_at=now, updated_at=now)
    db.insert("tasks", id="k_1", parent_id="m_inc", label="A", title="子任务1", goal="g1",
              status="running", worker_id="developer", created_at=now, updated_at=now)
    db.insert("tasks", id="k_2", parent_id="m_inc", label="B", title="子任务2", goal="g2",
              status="running", worker_id="tester", created_at=now, updated_at=now)

    e1 = events.event("k_1", "step", "读 a.py", tool="read_file")
    e2 = events.event("k_2", "step", "读 b.py", tool="read_file")

    with TestClient(app) as tc:
        full = tc.get("/api/tasks/m_inc").json()
        assert {e["id"] for e in full["events"]} >= {e1["id"], e2["id"]}
        cursor = max(e["id"] for e in full["events"])

        # 无新增事件时返回空数组
        assert tc.get(f"/api/tasks/m_inc?since={cursor}").json()["events"] == []

        # 两个队员各产生新事件后，一次请求按 id 升序拿齐增量
        e3 = events.event("k_1", "thought", "准备写代码")
        e4 = events.event("k_2", "step", "跑测试", tool="run_shell", output="退出码 0")
        inc = tc.get(f"/api/tasks/m_inc?since={cursor}").json()["events"]
        assert [e["id"] for e in inc] == [e3["id"], e4["id"]]


# ---------- 三、项目切换器运行状态（在干活 / 等你确认 / 刚完成） ----------


def test_project_switcher_run_statuses(fresh_db, tmp_path):
    p_idle = tmp_path / "proj_idle"
    p_work = tmp_path / "proj_work"
    p_conf = tmp_path / "proj_conf"
    p_done = tmp_path / "proj_done"
    p_old = tmp_path / "proj_old"
    for d in (p_idle, p_work, p_conf, p_done, p_old):
        d.mkdir()
        project.open_project(str(d))

    base_now = db.now()
    # 把五个项目的上次打开时间都拨到 1 小时前
    one_hour_ago = base_now - 3600 * 1000
    for d in (p_idle, p_work, p_conf, p_done, p_old):
        db.ex("UPDATE projects SET last_opened_at=? WHERE path=?", (one_hour_ago, str(d.resolve())))

    # 1. p_work：正在干活
    db.insert("tasks", id="jw", parent_id=None, label="", title="写接口", goal="g", status="running",
              project_path=str(p_work.resolve()), created_at=base_now, updated_at=base_now)

    # 2. p_conf：正在跑但挂着待确认审批 -> 优先标「等你确认」(confirm)
    db.insert("tasks", id="jc", parent_id=None, label="", title="删旧表", goal="g", status="running",
              project_path=str(p_conf.resolve()), created_at=base_now, updated_at=base_now)
    db.insert("approvals", task_id="jc", main_id="jc", run_id="r1", worker_id="developer",
              tool="run_shell", args={}, summary="rm -rf tmp", risk="exec", status="pending", created_at=base_now)

    # 3. p_done：10 分钟前刚做完（晚于 1 小时前的 last_opened_at，且在 24h 内） -> 「刚完成」(done)
    ten_min_ago = base_now - 10 * 60 * 1000
    db.insert("tasks", id="jd", parent_id=None, label="", title="跑完单测", goal="g", status="done",
              project_path=str(p_done.resolve()), created_at=one_hour_ago - 1000, updated_at=ten_min_ago)

    # 4. p_old：25 小时前做完 -> 超过 24 小时不标「刚完成」
    over_24h = base_now - 25 * 3600 * 1000
    db.ex("UPDATE projects SET last_opened_at=? WHERE path=?", (over_24h - 3600 * 1000, str(p_old.resolve())))
    db.insert("tasks", id="jo", parent_id=None, label="", title="旧任务", goal="g", status="done",
              project_path=str(p_old.resolve()), created_at=over_24h - 5000, updated_at=over_24h)

    by_name = {item["name"]: item["run_status"] for item in project.list_projects(20)}
    assert by_name["proj_idle"] == ""
    assert by_name["proj_work"] == "working"
    assert by_name["proj_conf"] == "confirm"
    assert by_name["proj_done"] == "done"
    assert by_name["proj_old"] == ""

    # 5. 用户打开 proj_done 查看后，「刚完成」状态自动消退
    project.open_project(str(p_done))
    by_name_after = {item["name"]: item["run_status"] for item in project.list_projects(20)}
    assert by_name_after["proj_done"] == ""
