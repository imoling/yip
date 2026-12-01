"""外部队员读大文件时，一行 JSON 能到几百 KB：不能因为超过 asyncio 默认 64 KB 的单行上限被当成「进程提前退出」。"""
import sys
import textwrap

from server import worker_acp

AGENT = textwrap.dedent('''
    import json, sys
    for line in sys.stdin:
        msg = json.loads(line)
        big = "索引" * 120000  # 约 1.4 MB 的转义后 JSON 一行
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "method": "session/update",
                                     "params": {"update": {"sessionUpdate": "tool_call_update", "title": big}}}) + "\\n")
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": msg["id"], "result": {"ok": len(big)}}) + "\\n")
        sys.stdout.flush()
''')


async def test_big_line_does_not_kill_client(tmp_path):
    seen = []

    async def on_update(p):
        seen.append(len(p["update"]["title"]))

    c = worker_acp.ACPClient([sys.executable, "-c", AGENT], tmp_path, {}, on_update=on_update)
    await c.start()
    try:
        assert await c.request("initialize", {}, timeout=20) == {"ok": 240000}
        assert seen == [240000]
    finally:
        await c.close()
