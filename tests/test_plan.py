# Copyright (c) 2026 imoling. Apache License 2.0, see LICENSE.
"""计划：从队员的回复里认出阶段（【计划】格式和「阶段 N：」标题两种），每轮按【做完了】【卡住】标状态。"""
from server import plan

WINWORK = """分阶段方案

**阶段 0：打底（小）** 做初始提交。验收标准：单元测试和端到端测试都能跑通；你在浏览器里看过 3D 画面。

**阶段 1：体能和换人（中）** 每名球员加一个体能值。 验收标准：测试证明体能消耗会让后 30 分钟的失球增多。

**阶段 2：多阵型（中）** 阵型抽成一份数据。

需要你定的事"""


def test_parse_heading_style_reply():
    st = plan.parse_stages(WINWORK)
    assert [(s["id"], s["title"]) for s in st] == [("0", "打底"), ("1", "体能和换人"), ("2", "多阵型")]
    assert st[0]["accept"].startswith("单元测试和端到端测试都能跑通")
    assert st[1]["accept"].startswith("测试证明体能消耗")
    assert st[2]["accept"] == ""


def test_parse_plan_block_and_done():
    reply = "先这样分：\n【计划】\n1. 球员卡：能抽卡\n2、体能：会累\n\n别的说明 3. 不算"
    assert plan.parse_stages(reply) == [{"id": "1", "title": "球员卡", "accept": "能抽卡"},
                                        {"id": "2", "title": "体能", "accept": "会累"}]
    assert plan.parse_done("这轮收尾\n【做完了】1、2") == ["1", "2"]
    assert plan.parse_stages("随便聊聊，没有计划") == []


def test_turns_move_status():
    st = plan.merge([], [{"id": "1", "title": "a", "accept": ""}, {"id": "2", "title": "b", "accept": ""}])
    st = plan.mark_doing(st, 1000)
    assert [s["status"] for s in st] == ["doing", "todo"] and st[0]["rounds"] == 1
    st = plan.mark_doing(st, 2000)  # 这一段一轮没做完，又开一轮
    assert st[0]["rounds"] == 2 and st[0]["started_at"] == 1000
    st = plan.apply_turn(st, ["1"], stuck=False, commit="abc", checks=[{"cmd": "npm test", "ok": True}],
                         did=["体能：会累"], tests=["9 个单元测试全部通过"], brief="加了体能", now=5000)
    assert [s["status"] for s in st] == ["done", "todo"] and st[0]["commit"] == "abc"
    assert st[0]["did"] == ["体能：会累"] and st[0]["done_at"] == 5000 and st[0]["summary"] == "加了体能"
    st = plan.apply_turn(plan.mark_doing(st, 6000), [], stuck=True, commit="", checks=[], did=[], tests=[], brief="", now=7000)
    assert [s["status"] for s in st] == ["done", "stuck"]
    again = plan.merge(st, [{"id": "1", "title": "a2", "accept": "x"}, {"id": "3", "title": "c", "accept": ""}])
    assert again[0]["status"] == "done" and again[0]["title"] == "a2" and again[0]["did"] == ["体能：会累"]
    assert again[1]["status"] == "todo"


REPLY = """阶段 1「体能和换人」做完了。9 个单元测试全部通过，在真浏览器里也走通了完整流程。

**这一段做了什么**
- **体能**：每名球员开场 100，跑得越多掉得越快。中场休息回 8 点。
- **换人**：每队每场最多 3 次。

替主人定的：
- 方向先做单机，联机放到最后；1 倍速下一场仍约 5 分钟。
- 这一段没有调比分。

做完了：阶段 1"""


def test_read_what_was_done_from_reply():
    assert plan.summary(REPLY) == "9 个单元测试全部通过，在真浏览器里也走通了完整流程。"
    assert plan.did_what(REPLY) == ["体能：每名球员开场 100，跑得越多掉得越快", "换人：每队每场最多 3 次"]
    assert plan.reported_tests(REPLY) == ["9 个单元测试全部通过"]
    assert plan.decided_in(REPLY) == ["方向先做单机，联机放到最后", "这一段没有调比分"]
    # 没有「做了什么」小标题时，取第一组带加粗小标题的条目
    other = "比赛里现在有角球。\n\n**加了哪些规则**\n\n- **角球**：进攻方进禁区。\n- **越位**：传球瞬间判定。"
    assert plan.did_what(other) == ["角球：进攻方进禁区", "越位：传球瞬间判定"]


def test_old_done_stages_filled_from_turns():
    d = {"stages": [{"id": "1", "title": "体能", "accept": "", "status": "done", "commit": "abc"}], "decided": []}
    out = plan.fill_from_turns(d, {"abc": {"content": REPLY, "at": 42}})
    assert out["stages"][0]["did"][1] == "换人：每队每场最多 3 次" and out["stages"][0]["done_at"] == 42
    assert [x["q"] for x in out["decided"]] == ["方向先做单机，联机放到最后", "这一段没有调比分"]


def test_dispatch_parts_as_plan():
    main = {"id": "m", "title": "宝钢投标书", "updated_at": 9}
    kids = [
        {"id": "k1", "title": "技术方案", "status": "done", "worker_id": "w1", "accept": '["写满 5 节"]', "bounces": 1,
         "created_at": 1, "updated_at": 61001, "result": "技术方案写好了。共 5 节，12 个测试都通过"},
        {"id": "k2", "title": "报价", "status": "running", "worker_id": "w2", "accept": "[]", "bounces": 0,
         "created_at": 2, "updated_at": 3, "result": ""},
        {"id": "k3", "title": "撤掉的", "status": "cancelled", "worker_id": "w2", "accept": "[]", "bounces": 0,
         "created_at": 2, "updated_at": 3, "result": ""},
    ]
    d = plan.from_dispatch(main, kids, {"w1": "方案架构师", "w2": "报告撰写员"})
    assert d["source"] == "dispatch" and d["title"] == "宝钢投标书"
    assert [(s["title"], s["status"], s["who"]) for s in d["stages"]] == [("技术方案", "done", "方案架构师"), ("报价", "doing", "报告撰写员")]
    assert d["stages"][0]["accept"] == "写满 5 节" and d["stages"][0]["sent_back"] == 1


def test_decided_written_on_one_line():
    """「替主人定的：A；B」写在一行时，冒号后面就是替你定的事，不往下收别的行"""
    r = "第 3 段完成：可设优先级。\n替主人定的：旧任务默认中；同优先级保留原顺序。\n修改了 API；npm test 19/19 通过。"
    assert plan.decided_in(r) == ["旧任务默认中", "同优先级保留原顺序"]
