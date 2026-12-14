"""目录工作台集成终端：按（项目路径，会话 id）保活的跨平台 PTY 会话池与输出环形缓冲。"""
from __future__ import annotations

import asyncio
import atexit
import codecs
import collections
import contextlib
import dataclasses
import os
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from . import project
from .tools import shell as t_shell

router = APIRouter()

MAX_SESSIONS_PER_PROJECT = 4
MAX_BUF_LINES = 2000
MAX_BUF_BYTES = 256 * 1024
SID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

SessionKey = tuple[str, str]
SERVICE_PREFIX = "svc-"


class TerminalUnavailableError(RuntimeError):
    """当前平台缺少可用终端驱动时抛出。"""


class SessionLimitError(RuntimeError):
    """单个项目的并发终端会话数达到上限时抛出。"""


# ---------- 纯计算层：参数校验与输出环形缓冲 ----------


def _clamp(val: int | None, default: int, lo: int, hi: int) -> int:
    try:
        n = int(val if val is not None else default)
    except (TypeError, ValueError):
        n = default
    return max(lo, min(n, hi))


def validate_session_id(raw: str) -> str:
    sid = (raw or "").strip()
    if not SID_RE.match(sid):
        raise ValueError("终端会话标识无效")
    return sid


@dataclasses.dataclass
class OutputBuffer:
    chunks: collections.deque[tuple[str, int, int]]
    total_bytes: int
    total_lines: int


def new_output_buffer() -> OutputBuffer:
    return OutputBuffer(chunks=collections.deque(), total_bytes=0, total_lines=0)


def _trim_oversized_text(text: str, max_bytes: int, max_lines: int) -> str:
    raw = text.encode("utf-8", "replace")
    if len(raw) > max_bytes:
        text = raw[-max_bytes:].decode("utf-8", "ignore")
    lines = text.splitlines(keepends=True)
    if len(lines) > max_lines:
        text = "".join(lines[-max_lines:])
    return text


def append_output(buf: OutputBuffer, text: str, max_bytes: int, max_lines: int) -> None:
    if not text:
        return
    piece = _trim_oversized_text(text, max_bytes, max_lines)
    b_len = len(piece.encode("utf-8", "replace"))
    l_cnt = piece.count("\n")
    buf.chunks.append((piece, b_len, l_cnt))
    buf.total_bytes += b_len
    buf.total_lines += l_cnt
    while len(buf.chunks) > 1 and (buf.total_bytes > max_bytes or buf.total_lines > max_lines):
        _, old_b, old_l = buf.chunks.popleft()
        buf.total_bytes -= old_b
        buf.total_lines -= old_l


def dump_output(buf: OutputBuffer) -> str:
    return "".join(chunk for chunk, _, _ in buf.chunks)


# ---------- I/O 层：PTY 会话池与进程组生命周期 ----------


@dataclasses.dataclass
class TerminalSession:
    key: SessionKey
    cwd: Path
    sub_dir: str
    cols: int
    rows: int
    created_at: float
    buffer: OutputBuffer
    clients: set[asyncio.Queue[str | None]]
    closed: bool
    kind: str
    master_fd: int
    proc: subprocess.Popen[bytes] | None
    pgid: int
    loop: asyncio.AbstractEventLoop | None
    win_proc: Any
    win_task: asyncio.Task[None] | None


_POOL: dict[SessionKey, TerminalSession] = {}
_POOL_LOCK = threading.Lock()


def _pgid_alive(pgid: int) -> bool:
    if pgid <= 0 or sys.platform == "win32":
        return False
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _session_alive(sess: TerminalSession) -> bool:
    if sess.closed:
        return False
    if sess.kind == "unix":
        return sess.proc is not None and sess.proc.poll() is None
    return sess.win_proc is not None and bool(sess.win_proc.isalive())


