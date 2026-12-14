# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""队员的 Agent SDK 引擎（试验）：干活的那一层交给 Claude Agent SDK，外面照旧是 Yip 的验收、返工、小队和放行。

    load_context → sdk（跑一段 Claude Code 会话，直到它说做完了）→ verify → 不过：意见进 inbox，再回 sdk 接着同一段会话改

Claude Code 自带的：读写改文件、命令、grep / glob、待办、对话长了自动压缩、提示词缓存、只读工具并发。
Yip 补上的（进程内 MCP，名字是 mcp__yip__<工具名>）：搜索、读网页、浏览器、Office、邮件、技能、小队频道、连接器。

模型：用 Yip 设置里的日常 / 难活模型，要求这家服务有 Anthropic 兼容入口（providers.Preset.anthropic_url），
本机应用管的服务由它自己的 anthropic_env() 给网关和令牌。密钥只进子进程环境，配置目录是 data/sdk-claude/，
不读主人 ~/.claude 里的 hooks、插件和连接器。放行不走 LangGraph interrupt：can_use_tool 里等「等你确认」点完再接着跑。
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from . import artifacts, db, events, providers, settings, worker_claude
from .live import Live
from .tools import Ctx, Tool, ToolError
from .tools import risk as t_risk
from .workers import registry

