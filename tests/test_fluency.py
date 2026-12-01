from server import setup, worker
from server.router import front
from server.tools import web as t_web


def test_l0_routing_for_simple_lookup(fresh_db):
    # 简单询问某平台有没有卖 / 价格，应走 L0 chat 直答，不立项派活
    assert front.rule_route("jd上有memo的智能眼镜吗", [])["kind"] == "chat"
    assert front.rule_route("确认下，京东有没有 Halliday G2 的购买方式？", [])["kind"] == "chat"
    # 明确要求写文档/对比表，仍走 new 派活
    assert front.rule_route("帮我整理一份三家竞品定价对比报告", [])["kind"] == "new"


def test_setup_exposes_quick_search_and_login():
    names = {t["function"]["name"] for t in setup.TOOLS}
    assert "quick_search" in names
    assert "read_url" in names
    assert "browser_login" in names


def test_domestic_ecommerce_skips_slow_remote_fetch():
    for url in (
        "https://search.jd.com/Search?keyword=memo",
        "https://search.jd.hk/Search?keyword=g2",
        "https://item.taobao.com/item.htm?id=123",
        "https://www.xiaohongshu.com/explore/abc",
    ):
        assert t_web.NEEDS_BROWSER.match(url), url


def test_compact_messages_folds_older_web_outputs():
    msgs = [{"role": "user", "content": "查一下几个网页"}]
    for i in range(4):
        cid = f"c_{i}"
        msgs.append({
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": cid, "type": "function", "function": {"name": "web_fetch", "arguments": "{}"}}],
        })
        msgs.append({"role": "tool", "tool_call_id": cid, "content": f"PAGE_{i}_" + ("内容" * 400)})

    compacted = worker.compact_messages(msgs, keep_recent_web=2)
    tool_msgs = [m["content"] for m in compacted if m.get("role") == "tool"]
    assert len(tool_msgs) == 4
    # 前 2 条旧网页已折叠，后 2 条保留完整
    assert "已自动折叠" in tool_msgs[0]
    assert "已自动折叠" in tool_msgs[1]
    assert "已自动折叠" not in tool_msgs[2]
    assert "已自动折叠" not in tool_msgs[3]
    assert len(tool_msgs[0]) < len(tool_msgs[2])
