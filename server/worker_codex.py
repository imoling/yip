"""Codex 外部队员：走官方 `codex app-server`（stdio 上的 JSON-RPC），不再解析 codex exec 的文字输出。

- 沙箱固定 workspace-write：只写项目文件夹；要越界（联网、写外面、提权）时 Codex 发审批请求，
  Yip 放进「等你确认」逐条问，主人不点就不做。
- 模式对照：手动 → approvalPolicy untrusted（除了只读命令都问）；其他 → on-request（越出沙箱才问）；
  全部放行 → 审批请求一律「允许这一次」，不选「本会话都允许」，沙箱照旧。
- 密钥模式用 Yip 自己的 CODEX_HOME（data/codex-home），不碰主人 ~/.codex 里的登录。
- 驻场：进程常开接着发；进程没了用 thread/resume 按线程 id 接上。
"""
from __future__ import annotations

import asyncio
import contextlib
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import db, external, quota, settings
from .live import Live
from .worker_acp import NOBODY, YOU_DECIDE, ACPClient, AskUser

TURN_TIMEOUT = 1800.0


class CodexClient(ACPClient):
    JSONRPC_FIELD = False

    def __init__(self, cmd: list[str], cwd: Path, env: dict[str, str], model: str = "", *, worker_id: str):
        super().__init__(cmd, cwd, env, on_notify=self._notify, on_request=self._request)
        self.model = model  # 空串用 Codex 自己 config.toml 里的
        self.worker_id = worker_id  # 额度快照记在谁名下
        self.thread_id: str | None = None
        self.turn_id: str | None = None
        self._turn_done: asyncio.Future | None = None
        self.handler: "TurnHandler | None" = None

    def alive(self) -> bool:
        return bool(self.proc and self.proc.returncode is None and self.thread_id)

    async def handshake(self, api_key: str = "") -> None:
        await self.request("initialize", {
            "clientInfo": {"name": "yip", "title": "Yip", "version": "0.5"},
            "capabilities": {"experimentalApi": False, "requestAttestation": False},
        }, timeout=45.0)
        await self.notify("initialized", {})
        if api_key:
            await self.request("account/login/start", {"type": "apiKey", "apiKey": api_key}, timeout=45.0)

    async def account(self) -> dict:
        return await self.request("account/read", {}, timeout=30.0) or {}

    async def read_rate_limits(self) -> None:
        """读一次订阅额度记进快照；密钥模式或老版本没有这个接口，读不到就算了，不挡开工。"""
        with contextlib.suppress(Exception):
            res = await self.request("account/rateLimits/read", {}, timeout=15.0) or {}
            quota.update_codex(self.worker_id, res.get("rateLimits"))

    def _thread_params(self) -> dict:
        pol = settings.yip()["approval"]
        return {
            "cwd": str(self.cwd),
            "sandbox": "workspace-write",
            "approvalPolicy": "untrusted" if pol in ("ask_writes", "ask_all") else "on-request",
            **({"model": self.model} if self.model else {}),
        }

    async def open_thread(self, resume_id: str = "") -> str:
        res = None
        if resume_id:
            with contextlib.suppress(Exception):
                res = await self.request("thread/resume", {"threadId": resume_id, **self._thread_params()}, timeout=60.0)
        if not res:
            res = await self.request("thread/start", self._thread_params(), timeout=60.0)
        tid = ((res or {}).get("thread") or {}).get("id")
        if not tid:
            raise RuntimeError("Codex 没有返回线程 id")
        self.thread_id = str(tid)
        return self.thread_id

    async def run_turn(self, text: str, handler: "TurnHandler") -> str:
        """发一轮话，等 turn/completed；返回 Codex 最后说的话。"""
        self.handler = handler
        self._turn_done = asyncio.get_running_loop().create_future()
        res = await self.request("turn/start", {
            "threadId": self.thread_id,
            "input": [{"type": "text", "text": text, "text_elements": []}],
            "approvalPolicy": self._thread_params()["approvalPolicy"],
            **({"model": self.model} if self.model else {}),  # 每轮带上：驻场中途换了模型从这一轮起生效
        }, timeout=60.0)
        self.turn_id = ((res or {}).get("turn") or {}).get("id")
        try:
            turn = await asyncio.wait_for(asyncio.shield(self._turn_done), timeout=TURN_TIMEOUT)
        except asyncio.CancelledError:
            await self.interrupt()
            raise
        status = (turn or {}).get("status")
        if status == "failed":
            err = (turn or {}).get("error") or {}
            raise RuntimeError(f"Codex 这一轮失败：{str(err.get('message') or '没说原因')[:200]}")
        return handler.final_text()

    async def interrupt(self) -> None:
        if self.thread_id and self.turn_id:
            with contextlib.suppress(Exception):
                await self.request("turn/interrupt", {"threadId": self.thread_id, "turnId": self.turn_id}, timeout=10.0)

    async def _notify(self, method: str, params: dict) -> None:
        h = self.handler
        if method == "account/rateLimits/updated":
            quota.update_codex(self.worker_id, params.get("rateLimits"))
            return
        if method == "thread/tokenUsage/updated":
            if h:
                h.on_usage(tokens_of(((params.get("tokenUsage") or {}).get("last")) or {}))
            return
        if method == "turn/completed":
            if self._turn_done and not self._turn_done.done():
                self._turn_done.set_result(params.get("turn") or {})
            return
        if method == "error" and not params.get("willRetry") and h:
            await h.step(f"出错：{str((params.get('error') or {}).get('message') or '')[:80]}", failed=True)
            return
        if not h:
            return
        if method in ("item/started", "item/completed"):
            await h.item(params.get("item") or {}, done=method == "item/completed")
            return
        if not h.live:
            return
        delta = str(params.get("delta") or "")
        if method == "item/agentMessage/delta":
            h.live.text(delta)
        elif method in ("item/reasoning/textDelta", "item/reasoning/summaryTextDelta"):
            h.live.thinking(delta)

    async def _request(self, method: str, params: dict) -> Any:
        h = self.handler
        if method == "item/commandExecution/requestApproval":
            cmd = str(params.get("command") or "")
            why = str(params.get("reason") or "")
            ok = await h.ask("codex:exec", f"运行 {cmd[:90]}" if cmd else (why[:90] or "运行命令"), "exec", why) if h else False
            return {"decision": "accept" if ok else "decline"}
        if method == "item/fileChange/requestApproval":
            why = str(params.get("reason") or "")
            where = str(params.get("grantRoot") or "")
            title = f"改动项目外的文件：{where}" if where else (why[:90] or "改文件")
            ok = await h.ask("codex:edit", title, "edit", why) if h else False
            return {"decision": "accept" if ok else "decline"}
        if method == "item/permissions/requestApproval":
            want = params.get("permissions") or {}
            parts = [k for k in ("network", "fileSystem") if want.get(k)]
            title = "放开" + "和".join({"network": "联网", "fileSystem": "文件夹权限"}[k] for k in parts) if parts else "放开权限"
            ok = await h.ask("codex:permissions", title, "exec", str(params.get("reason") or "")) if h else False
            granted = {k: want[k] for k in parts} if ok else {}
            return {"permissions": granted, "scope": "turn"}
        if method in ("execCommandApproval", "applyPatchApproval"):  # 老协议，按同样的规矩问
            cmd = " ".join(params.get("command") or []) if method == "execCommandApproval" else ""
            key = "codex:exec" if cmd else "codex:edit"
            ok = await h.ask(key, f"运行 {cmd[:90]}" if cmd else "改文件", "exec" if cmd else "edit",
                             str(params.get("reason") or "")) if h else False
            return {"decision": "approved" if ok else {"denied": {"rejection": "主人没有允许"}}}
        if method == "item/tool/requestUserInput":
            return {"answers": await h.answer(params.get("questions") or []) if h else {}}
        if method == "mcpServer/elicitation/request":
            return {"action": "decline", "content": None, "_meta": None}
        raise LookupError(method)


