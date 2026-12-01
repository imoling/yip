import asyncio

from server import db, remote_approval
from tests.conftest import seed_context


def test_feishu_cards_and_quick_reply(fresh_db):
    ids = seed_context()
    aid = db.insert(
        "approvals", task_id=ids["A"], main_id=ids["main"], run_id="r1", worker_id="intel-researcher",
        tool="run_shell", args={"command": "ls"}, summary="运行命令 ls", risk="exec", status="pending",
        created_at=db.now(),
    )
    row = db.q1("SELECT * FROM approvals WHERE id=?", (aid,))
    card = remote_approval.build_approval_card(row)
    assert card["header"]["title"]["content"].startswith("Yip 等你确认")

    guard_card = remote_approval.build_approval_card({**row, "tool": "guard_pause", "args": {"kind": "budget"}})
    assert "安全阀" in guard_card["header"]["title"]["content"]

    dec_card = remote_approval.build_decision_card({"id": 7, "progress": 0.82, "detail": "改看服务政策"})
    assert "82%" in dec_card["elements"][0]["content"]

    assert remote_approval.parse_quick_reply("允许") == {"decision": "allow"}
    assert remote_approval.parse_quick_reply("本次都允许") == {"decision": "allow_task"}
    assert remote_approval.parse_quick_reply("不行") == {"decision": "deny"}
    assert remote_approval.parse_quick_reply("先交") == {"decision": "allow", "answer": "finish"}
    assert remote_approval.parse_quick_reply("随便聊聊") is None

    # 测试回调桥接与快捷文本回复分发
    called = []

    async def fake_approval(x_id: int, decision: str, answer=None):
        called.append((x_id, decision, answer))
        db.update("approvals", x_id, status="allowed" if decision != "deny" else "denied", decided_at=db.now())
        return {"ok": True}

    async def fake_decision(d_id: int, action: str):
        called.append((d_id, action, None))
        return {"ok": True}

    bridge = remote_approval.FeishuBridge()
    bridge.configure_handlers(on_approval=fake_approval, on_decision=fake_decision)

    ok, msg = asyncio.run(bridge.dispatch_text("允许"))
    assert ok is True
    assert msg == "已允许"
    assert called == [(aid, "allow", None)]
