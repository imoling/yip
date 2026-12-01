import asyncio
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver

from server import db, events, graph, handoff, runner, settings, worker
from server.router import actions
from server.workers import registry
from tests.conftest import seed_context


def test_handoff_preserves_progress_and_injects_brief(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKSPACE", str(tmp_path / "ws"))
    ids = seed_context(progress=(0.55, 0.2, 0.1))

    # 模拟前任已产出文件和步骤事件
    p = settings.workspace() / "三家竞品简报" / "定价草稿.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("# 定价草稿\n已完成两家对比", "utf-8")
    db.insert("artifacts", task_id=ids["A"], main_id=ids["main"], worker_id="intel-researcher",
              path=str(p), name="定价草稿.md", kind="doc", size=24, preview="# 定价草稿", created_at=db.now())
    events.event(ids["A"], "step", "检索两家竞品企业版报价", output="A厂 99元/人/月")

    brief = handoff.build_brief(ids["A"], "intel-researcher")
    assert "定价草稿.md" in brief
    assert "检索两家竞品企业版报价" in brief

    async def run():
        cp = MemorySaver()
        runner.RUNNER = runner.Runner(worker.build(cp), graph.build(cp))
        try:
            updated = await actions.reassign(ids["A"], "data-analyst", mode="handoff")
            assert updated["worker_id"] == "data-analyst"
            assert updated["handoff_note"] and "定价草稿.md" in updated["handoff_note"]
            assert updated["progress"] >= 0.5

            evs = db.q("SELECT type FROM task_events WHERE task_id=?", (ids["A"],))
            ev_types = [e["type"] for e in evs]
            assert "handed_off" in ev_types
            assert "discarded" not in ev_types

            card = registry.get("data-analyst")
            prompt = worker.system_prompt(card, {"task_id": ids["A"], "goal": updated["goal"], "constraints": []}, [])
            assert "前任交接单" in prompt
            assert "定价草稿.md" in prompt

            # 再测从头重做模式：应清空交接单并落 discarded
            restarted = await actions.reassign(ids["A"], "report-writer", mode="restart")
            assert restarted["worker_id"] == "report-writer"
            assert restarted["handoff_note"] is None
            evs2 = [e["type"] for e in db.q("SELECT type FROM task_events WHERE task_id=?", (ids["A"],))]
            assert "discarded" in evs2
        finally:
            for tid in list(runner.RUNNER.runs):
                await runner.RUNNER.cancel(tid)

    asyncio.run(run())
