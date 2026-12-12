# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""目录工作台全链路离线测试：7 类画像、原地执行、作用域隔离、文件读写锁、Range 媒体流、剪辑师与本机技能引入。"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from server import context_file, db, events, main, project
from server.router import front
from server.tools import Ctx, ToolError
from server.tools import files as t_files
from server.tools import skills as t_skills
from server.workers import registry, validate


def _mk(tmp: Path, name: str, files: dict[str, bytes | str]) -> Path:
    d = tmp / name
    d.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        p = d / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content, encoding="utf-8")
    return d


def test_seven_directory_profiles(tmp_path):
    registry.reload()
    cases = [
        ("p_code", {"package.json": "{}", "src/app.ts": "export const x = 1;"}, "code", "developer"),
        ("p_write", {"初稿.md": "# 标题\n正文", "images/a.png": b"\x89PNG"}, "writing", "content-writer"),
        ("p_media", {"01-进场.mp4": b"0000", "口播.md": "hello"}, "media", "video-editor"),
        ("p_solution", {"招标需求.pdf": b"%PDF", "mock/index.html": "<h1>Mock</h1>", "shots/fig-1.png": b"\x89PNG"}, "solution", "solution-architect"),
        ("p_slides", {"汇报.pptx": b"PK", "讲稿.md": "page 1"}, "slides", "ppt-designer"),
        ("p_data", {"q1.csv": "a,b\n1,2", "q2.xlsx": b"PK"}, "data", "data-analyst"),
        ("p_prop", {"第1章-导论.docx": b"PK", "三校意见.pdf": b"%PDF"}, "proposal", "copyeditor"),
        ("p_gen", {"杂项.bin": b"\x00\x01"}, "general", "file-keeper"),
    ]
    for name, files, expect_kind, expect_worker in cases:
        d = _mk(tmp_path, name, files)
        res = project.open_project(str(d))
        assert res["project"]["kind"] == expect_kind, f"{name} got {res['project']['kind']}"
        assert expect_worker in res["project"]["recommended_squad"], f"{name} squad={res['project']['recommended_squad']}"
        assert [p["kind"] for p in res["profiles"]] == [
            "code", "writing", "media", "solution", "slides", "data", "proposal", "general"
        ]
    sol = project.open_project(str(tmp_path / "p_solution"))["project"]
    assert sol["solution"]["proto_rel"] == "mock/index.html"
    assert len(sol["solution"]["shots"]) == 1


def test_in_place_context_and_git_exclude(tmp_path):
    d = _mk(tmp_path, "repo", {".git/info/exclude": "# git exclude\n", "main.py": "print(1)\n"})
    mid = db.new_id()
    db.insert("tasks", id=mid, parent_id=None, label="", title="测试任务", goal="改代码",
              constraints=[], status="running", project_path=str(d), created_at=db.now(), updated_at=db.now())
    assert context_file.project_dir(mid) == d.resolve()
    cp = context_file.context_path(mid)
    assert cp == d.resolve() / ".yip" / "CONTEXT.md"
    assert ".yip/" in (d / ".git" / "info" / "exclude").read_text("utf-8")


def test_file_refs_and_conflict_guard(tmp_path):
    d = _mk(tmp_path, "docs", {"draft.md": "L1\nL2\nL3\nL4\n", "clip.mp4": b"abcdef0123456789"})
    expanded, refs = project.expand_file_refs(str(d), "帮我改 #draft.md:L2-L3 并看 #clip.mp4@01:15")
    assert len(refs) == 2
    assert "2: L2" in expanded and "3: L3" in expanded
    assert "01:15" in expanded

    # 越界路径拒绝
    with pytest.raises(ValueError):
        project.safe_file(d, "../../etc/passwd")

    # 文本读写乐观锁冲突保护
    r0 = project.read_text_file(str(d), "draft.md")
    r1 = project.write_text_file(str(d), "draft.md", "new text\n", expected_mtime=r0["mtime"])
    assert r1["size"] > 0
    with pytest.raises(PermissionError):
        project.write_text_file(str(d), "draft.md", "stale\n", expected_mtime=r0["mtime"] - 5000)


