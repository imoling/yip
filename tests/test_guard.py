from server import guard


def test_guard_loop_repeat_and_pingpong():
    fp1 = guard.fingerprint("run_shell", {"command": "pytest"})
    fp2 = guard.fingerprint("read_file", {"path": "a.py"})

    # 1. 连续 3 次相同指纹
    hist_repeat = [{"fp": fp1, "tool": "run_shell", "error": False}] * 3
    hit = guard.check_loop(hist_repeat)
    assert hit and hit["kind"] == "repeat"

    # 2. 连续 3 次同类工具报错（参数不同）
    hist_err = [
        {"fp": guard.fingerprint("run_shell", {"command": f"cmd {i}"}), "tool": "run_shell", "error": True}
        for i in range(3)
    ]
    hit_err = guard.check_loop(hist_err)
    assert hit_err and hit_err["kind"] == "error_repeat"

    # 3. A-B-A-B 乒乓打转
    hist_pp = [
        {"fp": fp1, "tool": "run_shell", "error": False},
        {"fp": fp2, "tool": "read_file", "error": False},
        {"fp": fp1, "tool": "run_shell", "error": False},
        {"fp": fp2, "tool": "read_file", "error": False},
    ]
    hit_pp = guard.check_loop(hist_pp)
    assert hit_pp and hit_pp["kind"] == "pingpong"


def test_guard_budget_and_estimate():
    assert guard.check_budget(50000, 0) is None
    assert guard.check_budget(50000, 120000) is None
    hit = guard.check_budget(125000, 120000)
    assert hit and hit["kind"] == "budget"

    est = guard.estimate_tokens([{"role": "user", "content": "你好世界" * 25}], {"content": "ok"})
    assert est > 10


async def test_allow_all_budget_logs_instead_of_pausing(fresh_db):
    """全部放行：Token 到上限只记一笔、额度加一档接着做；其他模式照常停下问。"""
    from server import db, settings, worker

    now = db.now()
    db.insert("tasks", id="m1", parent_id=None, label="", title="t", goal="g", status="running", created_at=now, updated_at=now)
    db.insert("tasks", id="k1", parent_id="m1", label="A", title="t", goal="g", status="running", worker_id="developer",
              tokens_used=320000, created_at=now, updated_at=now)
    s = {"task_id": "k1", "run_id": "r1", "worker_id": "developer", "messages": [], "pending": [], "call_hist": [], "step": 1}

    settings.save({"yip": {"approval": "allow_all", "max_task_tokens": 300000}})
    out = await worker.gate(s)
    assert out == {"budget_bonus": 150000}
    assert not db.q("SELECT * FROM approvals WHERE tool='guard_pause'")
    assert any("全部放行下接着做" in (e["payload"] or {}).get("text", "") for e in db.q("SELECT * FROM task_events WHERE task_id='k1'"))

    settings.save({"yip": {"approval": "auto"}})
    try:
        await worker.gate(s)
    except BaseException:  # noqa: BLE001  图外调用 interrupt 会抛错，说明停下来了
        pass
    assert db.q("SELECT * FROM approvals WHERE tool='guard_pause'"), "自动模式照常停下问"
