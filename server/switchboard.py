# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""Switchboard 模型服务：本机 iml-switchboard 的 OpenAI 兼容门面，地址和门面密钥都从它自己那里读，主人不用填。

门面密钥本来就是 Switchboard 发给本机应用用的（它的「应用」页会把同一把钥匙写进 WorkBuddy、pi 这些应用的配置）；
Yip 用「门面密钥.yip」，Switchboard 账本上这些调用记在 Yip 名下。每次现读，不存进 Yip 设置。
它只监听 127.0.0.1，端口默认 18081，环境变量 IMLS_ADDR=127.0.0.1:<端口> 能改。没开时在后台拉起来。
"""
from __future__ import annotations

import asyncio
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

NAME = "Switchboard"
HOST_TAG = "yip"
WAIT_S = 15.0


class SwitchboardError(Exception):
    pass


def _port() -> int:
    raw = os.environ.get("IMLS_ADDR", "")
    m = re.fullmatch(r"127\.0\.0\.1:(\d{1,5})", raw)
    return int(m.group(1)) if m and 0 < int(m.group(1)) < 65536 else 18081


def base_url() -> str:
    return f"http://127.0.0.1:{_port()}/v1"


def config_file() -> Path:
    if sys.platform == "win32":
        return Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "Switchboard" / "config.yaml"
    return Path.home() / "Library" / "Application Support" / "Switchboard" / "config.yaml"


def key() -> str:
    """门面密钥加上 Yip 的标记；读不到返回空串。"""
    try:
        txt = config_file().read_text("utf-8")
    except OSError:
        return ""
    m = re.search(r"(?m)^\s+facade_key:\s*[\"']?([^\"'\s#]+)", txt)
    return f"{m.group(1)}.{HOST_TAG}" if m else ""


def creds() -> tuple[str, str]:
    return base_url(), key()


def _listening() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", _port()), timeout=0.5):
            return True
    except OSError:
        return False


def _launch() -> None:
    subprocess.run(["open", "-g", "-j", "-a", "Switchboard"], check=True, capture_output=True, timeout=15)


async def ensure() -> tuple[str, str]:
    """发请求前调：没装说一句，没开就在后台拉起来等它监听。返回地址和密钥。"""
    if not key():
        raise SwitchboardError("本机没装 Switchboard，或还没打开过")
    if _listening():
        return creds()
    if sys.platform != "darwin":
        raise SwitchboardError("Switchboard 没打开：打开后重试")
    try:
        await asyncio.to_thread(_launch)
    except Exception as e:  # noqa: BLE001
        raise SwitchboardError("Switchboard 没打开：自动打开失败，手动打开后重试") from e
    end = time.monotonic() + WAIT_S
    while time.monotonic() < end:
        await asyncio.sleep(0.3)
        if await asyncio.to_thread(_listening):
            return creds()
    raise SwitchboardError("Switchboard 没打开：打开后没响应，手动打开看看")


async def anthropic_env(fast: bool = True) -> dict[str, str]:
    """Agent SDK 引擎（worker_sdk.py）用 Switchboard：它的门面同样收 Anthropic 格式（/v1/messages），模型名照设置里的分档"""
    from . import settings
    base, k = await ensure()
    lo = settings.resolve(True)["model"] or "router-low"
    hi = settings.resolve(False)["model"] or "router-high"
    cur = lo if fast else hi
    return {"ANTHROPIC_BASE_URL": base[: -len("/v1")] if base.rstrip("/").endswith("/v1") else base.rstrip("/"),
            "ANTHROPIC_AUTH_TOKEN": k, "ANTHROPIC_API_KEY": "", "ANTHROPIC_MODEL": cur,
            "ANTHROPIC_DEFAULT_SONNET_MODEL": cur, "ANTHROPIC_DEFAULT_OPUS_MODEL": hi,
            "ANTHROPIC_DEFAULT_HAIKU_MODEL": lo, "ANTHROPIC_SMALL_FAST_MODEL": lo}