def test_concurrent_write_lock(tmp_path):
    d = _mk(tmp_path, "lockdir", {"a.txt": "hi"})
    p = d / "a.txt"
    assert project.mark_write_start(p, "t_1", "developer") is None
    msg = project.mark_write_start(p, "t_2", "tester")
    assert msg and "正在修改" in msg
    ctx2 = Ctx(task_id="t_2", main_id="m_1", worker_id="tester", workspace=d)
    with pytest.raises(ToolError, match="正在修改"):
        asyncio.run(t_files.write_file(ctx2, "a.txt", "overwrite"))
    project.mark_write_end(p, "t_1")
    assert project.mark_write_start(p, "t_2", "tester") is None
    project.mark_write_end(p, "t_2")


def test_project_scope_isolation_and_range_api(tmp_path):
    d1 = _mk(tmp_path, "projA", {"a.mp4": b"0123456789abcdefghij"})
    d2 = _mk(tmp_path, "projB", {"b.md": "# B"})
    with TestClient(main.app) as client:
        r = client.post("/api/projects/open", json={"path": str(d1)})
        assert r.status_code == 200
        assert r.json()["project"]["kind"] == "media"

        # Range 206 流式切片
        rg = client.get("/api/projects/raw", params={"path": str(d1), "rel": "a.mp4"}, headers={"Range": "bytes=4-9"})
        assert rg.status_code == 206
        assert rg.content == b"456789"
        assert rg.headers["content-range"] == "bytes 4-9/20"

        # 作用域隔离：projA 消息不串入全局，也不串入 projB
        events.message(None, "user", "全局消息", project_path="")
        events.message(None, "user", "目录A消息", project_path=str(d1.resolve()))
        events.message(None, "user", "目录B消息", project_path=str(d2.resolve()))

        s_global = client.get("/api/state").json()["messages"]
        s_a = client.get("/api/state", params={"project_path": str(d1)}).json()["messages"]
        s_b = client.get("/api/state", params={"project_path": str(d2)}).json()["messages"]
        assert any(m["content"] == "全局消息" for m in s_global)
        assert not any(m["content"] == "目录A消息" for m in s_global)
        assert [m["content"] for m in s_a] == ["目录A消息"]
        assert [m["content"] for m in s_b] == ["目录B消息"]

        # live_jobs 作用域隔离
        mid_a = db.new_id()
        db.insert("tasks", id=mid_a, parent_id=None, label="", title="A任务", goal="剪片",
                  constraints=[], status="running", project_path=str(d1.resolve()),
                  created_at=db.now(), updated_at=db.now())
        assert len(front.live_jobs(str(d1.resolve()))) == 1
        assert len(front.live_jobs(str(d2.resolve()))) == 0
        assert len(front.live_jobs("")) == 0


def test_video_editor_worker_and_host_skill_link(fresh_db, tmp_path):
    registry.reload()
    card = registry.get("video-editor")
    assert card is not None and card.name == "剪辑师"
    assert card.demos and card.inputs and card.deliverable
    mine = t_skills.for_worker(card, None)
    assert any(s.id == "video-cut" for s in mine)

    # 本机技能扫描与软链引入
    host_root = tmp_path / "host_skills"
    sk = _mk(host_root, "demo-asr", {"SKILL.md": "---\nname: demo-asr\ndescription: 本地转写\n---\n# 本地转写\n步骤"})
    found = t_skills.discover_host_skills([host_root])
    assert len(found) == 1 and found[0]["id"] == "demo-asr" and not found[0]["installed"]
    linked = t_skills.link_host_skill(str(sk))
    assert linked.id == "demo-asr"
    found2 = t_skills.discover_host_skills([host_root])
    assert found2[0]["installed"] is True


