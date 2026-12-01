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
from .worker_acp import LANG_RULE
from .tools import EXEC, EXTERNAL
from .tools import risk as t_risk

READ_TOOLS = {"Read", "Glob", "Grep", "LS", "NotebookRead", "TodoWrite", "WebSearch", "WebFetch", "ToolSearch"}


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


async def run(*, spec_id: str, cli_path: str, project_dir: Path, prompt: str, resume: str,
              step, thought, ask: Ask, grants: Callable[[], list[str]]) -> tuple[str, str]:
    """跑一轮，返回最后的回复和 session_id。"""
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, ClaudeSDKClient, PermissionResultAllow,
                                  PermissionResultDeny, ResultMessage, TextBlock, ThinkingBlock, ToolResultBlock,
                                  ToolUseBlock, UserMessage)

    policy = settings.yip()["approval"]
    pdir = str(project_dir)

    async def can_use_tool(name: str, inp: dict, _ctx) -> object:
        if name == "AskUserQuestion":
            return PermissionResultDeny(message="主人不在这个对话里；按你的判断做，要主人定的写进最后的回复")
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
    err_tail: list[str] = []
    opts = ClaudeAgentOptions(
        cwd=pdir,
        cli_path=cli_path or None,
        env=env,
        permission_mode="default" if policy in ("ask_writes", "ask_all") else "acceptEdits",
        can_use_tool=can_use_tool,
        setting_sources=["project"],
        system_prompt={"type": "preset", "preset": "claude_code", "append": LANG_RULE},
        resume=resume or None,
        stderr=lambda ln: err_tail.append(ln[-300:]) if len(err_tail) < 40 else None,
    )
    texts: list[str] = []
    final, sid = "", resume
    async with ClaudeSDKClient(options=opts) as client:
        await client.query(prompt)
        try:
            async for msg in client.receive_response():
                if isinstance(msg, AssistantMessage):
                    for b in msg.content:
                        if isinstance(b, TextBlock) and b.text.strip():
                            texts.append(b.text.strip())
                        elif isinstance(b, ThinkingBlock) and b.thinking.strip():
                            await thought(b.thinking.strip()[:300])
                        elif isinstance(b, ToolUseBlock):
                            await step(_brief(b.name, b.input or {}))
                elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
                    for b in msg.content:
                        if isinstance(b, ToolResultBlock) and b.is_error:
                            out = b.content if isinstance(b.content, str) else str(b.content or "")
                            await step("这一步没成", output=out[-600:], failed=True)
                elif isinstance(msg, ResultMessage):
                    sid = msg.session_id or sid
                    if msg.is_error:
                        why = "；".join(msg.errors or []) or msg.result or msg.subtype
                        raise RuntimeError(f"Claude Code 出错：{str(why)[:200]}")
                    final = (msg.result or "").strip()
        except asyncio.CancelledError:
            await client.interrupt()
            raise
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
