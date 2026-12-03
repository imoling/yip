# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""接入脚本网络围栏：在 socket 层拦截一切未在 adapter.json hosts 中声明的外部连接。"""
from __future__ import annotations

import fnmatch
import socket

_INSTALLED = False
_ALLOWED: tuple[str, ...] = ()
_ORIG_GETADDRINFO = socket.getaddrinfo
_ORIG_CREATE_CONN = socket.create_connection


class HostBlockedError(PermissionError):
    pass


def _host_ok(host: str | bytes | None) -> bool:
    if not _ALLOWED:
        return False
    h = (host.decode("utf-8", "ignore") if isinstance(host, bytes) else str(host or "")).strip().lower().rstrip(".")
    if not h:
        return False
    for pat in _ALLOWED:
        p = pat.strip().lower().rstrip(".")
        if not p:
            continue
        if h == p or fnmatch.fnmatch(h, p):
            return True
    return False


def install(hosts: list[str]) -> None:
    """启用当前进程的网络白名单（仅在独立子进程 runner_entry 里调用，不影响主服务进程）。"""
    global _INSTALLED, _ALLOWED
    _ALLOWED = tuple(h.strip().lower() for h in hosts if str(h or "").strip())
    if _INSTALLED:
        return
    _INSTALLED = True

    def guarded_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
        if not _host_ok(host):
            allowed = "、".join(_ALLOWED) or "无（未声明任何域名）"
            raise HostBlockedError(f"接入网络围栏拦截：不允许连接 {host}（只许连 {allowed}）")
        return _ORIG_GETADDRINFO(host, port, family, type, proto, flags)

    def guarded_create_connection(address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) and address else ""
        if not _host_ok(host):
            allowed = "、".join(_ALLOWED) or "无（未声明任何域名）"
            raise HostBlockedError(f"接入网络围栏拦截：不允许连接 {host}（只许连 {allowed}）")
        return _ORIG_CREATE_CONN(address, *args, **kwargs)

    socket.getaddrinfo = guarded_getaddrinfo  # type: ignore[assignment]
    socket.create_connection = guarded_create_connection  # type: ignore[assignment]
