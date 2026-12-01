#!/usr/bin/env python3
# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""本地卡点巡检脚本：
扫一遍本机 SQLite（decisions / tasks / approvals / task_events），生成 Markdown 卡点报告，
帮助发现高频误判句式、常返工或失败的队员、常被拒绝的工具调用以及安全告警。

用法：
    .venv/bin/python scripts/inspect_dump.py
    .venv/bin/python scripts/inspect_dump.py --days 14 --out data/dump.md
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import db  # noqa: E402


def build_report(days: int = 30) -> str:
    db.connect()
    cutoff = db.now() - days * 86400 * 1000
    decs = db.q("SELECT * FROM decisions WHERE created_at>=? ORDER BY id DESC", (cutoff,))
    tasks = db.q("SELECT * FROM tasks WHERE created_at>=? ORDER BY created_at DESC", (cutoff,))
    approvals = db.q("SELECT * FROM approvals WHERE created_at>=? ORDER BY id DESC", (cutoff,))
    sentinels = db.q("SELECT * FROM task_events WHERE type='sentinel' AND created_at>=? ORDER BY id DESC", (cutoff,))

    overridden = [d for d in decs if d.get("overridden")]
    judged = [d for d in decs if d.get("status") != "pending_confirm"]
    acc = f"{(len(judged) - len(overridden)) / len(judged) * 100:.1f}%" if judged else "暂无数据"

    subs = [t for t in tasks if t.get("parent_id")]
    failed_subs = [t for t in subs if t.get("status") == "failed"]
    reworked = [t for t in subs if (t.get("bounces") or 0) > 0]
    worker_fail = collections.Counter(t.get("worker_id") or "未知" for t in failed_subs)
    denied = [a for a in approvals if a.get("status") == "denied"]
    denied_tools = collections.Counter(a.get("tool") or "未知" for a in denied)

    lines = [
        f"# Yip 本机运行卡点报告（最近 {days} 天）",
        f"- 生成时间：{dt.datetime.now().strftime('%Y-%m-%d %H:%M')}",
        f"- 插话判断：{len(judged)} 次，被改判 {len(overridden)} 次（保持率 {acc}）",
        f"- 子任务：{len(subs)} 个，失败 {len(failed_subs)} 个，退回返工 {len(reworked)} 个",
        f"- 确认请求：{len(approvals)} 次，被拒绝 {len(denied)} 次",
        f"- Sentinel 防注入告警：{len(sentinels)} 次",
        "",
        "## 1. 被用户改判的高频插话",
    ]
    if overridden:
        for d in overridden[:15]:
            lines.append(f"- 「{d['utterance']}」：原判 `{d['intent']}` → 改为 `{d['final_action']}`（来源：{d.get('source') or '未知'}）")
    else:
        lines.append("- 最近没有被改判的插话")

    lines += ["", "## 2. 失败与返工集中的队员"]
    if worker_fail:
        for wid, cnt in worker_fail.most_common(10):
            lines.append(f"- `{wid}`：失败 {cnt} 次")
    else:
        lines.append("- 最近没有失败的子任务")

    lines += ["", "## 3. 常被拒绝的工具调用"]
    if denied_tools:
        for tool, cnt in denied_tools.most_common(10):
            lines.append(f"- `{tool}`：被拒 {cnt} 次")
    else:
        lines.append("- 最近没有被拒绝的工具调用")

    lines += ["", "## 4. 安全防线（Sentinel）拦截记录"]
    if sentinels:
        for ev in sentinels[:10]:
            p = ev.get("payload") or {}
            lines.append(f"- 任务 `{ev['task_id']}`：{p.get('text') or p}")
    else:
        lines.append("- 未触发注入拦截")

    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description="生成 Yip 本机运行卡点报告")
    ap.add_argument("--days", type=int, default=30, help="统计最近几天，默认 30")
    ap.add_argument("--out", type=str, default="", help="输出到指定 Markdown 文件")
    args = ap.parse_args()
    md = build_report(args.days)
    if args.out:
        p = Path(args.out)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(md, "utf-8")
        print(f"已写入 {p}")
    else:
        print(md)


if __name__ == "__main__":
    main()
