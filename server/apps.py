# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""本机应用托管的模型服务和队员：注册表。

有的模型服务地址和密钥由本机另一个应用管（Switchboard），Yip 每次现读、不存设置，没开时在后台拉起；
有的队员借本机应用自带的 Claude Code 跑，要额外的环境变量和就绪检查。内置只有 Switchboard，
本机私有扩展（server/private/，不进 git）在启动时往这里登记自己的。
"""
from __future__ import annotations

import importlib
from types import ModuleType
from typing import Awaitable, Callable

# 服务 id → 模块：NAME、creds() -> (地址, 密钥)、async ensure() -> (地址, 密钥)
MANAGED: dict[str, ModuleType] = {}
# 这些开头的报错已经是一句人话，界面原样显示
PLAIN_ERRORS: list[str] = ["Switchboard", "本机没装 Switchboard"]
# Claude Code 类队员 id → 派活前额外给的环境变量
SDK_ENV: dict[str, Callable[[], Awaitable[dict[str, str]]]] = {}
# 队员 id → 没准备好时的原因（准备好了返回空串）
PREFLIGHT: dict[str, Callable[[], str]] = {}
# 队员 id → 「检查连接」通过时括号里写什么
CHECK_NOTE: dict[str, str] = {}
# 外部队员能选哪些模型（队员页、输入框的下拉）：私有扩展自己登记，返回 [{"id", "name"}]
MODELS: dict[str, Callable[[], list[dict]]] = {}


def managed(pid: str) -> ModuleType | None:
    if pid == "switchboard":
        from . import switchboard
        return switchboard
    return MANAGED.get(pid)


_loaded = False


def load_private() -> None:
    """有本机私有扩展就加载一次；仓库里没有这个目录时什么都不做。"""
    global _loaded
    if _loaded:
        return
    _loaded = True
    try:
        importlib.import_module("server.private")
    except ModuleNotFoundError as e:
        if e.name != "server.private":
            raise
