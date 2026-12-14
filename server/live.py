# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""外部队员和 Agent SDK 引擎边出边写时的一行进度（SSE task_stream，不落库）。

模型想一段、写一个大文件常要好几分钟，期间没有工具调用，界面上一行不动看着像卡死；
这里把思考、回复、正在写的文件和正在跑的命令收成一句话推给 FlowTrace，步骤落库后清掉。"""
import asyncio
import re
import time
from pathlib import Path

from . import events

_PATH_RE = re.compile(r'"(?:file_path|notebook_path|path)"\s*:\s*"([^"]+)"')
WRITES = ("Write", "Edit", "MultiEdit", "NotebookEdit")


class Live:
    def __init__(self, task_id: str, *, gap: float):
        self.task_id = task_id
        self.gap = gap  # 推送间隔（秒）：250 毫秒够跟手，又不会把 SSE 挤满
        self.mode = ""  # think / text / tool / run
        self.buf = ""
        self.tool = ""
        self.at = 0.0
        self.shown = False
        self.later: asyncio.TimerHandle | None = None  # 节流期间来的最后一段，到点补推，不等下一段

    def _line(self) -> str:
        if self.mode == "think":
            return "正在想：" + self.buf[-200:].lstrip()
        if self.mode == "text":
            return self.buf[-240:].lstrip()
        if self.mode == "run":
            return self.buf
        m = _PATH_RE.search(self.buf)
        name = Path(m.group(1)).name if m else ""
        if self.tool in WRITES:
            return f"正在写 {name or '文件'}，已写约 {len(self.buf):,} 字"
        return f"正在准备 {self.tool}"

    def _push(self, force: bool) -> None:
        now = time.monotonic()
        if not force and now - self.at < self.gap:
            if not self.later:
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    return
                self.later = loop.call_later(self.gap - (now - self.at), self._flush)
            return
        self._cancel_later()
        self.at = now
        text = self._line().strip()
        if not text:
            return
        self.shown = True
        events.publish("task_stream", {"task_id": self.task_id, "text": text})

    def _flush(self) -> None:
        self.later = None
        if self.mode:
            self._push(True)

    def _cancel_later(self) -> None:
        if self.later:
            self.later.cancel()
            self.later = None

    def _switch(self, mode: str, tool: str) -> None:
        if (mode, tool) != (self.mode, self.tool):
            self.mode, self.tool, self.buf = mode, tool, ""

    def thinking(self, delta: str) -> None:
        self._switch("think", "")
        self.buf += delta
        self._push(False)

    def text(self, delta: str) -> None:
        self._switch("text", "")
        self.buf += delta
        self._push(False)

    def tool_start(self, name: str) -> None:
        self._switch("tool", name)
        self._push(True)

    def tool_input(self, delta: str) -> None:
        if self.mode != "tool":
            return
        self.buf += delta
        self._push(False)

    def running(self, what: str) -> None:
        """命令、读写这类工具在跑：Bash 跑完才记步骤，跑长命令时也得看得见"""
        self._switch("run", "")
        self.buf = what[:160]
        self._push(True)

    def clear(self) -> None:
        self._cancel_later()
        self.mode, self.tool, self.buf = "", "", ""
        if self.shown:
            self.shown = False
            events.publish("task_stream", {"task_id": self.task_id, "done": True})

    def sdk_event(self, ev: dict) -> None:
        """Agent SDK 的 StreamEvent.event（Anthropic 原始流事件）"""
        kind = ev.get("type")
        if kind == "content_block_start":
            blk = ev.get("content_block") or {}
            if blk.get("type") == "tool_use":
                self.tool_start(str(blk.get("name") or ""))
            return
        if kind != "content_block_delta":
            return
        d = ev.get("delta") or {}
        t = d.get("type")
        if t == "thinking_delta":
            self.thinking(str(d.get("thinking") or ""))
        elif t == "text_delta":
            self.text(str(d.get("text") or ""))
        elif t == "input_json_delta":
            self.tool_input(str(d.get("partial_json") or ""))


def brief_cmd(inp: dict) -> str:
    cmd = str(inp.get("command") or "").strip().splitlines()
    return "正在跑 " + (cmd[0][:120] if cmd else "命令")


def done(task_id: str) -> None:
    """一轮结束（包括出错、被停）：不管推没推过都清一次，界面上不留半句"""
    events.publish("task_stream", {"task_id": task_id, "done": True})
