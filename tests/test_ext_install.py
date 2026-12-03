# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""新电脑上的一键安装：npm 全局目录归管理员时自动装到用户目录；没装 Node 说清楚；装完找得到命令。"""
import os
import stat
from pathlib import Path

import pytest

from server import external

FAKE_NPM = """#!/bin/sh
if [ "$1" = "config" ]; then echo "{prefix}"; exit 0; fi
# npm install -g <pkg> [--prefix X]：往 $npm_config_prefix/bin 放一个假的 codex
dest="${{npm_config_prefix:-{prefix}}}/bin"
mkdir -p "$dest" || exit 13
printf '#!/bin/sh\\necho codex\\n' > "$dest/codex" && chmod +x "$dest/codex"
"""


@pytest.fixture
def box(tmp_path, monkeypatch, fresh_db):
    sysprefix = tmp_path / "usr-local"
    (sysprefix / "lib" / "node_modules").mkdir(parents=True)
    tools = tmp_path / "tools"
    tools.mkdir()
    npm = tools / "npm"
    npm.write_text(FAKE_NPM.format(prefix=sysprefix))
    npm.chmod(0o755)
    user = tmp_path / "home-npm"
    monkeypatch.setattr(external, "USER_NPM_PREFIX", user)
    monkeypatch.setattr(external, "search_path",
                        lambda base="": os.pathsep.join([str(tools), str(user / "bin"), str(sysprefix / "bin"), "/usr/bin", "/bin"]))
    return sysprefix, user


async def test_installs_to_user_dir_when_global_is_root_owned(box):
    sysprefix, user = box
    (sysprefix / "lib" / "node_modules").chmod(stat.S_IRUSR | stat.S_IXUSR)  # 像 /usr/local/lib/node_modules 归 root
    try:
        r = await external.assist_install("ext-codex")
    finally:
        (sysprefix / "lib" / "node_modules").chmod(0o755)
    assert r["ok"], r
    assert (user / "bin" / "codex").exists() and "用户目录" in r["message"]
    assert external.probe("ext-codex")["installed"]


async def test_keeps_global_dir_when_writable(box):
    sysprefix, user = box
    r = await external.assist_install("ext-codex")
    assert r["ok"] and (sysprefix / "bin" / "codex").exists() and not user.exists()
    assert "用户目录" not in r["message"]


async def test_no_node(box, monkeypatch):
    monkeypatch.setattr(external, "search_path", lambda base="": "/nonexistent")
    r = await external.assist_install("ext-codex")
    assert not r["ok"] and "Node.js" in r["message"]


def test_bin_dirs_include_nvm(tmp_path, monkeypatch):
    home = tmp_path
    for v in ("v18.20.1", "v22.3.0"):
        (home / ".nvm" / "versions" / "node" / v / "bin").mkdir(parents=True)
    monkeypatch.setattr(external.Path, "home", lambda: home)
    from server.tools import shell
    monkeypatch.setattr(shell, "login_path", lambda: "/usr/bin")
    dirs = [str(d) for d in external.bin_dirs()]
    v22, v18 = (str(home / ".nvm/versions/node" / v / "bin") for v in ("v22.3.0", "v18.20.1"))
    assert dirs.index(v22) < dirs.index(v18), "新版 node 在前"