def test_project_chat_context_and_code_no_extra_md(tmp_path):
    from server import chatlog, graph
    d = _mk(tmp_path, "demo_repo", {"package.json": '{"name":"demo-repo"}', "README.md": "# Demo Repo\n功能列表", "src/main.ts": "console.log(1);"})
    project.open_project(str(d))

    # 全局聊天记录不应串入目录聊天上下文
    events.message(None, "user", "全局旧话题 YouTube 下载 38%", project_path="")
    events.message(None, "user", "目录里刚问了一句", project_path=str(d.resolve()))
    rec_proj = chatlog.recent(10, project_path=str(d.resolve()))
    assert [m["content"] for m in rec_proj] == ["目录里刚问了一句"]
    ctx = front._context("还有什么功能可以做", project_path=str(d.resolve()))
    assert "demo_repo" in ctx and "Demo Repo" in ctx and "YouTube" not in ctx

    # 代码工程目录下，未要求写文档时不自动生成 .md 汇总报告污染代码仓
    mid = db.new_id()
    cid = db.new_id()
    db.insert("tasks", id=mid, parent_id=None, label="", title="梳理架构", goal="检查测试并列出问题",
              constraints=[], status="running", project_path=str(d.resolve()), created_at=db.now(), updated_at=db.now())
    db.insert("tasks", id=cid, parent_id=mid, label="A", title="跑测试", goal="检查测试",
              constraints=[], status="done", worker_id="developer", result="全部 12 条测试通过",
              created_at=db.now(), updated_at=db.now())
    asyncio.run(graph.summarize({"main_id": mid, "goal": "检查测试并列出问题", "constraints": [],
                                 "subtasks": [], "artifacts": [], "memories": [], "again": False}))
    assert not (d / "梳理架构.md").exists()
    msgs = db.q("SELECT content FROM messages WHERE task_id=? AND role='assistant'", (mid,))
    assert any("全部 12 条测试通过" in m["content"] for m in msgs)


def test_switch_project_kind_and_browse_dirs(fresh_db, tmp_path):
    registry.reload()
    d = _mk(tmp_path, "mixed_dir", {"package.json": "{}", "sub1/a.txt": "x", "sub2/b.txt": "y"})
    with TestClient(main.app) as client:
        op = client.post("/api/projects/open", json={"path": str(d)}).json()["project"]
        assert op["kind"] == "code" and op["kind_mode"] == "auto"

        # 手动切换为音视频剪辑，驻场小队与建议同步更新
        sw = client.put("/api/projects/kind", json={"path": str(d), "kind": "media"})
        assert sw.status_code == 200
        body = sw.json()
        assert body["kind"] == "media" and body["kind_mode"] == "manual"
        assert "video-editor" in body["squad"]

        # 切回智能自适应，恢复 code
        auto = client.put("/api/projects/kind", json={"path": str(d), "kind": "auto"}).json()
        assert auto["kind"] == "code" and auto["kind_mode"] == "auto"

        # 内置目录浏览与首次开工设定卡保存接口
        br = client.get("/api/projects/browse", params={"path": str(d)}).json()
        names = [x["name"] for x in br["dirs"]]
        assert "sub1" in names and "sub2" in names

        cfg = client.post("/api/projects/configure", json={
            "path": str(d),
            "kind": "solution",
            "squad": ["solution-architect", "developer", "copyeditor"],
            "rule_note": "功能设计章节先跑原型再截图；▲项留真机补拍清单",
        })
        assert cfg.status_code == 200
        cbody = cfg.json()
        assert cbody["configured"] is True
        assert cbody["kind"] == "solution"
        assert "solution-architect" in cbody["squad"]
        assert "真机补拍清单" in (d / ".yip" / "CONTEXT.md").read_text("utf-8")


