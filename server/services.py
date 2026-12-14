# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""代码工程的服务：node 服务、前端 dev、后端 API 这类要一直开着的进程。

清单存在项目的 .yip/services.json：先按项目文件自动认（package.json、Python 入口、Procfile、Makefile、
项目 CLAUDE.md / README 里写的启动命令），主人和队员都能加、改、删。
每个服务跑在一个后台终端会话里（terminal.py 的会话池，会话名 svc-<id>），切项目不停、退出 Yip 时停；
点左栏那一行就打开它的终端页签看日志。端口看它的子进程在监听哪个，监听不到再从输出里认。"""
from __future__ import annotations

import asyncio
import json
import re
import socket
import subprocess
import time
from pathlib import Path

from . import events, terminal

# 两个标记都用 printf 的 %s 拼出来：终端回显的命令行里只有 %s，不会被当成标记
START_MARK = "[yip] 启动\n"
EXIT_MARK = "[yip] 服务退出，退出码 "
STOP_CODES = {129, 130, 137, 143}  # 被 Ctrl-C / 结束信号停掉的，算停了不算出错
_EXIT_RE = re.compile(re.escape(EXIT_MARK.strip()) + r"\s*(-?\d+)")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*\x07|\r")
_PORT_OUT = re.compile(r"(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::\]|\[::1\]):(\d{2,5})|(?i:port|端口)\s*[:=]?\s*(\d{2,5})")
_ERR_LINE = re.compile(r"(?i)\b(?:error|exception|traceback|eaddrinuse|cannot find|failed|fatal)\b|错误|失败")
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,30}$")
_SUBS = ("", "frontend", "web", "app", "client", "backend", "server", "api")


# ---------- 纯计算：从项目文件认启动命令 ----------

def _pm(files: set[str]) -> str:
    if "pnpm-lock.yaml" in files:
        return "pnpm"
    if "yarn.lock" in files:
        return "yarn"
    if "bun.lockb" in files or "bun.lock" in files:
        return "bun"
    return "npm"


def _guess_port(script: str) -> int:
    for pat, port in ((r"\bvite\b", 5173), (r"\bnext\b", 3000), (r"react-scripts", 3000), (r"\bastro\b", 4321),
                      (r"\bnuxt\b", 3000), (r"--port[ =](\d{2,5})", 0), (r"-p[ =]?(\d{2,5})", 0), (r"PORT=(\d{2,5})", 0),
                      (r"(?:\s|:)(\d{4,5})\b", 0)):
        m = re.search(pat, script)
        if m:
            return int(m.group(1)) if port == 0 else port
    return 0


def from_package(pkg: dict, files: set[str], sub: str) -> list[dict]:
    scripts = pkg.get("scripts") or {}
    out = []
    names = {"dev": "开发服务", "start": "启动", "serve": "服务", "preview": "预览"}
    for key in ("dev", "start", "serve"):
        if key not in scripts:
            continue
        pm = _pm(files)
        cmd = f"{pm} run {key}" if pm != "npm" or key != "start" else "npm start"
        out.append({"name": f"{sub + ' ' if sub else ''}{names[key]}", "cmd": cmd, "cwd": sub,
                    "port": _guess_port(str(scripts[key]))})
        if key == "dev":  # 有 dev 就不再列 start / serve，那两个通常是上线用的
            break
    return out


def from_python(texts: dict[str, str], sub: str, *, package: bool, venv: bool) -> list[dict]:
    """texts：文件名 → 内容（只给入口候选：manage.py、main.py、app.py、server.py…）；
    package：这个子目录是 Python 包（有 __init__.py），就从项目根按 包名.模块 起；venv：项目根有 .venv"""
    py = ".venv/bin/python" if venv and (package or not sub) else "python3"
    uv = ".venv/bin/uvicorn" if venv and (package or not sub) else "uvicorn"
    if "manage.py" in texts:
        return [{"name": f"{sub + ' ' if sub else ''}Django", "cmd": f"{py} manage.py runserver", "cwd": "" if package else sub,
                 "port": 8000}]
    for f, t in texts.items():
        mod = f[:-3].replace("/", ".")
        cwd = sub
        if package:
            mod, cwd = f"{sub}.{mod}", ""
        m = re.search(r"^(\w+)\s*=\s*FastAPI\(", t, re.M)
        if m:
            return [{"name": f"{sub + ' ' if sub else ''}API", "cmd": f"{uv} {mod}:{m.group(1)} --reload",
                     "cwd": cwd, "port": 8000}]
        m = re.search(r"^(\w+)\s*=\s*Flask\(", t, re.M)
        if m:
            return [{"name": f"{sub + ' ' if sub else ''}Flask", "cmd": f"flask --app {mod} run", "cwd": cwd, "port": 5000}]
    return []


def from_procfile(text: str) -> list[dict]:
    out = []
    for ln in text.splitlines():
        m = re.match(r"^([A-Za-z][\w-]*)\s*:\s*(.+)$", ln.strip())
        if m:
            out.append({"name": m.group(1), "cmd": m.group(2).strip(), "cwd": "", "port": _guess_port(m.group(2))})
    return out


def from_makefile(text: str) -> list[dict]:
    for t in ("dev", "run", "serve", "start"):
        if re.search(rf"^{t}\s*:", text, re.M):
            return [{"name": f"make {t}", "cmd": f"make {t}", "cwd": "", "port": 0}]
    return []


_DOC_CMD = re.compile(r"`((?:\.?[\w./-]*/)?(?:node|npm run|npm start|pnpm|yarn|bun run|deno run|python3?|uvicorn|flask|go run|cargo run)[^`]*)`")
_DOC_HINT = re.compile(r"服务|启动|运行|起来|server|serve|dev", re.I)


def _name_of(cmd: str, line: str) -> str:
    for word, name in (("联机", "联机服务"), ("后端", "后端"), ("前端", "前端"), ("接口", "接口服务")):
        if word in line:
            return name
    if re.search(r"uvicorn|flask|manage\.py|gunicorn", cmd):
        return "后端"
    if re.search(r"\b(?:dev|vite|serve)\b", cmd):
        return "前端"
    m = re.search(r"([\w-]+)\.(?:js|mjs|ts|py)\b", cmd)
    return m.group(1) if m else "服务"


def from_doc(text: str) -> list[dict]:
    """项目说明里写的启动命令：带「服务 / 启动」字样那一行里反引号包着的命令；[端口] 这类可选参数去掉"""
    out = []
    for ln in text.splitlines():
        if not _DOC_HINT.search(ln):
            continue
        for m in _DOC_CMD.finditer(ln):
            cmd = re.sub(r"\s*\[[^\]]*\]", "", m.group(1)).strip()
            if re.search(r"\b(?:test|--test|build|install|lint)\b", cmd):
                continue
            port = re.search(r"默认\s*(?:端口\s*)?(\d{2,5})|(?:port|端口)\s*(\d{2,5})", ln, re.I)
            name = _name_of(cmd, ln)
            out.append({"name": name, "cmd": cmd, "cwd": "",
                        "port": int(next(g for g in port.groups() if g)) if port else _guess_port(cmd)})
    return out


def slug(name: str, cmd: str, taken: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", cmd.lower()).strip("-")[:24] or "svc"
    sid, n = base, 2
    while sid in taken:
        sid, n = f"{base}-{n}", n + 1
    return sid


def dedupe(found: list[dict]) -> list[dict]:
    """同一个目录里、去掉 --参数 后一样的命令只留第一条（说明文档里写的排在前面）"""
    seen: set[tuple[str, str]] = set()
    out = []
    for x in found:
        k = (x["cwd"], re.sub(r"\s+--?[\w-]+(?:[ =]\S+)?", "", x["cmd"]).strip())
        if k not in seen:
            seen.add(k)
            out.append(x)
    return out[:8]


_WILD = {"*", "0.0.0.0", "[::]", "::"}
# 各家开发服务「听所有网卡」的写法；按命令或 npm 脚本里出现的词认
_LAN_RULES: tuple[tuple[str, str], ...] = (
    (r"\buvicorn\b", "--host 0.0.0.0"),
    (r"\bflask\s+run\b", "--host 0.0.0.0"),
    (r"\bng\s+serve\b", "--host 0.0.0.0"),
    (r"\bwebpack(?:-dev-server|\s+serve)\b", "--host 0.0.0.0"),
    (r"\bnext\s+(?:dev|start)\b", "-H 0.0.0.0"),
    (r"\b(?:vite|astro|nuxt|nuxi|svelte-kit|remix\s+vite:dev)\b", "--host"),
)


def lan_cmd(cmd: str, script: str) -> str:
    """让服务也给局域网用的启动命令；认不出来返回空串。script 是 npm 脚本的原文（不是 npm 脚本就空）"""
    if re.search(r"\bhttp\.server\b", cmd):
        return re.sub(r"--bind\s+\S+", "--bind 0.0.0.0", cmd) if "--bind" in cmd else cmd
    m = re.search(r"\bmanage\.py\s+runserver(?:\s+(\S+))?", cmd)
    if m:
        port = (m.group(1) or "8000").rsplit(":", 1)[-1]
        return cmd[:m.start()] + f"manage.py runserver 0.0.0.0:{port}" + cmd[m.end():]
    target = script or cmd
    flag = next((f for pat, f in _LAN_RULES if re.search(pat, target)), "")
    if not flag:
        return ""
    key = flag.split()[0]
    if not script and key in cmd:  # 自己带了 --host / -H：换成所有网卡
        return re.sub(re.escape(key) + r"(?:[ =](?!-)\S+)?", flag, cmd, count=1)
    if script and re.match(r"npm (?:run|start)\b", cmd):
        return f"{cmd} -- {flag}"
    return f"{cmd} {flag}"


def parse_ports(text: str) -> list[int]:
    out: list[int] = []
    for m in _PORT_OUT.finditer(text):
        p = int(m.group(1) or m.group(2))
        if 80 <= p <= 65535 and p not in out:
            out.append(p)
    return out


def last_run(text: str) -> tuple[str, int | None]:
    """终端输出里最后一次启动之后的那段，以及它退出时的退出码（还在跑、没起过是 None）"""
    clean = _ANSI.sub("", text)
    i = clean.rfind(START_MARK)
    seg = clean[i + len(START_MARK):] if i >= 0 else clean
    m = _EXIT_RE.search(seg)
    return (seg[:m.start()] if m else seg), (int(m.group(1)) if m else None)


def error_line(seg: str) -> str:
    lines = [x.strip() for x in seg.splitlines() if x.strip() and EXIT_MARK not in x]
    hit = [x for x in lines if _ERR_LINE.search(x)]
    pick = (hit or lines or [""])[-1]
    return pick if len(pick) <= 160 else pick[:159] + "…"


# ---------- I/O：清单、进程、端口 ----------

def _file(pp: str) -> Path:
    return Path(pp) / ".yip" / "services.json"


def _read(p: Path, limit: int) -> str:
    try:
        return p.read_text("utf-8", errors="replace")[:limit]
    except OSError:
        return ""


def detect(root: Path) -> list[dict]:
    found: list[dict] = []
    for sub in _SUBS:
        d = root / sub if sub else root
        if not d.is_dir():
            continue
        files = {x.name for x in d.iterdir()} if d.is_dir() else set()
        if "package.json" in files:
            try:
                found += from_package(json.loads(_read(d / "package.json", 200000) or "{}"), files, sub)
            except ValueError:
                pass
        cands = [f for f in ("manage.py", "main.py", "app.py", "server.py", "api.py") if f in files]
        if (d / "app" / "main.py").is_file():
            cands.append("app/main.py")
        if cands:
            found += from_python({f: _read(d / f, 60000) for f in cands}, sub,
                                 package=bool(sub) and "__init__.py" in files, venv=(root / ".venv").is_dir())
    found += from_procfile(_read(root / "Procfile", 20000))
    found += from_makefile(_read(root / "Makefile", 40000))
    docs: list[dict] = []
    for doc in ("CLAUDE.md", "AGENTS.md", "README.md"):
        docs += from_doc(_read(root / doc, 60000))
    found = docs + found
    if not found:
        for f in ("server.js", "app.js", "index.js", "server.mjs"):
            if "listen(" in _read(root / f, 200000):
                found.append({"name": "服务", "cmd": f"node {f}", "cwd": "", "port": 0})
                break
    return dedupe(found)


def load(pp: str) -> dict:
    try:
        d = json.loads(_file(pp).read_text("utf-8"))
    except (OSError, ValueError):
        d = {}
    return {"services": list(d.get("services") or []), "removed": list(d.get("removed") or []),
            "scanned": bool(d.get("scanned"))}


def save(pp: str, d: dict) -> None:
    f = _file(pp)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(d, ensure_ascii=False, indent=2), "utf-8")
    events.publish("services", {"path": pp})


def listing(pp: str) -> dict:
    """清单：第一次看时按项目文件认一遍；之后只补新认出来、主人没删过的"""
    d = load(pp)
    have = {(x["cwd"], x["cmd"]) for x in d["services"]}
    removed = {tuple(x) for x in d["removed"]}
    added = False
    for x in detect(Path(pp)):
        if (x["cwd"], x["cmd"]) in have or (x["cwd"], x["cmd"]) in removed:
            continue
        x = {**x, "id": slug(x["name"], x["cmd"], {s["id"] for s in d["services"]}), "auto": True}
        d["services"].append(x)
        added = True
    if added or not d["scanned"]:
        d["scanned"] = True
        save(pp, d)
    return d


def upsert(pp: str, item: dict) -> dict:
    d = listing(pp)
    cmd = str(item.get("cmd") or "").strip()
    if not cmd:
        raise ValueError("写一下启动命令")
    cwd = str(item.get("cwd") or "").strip().strip("/")
    if cwd and (".." in Path(cwd).parts or not (Path(pp) / cwd).is_dir()):
        raise ValueError("目录不在项目里")
    name = str(item.get("name") or "").strip()[:20] or cmd.split()[-1][:20]
    port = int(item.get("port") or 0)
    sid = str(item.get("id") or "")
    cur = next((s for s in d["services"] if s["id"] == sid), None)
    if cur:
        cur.update(name=name, cmd=cmd, cwd=cwd, port=port)
    else:
        cur = {"id": slug(name, cmd, {s["id"] for s in d["services"]}), "name": name, "cmd": cmd, "cwd": cwd,
               "port": port, "auto": False}
        d["services"].append(cur)
    save(pp, d)
    return cur


def remove(pp: str, sid: str) -> None:
    d = listing(pp)
    hit = next((s for s in d["services"] if s["id"] == sid), None)
    if not hit:
        raise ValueError("没有这个服务")
    d["services"] = [s for s in d["services"] if s["id"] != sid]
    if hit.get("auto"):
        d["removed"].append([hit["cwd"], hit["cmd"]])
    save(pp, d)


def _sid(sid: str) -> str:
    return terminal.SERVICE_PREFIX + sid


def _descendants(pid: int) -> list[dict]:
    if pid <= 0:
        return []
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid=,comm="], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    kids: dict[int, list[tuple[int, str]]] = {}
    for ln in out.splitlines():
        parts = ln.split(None, 2)
        if len(parts) >= 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append((int(parts[0]), parts[2] if len(parts) > 2 else ""))
    res, stack = [], [pid]
    while stack:
        for c, comm in kids.get(stack.pop(), []):
            res.append({"pid": c, "comm": comm})
            stack.append(c)
    return res


def _binds(pids: list[int]) -> dict[int, set[str]]:
    """这些进程在听哪些端口、各听在哪个地址上（* 表示所有网卡）"""
    if not pids:
        return {}
    try:
        out = subprocess.run(["lsof", "-nP", "-a", "-iTCP", "-sTCP:LISTEN", "-p", ",".join(map(str, pids)), "-Fn"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return {}
    got: dict[int, set[str]] = {}
    for ln in out.splitlines():
        m = re.match(r"^n(.*):(\d+)$", ln)
        if m:
            got.setdefault(int(m.group(2)), set()).add(m.group(1))
    return got


_IP: dict[str, float | str] = {"ip": "", "at": 0.0}


def _private(ip: str) -> bool:
    """只认局域网段：代理软件的虚拟网卡（比如 28.0.0.1、198.18.x）不算"""
    parts = ip.split(".")
    if len(parts) != 4 or not all(x.isdigit() for x in parts):
        return False
    a, b = int(parts[0]), int(parts[1])
    return a == 10 or (a == 172 and 16 <= b <= 31) or (a == 192 and b == 168)


def lan_ip() -> str:
    """这台电脑在局域网里的地址（先 Wi-Fi / 有线网卡，再看默认出口）；换网络会变，缓存 30 秒"""
    if time.monotonic() - float(_IP["at"]) < 30:
        return str(_IP["ip"])
    found = ""
    for nic in ("en0", "en1", "en2"):
        try:
            ip = subprocess.run(["ipconfig", "getifaddr", nic], capture_output=True, text=True, timeout=2).stdout.strip()
        except (OSError, subprocess.TimeoutExpired):
            ip = ""
        if _private(ip):
            found = ip
            break
    if not found:
        try:  # UDP 只选路由不发包
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as so:
                so.connect(("10.255.255.255", 1))
                ip = so.getsockname()[0]
            found = ip if _private(ip) else ""
        except OSError:
            found = ""
    _IP.update(ip=found, at=time.monotonic())
    return found


def who_listens(port: int) -> dict | None:
    """端口被谁占着：{pid, name}"""
    if not port:
        return None
    try:
        out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    pid, name = 0, ""
    for ln in out.splitlines():
        if ln.startswith("p") and not pid:
            pid = int(ln[1:])
        elif ln.startswith("c") and not name:
            name = ln[1:]
    return {"pid": pid, "name": name} if pid else None


def state(pp: str, svc: dict) -> dict:
    """一个服务此刻的样子：running / stopped / error，端口，出错那一行，局域网地址"""
    sess = terminal.find_session(pp, _sid(svc["id"]))
    if sess is None:
        return {**svc, "status": "stopped", "ports": [], "error": "", "session": "", "lan_url": "", "local_only": False,
                "can_lan": bool(lan_cmd(svc["cmd"], _script_of(pp, svc)))}
    procs = _descendants(terminal.shell_pid(sess))
    seg, code = last_run(terminal.output(sess))
    running = bool(procs) and code is None
    binds = _binds([p["pid"] for p in procs]) if running else {}
    ports = list(binds)
    if running and not ports:
        ports = [p for p in parse_ports(seg) if p == svc.get("port")] or parse_ports(seg)[:1]
    status = "running" if running else ("error" if code is not None and code != 0 and code not in STOP_CODES else "stopped")
    # 听在所有网卡上才给局域网地址；只听本机的标出来，界面上给「让局域网访问」
    wild = next((pt for pt in ports if binds.get(pt, set()) & _WILD), 0)
    ip = lan_ip() if wild else ""
    return {**svc, "status": status, "ports": ports[:3], "error": error_line(seg) if status == "error" else "",
            "session": _sid(svc["id"]), "lan_url": f"http://{ip}:{wild}" if ip else "",
            "local_only": bool(binds) and not wild, "can_lan": bool(lan_cmd(svc["cmd"], _script_of(pp, svc)))}


def overview(pp: str) -> list[dict]:
    return [state(pp, s) for s in listing(pp)["services"]]


def _get(pp: str, sid: str) -> dict:
    hit = next((s for s in listing(pp)["services"] if s["id"] == sid), None)
    if not hit:
        raise ValueError("没有这个服务")
    return hit


def _script_of(pp: str, svc: dict) -> str:
    m = re.match(r"(?:npm|pnpm|yarn|bun)(?: run)? (\S+)$", svc["cmd"].strip())
    if not m:
        return ""
    try:
        pkg = json.loads((Path(pp) / svc["cwd"] / "package.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str((pkg.get("scripts") or {}).get(m.group(1)) or "")


def run_cmd(pp: str, svc: dict) -> str:
    """实际敲进终端的命令：开了局域网访问就补上听所有网卡的参数"""
    return (svc.get("lan") and lan_cmd(svc["cmd"], _script_of(pp, svc))) or svc["cmd"]


async def set_lan(pp: str, sid: str, on: bool) -> dict:
    """让局域网访问 / 只给本机：记在清单里，在跑的话重启一次才生效"""
    d = listing(pp)
    svc = next((s for s in d["services"] if s["id"] == sid), None)
    if not svc:
        raise ValueError("没有这个服务")
    if on and not lan_cmd(svc["cmd"], _script_of(pp, svc)):
        raise ValueError("认不出这条命令怎么改，要在启动命令里让它监听 0.0.0.0")
    svc["lan"] = on
    if not on:
        svc.pop("lan", None)
    save(pp, d)
    if state(pp, svc)["status"] == "running":
        return await restart(pp, sid)
    return state(pp, svc)


async def start(pp: str, sid: str) -> dict:
    svc = _get(pp, sid)
    cur = await asyncio.to_thread(state, pp, svc)
    if cur["status"] == "running":
        return {"ok": True, **cur}
    busy = await asyncio.to_thread(who_listens, int(svc.get("port") or 0))
    if busy:
        return {"ok": False, "busy": {**busy, "port": svc["port"]}, **cur}
    cwd = Path(pp) / svc["cwd"] if svc["cwd"] else Path(pp)
    sess = terminal.ensure_session(pp, _sid(sid), cwd, svc["cwd"], asyncio.get_running_loop())
    started, exited = START_MARK.split("] ", 1)[1].strip(), EXIT_MARK.split("] ", 1)[1].strip()
    # 先 clear：日志页签里只留服务自己的输出，不留这行包装命令的回显
    await terminal.send(sess, f"clear; printf '[yip] %s\\n' {started}; {run_cmd(pp, svc)}; printf '\\n[yip] %s %s\\n' {exited} $?\n")
    events.publish("services", {"path": pp})
    for _ in range(30):  # 等它起来或者挂掉，最多 3 秒；慢的界面轮询接着看
        await asyncio.sleep(0.1)
        cur = await asyncio.to_thread(state, pp, svc)
        if cur["ports"] or cur["status"] == "error":
            break
    events.publish("services", {"path": pp})  # 起来了（或挂了）再告诉界面一次，刚敲下命令那一刻进程还没出来
    return {"ok": cur["status"] != "error", **cur}


async def stop(pp: str, sid: str) -> dict:
    import os
    import signal
    svc = _get(pp, sid)
    sess = terminal.find_session(pp, _sid(sid))
    if sess is None:
        return {"ok": True, **(await asyncio.to_thread(state, pp, svc))}
    await terminal.send(sess, "\x03")
    shell = terminal.shell_pid(sess)
    for sig in (None, signal.SIGTERM, signal.SIGKILL):
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if not await asyncio.to_thread(_descendants, shell):
                break
            await asyncio.sleep(0.1)
        else:
            if sig is None:
                continue
        procs = await asyncio.to_thread(_descendants, shell)
        if not procs:
            break
        if sig is not None:
            for p in procs:
                try:
                    os.kill(p["pid"], sig)
                except OSError:
                    pass
    events.publish("services", {"path": pp})
    return {"ok": True, **(await asyncio.to_thread(state, pp, svc))}


async def restart(pp: str, sid: str) -> dict:
    await stop(pp, sid)
    return await start(pp, sid)


def kill_port_owner(pid: int, port: int) -> None:
    """主人点了「结束它」：只结束真在监听这个端口的那个进程"""
    import os
    import signal
    owner = who_listens(port)
    if not owner or owner["pid"] != pid:
        raise ValueError("这个端口已经没人占了")
    os.kill(pid, signal.SIGTERM)


def log_tail(pp: str, sid: str, lines: int) -> str:
    sess = terminal.find_session(pp, _sid(sid))
    if sess is None:
        return ""
    seg, _ = last_run(terminal.output(sess))
    return "\n".join(seg.splitlines()[-lines:])


def any_running(pp: str) -> bool:
    return any(state(pp, s)["status"] == "running" for s in load(pp)["services"])
