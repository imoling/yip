# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""有长任务在跑时不让 Mac 闲置睡眠：睡着了后台服务、外部队员和网络请求会一起停，一夜白跑。

用系统自带的 caffeinate -i（只挡闲置睡眠，不挡合盖）；-w 跟着 Yip 的进程走，Yip 没了它自己退，不留孤儿。"""
import os
import subprocess
import sys

_holders: set[str] = set()
_proc: subprocess.Popen | None = None


def holding() -> bool:
    return bool(_holders)


def hold(key: str) -> None:
    global _proc
    _holders.add(key)
    if sys.platform != "darwin" or (_proc and _proc.poll() is None):
        return
    try:
        _proc = subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        _proc = None


def release(key: str) -> None:
    _holders.discard(key)
    if not _holders:
        _stop()


def release_all() -> None:
    _holders.clear()
    _stop()


def _stop() -> None:
    global _proc
    if _proc and _proc.poll() is None:
        _proc.terminate()
        try:
            _proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            _proc.kill()
    _proc = None