def _fanout_chunk(sess: TerminalSession, text: str) -> None:
    append_output(sess.buffer, text, MAX_BUF_BYTES, MAX_BUF_LINES)
    for qu in list(sess.clients):
        with contextlib.suppress(asyncio.QueueFull):
            qu.put_nowait(text)


def _detach_unix_fd(sess: TerminalSession) -> None:
    fd = sess.master_fd
    if fd < 0:
        return
    sess.master_fd = -1
    if sess.loop is not None:
        with contextlib.suppress(Exception):
            sess.loop.remove_reader(fd)
    with contextlib.suppress(OSError):
        os.close(fd)


def _mark_session_eof(sess: TerminalSession) -> None:
    with _POOL_LOCK:
        if _POOL.get(sess.key) is sess:
            _POOL.pop(sess.key, None)
        sess.closed = True
    _detach_unix_fd(sess)
    for qu in list(sess.clients):
        with contextlib.suppress(asyncio.QueueFull):
            qu.put_nowait(None)


def _spawn_unix_session(
    key: SessionKey,
    cwd: Path,
    sub_dir: str,
    cols: int,
    rows: int,
    loop: asyncio.AbstractEventLoop,
) -> TerminalSession:
    import fcntl
    import pty
    import struct
    import termios

    master_fd, slave_fd = pty.openpty()
    with contextlib.suppress(OSError):
        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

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

    def _preexec() -> None:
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
    try:
        pgid = os.getpgid(proc.pid)
    except OSError:
        pgid = proc.pid

    sess = TerminalSession(
        key=key,
        cwd=cwd,
        sub_dir=sub_dir,
        cols=cols,
        rows=rows,
        created_at=time.time(),
        buffer=new_output_buffer(),
        clients=set(),
        closed=False,
        kind="unix",
        master_fd=master_fd,
        proc=proc,
        pgid=pgid,
        loop=loop,
        win_proc=None,
        win_task=None,
    )
    decoder = codecs.getincrementaldecoder("utf-8")("replace")

    def _on_read() -> None:
        if sess.master_fd < 0:
            return
        try:
            data = os.read(sess.master_fd, 4096)
        except BlockingIOError:
            return
        except OSError:
            data = b""
        if not data:
            tail = decoder.decode(b"", final=True)
            if tail:
                _fanout_chunk(sess, tail)
            _mark_session_eof(sess)
            return
        text = decoder.decode(data, final=False)
        if text:
            _fanout_chunk(sess, text)

    loop.add_reader(master_fd, _on_read)
    return sess


def _load_winpty() -> Any:
    try:
        from winpty import PtyProcess  # type: ignore[import-not-found]
    except ImportError as e:
        raise TerminalUnavailableError("Windows 集成终端需要安装 pywinpty（pip install pywinpty），请先用系统终端打开目录") from e
    return PtyProcess


async def _run_windows_pty(ws: WebSocket | None, cwd: Path, init_cols: int, init_rows: int) -> None:
    """保留给跨平台降级单测的入口，验证未安装 pywinpty 时抛出友好提示。"""
    PtyProcess = _load_winpty()
    if ws is None:
        return
    shell_bin = os.environ.get("COMSPEC") or "powershell.exe"
    proc = PtyProcess.spawn([shell_bin], cwd=str(cwd), dimensions=(init_rows, init_cols))
    with contextlib.suppress(Exception):
        proc.close(force=True)


