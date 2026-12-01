import os
import time

from server import context_file, db
from tests.conftest import seed_context


def test_context_file_bidirectional_sync(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setenv("SA_WORKSPACE", str(tmp_path / "ws"))
    ids = seed_context()

    p = context_file.sync_write(ids["main"])
    assert p is not None and p.exists()
    content = p.read_text("utf-8")
    assert "三家竞品简报" in content
    assert context_file.USER_HEADER in content

    # 模拟用户手动在「主人手写补充」区块里新增约束
    edited = content + "\n- 定价口径统一用人民币年付\n- 加上开源版本对比\n"
    p.write_text(edited, "utf-8")
    # 确保 mtime 严格大于上次记录
    future = time.time() + 5
    os.utime(p, (future, future))

    added = context_file.pull_user_edits(ids["main"])
    assert added == ["定价口径统一用人民币年付", "加上开源版本对比"]

    main = db.task(ids["main"])
    assert "定价口径统一用人民币年付" in (main["constraints"] or [])
    sub_a = db.task(ids["A"])
    assert "加上开源版本对比" in (sub_a["constraints"] or [])

    # 再次系统刷新时，主人手写补充不能被覆盖丢失
    context_file.sync_write(ids["main"])
    after = p.read_text("utf-8")
    assert "定价口径统一用人民币年付" in after
    assert "加上开源版本对比" in after
