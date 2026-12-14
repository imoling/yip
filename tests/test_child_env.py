# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""启动 Yip 后端时带的 PORT 不能传给队员命令和项目服务：npm run dev 会去抢 Yip 自己的端口"""
import asyncio
import sys

import pytest

from server.tools import shell
from server.tools import Ctx


@pytest.mark.skipif(sys.platform == "win32", reason="用 sh 读环境变量")
def test_run_shell_does_not_pass_yip_port(tmp_path, monkeypatch):
    monkeypatch.setenv("PORT", "8775")
    monkeypatch.setenv("YIP_KEEP_ME", "1")
    out = asyncio.run(shell.run_shell(Ctx("t", "m", "w", tmp_path / "ws"), 'echo "port=[${PORT:-}] keep=[$YIP_KEEP_ME]"'))
    assert "port=[]" in out and "keep=[1]" in out