def _spawn_windows_session(
    key: SessionKey,
    cwd: Path,
    sub_dir: str,
    cols: int,
    rows: int,
    loop: asyncio.AbstractEventLoop,
) -> TerminalSession:
    PtyProcess = _load_winpty()
    shell_bin = os.environ.get("COMSPEC") or "powershell.exe"
    wproc = PtyProcess.spawn([shell_bin], cwd=str(cwd), dimensions=(rows, cols))
    sess = TerminalSession(
        key=key,
        cwd=cwd,
        sub_dir=sub_dir,
        cols=cols,
        rows=rows,
        created_at=time.time(),
        buffer=new_output_buffer(),
        clients=set(),
        closed=False,
        kind="win",
        master_fd=-1,
        proc=None,
        pgid=0,
        loop=loop,
        win_proc=wproc,
        win_task=None,
    )

    async def _win_reader() -> None:
        while not sess.closed and wproc.isalive():
            try:
                chunk = await asyncio.to_thread(wproc.read, 4096)
            except Exception:
                break
            if not chunk:
                break
            _fanout_chunk(sess, chunk)
        _mark_session_eof(sess)

    sess.win_task = loop.create_task(_win_reader())
    return sess


def _prune_dead_locked(project_key: str) -> list[TerminalSession]:
    dead: list[TerminalSession] = []
    for k, s in list(_POOL.items()):
        if k[0] == project_key and not _session_alive(s):
            _POOL.pop(k, None)
            s.closed = True
            dead.append(s)
    return dead


def _get_or_create_session(
    project_key: str,
    session_id: str,
    cwd: Path,
    sub_dir: str,
    cols: int,
    rows: int,
    loop: asyncio.AbstractEventLoop,
) -> TerminalSession:
    key = (project_key, session_id)
    with _POOL_LOCK:
        dead = _prune_dead_locked(project_key)
        existing = _POOL.get(key)
        if existing is not None:
            for d in dead:
                _detach_unix_fd(d)
            return existing
        # 服务（svc- 开头，services.py 管）不占终端名额
        live_count = sum(1 for k in _POOL if k[0] == project_key and not k[1].startswith(SERVICE_PREFIX))
        if not session_id.startswith(SERVICE_PREFIX) and live_count >= MAX_SESSIONS_PER_PROJECT:
            for d in dead:
                _detach_unix_fd(d)
            raise SessionLimitError(f"每个项目最多开 {MAX_SESSIONS_PER_PROJECT} 个终端")

    for d in dead:
        _detach_unix_fd(d)

    if sys.platform == "win32":
        created = _spawn_windows_session(key, cwd, sub_dir, cols, rows, loop)
    else:
        created = _spawn_unix_session(key, cwd, sub_dir, cols, rows, loop)

    race_winner: TerminalSession | None = None
    with _POOL_LOCK:
        cur = _POOL.get(key)
        if cur is not None and _session_alive(cur):
            race_winner = cur
        else:
            _POOL[key] = created
    if race_winner is not None:
        _terminate_session_sync(created)
        return race_winner
    return created


def _signal_pgid(pgid: int, sig: int) -> None:
    if pgid <= 0:
        return
    with contextlib.suppress(OSError):
        os.killpg(pgid, sig)


def _kill_unix_proc_sync(proc: subprocess.Popen[bytes], pgid: int) -> None:
    # 终端内拉起的服务（如 http.server）与登录 shell 同属一个进程组，必须等待整个进程组清空再返回
    _signal_pgid(pgid, signal.SIGHUP)
    _signal_pgid(pgid, signal.SIGTERM)
    deadline = time.monotonic() + 0.6
    while time.monotonic() < deadline:
        if proc.poll() is not None and not _pgid_alive(pgid):
            break
        time.sleep(0.03)
    if proc.poll() is None or _pgid_alive(pgid):
        _signal_pgid(pgid, signal.SIGKILL)
        with contextlib.suppress(Exception):
            proc.kill()
    with contextlib.suppress(Exception):
        proc.wait(timeout=0.5)


def _terminate_session_sync(sess: TerminalSession) -> None:
    sess.closed = True
    _detach_unix_fd(sess)
    for qu in list(sess.clients):
        with contextlib.suppress(asyncio.QueueFull):
            qu.put_nowait(None)
    if sess.win_task is not None:
        sess.win_task.cancel()
    if sess.kind == "unix" and sess.proc is not None:
        _kill_unix_proc_sync(sess.proc, sess.pgid)
        return
    if sess.kind == "win" and sess.win_proc is not None:
        with contextlib.suppress(Exception):
            sess.win_proc.close(force=True)


