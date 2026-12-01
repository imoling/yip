"""长期目标 v13：就地定目标、一个目录一个目标、计划值两种算法、复盘问一次没回记一笔。"""
import asyncio
import datetime as dt

import pytest

from server import db, goals, settings


def _msgs(pp=""):
    return db.q("SELECT * FROM messages WHERE COALESCE(project_path,'')=? ORDER BY id", (pp,))


def _starter(calls):
    def start(text, shown, gid, pp=None):
        calls.append((text, gid, pp))
        return {"id": f"t_{len(calls)}"}
    return start


def test_define_in_main_chat_then_confirm(fresh_db, monkeypatch):
    monkeypatch.setattr(goals.llm, "configured", lambda: False)
    calls = []
    g = asyncio.run(goals.start_draft("我想 3 个月内把公众号做到 5000 关注"))
    assert g["status"] == "draft"
    ask = _msgs()[-1]
    assert ask["meta"]["kind"] == "goal_ask" and ask["content"] == "放在哪个项目"
    assert ask["meta"]["options"][-1].startswith("新建 目标/")

    # 跟目标无关的话：放手，交回正常分流
    assert asyncio.run(goals.route_text("帮我写个周报", "", [], _starter(calls))) is None
    assert not goals.live_draft("")
    asyncio.run(goals.resume(g["id"]))
    assert goals.live_draft("")

    got = asyncio.run(goals.route_text(ask["meta"]["options"][-1], "", [], _starter(calls)))
    assert got["kind"] == "goal"
    card = _msgs()[-1]
    assert card["meta"]["kind"] == "goal_draft" and card["meta"]["proposal"]["deadline"]

    asyncio.run(goals.route_text("就按这个", "", [], _starter(calls)))
    g2 = goals.get(g["id"])
    assert g2["status"] == "active" and g2["project_path"].startswith(str(settings.workspace() / "目标"))
    assert g2["next_review_at"] and g2["path"]
    assert calls and calls[0][1] == g["id"] and calls[0][2] == g2["project_path"], "第一步派到目标目录里"
    assert _msgs()[-1]["meta"]["kind"] == "goal_card"

    # 一个目录同一时间只挂一个没完成的目标
    with pytest.raises(ValueError):
        goals.save({"target": "另一个", "project_path": g2["project_path"]})
    assert goals.active_id(g2["project_path"]) == g["id"]


def _goal(tmp_path, **kw):
    pp = str(tmp_path)
    g = goals.save({"title": "PMP", "target": "年底考下 PMP", "project_path": pp, "rule": {"type": "weekly", "time": "22:00", "days": [3]},
                    **kw})
    return g, pp


def test_plan_value_cumulative_and_quota(fresh_db, tmp_path):
    today = dt.date.today()
    st = [{"title": "教材", "until": (today - dt.timedelta(days=10)).isoformat(), "checks": [{"text": "看完", "done": True}]},
          {"title": "刷题", "until": (today + dt.timedelta(days=10)).isoformat(), "checks": ["正确率 70%"],
           "targets": {"正确率": 70}, "start": {"正确率": 50}}]
    ms = [{"name": "正确率", "unit": "%", "mode": "cumulative", "start": 40, "target": 80},
          {"name": "每周刷题", "unit": "道", "mode": "quota", "target": 200}]
    g, _ = _goal(tmp_path, path=st, metrics=ms)
    assert g["stage"]["index"] == 1 and g["stage"]["left"] == 10
    by = {m["name"]: m for m in g["metric_view"]}
    assert by["正确率"]["plan"] == pytest.approx(60, abs=0.6), "本段 50→70，过了一半"
    assert by["每周刷题"]["plan"] == 200, "定额不插值"


def test_first_stage_plan_starts_from_metric_start(fresh_db, tmp_path):
    """第一段没设起点：从指标起点插值，不拿刚报的数当起点。"""
    today = dt.date.today()
    g, _ = _goal(tmp_path, path=[{"title": "打底", "until": (today + dt.timedelta(days=28)).isoformat(), "checks": ["x"],
                                  "targets": {"关注": 3020}}],
                 metrics=[{"name": "关注", "unit": "人", "start": 2140, "target": 5000}])
    db.update("goals", g["id"], started_at=db.now() - 2 * 86400 * 1000)
    db.insert("goal_checkins", goal_id=g["id"], kind="review", stage=0, vals={"关注": 2350}, missed=0, note="",
              level="", job="", adjust=[], ticks=[], created_at=db.now())
    m = goals.get(g["id"])["metric_view"][0]
    assert m["last"] == 2350 and 2140 < m["plan"] < 2350


