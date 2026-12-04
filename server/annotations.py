# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""人机双写批注账本：按项目 .yip/annotations.json 持久化，不污染原文档正文。

支持 Markdown 与 Office（.docx / .xlsx / .pptx）共用同一套批注结构：
- quote: 被划选的原文摘录
- anchor: 定位锚点（如「第 12–14 行」「第 4 段」「Sheet1」「第 3 页」）
- comment: 主人的修改意见
- status: open（待处理）| sent（已交给队员）| resolved（已核销）
"""
from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from . import project

VALID_STATUS = ("open", "sent", "resolved")


def _store_path(root: Path) -> Path:
    return root / ".yip" / "annotations.json"


def _load(root: Path) -> dict[str, list[dict]]:
    p = _store_path(root)
    if not p.is_file():
        return {}
    try:
        raw = json.loads(p.read_text("utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save(root: Path, data: dict[str, list[dict]]) -> None:
    p = _store_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(p)


def _norm_rel(root: Path, rel: str) -> str:
    target = project.safe_file(root, rel)
    return target.relative_to(root).as_posix()


def list_items(raw_path: str, rel: str = "") -> list[dict]:
    root = project.resolve_project(raw_path)
    data = _load(root)
    if rel.strip():
        key = _norm_rel(root, rel)
        return list(data.get(key) or [])
    out: list[dict] = []
    for items in data.values():
        if isinstance(items, list):
            out.extend(items)
    out.sort(key=lambda x: int(x.get("created_at") or 0))
    return out


def add_item(raw_path: str, rel: str, *, quote: str, comment: str, anchor: str = "",
             before: str = "", after: str = "", author: str = "", word_id: str = "") -> dict:
    root = project.resolve_project(raw_path)
    key = _norm_rel(root, rel)
    c = (comment or "").strip()
    if not c:
        raise ValueError("批注内容不能为空")
    q = (quote or "").strip()[:500]
    now = int(time.time() * 1000)
    item = {
        "id": uuid.uuid4().hex[:10],
        "rel": key,
        "quote": q,
        "anchor": (anchor or "").strip()[:80],
        "comment": c[:1200],
        "status": "open",
        "created_at": now,
        "updated_at": now,
    }
    # 前后各几个字：原文重复出现时靠它定位到对的那一处
    if before.strip():
        item["before"] = before[-40:]
    if after.strip():
        item["after"] = after[:40]
    if author.strip():
        item["author"] = author.strip()[:40]
    if word_id:
        item["word_id"] = str(word_id)
    data = _load(root)
    items = list(data.get(key) or [])
    items.append(item)
    data[key] = items
    _save(root, data)
    return item


def update_item(raw_path: str, rel: str, aid: str, *, comment: str | None = None, status: str | None = None) -> dict:
    root = project.resolve_project(raw_path)
    key = _norm_rel(root, rel)
    data = _load(root)
    items = list(data.get(key) or [])
    hit = next((x for x in items if x.get("id") == aid), None)
    if not hit:
        raise ValueError("找不到这条批注")
    if comment is not None:
        c = comment.strip()
        if not c:
            raise ValueError("批注内容不能为空")
        hit["comment"] = c[:1200]
    if status is not None:
        if status not in VALID_STATUS:
            raise ValueError("无效的批注状态")
        hit["status"] = status
    hit["updated_at"] = int(time.time() * 1000)
    data[key] = items
    _save(root, data)
    return hit


def mark_sent(raw_path: str, rel: str, ids: list[str] | None = None) -> list[dict]:
    root = project.resolve_project(raw_path)
    key = _norm_rel(root, rel)
    data = _load(root)
    items = list(data.get(key) or [])
    want = set(ids) if ids else None
    now = int(time.time() * 1000)
    changed: list[dict] = []
    for x in items:
        if x.get("status") == "open" and (want is None or x.get("id") in want):
            x["status"] = "sent"
            x["updated_at"] = now
            changed.append(x)
    data[key] = items
    _save(root, data)
    return changed


def delete_item(raw_path: str, rel: str, aid: str) -> bool:
    root = project.resolve_project(raw_path)
    key = _norm_rel(root, rel)
    data = _load(root)
    items = list(data.get(key) or [])
    nxt = [x for x in items if x.get("id") != aid]
    if len(nxt) == len(items):
        return False
    if nxt:
        data[key] = nxt
    else:
        data.pop(key, None)
    _save(root, data)
    return True


def clear_items(raw_path: str, rel: str, *, mode: str = "resolved") -> int:
    """mode: resolved（清空已核销）| sent（把已交办全部核销）| all（清空该文件全部批注）"""
    root = project.resolve_project(raw_path)
    key = _norm_rel(root, rel)
    data = _load(root)
    items = list(data.get(key) or [])
    if mode == "sent":
        now = int(time.time() * 1000)
        n = 0
        for x in items:
            if x.get("status") == "sent":
                x["status"] = "resolved"
                x["updated_at"] = now
                n += 1
        data[key] = items
        _save(root, data)
        return n
    if mode == "all":
        n = len(items)
        data.pop(key, None)
        _save(root, data)
        return n
    nxt = [x for x in items if x.get("status") != "resolved"]
    n = len(items) - len(nxt)
    if nxt:
        data[key] = nxt
    else:
        data.pop(key, None)
    _save(root, data)
    return n


def set_word_id(raw_path: str, rel: str, aid: str, word_id: str) -> None:
    """记下这条批注已经写进 Word，编号是多少；再导出时跳过"""
    root = project.resolve_project(raw_path)
    key = _norm_rel(root, rel)
    data = _load(root)
    for x in data.get(key) or []:
        if x.get("id") == aid:
            x["word_id"] = str(word_id)
            x["updated_at"] = int(time.time() * 1000)
    _save(root, data)


def import_word(raw_path: str, rel: str, word_items: list[dict]) -> int:
    """把 Word / WPS 里别人写的批注收进批注栏；已经收过的（同一个 Word 编号）不重复收"""
    root = project.resolve_project(raw_path)
    key = _norm_rel(root, rel)
    data = _load(root)
    items = list(data.get(key) or [])
    have = {str(x.get("word_id")) for x in items if x.get("word_id")}
    now = int(time.time() * 1000)
    n = 0
    for w in word_items:
        wid = str(w.get("word_id") or "")
        c = (w.get("comment") or "").strip()
        if not wid or wid in have or not c:
            continue
        items.append({
            "id": uuid.uuid4().hex[:10], "rel": key,
            "quote": (w.get("quote") or "").strip()[:500], "anchor": (w.get("where") or "")[:80],
            "comment": c[:1200], "status": "open", "created_at": now + n, "updated_at": now + n,
            "author": (w.get("author") or "")[:40], "word_id": wid, "from_word": True,
        })
        have.add(wid)
        n += 1
    if n:
        data[key] = items
        _save(root, data)
    return n


OFFICE_SUFFIX = (".docx", ".pptx", ".xlsx", ".xlsm")


def build_handoff_prompt(rel: str, items: list[dict]) -> str:
    """把多条批注整理成结构化修改指令，发给队员精准定向修改。"""
    office = rel.lower().endswith(OFFICE_SUFFIX)
    if rel.lower().endswith(".pdf"):
        how = "这是 PDF，原件不改：按批注把改好的内容另写一份（同名 .md，或主人要的格式），每条注明对应原文第几页。"
    elif office:
        how = "这是 Office 文件：先 office_outline 看位置，再用 office_edit 按原文逐处改，样式和排版不要动，不要重新生成整份文件。"
    else:
        how = "直接改原文件，未批注的地方一个字不动。"
    lines = [
        f"请按以下 {len(items)} 条批注修改 #{rel} 。",
        f"只改批注指出的地方，我手动改过的部分保留；{how}改完逐条说一句改了什么，做不到的说明原因。",
        "",
    ]
    for i, it in enumerate(items, 1):
        loc = f"（{it['anchor']}）" if it.get("anchor") else ""
        who = f"{it['author']} " if it.get("author") else ""
        quote = (it.get("quote") or "").strip().replace("\n", " ")
        lines.append(f"{i}. 位置{loc}：")
        if quote:
            ctx = ""
            if it.get("before") or it.get("after"):
                ctx = f"（前文「…{it.get('before', '')[-12:]}」，后文「{it.get('after', '')[:12]}…」）"
            lines.append(f"   原文：「{quote[:220]}」{ctx}")
        lines.append(f"   {who}批注：{it['comment']}")
    return "\n".join(lines)
