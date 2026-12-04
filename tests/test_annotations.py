# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""人机双写批注账本与 Office 锚点测试。"""
from pathlib import Path

from fastapi.testclient import TestClient

from server.main import app


def test_annotations_crud_and_handoff(tmp_path: Path):
    proj = tmp_path / "writing"
    proj.mkdir()
    (proj / "初稿.md").write_text("# 标题\n\n第一段文字。\n\n第二段文字。\n", encoding="utf-8")

    client = TestClient(app)

    # 新增两条批注
    r1 = client.post("/api/projects/annotations", json={
        "path": str(proj), "rel": "初稿.md",
        "quote": "第一段文字。", "anchor": "第 3 行", "comment": "开头太干，换成一个真实场景",
    })
    assert r1.status_code == 200
    a1 = r1.json()["item"]
    assert a1["status"] == "open"

    r2 = client.post("/api/projects/annotations", json={
        "path": str(proj), "rel": "初稿.md",
        "quote": "第二段文字。", "anchor": "第 5 行", "comment": "这里补一组数据佐证",
    })
    assert r2.status_code == 200
    a2 = r2.json()["item"]

    # 列表校验
    rl = client.get("/api/projects/annotations", params={"path": str(proj), "rel": "初稿.md"})
    assert rl.status_code == 200 and len(rl.json()["items"]) == 2

    # 一键打包交给队员
    rh = client.post("/api/projects/annotations/handoff", json={"path": str(proj), "rel": "初稿.md"})
    assert rh.status_code == 200
    body = rh.json()
    assert body["count"] == 2
    assert "#初稿.md" in body["prompt"]
    assert "开头太干" in body["prompt"] and "补一组数据" in body["prompt"]

    # 已交办状态全部核销并清空
    rc1 = client.post("/api/projects/annotations/clear", json={"path": str(proj), "rel": "初稿.md", "mode": "sent"})
    assert rc1.status_code == 200 and rc1.json()["count"] == 2
    rc2 = client.post("/api/projects/annotations/clear", json={"path": str(proj), "rel": "初稿.md", "mode": "resolved"})
    assert rc2.status_code == 200 and rc2.json()["count"] == 2
    assert client.get("/api/projects/annotations", params={"path": str(proj), "rel": "初稿.md"}).json()["items"] == []

    # 不污染原 Markdown 文件，存在 .yip/annotations.json
    assert "开头太干" not in (proj / "初稿.md").read_text(encoding="utf-8")
