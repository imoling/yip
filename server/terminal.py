"""目录工作台集成终端：跨平台驱动层（Unix 走 pty，Windows 走 pywinpty ConPTY，缺省给出友好降级提示）。"""
from __future__ import annotations

import asyncio
import codecs
import contextlib
import os
import subprocess
import sys
from pathlib import Path

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from . import project
from .tools import shell as t_shell

router = APIRouter()


class TerminalUnavailableError(RuntimeError):
    """当前平台缺少可用终端驱动时抛出。"""


def _clamp(val: int | None, default: int, lo: int, hi: int) -> int:
    try:
        n = int(val or default)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(n, hi))


async def _run_unix_pty(ws: WebSocket, cwd: Path, init_cols: int, init_rows: int) -> None:
    import fcntl
    import pty
    import signal
    import struct
    import termios

    master_fd, slave_fd = pty.openpty()
    with contextlib.suppress(OSError):
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", init_rows, init_cols, 0, 0))

    shell_bin = os.environ.get("SHELL") or "/bin/zsh"
    lang = os.environ.get("LANG") or "en_US.UTF-8"
    env = {
        **os.environ,
        "PATH": t_shell.login_path(),
        "TERM": "xterm-256color",
        "COLORTERM": "truecolor",
        "LANG": lang,
        "LC_CTYPE": os.environ.get("LC_CTYPE") or lang,
    }

    def _preexec():
        os.setsid()
        fcntl.ioctl(slave_fd, termios.TIOCSCTTY, 0)

    proc = subprocess.Popen(
        [shell_bin, "-l"],
        cwd=str(cwd),
        env=env,
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        preexec_fn=_preexec,
        close_fds=True,
    )
    os.close(slave_fd)
    os.set_blocking(master_fd, False)

    loop = asyncio.get_running_loop()
    out_q: asyncio.Queue[str | None] = asyncio.Queue()
    decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def _on_read():
        try:
            data = os.read(master_fd, 4096)
            if not data:
                tail = decoder.decode(b"", final=True)
                if tail:
                    out_q.put_nowait(tail)
                out_q.put_nowait(None)
            else:
                text = decoder.decode(data, final=False)
                if text:
                    out_q.put_nowait(text)
        except OSError:
            out_q.put_nowait(None)

    loop.add_reader(master_fd, _on_read)

    async def sender():
        while True:
            chunk = await out_q.get()
            if chunk is None:
                break
            await ws.send_json({"type": "output", "data": chunk})

    async def receiver():
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "input":
                raw = str(msg.get("data") or "").encode("utf-8")
                if raw:
                    os.write(master_fd, raw)
            elif kind == "resize":
                c = _clamp(msg.get("cols"), 100, 20, 300)
                r = _clamp(msg.get("rows"), 24, 5, 120)
                with contextlib.suppress(OSError):
                    fcntl.ioctl(master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", r, c, 0, 0))

    send_t = asyncio.create_task(sender())
    recv_t = asyncio.create_task(receiver())
    try:
        _, pending = await asyncio.wait({send_t, recv_t}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
    except WebSocketDisconnect:
        pass
    finally:
        loop.remove_reader(master_fd)
        with contextlib.suppress(OSError):
            os.close(master_fd)
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                os.killpg(os.getpgid(proc.pid), signal.SIGHUP)
            with contextlib.suppress(Exception):
                proc.terminate()
                proc.wait(timeout=1.5)
            if proc.poll() is None:
                with contextlib.suppress(OSError):
                    proc.kill()


async def _run_windows_pty(ws: WebSocket, cwd: Path, init_cols: int, init_rows: int) -> None:
    try:
        from winpty import PtyProcess  # type: ignore[import-not-found]
    except ImportError as e:
        raise TerminalUnavailableError("Windows 集成终端需要安装 pywinpty（pip install pywinpty），请先用系统终端打开目录") from e

    shell_bin = os.environ.get("COMSPEC") or "powershell.exe"
    proc = PtyProcess.spawn([shell_bin], cwd=str(cwd), dimensions=(init_rows, init_cols))

    async def sender():
        while proc.isalive():
            try:
                chunk = await asyncio.to_thread(proc.read, 4096)
            except EOFError:
                break
            except Exception:
                break
            if not chunk:
                break
            await ws.send_json({"type": "output", "data": chunk})

    async def receiver():
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "input":
                data = str(msg.get("data") or "")
                if data:
                    await asyncio.to_thread(proc.write, data)
            elif kind == "resize":
                c = _clamp(msg.get("cols"), 100, 20, 300)
                r = _clamp(msg.get("rows"), 24, 5, 120)
                with contextlib.suppress(Exception):
                    proc.setwinsize(r, c)

    send_t = asyncio.create_task(sender())
    recv_t = asyncio.create_task(receiver())
    try:
        _, pending = await asyncio.wait({send_t, recv_t}, return_when=asyncio.FIRST_COMPLETED)
        for t in pending:
            t.cancel()
    except WebSocketDisconnect:
        pass
    finally:
        with contextlib.suppress(Exception):
            proc.close(force=True)


@router.websocket("/api/projects/terminal")
async def project_terminal_ws(ws: WebSocket, path: str = "", sub: str = "", cols: int = 100, rows: int = 24):
    """目录工作台集成终端：基于本机 PTY 驱动真实登录 shell，cwd 锁在当前项目目录或指定子目录。"""
    try:
        root = project.resolve_project(path)
        cwd = project.safe_dir(root, sub) if sub else root
    except ValueError as e:
        await ws.close(code=4400, reason=str(e))
        return

    await ws.accept()
    init_cols = _clamp(cols, 100, 20, 300)
    init_rows = _clamp(rows, 24, 5, 120)
    try:
        if sys.platform == "win32":
            await _run_windows_pty(ws, cwd, init_cols, init_rows)
        else:
            await _run_unix_pty(ws, cwd, init_cols, init_rows)
    except TerminalUnavailableError as e:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "output", "data": f"\r\n[提示] {e}\r\n"})
            await ws.close(code=1000, reason=str(e))
