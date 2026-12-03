# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""多模态与自定义服务密钥库：单独存 SA_DATA_DIR/secrets.json（0600，不进 git、不对队员工具暴露）。

为什么不用 macOS Keychain：桌面版在未用开发者证书正式签名前（ad-hoc 签名），每次重编或更新二进制 CDHash 都会变，
写系统钥匙串会反复弹系统密码框。单独落 0600 文件并在运行时按 adapter.json 声明的变量名注入子进程环境，既稳又不烦人。
"""
from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path

from .. import db

_VAULT: dict[str, tuple[str, float]] = {}
TTL = 60 * 60

KNOWN_PREFIX = re.compile(
    r"\b(?:tvly-[A-Za-z0-9_-]{12,}|sk-[A-Za-z0-9_-]{14,}|ak-[A-Za-z0-9_-]{10,}|"
    r"gsk_[A-Za-z0-9]{16,}|AIza[0-9A-Za-z_-]{25,})"
)
TOKENISH = re.compile(r"(?<![/\w.-])[A-Za-z0-9+/=_-]{16,}(?![/\w.-])")
SHORT_APPID = re.compile(r"^[0-9a-fA-F]{8}$|^[A-Za-z0-9]{8,15}$")


def _path() -> Path:
    return db.DATA_DIR / "secrets.json"


def load_all() -> dict[str, dict[str, str]]:
    p = _path()
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text("utf-8"))
        return {str(k): {str( sk): str(sv) for sk, sv in v.items() if sv}
                for k, v in raw.items() if isinstance(v, dict)}
    except Exception:  # noqa: BLE001
        return {}


def _save_all(data: dict[str, dict[str, str]]) -> None:
    db.DATA_DIR.mkdir(parents=True, exist_ok=True)
    p = _path()
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    try:
        os.chmod(p, 0o600)
    except OSError:
        pass


def get_service(service_id: str) -> dict[str, str]:
    return dict(load_all().get(service_id) or {})


def set_service(service_id: str, values: dict[str, str], *, merge: bool = True) -> None:
    all_sec = load_all()
    cur = dict(all_sec.get(service_id) or {}) if merge else {}
    for k, v in (values or {}).items():
        real = unmask(str(v or "").strip())
        if real and real != "••••••":
            cur[str(k)] = real
    if cur:
        all_sec[service_id] = cur
    else:
        all_sec.pop(service_id, None)
    _save_all(all_sec)


def remove_service(service_id: str) -> None:
    all_sec = load_all()
    if service_id in all_sec:
        all_sec.pop(service_id, None)
        _save_all(all_sec)


def summary(service_id: str, expected: list[str] | None = None) -> dict:
    """给设置详情看的脱敏摘要，绝不返回明文。"""
    got = get_service(service_id)
    keys = list(expected or got.keys())
    present = [k for k in keys if got.get(k)]
    missing = [k for k in keys if not got.get(k)]
    return {"keys": keys, "present": present, "missing": missing, "ready": bool(keys) and not missing if expected else bool(got)}


def _stash(raw: str) -> str:
    now = time.time()
    for k in [k for k, (_, t) in list(_VAULT.items()) if now - t > TTL]:
        _VAULT.pop(k, None)
    if len(raw) <= 10:
        ph = f"【密钥 {raw[:2]}…{raw[-2:]}】"
    else:
        head = raw.split("-")[0] + "-" if "-" in raw[:6] else raw[:3]
        ph = f"【密钥 {head}…{raw[-4:]}】"
    _VAULT[ph] = (raw, now)
    return ph


def mask_connect_input(text: str, *, waiting_slot: str = "") -> tuple[str, list[str]]:
    """在「接一个新的」会话里给输入打码：兼容标准长串、讯飞 8 位 APPID、以及正在等待某项密钥时的整行粘贴。"""
    if not text:
        return "", []
    s = text.strip()
    placeholders: list[str] = []

    # 正在等某一项密钥（比如 APISecret / APPID），且用户只贴了一串无空格字符（不是网址、不是本地路径）
    if waiting_slot and s and " " not in s and "\n" not in s and not s.startswith(("http://", "https://", "/", "~")):
        if len(s) >= 6 and re.search(r"[A-Za-z0-9]", s):
            ph = _stash(s)
            return ph, [ph]

    out = text
    candidates: list[str] = list(KNOWN_PREFIX.findall(out))
    for tok in TOKENISH.findall(out):
        if tok in candidates:
            continue
        # 排除普通网址路径段，保留含数字+字母的高熵串
        if re.search(r"[A-Za-z]", tok) and re.search(r"\d", tok):
            candidates.append(tok)

    # 单行短 APPID（如讯飞 8 位 hex，或者写了 appid: xxxxxxxx）
    for m in re.finditer(r"(?i)(?:app_?id|密钥|secret|key)\s*[:：=\s]\s*([A-Za-z0-9_-]{6,64})", out):
        val = m.group(1)
        if val not in candidates:
            candidates.append(val)
    if SHORT_APPID.match(s) and re.search(r"\d", s) and re.search(r"[A-Za-z]", s) and s not in candidates:
        candidates.append(s)

    for raw in sorted(set(candidates), key=len, reverse=True):
        ph = _stash(raw)
        out = out.replace(raw, ph)
        placeholders.append(ph)
    return out, placeholders


def unmask(val: str) -> str:
    """把【密钥 …】占位符换回真值；也兼容 server.setup 里的内存保险箱。"""
    v = (val or "").strip()
    if not v:
        return ""
    hit = _VAULT.get(v)
    if hit:
        return hit[0]
    m = re.search(r"【密钥 [^】]+】", v)
    if m:
        hit2 = _VAULT.get(m.group(0))
        if hit2:
            return hit2[0]
        from .. import setup
        rev = setup.reveal(m.group(0))
        if rev and rev != m.group(0):
            return rev
    from .. import setup
    return setup.reveal(v)
