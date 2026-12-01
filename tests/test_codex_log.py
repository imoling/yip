"""Codex 的 stderr 按段拆：日志、hook、回显的提示词、最终回复都不进过程；命令带退出码。"""
from pathlib import Path

from server.codex_log import CodexStderr

SAMPLE = (Path(__file__).parent / "data" / "codex_stderr.txt").read_text("utf-8")


def _run(text):
    p = CodexStderr()
    out = []
    for ln in text.splitlines():
        if ln.strip():
            out += p.feed(ln.strip())
    return out + p.finish()


def test_real_sample():
    evs = _run(SAMPLE)
    assert [e["type"] for e in evs] == ["step", "step"]
    assert evs[0]["text"] == "执行 cat a.py" and evs[0]["output"].startswith("退出码 0\nprint(1)")
    assert evs[1]["text"] == "执行 python3 a.py"
    joined = " ".join(e["text"] for e in evs)
    assert "ERROR" not in joined and "hook" not in joined and "运行后输出" not in joined, "日志和最终回复不进过程"


def test_mid_message_and_failure_kept():
    text = "\n".join([
        "user", "帮我修一下", "thinking", "**Planning** the fix", "codex", "我先看看测试。",
        "exec", "/bin/zsh -lc 'pytest -q' in /x", " exited 1 in 120ms:", "1 failed",
        "codex", "修好了。", "tokens used", "1,000",
    ])
    evs = _run(text)
    assert [e["text"] for e in evs] == ["Planning the fix", "我先看看测试。", "执行 pytest -q"]
    assert evs[2]["output"].startswith("退出码 1\n1 failed")
