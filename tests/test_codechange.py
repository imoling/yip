"""代码工程的改动快照：只比开工后改的，不碰主人的暂存区。"""
import subprocess
from pathlib import Path

from server import codechange


def _repo(tmp: Path) -> Path:
    r = tmp / "repo"
    r.mkdir()
    run = lambda *a: subprocess.run(["git", *a], cwd=r, check=True, capture_output=True)  # noqa: E731
    run("init", "-q")
    run("config", "user.email", "t@t")
    run("config", "user.name", "t")
    (r / "a.go").write_text("package a\n\nfunc A() {}\n")
    (r / ".gitignore").write_text("bin/\n")
    run("add", "-A")
    run("commit", "-qm", "init")
    return r


def test_changes_since_snapshot_only(tmp_path):
    r = _repo(tmp_path)
    (r / "a.go").write_text("package a\n\nfunc A() { _ = 1 }\n")  # 开工前就有的改动
    base = codechange.snapshot(r, use_cache=False)
    assert base
    staged_before = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=r, capture_output=True, text=True).stdout
    (r / "a.go").write_text("package a\n\nfunc A() { _ = 2 }\nfunc B() {}\n")
    (r / "b_test.go").write_text("package a\n")
    (r / "bin").mkdir()
    (r / "bin" / "tool").write_bytes(b"\0" * 10)
    got = {c["path"]: c for c in codechange.changes(r, base, use_cache=True)}
    assert set(got) == {"a.go", "b_test.go"}, "忽略的不算"
    assert got["a.go"]["add"] == 2 and got["a.go"]["del"] == 1, "只算开工后的那部分"
    assert got["b_test.go"]["status"] == "A"
    assert "func B" in codechange.file_diff(r, base, "a.go", use_cache=True)
    after = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=r, capture_output=True, text=True).stdout
    assert after == staged_before, "不动主人的暂存区"


def test_not_a_repo(tmp_path):
    assert codechange.snapshot(tmp_path, use_cache=False) == ""
    assert codechange.changes(tmp_path, "", use_cache=True) == []


def test_junk(tmp_path):
    assert codechange.is_junk(tmp_path / "build.log")
    assert codechange.is_junk(tmp_path / "fix.patch")
    exe = tmp_path / "imls-test"
    exe.write_bytes(b"\0" * 300_000)
    exe.chmod(0o755)
    assert codechange.is_junk(exe)
    assert not codechange.is_junk(tmp_path / "main.go")


def test_checks_keep_last_run():
    ev = {"k": [
        {"type": "step", "payload": {"tool": "run_shell", "text": "执行 go test ./...", "output": "退出码 1\nFAIL"}},
        {"type": "step", "payload": {"tool": "run_shell", "text": "执行 ls", "output": "退出码 0"}},
        {"type": "step", "payload": {"tool": "run_shell", "text": "执行 go test ./...", "output": "退出码 0\nok"}},
    ]}
    assert codechange.checks([{"id": "k"}], lambda t: ev[t]) == [{"cmd": "go test ./...", "ok": True}]


def test_tmp_is_self_ignored(tmp_path):
    r = _repo(tmp_path)
    base = codechange.snapshot(r, use_cache=False)
    d = codechange.ensure_tmp(r)
    (d / "imls-test").write_bytes(b"\0")
    assert codechange.changes(r, base, use_cache=False) == [], ".yip/tmp 自己忽略自己"
    codechange.clean_tmp(r)
    assert [x.name for x in d.iterdir()] == [".gitignore"]


def test_checks_drop_fixed_failures_and_read_output():
    ev = {"k": [
        {"type": "step", "payload": {"tool": "run_shell", "text": "执行 python3 -m pytest -q", "output": "退出码 1\n1 failed"}},
        {"type": "step", "payload": {"tool": "run_shell", "text": "执行 for p in a b; do $p -m …", "output": "退出码 0\n5 passed in 0.1s"}},
    ]}
    assert codechange.checks([{"id": "k"}], lambda t: ev[t]) == [{"cmd": "for p in a b; do $p -m …", "ok": True}]


def test_cache_not_listed(tmp_path):
    r = _repo(tmp_path)
    base = codechange.snapshot(r, use_cache=False)
    (r / "__pycache__").mkdir()
    (r / "__pycache__" / "a.cpython-312.pyc").write_bytes(b"\0")
    assert codechange.changes(r, base, use_cache=False) == []


def test_snapshot_skips_deps_and_reuses_index(tmp_path):
    """没写 .gitignore 的 node_modules 不进快照；临时 index 留在 .git/yip 里复用，主人的暂存区不动。"""
    import subprocess
    from server import codechange
    d = tmp_path / "r"
    d.mkdir()
    (d / "a.py").write_text("x = 1\n")
    for a in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "i"]):
        subprocess.run(["git", *a], cwd=d, check=True, capture_output=True)
    base = codechange.snapshot(d, use_cache=False)
    (d / "web" / "node_modules" / "x").mkdir(parents=True)
    (d / "web" / "node_modules" / "x" / "i.js").write_text("big\n")
    (d / "a.py").write_text("x = 2\n")
    got = codechange.changes(d, base, use_cache=False)
    assert [c["path"] for c in got] == ["a.py"]
    assert (d / ".git" / "yip" / "index").exists()
    staged = subprocess.run(["git", "diff", "--cached", "--name-only"], cwd=d, capture_output=True, text=True).stdout
    assert staged == ""


def test_one_commit_changes(tmp_path):
    """计划里「看这段改动」：一次提交前后改了什么，第一次提交和空树比"""
    import subprocess
    d = tmp_path / "c"
    d.mkdir()
    for a in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"]):
        subprocess.run(["git", *a], cwd=d, check=True)
    (d / "a.js").write_text("one\n")
    subprocess.run(["git", "add", "-A"], cwd=d, check=True)
    subprocess.run(["git", "commit", "-qm", "1"], cwd=d, check=True)
    (d / "a.js").write_text("one\ntwo\n")
    (d / "b.js").write_text("x\n")
    subprocess.run(["git", "add", "-A"], cwd=d, check=True)
    subprocess.run(["git", "commit", "-qm", "2"], cwd=d, check=True)
    first, second = subprocess.run(["git", "log", "--format=%h", "--reverse"], cwd=d, capture_output=True, text=True).stdout.split()
    a, b = codechange.commit_trees(d, second)
    assert {(f["path"], f["add"], f["status"]) for f in codechange.tree_changes(d, a, b)} == {("a.js", 1, "M"), ("b.js", 1, "A")}
    assert "+two" in codechange.tree_diff(d, a, b, "a.js", limit=10000)
    a, b = codechange.commit_trees(d, first)
    assert a == codechange.EMPTY_TREE and [f["path"] for f in codechange.tree_changes(d, a, b)] == ["a.js"]
    assert codechange.commit_trees(d, "not-a-sha; rm") == ("", "")