def test_review_asks_once_then_card_and_apply(fresh_db, tmp_path, monkeypatch):
    monkeypatch.setattr(goals.llm, "configured", lambda: False)
    today = dt.date.today()
    st = [{"title": "刷题", "until": (today + dt.timedelta(days=4)).isoformat(), "checks": ["报名", "正确率 70%"],
           "targets": {"正确率": 70}, "start": {"正确率": 45}}]
    g, pp = _goal(tmp_path, path=st, metrics=[{"name": "正确率", "unit": "%", "mode": "cumulative", "target": 70}])
    calls = []
    asyncio.run(goals.review(g["id"], _starter(calls)))
    kinds = [m["meta"]["kind"] for m in _msgs(pp)]
    assert kinds[-2:] == ["goal_review", "goal_ask"]
    assert _msgs("")[-1]["meta"]["kind"] == "goal_ping", "主对话冒一句"
    assert not calls, "要你报的数：不派活"

    asyncio.run(goals.route_text("58 左右", pp, [], _starter(calls)))
    card = _msgs(pp)[-1]
    assert card["meta"]["kind"] == "goal_review_card"
    assert "实际 58%" in card["content"] and "本段还剩 4 天" in card["content"]
    assert goals.get(g["id"])["review_open"] is None

    goals.set_check(g["id"], 0, 0, True)
    assert goals.get(g["id"])["path"][0]["checks"][0]["done"]
    # 模拟建议卡里有调整
    db.ex("UPDATE goal_checkins SET adjust=?, ticks=? WHERE id=?",
          ('[{"stage": 0, "until": "2099-01-01", "text": "延后"}]', '[{"stage": 0, "check": 1, "text": "正确率 70%"}]',
           card["meta"]["checkin"]))
    g2 = goals.apply_card(g["id"], card["meta"]["checkin"], "adjust")
    assert g2["path"][0]["until"] == "2099-01-01" and g2["path"][0]["checks"][1]["done"]
    assert any(c["kind"] == "adjust" for c in goals.checkins(g["id"]))


def test_no_answer_next_day_is_missed(fresh_db, tmp_path):
    g, pp = _goal(tmp_path, metrics=[{"name": "体重", "unit": "斤", "target": 180}])
    db.update("goals", g["id"], review_open=db.now() - goals.MISS_AFTER - 1000, next_review_at=None)
    asyncio.run(goals.tick(_starter([])))
    c = goals.checkins(g["id"])[0]
    assert c["missed"] == 1 and c["note"] == "这次没报数"
    assert goals.get(g["id"])["review_open"] is None


def test_yip_metrics_review_dispatches_job(fresh_db, tmp_path):
    g, pp = _goal(tmp_path, kind="maintain", metrics=[{"name": "新动态", "source": "yip", "mode": "quota"}])
    calls = []
    asyncio.run(goals.review(g["id"], _starter(calls)))
    assert calls and calls[0][2] == pp and "动静" in calls[0][0]
    goals.record_progress(g["id"], "B 家降价 15%\n动静：值得看", task_id="t_1")
    c = goals.checkins(g["id"])[0]
    assert c["level"] == "notable"
    assert goals.get(g["id"])["blocks"] == ["notable"]


