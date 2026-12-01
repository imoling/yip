# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""文件树按层扫（额度用完浅层不缺）和 Claude Code 队员工具结果的解析。"""
from pathlib import Path

import pytest

from server import project, worker_claude


def _count(ts):
    return sum(1 + _count(x.get("children") or []) for x in ts)


def test_scan_tree_keeps_top_level_when_budget_runs_out(tmp_path: Path):
    for d in "abcdefghij":
        sub = tmp_path / d
        for i in range(60):
            (sub / f"x{i}").mkdir(parents=True)
            (sub / f"x{i}" / "f.txt").write_text("1")
    (tmp_path / "zz.md").write_text("1")
    tree = project.scan_tree(tmp_path, max_entries=100)
    names = [n["name"] for n in tree]
    assert names[:10] == list("abcdefghij") and "zz.md" in names  # 顶层一个不少
    assert all(n.get("partial") for n in tree if n["dir"] and not n["children"])
    # 展开没扫到的文件夹时单独要这一层，rel 仍相对项目
    part = next(n for n in tree if n.get("partial"))
    kids = project.scan_tree(tmp_path, sub=part["rel"])
    assert kids and kids[0]["rel"].startswith(part["rel"] + "/")
    with pytest.raises(ValueError):
        project.scan_tree(tmp_path / "a", sub="../b")


def test_scan_tree_full_dirs_not_partial(tmp_path: Path):
    (tmp_path / "旧版").mkdir()
    (tmp_path / "旧版" / "a.md").write_text("1")
    tree = project.scan_tree(tmp_path)
    assert tree[0]["children"][0]["name"] == "a.md" and "partial" not in tree[0]


def test_bash_exit_code_and_text():
    assert worker_claude._exit_code("Exit code 2\nboom", True) == (2, "boom")
    assert worker_claude._exit_code("ok", False) == (0, "ok")
    assert worker_claude._exit_code("Command timed out", True)[0] == 1
    assert worker_claude._text([{"type": "text", "text": "hi"}, {"type": "image", "source": {}}]) == "hi\n[image]"
    assert worker_claude._first_line("\n<tool_use_error>x</tool_use_error>\nFile does not exist.") == "File does not exist."
    assert worker_claude.MAX_LINE > 1024 * 1024
