"""外部队员的通用 ACP（Agent Client Protocol）执行引擎。

通过标准 JSON-RPC 2.0 over stdio 驱动本机官方外部 Agent（agy / hermes / codex 等）：
- 启动前按外部队员维度加并发闸门（默认 1），防止并发刷量触发风控；
- 将子进程 cwd 锁定在当前任务的项目文件夹内；
- 实时转发思考、工具调用到 Yip 动态；
- 拦截 session/request_permission，接入 Yip 的「等你确认」抽屉；
- 任务取消/推翻时发送 session/cancel 并优雅终止子进程；
- 执行前后对比工作文件夹快照，自动把外部 Agent 写出的文件登记为产物。
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
import uuid
from pathlib import Path
from typing import Any, Awaitable, Callable

from . import artifacts, codex_log, context_file, db, events, external, llm, quota, settings, team, verify
from . import live as live_mod
from .tools import Ctx
from .tools import shell as t_shell
from .workers import registry

_SEMS: dict[str, asyncio.Semaphore] = {}
_APPROVAL_WAITERS: dict[int, asyncio.Future[str]] = {}
_POOL: dict[str, "ACPClient"] = {}  # 驻场模式：子任务 id → 一直开着的 ACP 会话，下一轮接着发
_POOL_AT: dict[str, float] = {}     # 常驻会话最后活跃时间（monotonic），用于空闲回收
_THOUGHT_TASKS: set[asyncio.Task] = set()


async def close_session(task_id: str) -> None:
    """驻场对话结束：关掉外部队员的会话进程。"""
    _POOL_AT.pop(task_id, None)
    c = _POOL.pop(task_id, None)
    if c:
        with contextlib.suppress(Exception):
            await c.close()


async def reap_idle(max_idle_sec: float = 1800.0) -> int:
    """回收长时间闲置的常驻 ACP 会话进程（释放内存；下一轮按 ext_session 自动无感续接）。"""
    now = time.monotonic()
    reaped = 0
    for tid in list(_POOL):
        last = _POOL_AT.get(tid, now)
        if now - last >= max_idle_sec:
            await close_session(tid)
            reaped += 1
    return reaped


async def shutdown() -> None:
    """服务退出时统一关闭所有常驻外部队员子进程，避免孤儿进程残留。"""
    for tid in list(_POOL):
        await close_session(tid)
    for t in list(_THOUGHT_TASKS):
        t.cancel()
    _THOUGHT_TASKS.clear()


# 界面上会把队员的思考和过程说明原样显示出来：要求它们也用中文
# 问主人一个问题：（问题，选项，选项说明，能不能多选）→ 主人的回答；None 是「你定吧」
AskUser = Callable[[str, list[str], list[str], bool], Awaitable[str | None]]
YOU_DECIDE = "主人说你定吧：按你的判断做，定下的写进最后的回复"
NOBODY = "主人不在这个对话里；按你的判断做，要主人定的写进最后的回复"

LANG_RULE = "思考过程、每一步的说明和最后的回复都用简体中文写；代码、命令、路径、报错原文保持原样。"
_HAN = re.compile(r"[\u4e00-\u9fff]")
_WORDS = re.compile(r"[A-Za-z]{3,}")


async def to_zh(text: str) -> str:
    """队员的思考块管不住语言（提示里要求了也常用英文写）：英文的交给日常模型翻成中文再显示，翻不了用原文。"""
    if _HAN.search(text) or len(_WORDS.findall(text)) < 3 or not llm.configured():
        return text
    try:
        out = await llm.chat([
            {"role": "system", "content": "把用户给的这段编程助手的思考翻译成简体中文，口吻自然，只输出译文；"
                                          "代码、命令、路径、文件名、报错原文保持原样。"},
            {"role": "user", "content": text},
        ], fast=True, json_mode=False, timeout=8)
    except Exception:  # noqa: BLE001
        return text
    out = out.strip()
    return out[:300] if _HAN.search(out) else text


async def emit_thought(tid: str, text: str) -> None:
    text = events.thought_text(text)
    if text:
        events.event(tid, "thought", await to_zh(text))


def schedule_thought(tid: str, text: str) -> None:
    """在后台异步翻译并推送思考块，不阻塞外部 Agent stdout 事件读取循环。"""
    clean = text.strip()[:300]
    if not clean:
        return
    try:
        task = asyncio.create_task(emit_thought(tid, clean))
    except RuntimeError:
        return
    _THOUGHT_TASKS.add(task)
    task.add_done_callback(_THOUGHT_TASKS.discard)


_OVERFLOW_RE = re.compile(
    r"context[_\s-]*length|maximum\s+context|prompt\s+is\s+too\s+long|too\s+many\s+tokens|"
    r"token\s+limit|input\s+is\s+too\s+long|exceed(?:s|ed)?\s+(?:the\s+)?(?:max(?:imum)?\s+)?(?:context|token)",
    re.I,
)


def _is_context_overflow(exc: BaseException) -> bool:
    return bool(_OVERFLOW_RE.search(str(exc or "")))


def _resident_prompt(card, s: dict, project_dir: Path, *, fresh: bool) -> str:
    """驻场模式发给外部队员的话：就是主人的原话。头一轮带一句工作目录的规矩；
    刚执行过 /compact 时带压缩交接摘要；接不上上一轮会话时补上前几轮的来龙去脉。"""
    inbox = [x for x in (s.get("inbox") or []) if str(x).strip()]
    words = "\n\n".join(inbox) if inbox else s["goal"]
    if not fresh:
        return words
    head = (f"你是 Yip 里的「{card.name}」，在 `{project_dir}` 里干活，只改这个目录里的文件；"
            "代码仓里不要新建汇报用的 Markdown，编译产物、日志放 `.yip/tmp/`。" + LANG_RULE)
    me = db.task(s["task_id"]) or {}
    handoff = str(me.get("handoff_note") or "").strip()
    if handoff:
        head += "\n\n## 上下文压缩交接摘要（接着做，不要推倒重来）\n" + handoff
        return head + "\n\n" + words
    from . import resident
    main = _main_of(s["task_id"])
    past = [t for t in resident.turns(main["id"]) if t.get("reply")][-6:] if main.get("kind") == "resident" else []
    if past:
        head += "\n\n## 前几轮\n" + "\n".join(f"- 主人：{t['ask'][:300]}\n  你回：{t['reply'][:400]}" for t in past)
    return head + "\n\n" + words


def _sem(worker_id: str) -> asyncio.Semaphore:
    spec = external.BY_ID.get(worker_id)
    limit = spec.max_concurrency if spec else 1
    if worker_id not in _SEMS:
        _SEMS[worker_id] = asyncio.Semaphore(max(1, limit))
    return _SEMS[worker_id]


def notify_approval(aid: int, decision: str) -> None:
    """审批抽屉做出决定后，立刻唤醒正在等放行的 ACP 子进程。"""
    fut = _APPROVAL_WAITERS.get(aid)
    if fut and not fut.done():
        fut.set_result(decision)


def _alive(s: dict) -> bool:
    t = db.task(s["task_id"])
    return bool(t and t["run_id"] == s["run_id"])


def _main_of(task_id: str) -> dict:
    t = db.task(task_id) or {}
    return db.task(t["parent_id"]) if t.get("parent_id") else t


def _project_dir(s: dict) -> Path:
    main = _main_of(s["task_id"])
    if main.get("project_path"):
        p = Path(main["project_path"]).expanduser().resolve()
        p.mkdir(parents=True, exist_ok=True)
        return p
    ws = settings.workspace().resolve()
    folder = (main.get("title") or "任务").replace("/", "-").strip() or "任务"
    p = (ws / folder).resolve()
    if ws not in p.parents and p != ws:
        p = ws
    p.mkdir(parents=True, exist_ok=True)
    return p


def _build_prompt(card, s: dict, project_dir: Path) -> str:
    main = _main_of(s["task_id"])
    ctx_rel = context_file.FILENAME
    ctx_body = ""
    is_code_proj = False
    if main.get("id"):
        context_file.pull_user_edits(main["id"])
        ctx_p = context_file.sync_write(main["id"])
        if ctx_p and ctx_p.exists():
            try:
                ctx_rel = str(ctx_p.relative_to(project_dir))
            except ValueError:
                ctx_rel = ctx_p.name
            try:
                ctx_body = ctx_p.read_text("utf-8", errors="replace").strip()[:2400]
            except OSError:
                ctx_body = ""
    if main.get("project_path"):
        from . import project
        is_code_proj = project.project_kind(str(project_dir)) == "code"
    me = db.task(s["task_id"]) or {}
    cons = list(me.get("constraints") or s.get("constraints") or [])
    extra_code_rule = (
        "\n- 当前是软件代码仓：除非主人明确要求写文档，否则不要新建额外的 Markdown 汇报文件污染仓库，直接在最终回复中列清结论与改动。"
        if is_code_proj else ""
    )
    parts = [
        f"你正在作为 Yip 团队的外部队员「{card.name}」执行子任务。{LANG_RULE}",
        f"## 这次的活（今天是 {verify.today()}）\n{s['goal']}",
        f"## 整件事背景\n{main.get('goal') or s['goal']}",
        f"## 工作目录约束\n- 只能在当前项目目录 `{project_dir}` 内读写文件，不要修改目录外的文件。\n"
        f"- 项目长期上下文与演进沉淀保存在 `{ctx_rel}`（非根目录 YIP_CONTEXT.md）。{extra_code_rule}",
    ]
    if ctx_body:
        parts.append(f"## 项目上下文（`{ctx_rel}` 摘要）\n{ctx_body}")
    if me.get("accept"):
        parts.append("## 验收标准\n" + "\n".join(f"- {a}" for a in me["accept"]))
    if cons:
        parts.append("## 必须遵守的约束（以最新为准）\n" + "\n".join(f"- {c}" for c in cons))
    if me.get("handoff_note"):
        parts.append("## 前任交接单（直接接着做，不要推倒重来）\n" + str(me["handoff_note"]))
    # 前序接力信息
    relays = []
    for pid in me.get("prereqs") or []:
        pt = db.task(pid)
        if pt:
            pc = registry.get(pt["worker_id"])
            relays.append(f"- {pt['title']}（{pc.name if pc else pt['worker_id']}）：{(pt.get('result') or '无说明').strip()[:800]}")
    if relays:
        parts.append("## 前面队友已交付\n" + "\n".join(relays))
    # 返工或复查意见
    inbox = s.get("inbox") or []
    if inbox:
        parts.append("## 最新修改意见\n" + "\n\n".join(inbox))
    parts.append("## 交付要求\n完成后用 3 到 6 行简洁中文说明：做了什么、生成或修改了哪些文件、怎么验证、还有什么未完成。")
    return "\n\n".join(parts)


PIPE_LIMIT = 64 * 1024 * 1024  # 单行上限：外部队员读大文件时一行 JSON 能到几百 KB，asyncio 默认只有 64 KB


class ACPClient:
    """轻量级异步 ACP（JSON-RPC 2.0 over stdio）客户端。"""

    def alive(self) -> bool:
        return bool(self.proc and self.proc.returncode is None and self.session_id)

    JSONRPC_FIELD = True  # Codex app-server 的消息不带 "jsonrpc" 字段，子类关掉

    def __init__(self, cmd: list[str], cwd: Path, env: dict[str, str], *, on_update=None, on_permission=None,
                 on_notify=None, on_request=None):
        self.cmd = cmd
        self.cwd = cwd
        self.env = env
        self.on_update = on_update
        self.on_permission = on_permission
        self.on_notify = on_notify      # (method, params)：除 session/update 以外的通知
        self.on_request = on_request    # (method, params) -> result：对方发来的请求（审批等）
        self.proc: asyncio.subprocess.Process | None = None
        self._reader_task: asyncio.Task | None = None
        self._stderr_task: asyncio.Task | None = None
        self._stderr_lines: list[str] = []
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._write_lock = asyncio.Lock()
        self.session_id: str | None = None

    async def start(self) -> None:
        self.proc = await asyncio.create_subprocess_exec(
            *self.cmd,
            cwd=str(self.cwd),
            env=self.env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=PIPE_LIMIT,
        )
        self._reader_task = asyncio.create_task(self._read_stdout())
        self._stderr_task = asyncio.create_task(self._read_stderr())

    async def _send_raw(self, payload: dict) -> None:
        if not self.proc or not self.proc.stdin:
            raise RuntimeError("ACP 进程未启动")
        if not self.JSONRPC_FIELD:
            payload = {k: v for k, v in payload.items() if k != "jsonrpc"}
        line = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        async with self._write_lock:
            self.proc.stdin.write(line)
            await self.proc.stdin.drain()

    async def request(self, method: str, params: dict, timeout: float = 120.0) -> Any:
        rid = self._next_id
        self._next_id += 1
        fut: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        try:
            await self._send_raw({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
            return await asyncio.wait_for(fut, timeout=timeout)
        finally:
            self._pending.pop(rid, None)

    async def notify(self, method: str, params: dict) -> None:
        with contextlib.suppress(Exception):
            await self._send_raw({"jsonrpc": "2.0", "method": method, "params": params})

    async def _reply(self, msg_id: Any, *, result: Any = None, error: dict | None = None) -> None:
        payload: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id}
        if error is not None:
            payload["error"] = error
        else:
            payload["result"] = result
        await self._send_raw(payload)

    async def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        try:
            while True:
                line = await self.proc.stderr.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if text:
                    self._stderr_lines.append(text)
                    if len(self._stderr_lines) > 30:
                        self._stderr_lines = self._stderr_lines[-30:]
        except asyncio.CancelledError:
            return

    async def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            while True:
                line = await self.proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not text or not text.startswith("{"):
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if "id" in msg and "method" not in msg:
                    fut = self._pending.get(msg["id"])
                    if fut and not fut.done():
                        if "error" in msg and msg["error"] is not None:
                            err = msg["error"]
                            detail = err.get("message") if isinstance(err, dict) else str(err)
                            fut.set_exception(RuntimeError(f"ACP 错误：{detail}"))
                        else:
                            fut.set_result(msg.get("result"))
                elif "method" in msg and "id" not in msg:
                    if msg["method"] == "session/update" and self.on_update:
                        with contextlib.suppress(Exception):
                            await self.on_update(msg.get("params") or {})
                    elif self.on_notify:
                        with contextlib.suppress(Exception):
                            await self.on_notify(msg["method"], msg.get("params") or {})
                elif "method" in msg and "id" in msg:
                    asyncio.create_task(self._handle_server_request(msg["id"], msg["method"], msg.get("params") or {}))
        except asyncio.CancelledError:
            return
        except Exception as e:  # noqa: BLE001  读管道出错不是对方退出，说清楚，并收掉进程
            why = f"读外部队员的输出出错：{type(e).__name__} {str(e)[:120]}"
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError(why))
            if self.proc and self.proc.returncode is None:
                with contextlib.suppress(ProcessLookupError):
                    self.proc.terminate()
        finally:
            err_tail = " | ".join(self._stderr_lines[-3:])
            code = self.proc.returncode if self.proc else None
            why = f"外部队员进程提前退出{f'（退出码 {code}）' if code is not None else ''}{('：' + err_tail) if err_tail else ''}"
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(RuntimeError(why))

    async def _handle_server_request(self, msg_id: Any, method: str, params: dict) -> None:
        if self.on_request:
            try:
                res = await self.on_request(method, params)
            except LookupError:
                res = None
                with contextlib.suppress(Exception):
                    await self._reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})
                return
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                with contextlib.suppress(Exception):
                    await self._reply(msg_id, error={"code": -32000, "message": str(e)[:200]})
                return
            with contextlib.suppress(Exception):
                await self._reply(msg_id, result=res)
            return
        if method == "session/request_permission" and self.on_permission:
            try:
                res = await self.on_permission(params)
                await self._reply(msg_id, result=res)
            except asyncio.CancelledError:
                with contextlib.suppress(Exception):
                    await self._reply(msg_id, result={"outcome": {"outcome": "cancelled"}})
            except Exception as e:  # noqa: BLE001
                with contextlib.suppress(Exception):
                    await self._reply(msg_id, error={"code": -32000, "message": str(e)})
            return
        with contextlib.suppress(Exception):
            await self._reply(msg_id, error={"code": -32601, "message": f"Method not found: {method}"})

    async def initialize(self) -> dict:
        return await self.request("initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": False, "writeTextFile": False}, "terminal": False},
            "clientInfo": {"name": "Yip", "version": "1.0.0"},
        }, timeout=45.0)

    async def new_session(self) -> str:
        res = await self.request("session/new", {"cwd": str(self.cwd), "mcpServers": []}, timeout=45.0)
        sid = (res or {}).get("sessionId")
        if not sid:
            raise RuntimeError("外部队员未返回 sessionId")
        self.session_id = str(sid)
        self.session_info = res or {}
        return self.session_id

    def models(self) -> list[dict]:
        """这个会话报上来的可选模型：ACP 的 models.availableModels，或 configOptions 里 category=model 的那个下拉"""
        info = getattr(self, "session_info", {}) or {}
        out = [{"id": str(m.get("modelId") or ""), "name": str(m.get("name") or m.get("modelId") or "")}
               for m in ((info.get("models") or {}).get("availableModels") or []) if m.get("modelId")]
        if out:
            return out
        for opt in info.get("configOptions") or []:
            if opt.get("category") == "model":
                return [{"id": str(o.get("value") or ""), "name": str(o.get("name") or o.get("value") or "")}
                        for o in _flat_options(opt.get("options") or []) if o.get("value")]
        return []

    async def use_model(self, model: str) -> bool:
        """切到这个模型；它没报能切或不认这个名字返回 False"""
        info = getattr(self, "session_info", {}) or {}
        if not model or not self.session_id:
            return False
        if (info.get("models") or {}).get("availableModels"):
            await self.request("session/set_model", {"sessionId": self.session_id, "modelId": model}, timeout=30.0)
            return True
        for opt in info.get("configOptions") or []:
            if opt.get("category") == "model":
                await self.request("session/set_config_option", {"sessionId": self.session_id,
                                                                 "configId": opt.get("id"), "value": model}, timeout=30.0)
                return True
        return False

    async def prompt(self, text: str, timeout: float = 900.0) -> dict:
        if not self.session_id:
            raise RuntimeError("尚未建立 ACP 会话")
        return await self.request("session/prompt", {
            "sessionId": self.session_id,
            "prompt": [{"type": "text", "text": text}],
        }, timeout=timeout)

    async def cancel(self) -> None:
        if self.session_id:
            await self.notify("session/cancel", {"sessionId": self.session_id})

    async def close(self) -> None:
        if self.proc and self.proc.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                self.proc.terminate()
            try:
                await asyncio.wait_for(self.proc.wait(), timeout=3.0)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.proc.kill()
        for t in (self._reader_task, self._stderr_task):
            if t and not t.done():
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t


def _flat_options(opts: list) -> list[dict]:
    """configOptions 的选项可能分组：{group, options: [...]}，摊平"""
    out = []
    for o in opts:
        if isinstance(o, dict) and isinstance(o.get("options"), list):
            out += _flat_options(o["options"])
        elif isinstance(o, dict):
            out.append(o)
    return out


SID_RE = re.compile(r"(?i)^session id:\s*([0-9a-f][0-9a-f-]{7,})")


def _resume_cmd(cmd: list[str], me: dict, resident: bool) -> list[str]:
    """驻场模式下让命令行队员接着上一轮：Codex 用 exec resume，Claude Code 头一轮定 --session-id、之后 --resume。"""
    if not resident or not cmd:
        return cmd
    sid = str(me.get("ext_session") or "")
    name = Path(cmd[0]).name
    if name == "codex" and len(cmd) > 1 and cmd[1] == "exec" and sid:
        return cmd[:2] + ["resume", sid] + cmd[2:]
    if name == "claude" and "-p" in cmd:
        if not sid:
            sid = str(uuid.uuid4())
            db.update("tasks", me["id"], ext_session=sid)
            return cmd[:1] + ["--session-id", sid] + cmd[1:]
        return cmd[:1] + ["--resume", sid] + cmd[1:]
    return cmd


def acp_tokens(u: dict) -> int:
    """ACP 的 session/prompt 回包里的 usage（新版协议才有）：缓存读到的按十分之一，和别的方式一致。"""
    total = int(u.get("totalTokens") or 0) or int(u.get("inputTokens") or 0) + int(u.get("outputTokens") or 0)
    cached = min(int(u.get("cachedReadTokens") or 0), total)
    return total - cached + cached // 10


def _pick_option(options: list[dict], kinds: tuple[str, ...]) -> str | None:
    for kind in kinds:
        for opt in options:
            if opt.get("kind") == kind and opt.get("optionId"):
                return str(opt["optionId"])
    return None


def grants_of(main: dict) -> list[str]:
    return list((db.task(main["id"]) or {}).get("grants") or [])


async def ask_owner(s: dict, main: dict, spec, *, tool_key: str, title: str, kind: str, risk: str = "exec",
                    detail: str = "") -> str:
    """外部队员要做一件需要放行的事：放进「等你确认」，等主人点。返回 allow / allow_task / deny。

    「本次都允许」只记在 Yip 这边（tasks.grants），不替主人在外部 Agent 那边点「总是允许」：
    那样会写进它自己的配置，Yip 关了也一直生效。
    """
    tid, run_id, wid = s["task_id"], s["run_id"], s["worker_id"]
    args = {"title": title, "kind": kind}
    if detail:
        args["detail"] = detail[:600]
    aid = db.insert(
        "approvals",
        task_id=tid,
        main_id=main["id"],
        run_id=run_id,
        worker_id=wid,
        tool=tool_key,
        args=args,
        summary=f"{spec.name}：{title}",
        risk=risk,
        status="pending",
        created_at=db.now(),
    )
    row = db.q1("SELECT * FROM approvals WHERE id=?", (aid,))
    events.event(tid, "approval", f"等你允许：{row['summary']}", approval_id=aid)
    events.publish("approval", row)
    db.update("tasks", tid, note=f"等你允许：{title}")
    events.task_changed(tid)
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    _APPROVAL_WAITERS[aid] = fut
    try:
        return await fut
    finally:
        _APPROVAL_WAITERS.pop(aid, None)


async def ask_question(s: dict, main: dict, spec, *, question: str, options: list[str], descs: list[str],
                       multi: bool) -> str | None:
    """外部队员问主人一个问题：放进「等你确认」（ask_user，按 1 到 3 选，也能自己写一句），等主人答。
    主人点「你定吧」返回 None。做完为止开着时不等主人：按队员推荐的先定，攒进「替你定的事」。"""
    tid = s["task_id"]
    from . import autorun
    picked = autorun.decide(main.get("project_path") or "", main["id"], question, options)
    if picked is not None:
        events.event(tid, "step", f"主人不在，按推荐的定了：{question[:60]} → {picked[:40]}", tool=spec.id, label=spec.name)
        return f"{picked}（主人不在，按你推荐的先定；在回复里写明）"
    args = {"question": question[:300], "options": options[:5], "descs": [d[:80] for d in descs[:5]], "multi": multi}
    aid = db.insert("approvals", task_id=tid, main_id=main["id"], run_id=s["run_id"], worker_id=s["worker_id"],
                    tool="ask_user", args=args, summary=f"{spec.name}问：{question[:80]}", risk="read",
                    status="pending", created_at=db.now())
    events.event(tid, "approval", f"等你回答：{question[:80]}", approval_id=aid)
    events.publish("approval", db.q1("SELECT * FROM approvals WHERE id=?", (aid,)))
    db.update("tasks", tid, note=f"等你回答：{question[:60]}")
    events.task_changed(tid)
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    _APPROVAL_WAITERS[aid] = fut
    try:
        decision = await fut
    finally:
        _APPROVAL_WAITERS.pop(aid, None)
    row = db.q1("SELECT answer FROM approvals WHERE id=?", (aid,)) or {}
    db.update("tasks", tid, note=f"{spec.name} 正在做")
    events.task_changed(tid)
    return None if decision == "deny" else (str(row.get("answer") or "").strip() or None)


async def acp_node(s: dict) -> dict:
    """驻场模式若命中外部队员上下文超长报错，自动压缩并新开干净会话重试一次。"""
    try:
        return await _acp_node_once(s)
    except Exception as exc:
        tid = s["task_id"]
        me = db.task(tid) or {}
        main = _main_of(tid)
        pp = (main.get("project_path") or "").strip()
        if bool(me.get("resident")) and pp and _is_context_overflow(exc):
            from . import resident as res_mod
            wid = s["worker_id"]
            card = registry.get(wid)
            events.event(tid, "step", "上下文已满，自动压缩并新开会话接着做",
                         tool=wid, label=card.name if card else wid)
            await res_mod.compact(pp, wid=wid, auto=True)
            return await _acp_node_once(s)
        raise
    finally:
        live_mod.done(s["task_id"])


async def _acp_node_once(s: dict) -> dict:
    """LangGraph 队员节点：调用外部 ACP 队员完成当前任务。"""
    wid = s["worker_id"]
    card = registry.get(wid)
    spec = external.BY_ID.get(wid)
    if not card or not spec:
        raise RuntimeError(f"找不到外部队员：{wid}")
    cfg = external.get_entry(wid)
    pr = external.probe(wid, cfg["command"])
    proto = external.protocol_of(wid, pr["cmd"])
    if not pr["installed"] or (not pr["cmd"] and proto != "sdk"):
        raise RuntimeError(f"{spec.name} 未就绪：{pr['reason']}")
    blk = quota.blocked(wid)
    if blk:  # 派活时已经绕开了，这里挡的是驻场和主人点名的
        raise RuntimeError(quota.block_text(spec.name, blk, db.now()) + "；先换个队员，或者到点再叫它")

    tid = s["task_id"]
    main = _main_of(tid)
    project_dir = _project_dir(s)
    snap_root = project_dir if main.get("project_path") else settings.workspace().resolve()
    ctx = Ctx(task_id=tid, main_id=main.get("id", tid), worker_id=wid, workspace=snap_root,
              constraints=list(s.get("constraints") or []))

    chunks: list[str] = []
    thought_buf: list[str] = []
    step_count = 0
    live = live_mod.Live(tid, gap=0.25)

    async def on_update(params: dict) -> None:
        nonlocal step_count
        if not _alive(s):
            return
        upd = params.get("update") or params
        kind = upd.get("sessionUpdate") or ""
        if kind == "agent_message_chunk":
            content = upd.get("content") or {}
            txt = content.get("text") if isinstance(content, dict) else ""
            if txt:
                chunks.append(txt)
                live.text(txt)
        elif kind == "agent_thought_chunk":
            content = upd.get("content") or {}
            txt = content.get("text") if isinstance(content, dict) else ""
            if txt:
                live.thinking(txt)
                thought_buf.append(txt)
                joined = "".join(thought_buf)
                if len(joined) >= 120 or "\n" in txt:
                    thought_buf.clear()
                    schedule_thought(tid, joined)
        elif kind in ("tool_call", "tool_call_update"):
            title = str(upd.get("title") or upd.get("name") or "执行操作").strip()[:80]
            status = str(upd.get("status") or "")
            if status in ("completed", "failed"):
                live.clear()
            else:
                live.running(f"正在{title}" if not title.startswith("正在") else title)
            step_count += 1
            prog = round(min(0.1 + step_count * 0.06, 0.92), 3)
            db.update("tasks", tid, note=title, progress=prog)
            events.task_changed(tid)
            if kind == "tool_call" or status in ("completed", "failed"):
                out_text = ""
                for item in upd.get("content") or []:
                    if isinstance(item, dict):
                        c = item.get("content")
                        if isinstance(c, dict) and c.get("text"):
                            out_text += str(c["text"])[:400]
                ev_type = "tool_error" if status == "failed" else "step"
                events.event(tid, ev_type, title, tool=spec.id, label=spec.name, output=out_text[:600],
                             acp_kind=str(upd.get("kind") or ""))

    async def on_permission(params: dict) -> dict:
        options = params.get("options") or []
        tc = params.get("toolCall") or {}
        title = str(tc.get("title") or tc.get("kind") or f"{spec.name} 请求执行操作").strip()[:120]
        tool_key = f"acp:{spec.id}:{tc.get('kind') or 'exec'}"
        # 只选「允许这一次」：「总是允许」会写进外部 Agent 自己的配置，Yip 管不到
        allow_once = _pick_option(options, ("allow_once",))
        reject_once = _pick_option(options, ("reject_once", "reject_always"))
        asked = not (settings.yip()["approval"] == "allow_all" or tool_key in grants_of(main))
        decision = await ask_owner(s, main, spec, tool_key=tool_key, title=title,
                                   kind=str(tc.get("kind") or "exec")) if asked else "allow"
        if decision in ("allow", "allow_task"):
            # 对方只给「总是允许」时，只有主人亲手点过才选它，Yip 自己不替主人点
            opt = allow_once or (_pick_option(options, ("allow_always",)) if asked else None)
            if opt:
                return {"outcome": {"outcome": "selected", "optionId": opt}}
        if reject_once:
            return {"outcome": {"outcome": "selected", "optionId": reject_once}}
        return {"outcome": {"outcome": "cancelled"}}

    async def step(title: str, output: str = "", failed: bool = False, *, emit: bool = True, **extra) -> None:
        """emit=False 只更新进度那一行（命令还在跑，等结果出来再记一步）；extra 原样进事件（tool、acp_kind）"""
        nonlocal step_count
        if not _alive(s):
            return
        if emit:
            step_count += 1
        db.update("tasks", tid, note=title[:84], progress=round(min(0.1 + step_count * 0.05, 0.92), 3))
        events.task_changed(tid)
        if emit:
            extra.setdefault("tool", spec.id)
            events.event(tid, "tool_error" if failed else "step", title[:120], label=spec.name, output=output[:600], **extra)

    async def thought(text: str) -> None:
        if _alive(s) and text.strip():
            schedule_thought(tid, text)

    async def ask(tool_key: str, title: str, kind: str, detail: str = "") -> bool:
        if settings.yip()["approval"] == "allow_all" or tool_key in grants_of(main):
            return True
        decision = await ask_owner(s, main, spec, tool_key=tool_key, title=title, kind=kind, detail=detail)
        return decision in ("allow", "allow_task")

    async def ask_user_now(question: str, options: list[str], descs: list[str], multi: bool) -> str | None:
        return await ask_question(s, main, spec, question=question, options=options, descs=descs, multi=multi)

    def add_usage(n: int) -> None:
        if n > 0:
            db.update("tasks", tid, tokens_used=int((db.task(tid) or {}).get("tokens_used") or 0) + n)

    if wid == "ext-agy":
        found = external.agy_custom_agents(project_dir)
        if found:
            events.event(tid, "step", f"项目里有 Antigravity 自定义 agent（{'、'.join(found[:3])}），按 4 倍扣配额；Yip 只用默认 agent",
                         tool=spec.id, label=spec.name)

    before = t_shell._snapshot(snap_root)
    me = db.task(tid) or {}
    resident = bool(me.get("resident"))
    # 这一轮用哪个模型：驻场时输入框里临时选的 > 队员页配的默认 > 它自己的默认（空串）
    want_model = cfg["model"]
    if resident and (main.get("project_path") or "").strip():
        from . import resident as res_mod
        want_model = res_mod.model_choice(str(Path(main["project_path"]).expanduser().resolve())) or want_model
    pooled = _POOL.get(tid) if resident else None
    if pooled and not pooled.alive():
        _POOL.pop(tid, None)
        pooled = None
    if resident:
        can_resume = bool(pooled) or (proto in ("cli", "app-server", "sdk") and bool(me.get("ext_session")))
        prompt_text = _resident_prompt(card, s, project_dir, fresh=not can_resume)
    else:
        prompt_text = _build_prompt(card, s, project_dir)
    sid_found: list[str] = []
    if proto == "app-server":
        from . import worker_codex
        handler = worker_codex.TurnHandler(step=step, thought=thought, ask=ask, on_usage=add_usage,
                                           ask_user=ask_user_now if resident else None, live=live)
        client = pooled if isinstance(pooled, worker_codex.CodexClient) else None
        async with _sem(wid):
            try:
                if not client:
                    db.update("tasks", tid, note=f"连接 {spec.name}…", progress=0.05)
                    events.task_changed(tid)
                    events.event(tid, "step", f"启动外部队员：{spec.name}", tool=spec.id, label=spec.name)
                    env, key = worker_codex.env_for(wid)
                    client = worker_codex.CodexClient(pr["cmd"], project_dir, env, model=want_model, worker_id=wid)
                    await client.start()
                    await client.handshake(key)
                    await client.read_rate_limits()
                    thread = await client.open_thread(str(me.get("ext_session") or "") if resident else "")
                    if resident:
                        _POOL[tid] = client
                        _POOL_AT[tid] = time.monotonic()
                        db.update("tasks", tid, ext_session=thread)
                if want_model != client.model:  # 驻场中途换了模型：从这一轮起用新的
                    client.model = want_model
                    events.event(tid, "step", f"换成模型 {want_model or '它自己的默认'}", tool=spec.id, label=spec.name)
                db.update("tasks", tid, note=f"{spec.name} 正在做", progress=0.1)
                events.task_changed(tid)
                if resident:
                    _POOL_AT[tid] = time.monotonic()
                chunks.append(await client.run_turn(prompt_text, handler))
                if resident:
                    _POOL_AT[tid] = time.monotonic()
            except asyncio.CancelledError:
                raise
            except Exception:
                _POOL.pop(tid, None)
                _POOL_AT.pop(tid, None)
                await client.close() if client else None
                raise
            finally:
                if client:
                    client.handler = None
                if not resident and client:
                    await client.close()
    elif proto == "sdk":
        from . import worker_claude
        async with _sem(wid):
            db.update("tasks", tid, note=f"连接 {spec.name}…", progress=0.05)
            events.task_changed(tid)
            events.event(tid, "step", f"启动外部队员：{spec.name}" + (f"，用模型 {want_model}" if want_model else ""),
                         tool=spec.id, label=spec.name)
            text, sid = await worker_claude.run(
                spec_id=wid, cli_path=pr["cmd"][0] if pr["cmd"] else "", project_dir=project_dir, prompt=prompt_text,
                resume=str(me.get("ext_session") or "") if resident else "",
                step=step, thought=thought, ask=ask, ask_user=ask_user_now if resident else None,
                grants=lambda: grants_of(main), model=want_model, live=live,
                on_usage=add_usage, on_rate_limit=lambda info: quota.update_claude(wid, info))
            chunks.append(text)
            if resident and sid:
                db.update("tasks", tid, ext_session=sid)
    elif proto == "cli":
        import re as _re
        ansi_re = _re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
        cmd = _resume_cmd(list(pr["cmd"]), me, resident)
        if want_model and spec.model_flag and spec.model_flag not in cmd:
            cmd[1:1] = [spec.model_flag, want_model]
        use_stdin = bool(cmd and cmd[-1] == "-")
        if not use_stdin:
            cmd.append(prompt_text)
        async with _sem(wid):
            db.update("tasks", tid, note=f"已启动 {spec.name}，正在读取目录…", progress=0.1)
            events.task_changed(tid)
            events.event(tid, "step", f"启动 {spec.name}，锁定目录 {project_dir.name}", tool=spec.id, label=spec.name)
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(project_dir),
                env=external.runtime_env(wid),
                stdin=asyncio.subprocess.PIPE if use_stdin else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                limit=PIPE_LIMIT,
            )
            if use_stdin and proc.stdin:
                proc.stdin.write(prompt_text.encode("utf-8"))
                await proc.stdin.drain()
                proc.stdin.close()

            out_lines: list[str] = []
            err_lines: list[str] = []
            last_emit = 0.0
            codex_p = codex_log.CodexStderr() if Path(cmd[0]).name == "codex" else None

            def _emit(evs: list[dict]) -> None:
                nonlocal step_count
                for ev in evs:
                    step_count += 1
                    db.update("tasks", tid, note=ev["text"][:84], progress=round(min(0.12 + step_count * 0.05, 0.92), 3))
                    events.task_changed(tid)
                    if ev["type"] == "step":
                        events.event(tid, "step", ev["text"], tool="run_shell", label=spec.name, output=ev.get("output", ""))
                    else:
                        asyncio.ensure_future(emit_thought(tid, ev["text"]))

            async def _pump_stdout() -> None:
                assert proc.stdout is not None
                while True:
                    line = await proc.stdout.readline()
                    if not line:
                        break
                    s_ln = ansi_re.sub("", line.decode("utf-8", errors="replace")).rstrip("\r\n")
                    out_lines.append(s_ln)

            async def _pump_stderr() -> None:
                nonlocal step_count, last_emit
                assert proc.stderr is not None
                loop = asyncio.get_running_loop()
                while True:
                    line = await proc.stderr.readline()
                    if not line:
                        break
                    raw_ln = ansi_re.sub("", line.decode("utf-8", errors="replace")).strip()
                    if not raw_ln:
                        continue
                    err_lines.append(raw_ln)
                    m_sid = SID_RE.match(raw_ln)
                    if m_sid:
                        sid_found.append(m_sid.group(1))
                    if codex_p:  # Codex：按段拆，日志、hook、回显的提示词、最终回复都不进过程
                        _emit(codex_p.feed(raw_ln))
                        continue
                    if codex_log.LOG.search(raw_ln):
                        continue
                    # 过滤纯分隔符或底层元数据头，把真实命令/补丁/思考行实时推送到前端进展流
                    low = raw_ln.lower()
                    if raw_ln in ("--------", "---") or low.startswith(("openai codex", "workdir:", "model:", "provider:", "approval:", "sandbox:", "reasoning", "session id:")):
                        continue
                    now_t = loop.time()
                    is_cmd = low.startswith(("exec ", "$ ", "running ", "apply_patch", "file update", "patch "))
                    if is_cmd or (now_t - last_emit >= 1.2 and len(raw_ln) >= 6):
                        last_emit = now_t
                        step_count += 1
                        prog = round(min(0.12 + step_count * 0.05, 0.92), 3)
                        short = raw_ln[:84]
                        db.update("tasks", tid, note=short, progress=prog)
                        events.task_changed(tid)
                        events.event(tid, "step" if is_cmd else "thought", short, tool=spec.id, label=spec.name)

            try:
                await asyncio.wait_for(asyncio.gather(_pump_stdout(), _pump_stderr(), proc.wait()), timeout=900.0)
            except asyncio.CancelledError:
                with contextlib.suppress(ProcessLookupError):
                    proc.terminate()
                raise
            finally:
                if proc.returncode is None:
                    with contextlib.suppress(ProcessLookupError):
                        proc.kill()
            if codex_p:
                _emit(codex_p.finish())
            stdout_txt = "\n".join(out_lines).strip()
            stderr_txt = "\n".join(err_lines).strip()
            if proc.returncode != 0 and not stdout_txt:
                raise RuntimeError(f"{spec.name} 执行失败（退出码 {proc.returncode}）：{stderr_txt[-300:]}")
            if stdout_txt:
                chunks.append(stdout_txt)
            if resident and sid_found and not me.get("ext_session"):
                db.update("tasks", tid, ext_session=sid_found[-1])
    else:
        client = pooled or ACPClient(pr["cmd"], project_dir, external.runtime_env(wid),
                                     on_update=on_update, on_permission=on_permission)
        client.on_update, client.on_permission = on_update, on_permission  # 接着用的会话：回调换成这一轮的
        async with _sem(wid):
            try:
                if not pooled:
                    db.update("tasks", tid, note=f"连接 {spec.name}…", progress=0.05)
                    events.task_changed(tid)
                    events.event(tid, "step", f"启动外部队员：{spec.name}", tool=spec.id, label=spec.name)
                    await client.start()
                    await client.initialize()
                    await client.new_session()
                    if resident:
                        _POOL[tid] = client
                        _POOL_AT[tid] = time.monotonic()
                if want_model and getattr(client, "cur_model", "") != want_model:  # 头一轮，或驻场中途换了模型
                    why = "它没报能换模型"
                    try:
                        ok = await client.use_model(want_model)
                    except Exception as e:  # noqa: BLE001 — 换不了就用它自己的默认，不挡开工
                        ok, why = False, str(e)[:80]
                    client.cur_model = want_model if ok else getattr(client, "cur_model", "")
                    events.event(tid, "step", f"用模型 {want_model}" if ok else f"没换成 {want_model}（{why}），用它自己的默认",
                                 tool=spec.id, label=spec.name)
                db.update("tasks", tid, note=f"{spec.name} 正在做", progress=0.1)
                events.task_changed(tid)
                if resident:
                    _POOL_AT[tid] = time.monotonic()
                add_usage(acp_tokens(((await client.prompt(prompt_text)) or {}).get("usage") or {}))
                if resident:
                    _POOL_AT[tid] = time.monotonic()
            except asyncio.CancelledError:
                await client.cancel()
                raise
            except Exception:
                _POOL.pop(tid, None)
                _POOL_AT.pop(tid, None)
                await client.close()
                raise
            finally:
                if not resident:
                    await client.close()

    if not _alive(s):
        raise asyncio.CancelledError()

    if thought_buf:
        await emit_thought(tid, "".join(thought_buf))

    # 扫描当前目录新增或修改的文件，自动登记为产物
    made = [p for p, mt in t_shell._snapshot(snap_root).items() if before.get(p) != mt][:30]
    for p in made:
        artifacts.record(ctx, Path(p))

    result = "".join(chunks).strip()
    if not result and made:
        names = "、".join(Path(p).name for p in made[:5])
        result = f"已完成，共更新文件：{names}。"
    return {"result": result or f"{spec.name} 已完成任务。", "inbox": []}
