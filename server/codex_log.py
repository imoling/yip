# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""把 `codex exec` 写到 stderr 的过程按段拆成 Yip 的步骤。

stderr 长这样：开头一段横线夹着的配置；之后是一段段以单独一行的段名开头的内容：
`user`（回显的提示词）、`thinking`（推理摘要）、`exec`（一条命令、成功或失败、输出）、
`codex`（它说的话）、`file update`、`tokens used`。中间夹着日志行（带时间戳的 ERROR / WARN）和 `hook: …`。

规则：日志、hook、配置、回显的提示词、用量都不要；命令变成「跑」那一行（带退出码，测试结果才认得出）；
`codex` 段是它中途说的话，等下一段开始才算数——最后一段就是最终回复，stdout 里已经有了，不再显示一遍。
"""
from __future__ import annotations

import re

HEADERS = {"user", "thinking", "exec", "codex", "tokens used", "file update", "apply_patch", "mcp", "web search"}
LOG = re.compile(r"^\d{4}-\d\d-\d\dT[\d:.]+Z\s+(?:ERROR|WARN|INFO|DEBUG|TRACE)\b|^warning:|^hook: |^-{3,}$")
CMD = re.compile(r"^(?:/bin/\w+ -lc )?(?P<q>['\"]?)(?P<cmd>.*?)(?P=q)(?: in /\S.*)?$")
STATUS = re.compile(r"^\s*(?:succeeded|exited (?P<code>-?\d+)|failed)\b.*?:?\s*$")


class CodexStderr:
    def __init__(self) -> None:
        self.section = "banner"
        self.buf: list[str] = []
        self.cmd = ""
        self.code: int | None = None
        self.out: list[str] = []
        self.skip_next = False

    def feed(self, line: str) -> list[dict]:
        """喂一行，返回这行让哪些步骤落定：[{type, text, output?}]。"""
        raw = line.rstrip("\n")
        s = raw.strip()
        if LOG.search(s):
            return []
        if self.skip_next:
            self.skip_next = False
            return []
        if s in HEADERS:
            if s == "tokens used" and self.section == "codex":
                self.buf = []  # 用量前面那段 codex 就是最终回复，stdout 里已经有了
            done = self._close()
            self.section = s
            if s == "tokens used":
                self.skip_next = True
            return done
        if self.section == "exec":
            if not self.cmd:
                m = CMD.match(s)
                self.cmd = (m.group("cmd") if m else s)[:200]
            elif self.code is None and STATUS.match(raw):
                m = STATUS.match(raw)
                self.code = int(m.group("code")) if m and m.group("code") else (0 if "succeeded" in raw else 1)
            else:
                self.out.append(raw)
            return []
        if self.section in ("thinking", "codex") and s:
            self.buf.append(s)
        return []

    def _close(self) -> list[dict]:
        sec, out = self.section, []
        if sec == "exec" and self.cmd:
            body = "\n".join(self.out).strip()
            out.append({"type": "step", "text": f"执行 {self.cmd}", "output": f"退出码 {self.code if self.code is not None else 0}\n{body}"[:600]})
        elif sec in ("thinking", "codex") and self.buf:
            text = re.sub(r"\*\*(.+?)\*\*", r"\1", " ".join(self.buf)).strip()
            if text:
                out.append({"type": "thought", "text": text[:300]})
        self.buf, self.cmd, self.code, self.out = [], "", None, []
        return out

    def finish(self) -> list[dict]:
        """进程结束：最后一段 codex 是最终回复（stdout 里有），丢掉；别的段收尾。"""
        if self.section == "codex":
            self.buf = []
            return []
        return self._close()
