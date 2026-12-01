from server import graph, memory


def test_workflow_memory_guess_and_injection(fresh_db):
    text = "以后写代码的活先让 Antigravity 实现，再让代码审查员过一遍"
    assert memory.guess_kind(text) == "workflow"

    row = memory.add("workflow", text, source="manual")
    assert row is not None
    assert row["kind"] == "workflow"

    wb = memory.workflow_block("帮我写一个统计词频的 Python 脚本")
    assert "小队协作套路" in wb
    assert "Antigravity" in wb

    note = graph._note("写一段爬虫代码")
    assert "小队协作套路" in note
    assert "当前在岗队员" in note
