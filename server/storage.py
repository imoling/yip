# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""本地数据目录存储治理：LangGraph checkpoints 联动清理与过期回收、临时试听音频清理、废弃 office-runtime 回收。"""
from __future__ import annotations

import shutil
import sqlite3
import time
from pathlib import Path

from . import db


def _checkpoints_path() -> Path:
    return db.DATA_DIR / "checkpoints.db"


def _dir_size(p: Path) -> int:
    if not p.exists():
        return 0
    if p.is_file():
        try:
            return p.stat().st_size
        except OSError:
            return 0
    total = 0
    for f in p.rglob("*"):
        if f.is_file():
            try:
                total += f.stat().st_size
            except OSError:
                pass
    return total


def _cp_tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}


def purge_checkpoints(task_ids: list[str]) -> int:
    """删除指定任务对应的 LangGraph checkpoint 记录（支持 main:{id} 与 task:{id}）。"""
    cp = _checkpoints_path()
    ids = [str(x) for x in dict.fromkeys(task_ids) if x]
    if not ids or not cp.is_file():
        return 0
    threads = [f"main:{tid}" for tid in ids] + [f"task:{tid}" for tid in ids]
    removed = 0
    conn = sqlite3.connect(str(cp), timeout=5.0)
    try:
        tables = _cp_tables(conn)
        ph = ",".join("?" * len(threads))
        for tbl in ("writes", "checkpoints"):
            if tbl in tables:
                cur = conn.execute(f"DELETE FROM {tbl} WHERE thread_id IN ({ph})", tuple(threads))
                removed += cur.rowcount or 0
        conn.commit()
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    return removed


def prune_old_checkpoints(*, max_age_days: int = 7, vacuum: bool = False) -> dict:
    """清理早于 max_age_days 天的已终态任务快照及已不存在任务的孤儿快照。"""
    cp = _checkpoints_path()
    if not cp.is_file():
        return {"deleted_rows": 0, "before_bytes": 0, "after_bytes": 0}
    before = cp.stat().st_size
    cutoff = db.now() - max(0, int(max_age_days)) * 86400 * 1000
    keep_rows = db.q(
        "SELECT id FROM tasks WHERE status NOT IN ('done','failed','cancelled') "
        "OR COALESCE(resident,0)=1 OR updated_at>=?",
        (cutoff,),
    )
    keep_threads = {f"main:{r['id']}" for r in keep_rows} | {f"task:{r['id']}" for r in keep_rows}
    deleted = 0
    conn = sqlite3.connect(str(cp), timeout=5.0)
    try:
        tables = _cp_tables(conn)
        existing: set[str] = set()
        for tbl in ("checkpoints", "writes"):
            if tbl in tables:
                existing |= {r[0] for r in conn.execute(f"SELECT DISTINCT thread_id FROM {tbl}").fetchall()}
        stale = [t for t in existing if t not in keep_threads and (t.startswith("main:") or t.startswith("task:"))]
        for i in range(0, len(stale), 200):
            batch = stale[i : i + 200]
            ph = ",".join("?" * len(batch))
            for tbl in ("writes", "checkpoints"):
                if tbl in tables:
                    cur = conn.execute(f"DELETE FROM {tbl} WHERE thread_id IN ({ph})", tuple(batch))
                    deleted += cur.rowcount or 0
        conn.commit()
        if vacuum and deleted > 0:
            conn.execute("VACUUM")
    except sqlite3.Error:
        pass
    finally:
        conn.close()
    after = cp.stat().st_size if cp.is_file() else 0
    return {"deleted_rows": deleted, "before_bytes": before, "after_bytes": after}


def clean_temp_media(*, max_age_hours: float = 24.0) -> tuple[int, int]:
    """清理设置页试听生成的临时 try-speak-*.mp3 文件，返回文件数与释放字节数。"""
    d = db.DATA_DIR / "chat_media"
    if not d.is_dir():
        return 0, 0
    cutoff = time.time() - max(0.0, float(max_age_hours)) * 3600.0
    n = 0
    freed = 0
    for f in d.glob("try-speak-*"):
        if not f.is_file():
            continue
        try:
            st = f.stat()
            if st.st_mtime <= cutoff:
                sz = st.st_size
                f.unlink()
                n += 1
                freed += sz
        except OSError:
            pass
    return n, freed


def stats() -> dict:
    """汇总本地数据目录主要占用项，供设置页展示与一键清理。"""
    cp = _checkpoints_path()
    app_db = db.DATA_DIR / "app.db"
    office_rt = db.DATA_DIR / "office-runtime"
    browser_dir = db.DATA_DIR / "browser"
    media_dir = db.DATA_DIR / "chat_media"
    try_speak_bytes = sum(f.stat().st_size for f in media_dir.glob("try-speak-*") if f.is_file()) if media_dir.is_dir() else 0
    return {
        "checkpoints_bytes": _dir_size(cp),
        "app_db_bytes": _dir_size(app_db),
        "office_runtime_bytes": _dir_size(office_rt),
        "browser_bytes": _dir_size(browser_dir),
        "chat_media_bytes": _dir_size(media_dir),
        "temp_audio_bytes": try_speak_bytes,
    }


def cleanup(*, max_age_days: int = 7, remove_office_runtime: bool = False) -> dict:
    """一键清理过期检查点、试听临时音频与可选废弃的 office-runtime 目录。"""
    cp_res = prune_old_checkpoints(max_age_days=max_age_days, vacuum=True)
    audio_n, audio_freed = clean_temp_media(max_age_hours=0.0)
    office_freed = 0
    if remove_office_runtime:
        rt = db.DATA_DIR / "office-runtime"
        if rt.is_dir():
            office_freed = _dir_size(rt)
            shutil.rmtree(rt, ignore_errors=True)
    cp_freed = max(0, cp_res["before_bytes"] - cp_res["after_bytes"])
    return {
        "ok": True,
        "freed_bytes": cp_freed + audio_freed + office_freed,
        "checkpoints_deleted": cp_res["deleted_rows"],
        "temp_audio_deleted": audio_n,
        "office_runtime_freed": office_freed,
        "stats": stats(),
    }
