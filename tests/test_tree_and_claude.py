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
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yml").write_text("name: ci")
    (tmp_path / ".gitignore").write_text("*.log")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".DS_Store").write_text("x")
    tree = project.scan_tree(tmp_path)
    names = [n["name"] for n in tree]
    assert ".github" in names and ".gitignore" in names
    assert ".git" not in names and ".DS_Store" not in names
    old_dir = next(n for n in tree if n["name"] == "旧版")
    assert old_dir["children"][0]["name"] == "a.md" and "partial" not in old_dir


def test_bash_exit_code_and_text():
    assert worker_claude._exit_code("Exit code 2\nboom", True) == (2, "boom")
    assert worker_claude._exit_code("ok", False) == (0, "ok")
    assert worker_claude._exit_code("Command timed out", True)[0] == 1
    assert worker_claude._text([{"type": "text", "text": "hi"}, {"type": "image", "source": {}}]) == "hi\n[image]"
    assert worker_claude._first_line("\n<tool_use_error>x</tool_use_error>\nFile does not exist.") == "File does not exist."
    assert worker_claude.MAX_LINE > 1024 * 1024


def test_project_import_and_paste_files(tmp_path: Path):
    from fastapi.testclient import TestClient
    from server.main import app

    proj = tmp_path / "proj"
    (proj / "旧版").mkdir(parents=True)
    (proj / "已有.md").write_text("old", encoding="utf-8")

    ext = tmp_path / "external"
    (ext / "资料包").mkdir(parents=True)
    (ext / "资料包" / "说明.txt").write_text("hello", encoding="utf-8")
    (ext / "已有.md").write_text("new", encoding="utf-8")

    # 1. 上传接口：支持根目录、重名编号、子文件夹及嵌套目录结构
    client = TestClient(app)
    r = client.post(
        "/api/projects/import",
        data={"path": str(proj), "target_dir": "", "rels": ["已有.md", "嵌套/子文件.txt"]},
        files=[
            ("files", ("已有.md", b"uploaded", "text/markdown")),
            ("files", ("子文件.txt", b"nested", "text/plain")),
        ],
    )
    assert r.status_code == 200
    rels = [x["rel"] for x in r.json()["items"]]
    assert rels == ["已有 (1).md", "嵌套/子文件.txt"]
    assert (proj / "已有.md").read_text(encoding="utf-8") == "old"
    assert (proj / "已有 (1).md").read_bytes() == b"uploaded"
    assert (proj / "嵌套" / "子文件.txt").read_bytes() == b"nested"

    # 2. 粘贴接口：把本机文件和文件夹复制到子文件夹，重名自动编号
    r2 = client.post(
        "/api/projects/paste",
        json={"path": str(proj), "target_dir": "旧版", "sources": [str(ext / "已有.md"), str(ext / "资料包")]},
    )
    assert r2.status_code == 200
    rels2 = [x["rel"] for x in r2.json()["items"]]
    assert rels2 == ["旧版/已有.md", "旧版/资料包"]
    assert (proj / "旧版" / "资料包" / "说明.txt").read_text(encoding="utf-8") == "hello"

    # 再次粘贴同名文件夹应自动编号，不覆盖
    r3 = client.post(
        "/api/projects/paste",
        json={"path": str(proj), "target_dir": "旧版", "sources": [str(ext / "资料包")]},
    )
    assert r3.status_code == 200
    assert r3.json()["items"][0]["rel"] == "旧版/资料包 (1)"

    # 3. 安全校验：不能把文件夹复制到自己里面，也不能越界到项目外
    with pytest.raises(ValueError):
        project.copy_paths_into(str(proj), [str(proj / "旧版")], target_dir="旧版")
    with pytest.raises(ValueError):
        project.prepare_upload_dest(str(proj), "a.txt", target_dir="../outside")


def test_project_mkdir_rename_and_trash(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    from server.main import app

    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    proj = tmp_path / "proj"
    proj.mkdir()
    (proj / "a.txt").write_text("hi", encoding="utf-8")

    client = TestClient(app)

    # 新建文件夹
    r1 = client.post("/api/projects/mkdir", json={"path": str(proj), "parent": "", "name": "草稿"})
    assert r1.status_code == 200 and r1.json()["rel"] == "草稿"
    assert (proj / "草稿").is_dir()

    # 重命名文件
    r2 = client.post("/api/projects/rename", json={"path": str(proj), "rel": "a.txt", "name": "b.txt"})
    assert r2.status_code == 200 and r2.json()["rel"] == "b.txt"
    assert not (proj / "a.txt").exists() and (proj / "b.txt").read_text(encoding="utf-8") == "hi"

    # 非法名称拦截
    r_bad = client.post("/api/projects/rename", json={"path": str(proj), "rel": "b.txt", "name": "../x.txt"})
    assert r_bad.status_code == 400

    # 移到废纸篓（安全删除）
    r3 = client.post("/api/projects/delete", json={"path": str(proj), "rel": "b.txt"})
    assert r3.status_code == 200 and r3.json()["trashed"] is True
    assert not (proj / "b.txt").exists()
    assert (fake_home / ".Trash" / "b.txt").exists()