def test_auto_init_and_self_improving_context(fresh_db, tmp_path):
    d = _mk(tmp_path, "go_service", {
        "go.mod": "module github.com/imoling/switchboard\n\ngo 1.23\n",
        "README.md": "# Switchboard\n统一多模型网关与并发调度服务。\n",
        "AGENTS.md": "# Switchboard\n- 管理监听地址必须限制在 127.0.0.1\n",
        "internal/router.go": "package internal\n",
        # 模拟旧版曾被单次任务看板误覆盖的上下文，但里面有主人手写补充
        ".yip/CONTEXT.md": (
            "# 分析下项目看看还有什么需要完善 · 项目上下文\n\n"
            "## 队员分工\n- A 分析项目 · done\n\n"
            "## 主人手写补充\n- 修改驱动表必须加读写锁\n"
        ),
    })
    with TestClient(main.app) as client:
        op = client.post("/api/projects/open", json={"path": str(d)}).json()["project"]
        ctx_path = d / op["context_rel"]
        txt = ctx_path.read_text("utf-8")
        # 1. 自动升级为类 CLAUDE.md 的项目级 v2 结构，提取出 Go 模块、测试命令与 AGENTS 约定，并保留手写补充
        assert "yip-project-context:v2" in txt
        assert "github.com/imoling/switchboard" in txt
        assert "go test ./..." in txt
        assert "127.0.0.1" in txt
        assert "修改驱动表必须加读写锁" in txt
        assert "## 队员分工" not in txt

        # 2. 单次任务执行 sync_write 不再覆盖项目级 .yip/CONTEXT.md
        mid = db.new_id()
        db.insert("tasks", id=mid, parent_id=None, label="", title="临时排查", goal="查一个临时问题",
                  constraints=[], status="running", project_path=str(d.resolve()),
                  created_at=db.now(), updated_at=db.now())
        context_file.sync_write(mid)
        assert "临时排查" not in ctx_path.read_text("utf-8")

        # 3. 执行后自动演进沉淀（去重合并）与 /init 斜杠指令重抽保留沉淀
        added = project.evolve_context_rule(str(d), [
            "[架构] router.go 驱动表并发读写需持有 RWMutex",
            "[踩坑] 沙箱内监听端口受限不视为单元测试失败",
        ])
        assert len(added) == 2
        dup = project.evolve_context_rule(str(d), ["[架构] router.go 驱动表并发读写需持有 RWMutex"])
        assert dup == []

        say_res = client.post("/api/say", json={"text": "/init", "project_path": str(d)})
        assert say_res.status_code == 200 and say_res.json()["kind"] == "init"
        after_init = ctx_path.read_text("utf-8")
        assert "router.go 驱动表并发读写需持有 RWMutex" in after_init
        assert "修改驱动表必须加读写锁" in after_init
        reopened = client.post("/api/projects/open", json={"path": str(d)}).json()["project"]
        assert reopened["context_inited"] is True
        assert reopened["evolved_count"] == 2
        assert reopened["trace_mode"] == "detailed"

        # 4. 目录级「详细 / 简洁」执行过程展示模式持久化切换
        tm = client.put("/api/projects/trace", json={"path": str(d), "trace_mode": "compact"})
        assert tm.status_code == 200 and tm.json()["trace_mode"] == "compact"
        assert client.post("/api/projects/open", json={"path": str(d)}).json()["project"]["trace_mode"] == "compact"


def test_code_project_delivers_changes_not_files(tmp_path):
    """代码工程交「改动」：按 git 列改了哪些文件；编译产物和日志不进产物、不进对话。"""
    import subprocess
    from types import SimpleNamespace
    from server import artifacts, graph
    d = _mk(tmp_path, "go_repo", {"go.mod": "module x\n", "main.go": "package main\n"})
    for a in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"], ["add", "-A"], ["commit", "-qm", "i"]):
        subprocess.run(["git", *a], cwd=d, check=True, capture_output=True)
    project.open_project(str(d))
    pp = str(d.resolve())
    mid, cid = db.new_id(), db.new_id()
    db.insert("tasks", id=mid, parent_id=None, label="", title="修监听", goal="修一下监听地址",
              constraints=[], status="running", project_path=pp, created_at=db.now(), updated_at=db.now())
    db.insert("tasks", id=cid, parent_id=mid, label="A", title="修监听", goal="修", constraints=[], status="done",
              worker_id="developer", result="改好了，go test 通过", created_at=db.now(), updated_at=db.now())
    from server import codechange
    db.update("tasks", mid, code_base=codechange.snapshot(d, use_cache=False))
    (d / "main.go").write_text("package main\n\nfunc main() {}\n")
    (d / "run.log").write_text("x")
    ctx = SimpleNamespace(task_id=cid, main_id=mid, worker_id="developer")
    assert artifacts.record(ctx, d / "run.log") == 0
    assert artifacts.record(ctx, d / "main.go") > 0
    events.event(cid, "step", "执行 go test ./...", tool="run_shell", output="退出码 0\nok")
    asyncio.run(graph.summarize({"main_id": mid, "goal": "修一下监听地址", "constraints": [],
                                 "subtasks": [], "artifacts": [], "memories": [], "again": False}))
    m = db.q("SELECT content, meta FROM messages WHERE task_id=? AND role='assistant'", (mid,))[-1]
    ch = m["meta"]["changes"]
    assert [f["path"] for f in ch["files"]] == ["main.go"] and ch["junk"] == ["run.log"]
    assert ch["checks"] == [{"cmd": "go test ./...", "ok": True}]
    assert m["meta"]["kind"] == "changes" and m["meta"]["files"] == []
    assert "go test 通过" in m["content"]