def test_remove_cleans_owned_dir_keeps_user_dir(fresh_db, tmp_path, monkeypatch):
    """删目标：Yip 建的目录整个清掉、文件夹进废纸篓；主人自己挂的目录只删目标卡片，文件和平时的对话都留着。"""
    from server import events
    monkeypatch.setenv("SA_TRASH", str(tmp_path / "trash"))
    own = settings.workspace() / "目标" / "减重"
    own.mkdir(parents=True, exist_ok=True)
    (own / "计划.md").write_text("x")
    g = goals.save({"title": "减重", "target": "3 个月减 20 斤", "project_path": str(own.resolve())})
    pp = g["project_path"]
    events.message(None, "assistant", "草案", project_path="", kind="goal_draft", goal_id=g["id"])
    events.message(None, "user", "200 斤", project_path=pp)
    now = db.now()
    db.insert("tasks", id="m9", parent_id=None, label="", title="t", goal="g", status="done", project_path=pp,
              goal_id=g["id"], created_at=now, updated_at=now)
    db.insert("projects", path=pp, name="减重", last_opened_at=now)
    out = goals.remove(g["id"])
    assert out["trashed"] and (tmp_path / "trash" / "减重" / "计划.md").exists()
    assert not own.exists()
    assert not db.q("SELECT id FROM messages WHERE project_path=? OR json_extract(meta,'$.goal_id')=?", (pp, g["id"]))
    assert not db.task("m9") and not db.q1("SELECT path FROM projects WHERE path=?", (pp,))

    mine = tmp_path / "公众号写作"
    mine.mkdir()
    (mine / "稿子.md").write_text("x")
    g2 = goals.save({"title": "公众号", "target": "5000 关注", "project_path": str(mine)})
    events.message(None, "user", "平时的话", project_path=str(mine))
    events.message(None, "assistant", "复盘", project_path=str(mine), kind="goal_review", goal_id=g2["id"])
    db.insert("tasks", id="m8", parent_id=None, label="", title="t", goal="g", status="done", project_path=str(mine),
              goal_id=g2["id"], created_at=now, updated_at=now)
    out2 = goals.remove(g2["id"])
    assert not out2["trashed"] and (mine / "稿子.md").exists()
    assert [m["content"] for m in db.q("SELECT content FROM messages WHERE project_path=?", (str(mine),))] == ["平时的话"]
    assert db.task("m8")["goal_id"] is None


def test_double_sent_answer_makes_one_draft(fresh_db, monkeypatch):
    """定目标时连点了两次选项：同一句只收一次，不会多出一张草案。"""
    monkeypatch.setattr(goals.llm, "configured", lambda: False)
    calls = []
    g = asyncio.run(goals.start_draft("我想 3 个月内把公众号做到 5000 关注"))
    opt = _msgs()[-1]["meta"]["options"][-1]

    async def twice():
        return await asyncio.gather(goals.route_text(opt, "", [], _starter(calls)),
                                    goals.route_text(opt, "", [], _starter(calls)))
    a, b = asyncio.run(twice())
    assert a["kind"] == b["kind"] == "goal"
    drafts = [m for m in _msgs() if (m["meta"] or {}).get("kind") == "goal_draft"]
    users = [m for m in _msgs() if m["role"] == "user"]
    assert len(drafts) == 1 and len(users) == 1
    assert goals.get(g["id"])["status"] == "draft"


def test_main_chat_only_shows_own_approvals(fresh_db, tmp_path):
    """目标、项目里的放行请求在各自工作台问；主对话只给计数和去处。"""
    from fastapi.testclient import TestClient

    from server import main
    pp = str(tmp_path.resolve())
    goals.save({"title": "减重", "target": "3 个月减 10 斤", "project_path": pp})
    c = TestClient(main.app).__enter__()  # 先起后台：启动时会收掉上次没跑完的事
    now = db.now()
    db.insert("tasks", id="t_goal", title="称重提醒", goal="设提醒", status="running", project_path=pp,
              created_at=now, updated_at=now)
    db.insert("tasks", id="t_main", title="改名", goal="改名", status="running", project_path="",
              created_at=now, updated_at=now)
    for i, tid in enumerate(("t_goal", "t_main")):
        db.insert("approvals", task_id=tid, main_id=tid, run_id="r", worker_id="w", tool="computer_open",
                  args={}, summary=f"s{i}", risk="exec", status="pending", created_at=now)
    try:
        st = c.get("/api/state").json()
        assert [a["main_id"] for a in st["approvals"]] == ["t_main"]
        assert st["elsewhere"] == [{"path": pp, "count": 1, "goal": True, "title": "减重"}]
        sp = c.get("/api/state", params={"project_path": pp}).json()
        assert [a["main_id"] for a in sp["approvals"]] == ["t_goal"]
    finally:
        c.__exit__(None, None, None)
