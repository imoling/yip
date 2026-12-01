"""起手建议不能和「项目已更新」事件互相触发：同一份文件清单只问一次模型，刷新也不再起后台活。"""
from __future__ import annotations

from fastapi.testclient import TestClient

from server import events, llm, main, project


async def test_suggestions_once_per_file_list(fresh_db, tmp_path, monkeypatch):
    root = tmp_path / "proj"
    root.mkdir()
    (root / "a.py").write_text("print(1)\n")
    project.open_project(str(root))
    calls, published = [], []
    monkeypatch.setattr(llm, "configured", lambda: True)

    async def fake_json(msgs, **kw):
        calls.append(1)
        return {"suggestions": [{"title": "跑测试", "prompt": "运行测试"}]}
    monkeypatch.setattr(llm, "chat_json", fake_json)
    monkeypatch.setattr(events, "publish", lambda t, d=None: published.append(t))
    project._SUGGEST_DONE.clear()
    await project.refresh_suggestions_bg(str(root))
    await project.refresh_suggestions_bg(str(root))
    assert len(calls) == 1 and published.count("project_updated") == 1
    (root / "b.py").write_text("print(2)\n")  # 文件清单变了才重新生成；结果一样也不再发事件
    await project.refresh_suggestions_bg(str(root))
    assert len(calls) == 2 and published.count("project_updated") == 1


def test_refresh_open_starts_no_background_work(fresh_db, tmp_path, monkeypatch):
    root = tmp_path / "proj2"
    root.mkdir()
    (root / "a.py").write_text("x = 1\n")
    started = []

    async def fake_bg(pp):
        started.append(pp)
    monkeypatch.setattr(project, "refresh_suggestions_bg", fake_bg)
    with TestClient(main.app) as c:
        assert c.post("/api/projects/open", json={"path": str(root), "refresh": True}).status_code == 200
        assert started == []
        c.post("/api/projects/open", json={"path": str(root)})
        assert len(started) == 1
