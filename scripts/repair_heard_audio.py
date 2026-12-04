#!/usr/bin/env python3
# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""把「听到的」里已有场次的录音按切片重新合并一遍：修以前合出来全是电流声、或续录后半段没进录音的场次。

    .venv/bin/python scripts/repair_heard_audio.py            # 只看，不改
    .venv/bin/python scripts/repair_heard_audio.py --fix      # 重新合并；原来的录音改名成 录音.旧.m4a 留着

只读切片、只写录音文件和 .meta.json 里的 audio_file；逐字稿和纪要不动。
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from server import heard  # noqa: E402
from server.caps import builtin  # noqa: E402


def probe(p: Path) -> float:
    fp = builtin._find_bin("ffprobe") or "ffprobe"
    try:
        out = subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(p)],
                             capture_output=True, text=True, timeout=30).stdout.strip()
        return float(out or 0)
    except Exception:  # noqa: BLE001
        return 0.0


async def main(fix: bool) -> None:
    root = heard.heard_root()
    for sdir in sorted(p for p in root.iterdir() if p.is_dir()):
        mf = sdir / ".meta.json"
        if not mf.is_file():
            continue
        meta = json.loads(mf.read_text("utf-8"))
        files = heard._chunk_files(sdir)
        if not files:
            continue
        af = sdir / str(meta.get("audio_file") or "")
        have = probe(af) if af.is_file() else 0.0
        want = float(meta.get("duration") or 0)
        kinds = sorted({p.suffix for p in files} | {p.name.split("_", 1)[1].split(".")[0] for p in files})
        bad = (not af.is_file()) or heard._audio_stale(sdir, meta) or (want and abs(have - want) > max(10, want * 0.05))
        mark = "要修" if bad else "正常"
        print(f"{mark} | {sdir.name} | {len(files)} 片 {kinds} | 录音 {have:.0f} 秒 / 逐字稿 {want:.0f} 秒", flush=True)
        if not (fix and bad) or meta.get("status") == "recording" and meta.get("id") == heard._ACTIVE_ID:
            continue
        if af.is_file() and af.name.startswith("录音"):
            old = sdir / f"录音.旧{af.suffix}"
            n = 1
            while old.exists():
                n += 1
                old = sdir / f"录音.旧{n}{af.suffix}"
            af.rename(old)
        merged = await heard._merge_chunks(sdir)
        if merged:
            meta = json.loads(mf.read_text("utf-8"))
            meta["audio_file"] = merged
            mf.write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
            print(f"    已重新合并：{merged} {probe(sdir / merged):.0f} 秒", flush=True)
        else:
            print("    合并失败，原录音留着没动", flush=True)


if __name__ == "__main__":
    asyncio.run(main("--fix" in sys.argv))
