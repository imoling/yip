# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""自定义接入子进程入口：先装好 hosts 网络围栏，再以独立脚本模式执行 data/adapters/<id>/run.py。

支持两种拉起方式：
1. 源码环境：python -m server.caps.runner_entry <adapter_dir> <cap> [args...]
2. 打包环境：iml-yip-server --run-cap-adapter <adapter_dir> <cap> [args...]
"""
from __future__ import annotations

import json
import os
import runpy
import sys
import traceback
from pathlib import Path

from . import netguard


def run_adapter(argv: list[str]) -> int:
    if len(argv) < 2:
        print("用法：runner_entry <adapter_dir> <cap> [参数...]", file=sys.stderr)
        return 2
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    adir = Path(argv[0]).resolve()
    meta_file = adir / "adapter.json"
    script = adir / "run.py"
    if not meta_file.is_file() or not script.is_file():
        print(f"接入文件不完整：{adir}", file=sys.stderr)
        return 2

    try:
        meta = json.loads(meta_file.read_text("utf-8"))
    except Exception as e:  # noqa: BLE001
        print(f"adapter.json 解析失败：{e}", file=sys.stderr)
        return 2

    hosts = [str(h) for h in (meta.get("hosts") or []) if str(h).strip()]
    netguard.install(hosts)

    sys.argv = [str(script), *argv[1:]]
    unsafe = {"", os.getcwd(), str(adir)}
    sys.path[:] = [x for x in sys.path if (os.path.abspath(x) if x else "") not in unsafe]
    try:
        runpy.run_path(str(script), run_name="__main__")
    except netguard.HostBlockedError as e:
        print(str(e), file=sys.stderr)
        return 3
    except SystemExit as e:
        if e.code is None:
            return 0
        if isinstance(e.code, int):
            return e.code
        print(e.code, file=sys.stderr)
        return 1
    except BaseException:  # noqa: BLE001
        traceback.print_exc()
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(run_adapter(sys.argv[1:]))