Ask = Callable[[str, str, str, str], Awaitable[bool]]


def tokens_of(b: dict) -> int:
    """记进用量的 token，计法和 worker_claude.tokens_of 一致：缓存读到的按十分之一。

    OpenAI 的 inputTokens 已经含缓存读到的那部分，先减掉再按十分之一加回来；推理用的 token 含在 outputTokens 里。"""
    inp = int(b.get("inputTokens") or 0)
    cached = min(int(b.get("cachedInputTokens") or 0), inp)
    return inp - cached + int(b.get("outputTokens") or 0) + cached // 10


class TurnHandler:
    """一轮里的进度和审批：把 Codex 的条目翻成 Yip 的步骤，把审批请求接到「等你确认」。"""

    def __init__(self, *, step, thought, ask: Ask, on_usage: Callable[[int], None], ask_user: AskUser | None,
                 live: Live | None):
        self.step = step
        self.thought = thought
        self.ask = ask
        self.on_usage = on_usage  # 每次模型回完报一次这次用了多少 token
        self.ask_user = ask_user  # 主人在场（驻场）时才有：它的提问进「等你确认」
        self.live = live
        self.messages: list[tuple[str, str]] = []  # (phase, text)

    async def answer(self, questions: list) -> dict:
        """item/tool/requestUserInput：逐个问主人；「你定吧」或主人不在时回一句让它自己定"""
        out: dict[str, dict] = {}
        for q in questions:
            qid, text = str(q.get("id") or ""), str(q.get("question") or "").strip()
            if not qid:
                continue
            opts = [o for o in (q.get("options") or []) if isinstance(o, dict) and str(o.get("label") or "").strip()]
            got = None
            if self.ask_user and text:
                if self.live:
                    self.live.clear()
                got = await self.ask_user(text, [str(o["label"]).strip() for o in opts],
                                          [str(o.get("description") or "").strip() for o in opts], False)
            out[qid] = {"answers": [got] if got else [YOU_DECIDE if self.ask_user else NOBODY]}
        return out

    async def item(self, it: dict, *, done: bool) -> None:
        kind = it.get("type")
        if self.live:
            if kind == "commandExecution" and not done:
                self.live.running("正在跑 " + str(it.get("command") or "")[:120])
            else:
                self.live.clear()
        if kind == "commandExecution":
            cmd = str(it.get("command") or "")[:80]
            if not done:
                await self.step(f"运行 {cmd}")
            elif it.get("status") == "declined":
                await self.step(f"没运行（没放行）：{cmd}", failed=True)
            elif it.get("exitCode") not in (0, None) or it.get("status") == "failed":
                await self.step(f"命令失败（{it.get('exitCode')}）：{cmd}", output=str(it.get("aggregatedOutput") or "")[-600:],
                                failed=True)
        elif kind == "fileChange" and done:
            changes = it.get("changes") or []
            names = "、".join(Path(str(c.get("path") or "")).name for c in changes[:4])
            failed = it.get("status") == "failed"
            await self.step(f"{'改文件失败' if failed else '改了'} {names}" + (f" 等 {len(changes)} 个" if len(changes) > 4 else ""),
                            failed=failed)
        elif kind == "mcpToolCall" and not done:
            await self.step(f"调用 {it.get('server')} 的 {it.get('tool')}")
        elif kind == "webSearch" and not done:
            await self.step(f"搜索 {str(it.get('query') or '')[:60]}")
        elif kind == "reasoning" and done:
            summ = " ".join(str(x) for x in (it.get("summary") or []))
            if summ.strip():
                await self.thought(summ.strip()[:300])
        elif kind == "agentMessage" and done:
            text = str(it.get("text") or "").strip()
            if text:
                self.messages.append((str(it.get("phase") or ""), text))

    def final_text(self) -> str:
        finals = [t for ph, t in self.messages if ph != "commentary"]
        return (finals or [t for _, t in self.messages] or [""])[-1]


