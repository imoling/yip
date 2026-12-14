"""Claude Code 外部队员：走官方 Claude Agent SDK，不再解析 claude -p 的文字输出。

- 每个要放行的工具调用都经过 can_use_tool：Yip 按自己的模式判断，要问的放进「等你确认」。
- 模式对照：手动 → permission_mode default（改文件、跑命令都先过 Yip）；其他 → acceptEdits
  （项目文件夹里改文件不问，命令按 Yip 自动模式的规矩：删东西、装软件、碰文件夹以外才问）。
  不用 bypassPermissions：全部放行也只是 Yip 这边不问，Claude Code 自己的保护照旧。
- 只读项目里的设置（setting_sources=project），不加载主人 ~/.claude 里的 hooks、插件和连接器。
- 环境变量：SDK 会整份继承本进程环境，所以把白名单外的密钥类变量显式置空；
  本机登录模式下 ANTHROPIC_API_KEY 也置空，免得悄悄改走按量计费。
- 驻场：记下 session_id，下一轮 resume 接着上一轮。
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Awaitable, Callable

from . import external, settings
from .live import Live, brief_cmd
from .worker_acp import LANG_RULE, NOBODY, YOU_DECIDE, AskUser
from .tools import EXEC, EXTERNAL
from .tools import risk as t_risk

READ_TOOLS = {"Read", "Glob", "Grep", "LS", "NotebookRead", "TodoWrite", "WebSearch", "WebFetch", "ToolSearch"}
# 对话里的过程按类别显示：看文件、搜、查网页连着几次合成一行；命令显示成「跑」那一行，带退出码，点开看输出
KIND = {"Read": "read", "NotebookRead": "read", "LS": "read", "Glob": "search", "Grep": "search",
        "WebSearch": "fetch", "WebFetch": "fetch"}
# 一行 stream-json 的上限：读截图、PDF 时图片按 base64 塞进一行，SDK 默认 1 MB 会断
MAX_LINE = 64 * 1024 * 1024


def _text(content) -> str:
    """工具结果里的文字；图片等只记一个占位"""
    if isinstance(content, str):
        return content
    parts = []
    for c in content or []:
        if isinstance(c, dict):
            parts.append(str(c.get("text") or "") if c.get("type") == "text" else f"[{c.get('type') or '内容'}]")
    return "\n".join(p for p in parts if p)


def _exit_code(out: str, is_error: bool) -> tuple[int, str]:
    """Bash 出错时结果以 "Exit code N" 开头；没写码的错误（超时、被拦）记成 1"""
    import re
    m = re.match(r"\s*Exit code (-?\d+)\s*\n?", out)
    if m:
        return int(m.group(1)), out[m.end():]
    return (1 if is_error else 0), out


def _first_line(out: str) -> str:
    for ln in out.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("<"):
            return ln[:80]
    return ""


def options_env(spec_id: str) -> dict[str, str]:
    env = external.blocked_env(spec_id)
    spec = external.BY_ID[spec_id]
    if spec.env_key:
        env[spec.env_key] = external.runtime_env(spec_id).get(spec.env_key, "")  # 密钥模式给密钥；本机登录模式置空
    return env


def _brief(name: str, inp: dict) -> str:
    if name == "Bash":
        return f"运行 {str(inp.get('command') or '')[:90]}"
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        return f"改 {Path(str(inp.get('file_path') or inp.get('notebook_path') or '')).name}"
    if name in ("Read", "Glob", "Grep"):
        return f"看 {str(inp.get('file_path') or inp.get('pattern') or inp.get('path') or '')[:80]}"
    if name in ("WebFetch", "WebSearch"):
        return f"查 {str(inp.get('url') or inp.get('query') or '')[:80]}"
    return name


def needs_ask(name: str, inp: dict, policy: str, grants: list[str], project_dir: str) -> bool:
    """这个工具调用要不要问主人（只在 Claude Code 自己要放行时才会走到这里）。"""
    key = f"claude:{name}"
    if policy == "allow_all" or key in grants or "*" in grants:
        return False
    if policy in ("ask_writes", "ask_all"):
        return name not in READ_TOOLS
    if name in READ_TOOLS:
        return False
    if name == "Bash":
        return t_risk.risky("run_shell", EXEC, {"command": str(inp.get("command") or "")}, project_dir)
    if name in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        p = Path(str(inp.get("file_path") or inp.get("notebook_path") or "")).expanduser()
        try:
            p.resolve().relative_to(Path(project_dir).resolve())
            return False
        except ValueError:
            return True  # 项目文件夹以外
    if name.startswith("mcp__"):
        return t_risk.risky(name, EXTERNAL, inp, project_dir)
    return True


Ask = Callable[[str, str, str, str], Awaitable[bool]]


async def answer_questions(inp: dict, ask_user: AskUser) -> dict | None:
    """AskUserQuestion 的问题逐个放进「等你确认」；全是「你定吧」返回 None"""
    answers: dict[str, str] = {}
    for q in inp.get("questions") or []:
        text = str(q.get("question") or "").strip()
        if not text:
            continue
        opts = [o for o in (q.get("options") or []) if isinstance(o, dict) and str(o.get("label") or "").strip()]
        got = await ask_user(text, [str(o["label"]).strip() for o in opts],
                             [str(o.get("description") or "").strip() for o in opts], bool(q.get("multiSelect")))
        if got:
            answers[text] = got
    return answers or None


async def run(*, spec_id: str, cli_path: str, project_dir: Path, prompt: str, resume: str,
              step, thought, ask: Ask, ask_user: AskUser | None, grants: Callable[[], list[str]],
              on_usage: Callable[[int], None] | None = None, model: str = "",
              on_rate_limit: Callable[[dict], None] | None, live: Live | None) -> tuple[str, str]:
    """跑一轮，返回最后的回复和 session_id。

    ask_user：主人在场（驻场）时给，队员的 AskUserQuestion 进「等你确认」；不给就回一句让它自己定。"""
    from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny

    policy = settings.yip()["approval"]
    pdir = str(project_dir)

    async def can_use_tool(name: str, inp: dict, _ctx) -> object:
        if name == "AskUserQuestion":
            if not ask_user:
                return PermissionResultDeny(message=NOBODY)
            if live:
                live.clear()
            answers = await answer_questions(inp, ask_user)
            if not answers:
                return PermissionResultDeny(message=YOU_DECIDE)
            return PermissionResultAllow(updated_input={**inp, "answers": answers})
        if not needs_ask(name, inp, policy, grants(), pdir):
            return PermissionResultAllow()
        kind = "exec" if name == "Bash" else ("edit" if name in ("Edit", "Write", "MultiEdit", "NotebookEdit") else "tool")
        detail = str(inp.get("command") or inp.get("file_path") or "")[:600]
        ok = await ask(f"claude:{name}", _brief(name, inp), kind, detail)
        return PermissionResultAllow() if ok else PermissionResultDeny(message="主人没有允许这一步")

    env = options_env(spec_id)
    from . import apps
    if spec_id in apps.SDK_ENV:  # 借本机应用跑的队员：它要的网关、令牌、配置目录
        env.update(await apps.SDK_ENV[spec_id]())
    return await session(prompt, cwd=pdir, cli_path=cli_path, env=env, can_use_tool=can_use_tool,
                         permission_mode="default" if policy in ("ask_writes", "ask_all") else "acceptEdits",
                         append=LANG_RULE, resume=resume, step=step, thought=thought, on_usage=on_usage, model=model,
                         on_rate_limit=on_rate_limit, live=live)


EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")


def tokens_of(usage: dict) -> int:
    """记进预算的 token：输入、输出、写缓存照算，从缓存读的按十分之一算。
    Claude Code 每轮都带两万字上下的系统提示，大多是缓存命中，价钱约是正常输入的十分之一；
    全额算的话一件小活就过百万，默认的 30 万上限次次都会停。"""
    full = sum(int(usage.get(k) or 0) for k in ("input_tokens", "output_tokens", "cache_creation_input_tokens"))
    return full + int(usage.get("cache_read_input_tokens") or 0) // 10


async def session(prompt: str, *, cwd: str, cli_path: str, env: dict, can_use_tool, permission_mode: str,
                  append: str, resume: str, step, thought, mcp_servers: dict | None = None,
                  brief: Callable[[str, dict], str] | None = None, extra: Callable[[str], dict] | None = None,
                  on_edit: Callable[[str], None] | None = None, setting_sources: list[str] | None = None,
                  model: str = "", on_usage: Callable[[int], None] | None = None,
                  pre_tool: Callable[..., Awaitable[dict]] | None = None,
                  on_rate_limit: Callable[[dict], None] | None, live: Live | None) -> tuple[str, str]:
    """开一段 Claude Code 会话跑一轮，把消息流翻成 Yip 的步骤，返回（最后的回复，session_id）。

    命令跑完带退出码记成「跑」那一行；读文件、搜索按类别合成一行；改文件交给 on_edit 记产物；
    别的工具出错写成「xx 没成：原因」。走 Agent SDK 的外部队员和 Agent SDK 引擎共用。

    on_usage：每调一次模型报一次用了多少 token（同一次回复拆成几条消息时按消息号只算一次）。
    pre_tool：每次调工具前先过它（PreToolUse 钩子，只读工具也过），用来在预算到顶时停下等主人。
    on_rate_limit：订阅登录时额度状态变了（正常 / 快到了 / 用完）报一次，交给额度快照；API 密钥模式不会来。
    live：边出边写的那一行进度；给了就打开流式事件。"""
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, ClaudeSDKError,
                                  CLIJSONDecodeError, HookMatcher, RateLimitEvent, ResultMessage, StreamEvent, TextBlock,
                                  ThinkingBlock, ToolResultBlock, ToolUseBlock, UserMessage)
    brief = brief or _brief
    err_tail: list[str] = []
    opts = ClaudeAgentOptions(
        cwd=cwd,
        cli_path=cli_path or None,
        env=env,
        permission_mode=permission_mode,
        can_use_tool=can_use_tool,
        setting_sources=setting_sources if setting_sources is not None else ["project"],
        system_prompt={"type": "preset", "preset": "claude_code", "append": append},
        resume=resume or None,
        mcp_servers=mcp_servers or {},
        model=model or None,
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pre_tool], timeout=86400)]} if pre_tool else None,
        max_buffer_size=MAX_LINE,
        include_partial_messages=live is not None,
        stderr=lambda ln: err_tail.append(ln[-300:]) if len(err_tail) < 40 else None,
    )
    texts: list[str] = []
    final, sid = "", resume
    uses: dict[str, tuple[str, dict]] = {}  # tool_use_id → (工具名, 参数)，等结果出来对上
    counted: set[str] = set()
    running = {"n": 0}  # 这一轮按条已经记了多少

    def add(n: int) -> None:
        if on_usage and n > 0:
            running["n"] += n
            on_usage(n)
    try:
        async with ClaudeSDKClient(options=opts) as client:
            await client.query(prompt)
            try:
                async for msg in client.receive_response():
                    if isinstance(msg, StreamEvent):
                        if live:
                            live.sdk_event(msg.event or {})
                        continue
                    if live and isinstance(msg, (AssistantMessage, UserMessage)):
                        live.clear()  # 这条已经整条到了，下面记成步骤
                    if isinstance(msg, AssistantMessage):
                        mid = msg.message_id or str(id(msg))
                        if msg.usage and mid not in counted:
                            counted.add(mid)
                            add(tokens_of(msg.usage))
                        for b in msg.content:
                            if isinstance(b, TextBlock) and b.text.strip():
                                texts.append(b.text.strip())
                            elif isinstance(b, ThinkingBlock) and b.thinking.strip():
                                await thought(b.thinking.strip()[:300])
                            elif isinstance(b, ToolUseBlock):
                                inp = b.input or {}
                                uses[b.id] = (b.name, inp)
                                if live and b.name == "Bash":
                                    live.running(brief_cmd(inp))
                                if b.name == "Bash" or (on_edit and b.name in EDITS):  # 跑完、写完再记
                                    await step(brief(b.name, inp), emit=False)
                                else:
                                    more = extra(b.name) if extra else {}
                                    if not more and b.name in KIND:
                                        more = {"acp_kind": KIND[b.name]}
                                    await step(brief(b.name, inp), **more)
                    elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
                        for b in msg.content:
                            if not isinstance(b, ToolResultBlock):
                                continue
                            name, inp = uses.pop(b.tool_use_id, ("", {}))
                            out = _text(b.content)
                            if name == "Bash":
                                code, body = _exit_code(out, bool(b.is_error))
                                await step(f"执行 {str(inp.get('command') or '')[:300]}", output=f"退出码 {code}\n{body[-1200:]}",
                                           tool="run_shell")
                            elif b.is_error:
                                why = _first_line(out)
                                what = brief(name, inp) if name else "这一步"
                                await step(f"{what} 没成" + (f"：{why}" if why else ""), output=out[-600:], failed=True)
                            elif on_edit and name in EDITS:
                                on_edit(str(inp.get("file_path") or inp.get("notebook_path") or ""))
                    elif isinstance(msg, RateLimitEvent):
                        if on_rate_limit:
                            i = msg.rate_limit_info
                            on_rate_limit({"status": i.status, "rate_limit_type": i.rate_limit_type,
                                           "utilization": i.utilization, "resets_at": i.resets_at})
                    elif isinstance(msg, ResultMessage):
                        sid = msg.session_id or sid
                        if msg.usage:  # 收尾对账：有的中转站逐条报 0、只在整轮合计里给数，少记了补上差额
                            add(tokens_of(msg.usage) - running["n"])
                        if msg.is_error:
                            why = "；".join(msg.errors or []) or msg.result or msg.subtype
                            raise RuntimeError(f"Claude Code 出错：{str(why)[:200]}")
                        final = (msg.result or "").strip()
            except asyncio.CancelledError:
                await client.interrupt()
                raise
            finally:
                if live:
                    live.clear()
    except CLIJSONDecodeError as e:
        raise RuntimeError("Claude Code 回了一段读不懂的输出，这一轮停了；再说一句接着做") from e
    except ClaudeSDKError as e:
        tail = " ".join(err_tail[-3:]).strip()
        raise RuntimeError(f"Claude Code 出错：{(tail or str(e))[:200]}") from e
    return final or (texts[-1] if texts else ""), sid


async def check(spec_id: str, cli_path: str) -> tuple[bool, str]:
    """只看命令能不能起来（--version），不开会话，不花额度。"""
    exe = cli_path
    if not exe:
        import claude_agent_sdk
        b = Path(claude_agent_sdk.__file__).parent / "_bundled" / "claude"
        exe = str(b) if b.exists() else ""
    if not exe:
        return False, "找不到 Claude Code：本机没装，SDK 也没带"
    env = external.runtime_env(spec_id)
    try:
        proc = await asyncio.create_subprocess_exec(exe, "--version", env=env, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.STDOUT)
        raw, _ = await asyncio.wait_for(proc.communicate(), timeout=15.0)
    except Exception as e:  # noqa: BLE001
        return False, f"检测失败：{str(e)[:160]}"
    ver = raw.decode("utf-8", "replace").strip().splitlines()[-1:] or [""]
    if proc.returncode != 0:
        return False, f"命令异常退出（{proc.returncode}）：{ver[0][:120]}"
    from . import apps
    if spec_id in apps.CHECK_NOTE:
        return True, f"连通正常（{apps.CHECK_NOTE[spec_id]}，{ver[0][:40]}）"
    cfg = external.get_entry(spec_id)
    how = "密钥模式" if cfg["auth_mode"] == "api_key" and external.runtime_env(spec_id).get("ANTHROPIC_API_KEY") else "本机登录态"
    return True, f"连通正常（Agent SDK，{ver[0][:40]}，{how}）"
