"""安全阀（Guard）：检测队员原地打转（重复调用 / A-B-A-B 乒乓）与单任务 Token 预算超限。

纯函数逻辑，零外部依赖，便于离线单测。
触发后由 worker.gate 落一条 tool="guard_pause" 的审批请求并 interrupt()，把拍板权交给主人。
"""
from __future__ import annotations

import hashlib
import json

REPEAT_LIMIT = 3
PINGPONG_LEN = 4


def fingerprint(name: str, args: dict | None = None) -> str:
    """对工具名和规范化参数生成稳定短指纹。"""
    norm = json.dumps(args or {}, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha1(f"{name}:{norm}".encode("utf-8", "replace")).hexdigest()[:12]
    return f"{name}#{digest}"


def estimate_tokens(messages: list[dict], reply: dict | None = None) -> int:
    """上游未返回 usage 时的兜底估算（中文约 1 字 ≈ 1.2 token，英文约 4 字符 ≈ 1 token，折中按 2.5 字符/token）。"""
    chars = 0
    for m in messages or []:
        chars += len(str(m.get("content") or ""))
        if m.get("tool_calls"):
            chars += len(json.dumps(m["tool_calls"], ensure_ascii=False))
    if reply:
        chars += len(str(reply.get("content") or ""))
        if reply.get("tool_calls"):
            chars += len(json.dumps(reply["tool_calls"], ensure_ascii=False))
    return max(1, int(chars / 2.5))


def check_loop(history: list[dict]) -> dict | None:
    """检测连续重复调用或 A-B-A-B 乒乓打转；命中返回 {"kind": ..., "reason": ...}，否则 None。"""
    if len(history) < REPEAT_LIMIT:
        return None

    # 1. 同一指纹连续出现 REPEAT_LIMIT 次
    tail = history[-REPEAT_LIMIT:]
    fps = [str(x.get("fp") or "") for x in tail]
    if fps[0] and len(set(fps)) == 1:
        tool = tail[-1].get("tool") or "同一工具"
        return {
            "kind": "repeat",
            "reason": f"连续 {REPEAT_LIMIT} 次用相同参数调用 {tool}，疑似卡住了",
        }

    # 2. 同一工具连续出错 REPEAT_LIMIT 次
    if all(x.get("error") for x in tail) and len({x.get("tool") for x in tail}) == 1:
        tool = tail[-1].get("tool") or "工具"
        return {
            "kind": "error_repeat",
            "reason": f"{tool} 连续出错 {REPEAT_LIMIT} 次，建议换个思路或换人接力",
        }

    # 3. A-B-A-B 乒乓打转
    if len(history) >= PINGPONG_LEN:
        p4 = [str(x.get("fp") or "") for x in history[-PINGPONG_LEN:]]
        if p4[0] and p4[1] and p4[0] != p4[1] and p4[0] == p4[2] and p4[1] == p4[3]:
            t1 = history[-2].get("tool") or "A"
            t2 = history[-1].get("tool") or "B"
            return {
                "kind": "pingpong",
                "reason": f"在 {t1} 和 {t2} 之间来回打转，没有新进展",
            }

    return None


def check_budget(used_tokens: int, limit: int) -> dict | None:
    """检测单任务 Token 是否达到预算上限（limit <= 0 表示不限制）。"""
    if limit <= 0:
        return None
    if used_tokens >= limit:
        return {
            "kind": "budget",
            "reason": f"已用约 {used_tokens:,} tokens，达到当前上限（{limit:,}）",
        }
    return None