async def _write_input(sess: TerminalSession, text: str) -> None:
    if not text or sess.closed:
        return
    if sess.kind == "unix":
        if sess.master_fd >= 0:
            with contextlib.suppress(OSError):
                os.write(sess.master_fd, text.encode("utf-8"))
        return
    if sess.win_proc is not None:
        with contextlib.suppress(Exception):
            await asyncio.to_thread(sess.win_proc.write, text)


def _resize_session(sess: TerminalSession, cols: int, rows: int) -> None:
    if sess.closed or (sess.cols == cols and sess.rows == rows):
        return
    sess.cols = cols
    sess.rows = rows
    if sess.kind == "unix" and sess.master_fd >= 0:
        import fcntl
        import struct
        import termios

        with contextlib.suppress(OSError):
            fcntl.ioctl(sess.master_fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        return
    if sess.win_proc is not None:
        with contextlib.suppress(Exception):
            sess.win_proc.setwinsize(rows, cols)


# ---------- 给 services.py 用的公开入口 ----------


def ensure_session(project_key: str, session_id: str, cwd: Path, sub_dir: str,
                   loop: asyncio.AbstractEventLoop) -> TerminalSession:
    return _get_or_create_session(project_key, session_id, cwd, sub_dir, 120, 32, loop)


def find_session(project_key: str, session_id: str) -> TerminalSession | None:
    with _POOL_LOCK:
        s = _POOL.get((project_key, session_id))
    return s if s is not None and _session_alive(s) else None


async def send(sess: TerminalSession, text: str) -> None:
    await _write_input(sess, text)


def output(sess: TerminalSession) -> str:
    return dump_output(sess.buffer)


def service_projects() -> list[str]:
    with _POOL_LOCK:
        return sorted({k[0] for k, v in _POOL.items() if k[1].startswith(SERVICE_PREFIX) and not v.closed})


def shell_pid(sess: TerminalSession) -> int:
    return sess.proc.pid if sess.proc is not None else 0


def list_sessions(project_key: str) -> list[dict]:
    with _POOL_LOCK:
        dead = _prune_dead_locked(project_key)
        items = [s for k, s in _POOL.items() if k[0] == project_key]
    for d in dead:
        _detach_unix_fd(d)
    items.sort(key=lambda s: s.created_at)
    return [
        {
            "session_id": s.key[1],
            "sub_dir": s.sub_dir,
            "created_at": int(s.created_at * 1000),
        }
        for s in items
    ]


async def close_session(project_key: str, session_id: str) -> bool:
    with _POOL_LOCK:
        sess = _POOL.pop((project_key, session_id), None)
    if sess is None:
        return False
    await asyncio.to_thread(_terminate_session_sync, sess)
    return True


async def close_project(raw_path: str) -> int:
    try:
        key = str(project.resolve_project(raw_path))
    except ValueError:
        key = str(Path(os.path.expanduser(raw_path)).resolve()) if raw_path else ""
    if not key:
        return 0
    with _POOL_LOCK:
        targets = [_POOL.pop(k) for k in list(_POOL) if k[0] == key]
    if not targets:
        return 0
    await asyncio.gather(*(asyncio.to_thread(_terminate_session_sync, s) for s in targets))
    return len(targets)


async def shutdown() -> None:
    with _POOL_LOCK:
        targets = list(_POOL.values())
        _POOL.clear()
    if not targets:
        return
    await asyncio.gather(*(asyncio.to_thread(_terminate_session_sync, s) for s in targets))


def _shutdown_all_sync() -> None:
    with _POOL_LOCK:
        targets = list(_POOL.values())
        _POOL.clear()
    for s in targets:
        with contextlib.suppress(Exception):
            _terminate_session_sync(s)


atexit.register(_shutdown_all_sync)


# ---------- 路由接口（统一挂载于 /api/projects/*，自动复用 TokenGuard Origin 校验） ----------


@router.get("/api/projects/terminals")
async def get_project_terminals(path: str = ""):
    try:
        root = project.resolve_project(path)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    return {"sessions": [x for x in list_sessions(str(root)) if not x["session_id"].startswith(SERVICE_PREFIX)]}


@router.post("/api/projects/terminal/close")
async def close_project_terminal(body: dict):
    try:
        root = project.resolve_project(str(body.get("path") or ""))
        sid = validate_session_id(str(body.get("session_id") or ""))
    except ValueError as e:
        raise HTTPException(400, str(e)) from e
    closed = await close_session(str(root), sid)
    return {"ok": True, "closed": closed}


async def _pump_ws_output(ws: WebSocket, client_q: asyncio.Queue[str | None]) -> None:
    try:
        while True:
            chunk = await client_q.get()
            if chunk is None:
                with contextlib.suppress(Exception):
                    await ws.send_json({"type": "exit"})
                return
            await ws.send_json({"type": "output", "data": chunk})
    except (WebSocketDisconnect, RuntimeError):
        return


async def _pump_ws_input(ws: WebSocket, sess: TerminalSession) -> None:
    try:
        while True:
            msg = await ws.receive_json()
            kind = msg.get("type")
            if kind == "input":
                await _write_input(sess, str(msg.get("data") or ""))
            elif kind == "resize":
                c = _clamp(msg.get("cols"), 100, 20, 300)
                r = _clamp(msg.get("rows"), 24, 5, 120)
                _resize_session(sess, c, r)
    except (WebSocketDisconnect, RuntimeError):
        return


@router.websocket("/api/projects/terminal")
async def project_terminal_ws(
    ws: WebSocket,
    path: str = "",
    sid: str = "",
    sub: str = "",
    cols: int = 100,
    rows: int = 24,
):
    try:
        root = project.resolve_project(path)
        cwd = project.safe_dir(root, sub) if sub else root
        session_id = validate_session_id(sid)
    except ValueError as e:
        await ws.close(code=4400, reason=str(e))
        return

    await ws.accept()
    init_cols = _clamp(cols, 100, 20, 300)
    init_rows = _clamp(rows, 24, 5, 120)
    loop = asyncio.get_running_loop()

    try:
        sess = _get_or_create_session(str(root), session_id, cwd, sub.strip().strip("/"), init_cols, init_rows, loop)
    except SessionLimitError as e:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "output", "data": f"\r\n[{e}]\r\n"})
            await ws.close(code=4429)
        return
    except TerminalUnavailableError as e:
        with contextlib.suppress(Exception):
            await ws.send_json({"type": "output", "data": f"\r\n[{e}]\r\n"})
            await ws.close(code=1011)
        return

    # 同一事件循环无 await 区间内先快照缓冲再挂订阅队列，保证回放与实时输出零丢失、零重复
    replay = dump_output(sess.buffer)
    client_q: asyncio.Queue[str | None] = asyncio.Queue(maxsize=2048)
    sess.clients.add(client_q)
    _resize_session(sess, init_cols, init_rows)

    try:
        if replay:
            await ws.send_json({"type": "output", "data": replay})
        if sess.closed:
            await ws.send_json({"type": "exit"})
            return
        send_t = asyncio.create_task(_pump_ws_output(ws, client_q))
        recv_t = asyncio.create_task(_pump_ws_input(ws, sess))
        done, pending = await asyncio.wait({send_t, recv_t}, return_when=asyncio.FIRST_COMPLETED)
        for d in done:
            with contextlib.suppress(Exception):
                d.result()
        for t in pending:
            t.cancel()
        for t in pending:
            with contextlib.suppress(BaseException):
                await t
    except WebSocketDisconnect:
        pass
    finally:
        sess.clients.discard(client_q)