def codex_home(spec_id: str) -> Path:
    p = db.DATA_DIR / "codex-home"
    p.mkdir(parents=True, exist_ok=True)
    with contextlib.suppress(OSError):
        p.chmod(0o700)
    return p


def env_for(spec_id: str) -> tuple[dict[str, str], str]:
    """返回环境变量和要登录的密钥。密钥模式换到 Yip 自己的 CODEX_HOME，主人的 ~/.codex 登录不动。"""
    env = external.runtime_env(spec_id)
    cfg = external.get_entry(spec_id)
    key = env.pop("OPENAI_API_KEY", "") if cfg["auth_mode"] == "api_key" else ""
    if key:
        env["CODEX_HOME"] = str(codex_home(spec_id))
    return env, key


async def check(spec_id: str, cmd: list[str], cwd: Path) -> tuple[bool, str]:
    """握手 + 读账号，不开回合，不花额度。"""
    env, key = env_for(spec_id)
    c = CodexClient(cmd, cwd, env, worker_id=spec_id)
    try:
        await c.start()
        await asyncio.wait_for(c.handshake(key), timeout=30.0)
        acc = await asyncio.wait_for(c.account(), timeout=20.0)
        await c.read_rate_limits()
        a = acc.get("account") or {}
        if acc.get("requiresOpenaiAuth") and not a:
            return False, "Codex 还没登录：在终端跑 codex login，或改成密钥模式"
        who = {"apiKey": "密钥", "chatgpt": "ChatGPT 登录"}.get(str(a.get("type") or ""), "本机配置")
        return True, f"连通正常（app-server，{who}）"
    except asyncio.TimeoutError:
        return False, "连接超时：codex app-server 没在 30 秒内响应"
    except Exception as e:  # noqa: BLE001
        return False, f"握手失败：{str(e)[:200]}"
    finally:
        await c.close()


_REFRESHING: set[str] = set()


async def refresh_quota(spec_id: str, cmd: list[str], cwd: Path) -> None:
    """后台握手读一次订阅额度：不开线程、不发话，不花额度。同一个队员同时只读一次。"""
    if spec_id in _REFRESHING:
        return
    _REFRESHING.add(spec_id)
    env, key = env_for(spec_id)
    c = CodexClient(cmd, cwd, env, worker_id=spec_id)
    try:
        await c.start()
        await asyncio.wait_for(c.handshake(key), timeout=30.0)
        await c.read_rate_limits()
    except Exception:  # noqa: BLE001 — 读不到就沿用上次的，队员页照常显示
        pass
    finally:
        _REFRESHING.discard(spec_id)
        await c.close()
