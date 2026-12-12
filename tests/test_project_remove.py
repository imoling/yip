"""删除项目：只清 Yip 里的记录，别的文件夹一个字不动；Yip 建的可以移进废纸篓；挂着目标的不删；在跑的先停。"""
import asyncio
from pathlib import Path

import pytest

from server import db, project, settings


def _job(pp: str, tid: str, status: str = "done", parent: str | None = None):
    db.insert("tasks", id=tid, parent_id=parent, label="", title="t", goal="g", status=status, project_path=pp,
              created_at=db.now(), updated_at=db.now())
    db.ex("INSERT INTO task_events(task_id, type, payload, created_at) VALUES (?, 'step', '{}', ?)", (tid, db.now()))


def test_remove_keeps_foreign_folder(fresh_db, tmp_path):
    d = tmp_path / "我自己的文件夹"
    d.mkdir()
    (d / "笔记.md").write_text("别动我", "utf-8")
    pp = project.open_project(str(d))["project"]["path"]
    _job(pp, "m1")
    _job(pp, "k1", parent="m1")
    db.ex("INSERT INTO messages(task_id, role, content, project_path, created_at) VALUES ('m1','user','hi',?,?)", (pp, db.now()))
    fp = project.project_footprint(pp)
    assert fp["jobs"] == 1 and fp["messages"] == 1 and not fp["can_trash"]
    with pytest.raises(ValueError):
        asyncio.run(project.delete_project(pp, trash_folder=True))
    out = asyncio.run(project.delete_project(pp))
    assert out["removed"] and not out["trashed"]
    assert (d / "笔记.md").read_text("utf-8") == "别动我", "不是 Yip 建的文件夹一个字不动"
    assert not db.q1("SELECT path FROM projects WHERE path=?", (pp,))
    assert not db.q("SELECT id FROM tasks WHERE id IN ('m1','k1')")
    assert not db.q("SELECT id FROM task_events WHERE task_id IN ('m1','k1')")
    assert not db.q("SELECT id FROM messages WHERE project_path=?", (pp,))
    assert all(x["path"] != pp for x in project.list_projects())


def test_remove_trashes_yip_folder(fresh_db, monkeypatch, tmp_path):
    ws = Path(settings.workspace())
    d = ws / "项目" / f"测试删除{db.now()}"
    d.mkdir(parents=True)
    (d / "大纲.md").write_text("x", "utf-8")
    fake_home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    pp = project.open_project(str(d))["project"]["path"]
    assert project.project_footprint(pp)["can_trash"]
    out = asyncio.run(project.delete_project(pp, trash_folder=True))
    assert not d.exists() and Path(out["trashed"]).parent == fake_home / ".Trash"
    assert (Path(out["trashed"]) / "大纲.md").read_text("utf-8") == "x", "进的是废纸篓，能找回来"


def test_remove_refuses_goal_and_stops_live(fresh_db, tmp_path, monkeypatch):
    from server import goals, runner
    d = tmp_path / "p"
    d.mkdir()
    pp = project.open_project(str(d))["project"]["path"]
    monkeypatch.setattr(goals, "for_project", lambda x: {"id": "g"} if x == pp else None)
    with pytest.raises(ValueError):
        asyncio.run(project.delete_project(pp))
    monkeypatch.setattr(goals, "for_project", lambda x: None)
    _job(pp, "m2", status="running")
    stopped = []

    class R:
        async def cancel(self, tid):
            stopped.append(tid)
    monkeypatch.setattr(runner, "get", lambda: R())
    assert project.project_footprint(pp)["live"] == 1
    asyncio.run(project.delete_project(pp))
    assert stopped == ["m2"], "在跑的活先停下再删"
