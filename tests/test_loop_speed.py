# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""自家循环提速：只读调用并发、提示词分固定段和变化段、旧输出压缩、grep / glob / 待办。"""
import asyncio
import time
from pathlib import Path

from server import worker
from server.tools import READ, WRITE, Ctx, Tool
from server.tools import files as t_files
from server.tools import todos as t_todos


def test_parallel_ok_only_for_plain_reads():
    async def f(ctx, **a):
        return ""
    assert worker.parallel_ok(Tool("read_file", "", {}, f, READ))
    assert not worker.parallel_ok(Tool("write_file", "", {}, f, WRITE))
    assert not worker.parallel_ok(Tool("browser_snapshot", "", {}, f, READ))
    assert not worker.parallel_ok(Tool("ask_user", "", {}, f, READ))
    assert not worker.parallel_ok(None)


def test_fold_old_local_keeps_recent_rounds():
    big = "x" * 5000
    msgs = [{"role": "user", "content": "活"}]
    for i in range(5):
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": f"c{i}", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]})
        msgs.append({"role": "tool", "tool_call_id": f"c{i}", "content": big})
    out = worker.compact_messages(msgs)
    folded = [m for m in out if m["role"] == "tool" and "已省略" in m["content"]]
    assert len(folded) == 2  # 5 轮里最近 3 轮原样
    assert out[-1]["content"] == big and len(folded[0]["content"]) < 1000
    assert msgs[2]["content"] == big, "不改原来的历史"


def _ctx(tmp: Path) -> Ctx:
    return Ctx(task_id="t", main_id="t", worker_id="w", workspace=tmp)


def test_grep_and_glob(tmp_path: Path):
    (tmp_path / "需求").mkdir()
    (tmp_path / "需求" / "a.md").write_text("第一行\n报价 100 元\n")
    (tmp_path / "b.py").write_text("print('报价')\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "c.md").write_text("报价")
    ctx = _ctx(tmp_path)
    g = asyncio.run(t_files.glob_files(ctx, "**/*.md"))
    assert "需求/a.md" in g and "node_modules" not in g
    r = asyncio.run(t_files.grep_files(ctx, "报价", glob="*.md"))
    assert "需求/a.md:2:" in r and "b.py" not in r and "node_modules" not in r
    assert "没搜到" in asyncio.run(t_files.grep_files(ctx, "不存在的词"))


def test_write_todos(tmp_path: Path, monkeypatch):
    got = []
    monkeypatch.setattr(t_todos.events, "event", lambda tid, kind, text, **kw: got.append((kind, kw)))
    out = asyncio.run(t_todos.write_todos(_ctx(tmp_path), [{"text": "读需求", "done": True}, {"text": "写方案"}]))
    assert "1/2" in out and "写方案" in out
    assert got[0][0] == "todos" and got[0][1]["items"][1] == {"text": "写方案", "done": False}


def test_gather_runs_reads_together():
    async def slow(ctx, **a):
        await asyncio.sleep(0.2)
        return "ok"
    t = Tool("read_file", "", {}, slow, READ)

    async def run():
        t0 = time.monotonic()
        await asyncio.gather(*(t.run(None) for _ in range(4)))
        return time.monotonic() - t0
    assert asyncio.run(run()) < 0.5