SERVER = "yip"
PREFIX = f"mcp__{SERVER}__"
SECRET = ("KEY", "TOKEN", "SECRET", "PASSWORD")
QUIET = {"DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_ENABLE_TELEMETRY": "0", "DISABLE_TELEMETRY": "1",
         "DISABLE_ERROR_REPORTING": "1", "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}
TOOL_MAP = ("这里文件和命令用 Claude Code 自带的工具：看文件夹、读文件用 Read / Glob，写文件用 Write，改文件用 Edit，"
            "跑命令用 Bash，按内容搜用 Grep，列步骤用 TodoWrite；上面说到的 list_dir、read_file、write_file、edit_file、"
            "run_shell、grep、glob、write_todos 都换成这些。其余 Yip 的工具（web_search、web_fetch、make_docx、browser_open、"
            f"team_post 这些）名字前面加 {PREFIX}。")


def available() -> bool:
    try:
        import claude_agent_sdk  # noqa: F401
    except ImportError:
        return False
    return True


def _target(fast: bool) -> tuple[str, Any, dict]:
    c = settings.resolve(fast)
    return c["provider"], settings.managed(c["provider"]), c


def anthropic_url(pid: str) -> str:
    """这家服务的 Anthropic 入口：预置里写了的直接用，其余看「测试连接」时探到的"""
    pre = providers.BY_ID.get(pid)
    if pre and pre.anthropic_url:
        return pre.anthropic_url
    rec = settings.anthropic_of(pid)
    return rec["url"] if rec else ""


def why_not() -> str:
    """当前模型能不能走 Agent SDK：能返回空串，不能返回一句原因（设置页和进度里显示）。"""
    if not available():
        return "没装 claude-agent-sdk"
    if not settings.configured():
        return "还没配模型"
    for fast in (True, False):
        pid, mod, c = _target(fast)
        if mod is not None:
            if not hasattr(mod, "anthropic_env"):
                return f"{getattr(mod, 'NAME', pid)} 没有 Anthropic 接口"
            continue
        if not c["api_key"] and (providers.BY_ID.get(pid) or providers.BY_ID["custom"]).needs_key:
            return "模型服务还没填密钥"
        if anthropic_url(pid):
            continue
        if settings.anthropic_of(pid) is None:
            return "还没测过这个服务有没有 Anthropic 接口：到「设置 · 模型」点一下测试连接"
        return "当前模型服务没有 Anthropic 接口"
    return ""


def _candidates(base: str) -> list[str]:
    """Claude Code 会在 ANTHROPIC_BASE_URL 后面接 /v1/messages：服务地址去掉 /v1 先试，再试原样"""
    b = base.rstrip("/")
    first = [b[:-3]] if b.endswith("/v1") else []
    return list(dict.fromkeys(first + [b, b + "/anthropic"]))


async def probe(pid: str, base: str, key: str, model: str) -> str:
    """真发一句最短的话试 Anthropic 格式，通了返回那个入口（给 ANTHROPIC_BASE_URL），都不通返回空串"""
    import httpx
    body = {"model": model, "max_tokens": 8, "messages": [{"role": "user", "content": "回一个字：好"}]}
    heads = {"x-api-key": key, "Authorization": f"Bearer {key}", "anthropic-version": "2023-06-01"} if key else \
        {"anthropic-version": "2023-06-01"}
    async with httpx.AsyncClient(timeout=30, trust_env=False) as c:
        for url in _candidates(base):
            try:
                r = await c.post(url + "/v1/messages", json=body, headers=heads)
                if r.status_code == 200 and (r.json() or {}).get("type") == "message":
                    return url
            except (httpx.HTTPError, ValueError):
                continue
    return ""


async def probe_and_remember(pid: str, base: str, key: str, model: str) -> str:
    if not (pid and base and model) or settings.managed(pid) or (providers.BY_ID.get(pid) and
                                                                 providers.BY_ID[pid].anthropic_url):
        return ""
    if pid not in settings.load()["providers"]:  # 还没保存过的服务不记，保存后打开设置时再补测
        return ""
    url = await probe(pid, base, key, model)
    settings.remember_anthropic(pid, base, url)
    return url


async def probe_current() -> None:
    """打开设置时在后台补测：当前用的服务还没测过就测一次"""
    seen = set()
    for fast in (True, False):
        c = settings.resolve(fast)
        pid = c["provider"]
        if pid in seen or settings.managed(pid) or anthropic_url(pid) or settings.anthropic_of(pid) is not None:
            continue
        seen.add(pid)
        await probe_and_remember(pid, c["base_url"], c["api_key"], c["model"])


async def model_env(fast: bool, mine: dict | None = None) -> dict[str, str]:
    """给 Claude Code 子进程的模型环境：网关、令牌、主模型和小模型。mine：队员单独配的模型（只换主模型）。"""
    if mine:
        env = await model_env(fast)
        pid = mine["provider"]
        mod = settings.managed(pid)
        if mod is not None:
            menv = await mod.anthropic_env(fast)
            url, tok = menv["ANTHROPIC_BASE_URL"], menv["ANTHROPIC_AUTH_TOKEN"]
        else:
            url, tok = anthropic_url(pid), mine["api_key"]
        if url:  # 这家没有 Anthropic 入口：用不了就照设置走
            env.update({"ANTHROPIC_BASE_URL": url, "ANTHROPIC_AUTH_TOKEN": tok, "ANTHROPIC_MODEL": mine["model"],
                        "ANTHROPIC_DEFAULT_SONNET_MODEL": mine["model"]})
        return env
    pid, mod, c = _target(fast)
    _, _, hard = _target(False)
    if mod is not None:
        return await mod.anthropic_env(fast)
    small = settings.resolve(True)["model"] or c["model"]
    return {"ANTHROPIC_BASE_URL": anthropic_url(pid), "ANTHROPIC_AUTH_TOKEN": c["api_key"], "ANTHROPIC_API_KEY": "",
            "ANTHROPIC_MODEL": c["model"], "ANTHROPIC_DEFAULT_SONNET_MODEL": c["model"],
            "ANTHROPIC_DEFAULT_OPUS_MODEL": hard["model"] or c["model"],
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": small, "ANTHROPIC_SMALL_FAST_MODEL": small}


def base_env() -> dict[str, str]:
    """SDK 会整份继承本进程环境：密钥类变量全部置空，再关掉自动更新和上报，配置目录换成 Yip 自己的。"""
    home = db.DATA_DIR / "sdk-claude"
    home.mkdir(parents=True, exist_ok=True)
    os.chmod(home, 0o700)
    env = {k: "" for k in os.environ if any(x in k.upper() for x in SECRET)}
    return {**env, **QUIET, "CLAUDE_CONFIG_DIR": str(home)}


def _mcp_tool(t: Tool, ctx: Ctx):
    from claude_agent_sdk import SdkMcpTool

    async def handler(args: dict) -> dict:
        from .worker_deep import _rel
        args = {k: _rel(ctx, v) for k, v in (args or {}).items()}
        try:
            out = await t.run(ctx, **args)
            return {"content": [{"type": "text", "text": out}]}
        except ToolError as e:
            return {"content": [{"type": "text", "text": f"出错：{e}"}], "is_error": True}
        except TypeError as e:
            return {"content": [{"type": "text", "text": f"参数不对：{e}"}], "is_error": True}
        except Exception as e:  # noqa: BLE001 — 一个工具坏了不挡整段会话
            return {"content": [{"type": "text", "text": f"出错：{type(e).__name__}: {str(e)[:200]}"}], "is_error": True}

    return SdkMcpTool(t.name, t.description, t.parameters or {"type": "object", "properties": {}}, handler)


async def pause_for_budget(s: dict, main: dict, used: int, limit: int, reason: str) -> str:
    """Token 到上限：和标准方式一样放进「等你确认」（guard_pause），返回 more 加额接着做 / finish 先交现有成果"""
    import asyncio
    from . import worker_acp
    tid = s["task_id"]
    aid = db.insert("approvals", task_id=tid, main_id=main["id"], run_id=s["run_id"], worker_id=s["worker_id"],
                    tool="guard_pause", args={"call_id": f"guard:sdk:{used}", "kind": "budget", "reason": reason,
                                              "used_tokens": used, "limit": limit},
                    summary=reason, risk="guard", status="pending", created_at=db.now())
    row = db.q1("SELECT * FROM approvals WHERE id=?", (aid,))
    events.event(tid, "approval", f"触发安全阀：{reason}", approval_id=aid)
    events.publish("approval", row)
    db.update("tasks", tid, note=f"已暂停：{reason[:40]}")
    events.task_changed(tid)
    fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
    worker_acp._APPROVAL_WAITERS[aid] = fut
    try:
        choice = await fut
    finally:
        worker_acp._APPROVAL_WAITERS.pop(aid, None)
    row = db.q1("SELECT * FROM approvals WHERE id=?", (aid,)) or {}
    return "finish" if choice == "deny" or str(row.get("answer") or "").strip() == "finish" else "more"


class Budget:
    """一段会话里的 Token 账：每调一次模型累加进任务；到上限时在下一次调工具前停下等主人"""

    def __init__(self, s: dict, main: dict):
        from . import guard
        self.s, self.main, self.guard = s, main, guard
        me = db.task(s["task_id"]) or {}
        self.base = int(me.get("token_limit") or 0) or int(settings.yip().get("max_task_tokens") or 0)
        self.bonus = int(s.get("budget_bonus") or 0)
        self.finish = False

    def used(self) -> int:
        return int((db.task(self.s["task_id"]) or {}).get("tokens_used") or 0)

    def add(self, n: int) -> None:
        if n > 0:
            db.update("tasks", self.s["task_id"], tokens_used=self.used() + n)

    def limit(self) -> int:
        return self.base + self.bonus if self.base > 0 else 0

    async def check(self) -> str:
        """调工具前过一下：ok 接着做 / finish 主人让先交"""
        if self.finish:
            return "finish"
        hit = self.guard.check_budget(self.used(), self.limit())
        if not hit:
            return "ok"
        step = max(30000, self.limit() // 2)
        if settings.yip()["approval"] == "allow_all":  # 全部放行：只记一笔，额度加一档接着做
            events.event(self.s["task_id"], "step", f"{hit['reason']}，全部放行下接着做")
            self.bonus += step
            return "ok"
        got = await pause_for_budget(self.s, self.main, self.used(), self.limit(), hit["reason"])
        if got == "finish":
            self.finish = True
            events.event(self.s["task_id"], "step", "主人选择先交现有成果")
            return "finish"
        self.bonus += step
        return "ok"


def prompt(card, s: dict, skills) -> str:
    from .worker import prompt_parts
    stable, live = prompt_parts(card, s, skills)
    return f"{stable}\n\n{live}\n\n## 这个引擎里的工具\n{TOOL_MAP}"


async def sdk_node(s: dict) -> dict:
    """跑一段：头一回发目标，返工时发验收意见，resume 接着同一段会话。"""
    from . import worker_acp
    from .worker import _alive, _main_of, ctx_of, need_pro
    from .worker_deep import yip_tools
    from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny, create_sdk_mcp_server

    tid = s["task_id"]
    card = registry.get(s["worker_id"]) or registry.general()
    main = _main_of(tid)
    ctx = ctx_of(s)
    ws = str(ctx.workspace)
    ctx.workspace.mkdir(parents=True, exist_ok=True)
    tools, skills = await yip_tools(card, s)
    by = {PREFIX + t.name: t for t in tools}
    policy = settings.yip()["approval"]
    me = db.task(tid) or {}
    daily = not need_pro(s)

    class Who:  # ask_owner 只要一个名字
        name = card.name

    async def can_use_tool(name: str, inp: dict, _ctx) -> object:
        if name == "AskUserQuestion":
            return PermissionResultDeny(message="主人不在这段对话里；按最稳妥的方案做，要主人定的写进最后的回复")
        grants = worker_acp.grants_of(main)
        t = by.get(name)
        if t is not None:
            if t_risk.decide(t.name, t.risk, policy, grants, inp, ws) == "allow":
                return PermissionResultAllow()
            key, title, kind, risk = t.name, t.brief(inp), "tool", t.risk
        else:
            if not worker_claude.needs_ask(name, inp, policy, grants, ws):
                return PermissionResultAllow()
            key, title = f"claude:{name}", worker_claude._brief(name, inp)
            kind = "exec" if name == "Bash" else ("edit" if name in worker_claude.EDITS else "tool")
            risk = "exec" if name == "Bash" else "write"
        got = await worker_acp.ask_owner(s, main, Who, tool_key=key, title=title, kind=kind, risk=risk,
                                         detail=str(inp.get("command") or inp.get("file_path") or "")[:600])
        return PermissionResultAllow() if got in ("allow", "allow_task") else PermissionResultDeny(message="主人没有允许这一步")

    steps = {"n": int(s.get("step") or 0)}

    async def step(title: str, output: str = "", failed: bool = False, *, emit: bool = True, **extra) -> None:
        if not _alive(s):
            return
        if emit:
            steps["n"] += 1
            extra.setdefault("tool", "claude")
            events.event(tid, "tool_error" if failed else "step", title[:120], label=card.name, output=output[:600], **extra)
        db.update("tasks", tid, note=title[:84], progress=round(min(0.08 + steps["n"] * 0.03, 0.9), 3))
        events.task_changed(tid)

    async def thought(text: str) -> None:
        if _alive(s) and text.strip():
            events.event(tid, "thought", events.thought_text(text))

    def brief(name: str, inp: dict) -> str:
        t = by.get(name)
        return t.brief(inp) if t else worker_claude._brief(name, inp)

    def extra(name: str) -> dict:
        t = by.get(name)
        return {"tool": t.name} if t else {}

    def on_edit(path: str) -> None:
        if path:
            p = Path(path) if Path(path).is_absolute() else ctx.workspace / path
            if p.exists():
                artifacts.record(ctx, p)

    budget = Budget(s, main)

    async def pre_tool(_inp: dict, _tool_use_id, _ctx) -> dict:
        if await budget.check() == "ok":
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": "主人让先交现有成果：别再调工具，"
                                       "直接用几行说清做了什么、交了哪些文件、还差什么"}}

    inbox = [x for x in (s.get("inbox") or []) if str(x).strip()]
    resume = str(me.get("ext_session") or "") if inbox or s.get("reworks") else ""
    text = "\n\n".join(inbox) if inbox and resume else s["goal"]
    from .worker import own_model
    env = {**base_env(), **await model_env(daily, own_model(s) if daily else None)}
    db.update("tasks", tid, note="正在想下一步")
    events.task_changed(tid)
    final, sid = await worker_claude.session(
        text, cwd=ws, cli_path="", env=env, can_use_tool=can_use_tool,
        permission_mode="default" if policy in ("ask_writes", "ask_all") else "acceptEdits",
        append=prompt(card, s, skills) + "\n\n" + worker_acp.LANG_RULE, resume=resume, step=step, thought=thought,
        mcp_servers={SERVER: create_sdk_mcp_server(SERVER, tools=[_mcp_tool(t, ctx) for t in tools])},
        brief=brief, extra=extra, on_edit=on_edit, setting_sources=[], on_usage=budget.add, pre_tool=pre_tool,
        on_rate_limit=None,  # 引擎走设置里的模型服务，不是哪个队员的订阅
        live=Live(tid, gap=0.25))
    if sid:
        db.update("tasks", tid, ext_session=sid)
    if not _alive(s):
        import asyncio
        raise asyncio.CancelledError()
    return {"result": final.strip() or "（没有说明）", "inbox": [], "step": steps["n"], "budget_bonus": budget.bonus}
