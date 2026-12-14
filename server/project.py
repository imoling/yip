# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""目录工作台：8 类目录画像、驻场小队推荐、项目生命周期管理与 #文件引用展开。
底层文件操作见 project_fs.py，上下文生成与自演进见 project_context.py（此处保留完整 re-export 兼容）。"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path

from . import db, events, llm
from .workers import registry
from .project_fs import (  # noqa: F401
    ACTIVE_WRITES,
    CODE_EXT,
    CODE_MARKERS,
    DATA_EXT,
    DOC_EXT,
    FORBIDDEN_ROOTS,
    IMAGE_EXT,
    MEDIA_EXT,
    SKIP_DIRS,
    SLIDES_EXT,
    TEXT_EDIT_EXT,
    WRITING_EXT,
    _WATCHED,
    _unique_dest,
    _validate_entry_name,
    clipboard_file_paths,
    copy_paths_into,
    create_folder,
    delete_project,
    dir_fingerprint,
    file_kind,
    flat_files,
    is_text_editable,
    made_by_yip,
    mark_write_end,
    mark_write_start,
    prepare_upload_dest,
    project_footprint,
    read_text_file,
    rename_entry,
    resolve_project,
    safe_dir,
    safe_file,
    sanitize_rel_parts,
    scan_tree,
    site_base,
    site_root,
    trash_entry,
    watch_loop,
    write_text_file,
)
from .project_context import (  # noqa: F401
    CTX_MARKER,
    EVOLVE_EMPTY,
    EVOLVE_HEADER,
    EVOLVE_HINT,
    USER_HEADER,
    USER_HINT,
    _INIT_RUNNING,
    _extract_md_section,
    _ignore_yip_in_git,
    _needs_context_init,
    _norm_key,
    _parse_bullet_lines,
    _render_context_doc,
    _scan_repo_signals,
    _sync_rule_to_context,
    _write_atomic,
    context_file_rel,
    context_stats,
    ensure_context_file,
    evolve_context_bg,
    evolve_context_rule,
    init_context_async,
)

# 8 类目录画像（按 4×2 八宫格定稿顺序）：
# 1. 代码工程  2. 写作与多物料  3. 音视频剪辑  4. 图文标书与原型
# 5. 课件与路演  6. 数据与尽调  7. 审校与合规  8. 资料包治理
PROFILE_ORDER = ("code", "writing", "media", "solution", "slides", "data", "proposal", "general")

PROFILES: dict[str, dict] = {
    "code": {
        "label": "代码工程",
        "desc": "源码行号 + 底部终端，免多余 MD",
        "placeholder": "例如：改完代码必须跑测试验证，架构说明更新进项目上下文，不要生成多余的总结 MD 文件…",
        "squad": ["ext-agy", "ext-codex", "developer", "tester", "code-reviewer"],
        "suggestions": [
            {"title": "梳理工程结构", "prompt": "先读一遍目录结构和关键入口文件，把架构说明与开发约定整理进 .yip/CONTEXT.md，不改动仓库已有文档"},
            {"title": "运行测试并排查问题", "prompt": "检查并运行这个项目现有的测试或构建命令，直接汇报失败项和修复建议"},
            {"title": "审查关键代码风险", "prompt": "通读核心源码，按严重程度直接列出潜在缺陷、边界问题和改进点，不要新建 MD 文件"},
        ],
    },
    "writing": {
        "label": "写作与多物料",
        "desc": "居中温润纸面 + 排版/配图预览",
        "placeholder": "例如：直接场景开场，去 AI 腔，不用长破折号与三段式排比口号…",
        "squad": ["content-writer", "intel-researcher", "copyeditor", "ppt-designer"],
        "suggestions": [
            {"title": "核实信源并去 AI 味审校", "prompt": "核实草稿里的事实与数据出处，排查错别字并做一次去 AI 腔打磨"},
            {"title": "起候选标题并出排版页", "prompt": "基于当前草稿产出多组候选标题，并生成适合阅读的排版预览 HTML"},
            {"title": "一源多用拆分物料", "prompt": "基于当前底稿同步衍生一份短评版、60 秒口播脚本和单页核心观点概览"},
        ],
    },
    "media": {
        "label": "音视频剪辑",
        "desc": "审片播放器 + 同步字幕轨",
        "placeholder": "例如：保留原始视频不动，剪辑输出另存新文件，字幕末尾不加句号…",
        "squad": ["video-editor", "content-writer", "video-reviewer", "copyeditor"],
        "suggestions": [
            {"title": "转写未出字幕的音视频", "prompt": "检查项目里所有音视频素材规格，把人声素材转写成带时间轴的 .srt 字幕"},
            {"title": "挑金句列粗剪分镜脚本", "prompt": "结合字幕和口播构思，挑出核心片段列一份带时间码的粗剪脚本"},
            {"title": "裁切口误并合成粗剪版", "prompt": "按脚本去掉明显静音与口误片段，保留原片不动，另存一版可预览的粗剪视频"},
        ],
    },
    "solution": {
        "label": "图文标书与原型",
        "desc": "搭原型/连系统 + 截图录屏合入方案",
        "placeholder": "例如：功能设计章节先在 mock/ 搭可交互原型再实截高清界面配图；招标 ▲ 项留真机补拍清单，不拿原型图冒充…",
        "squad": ["solution-architect", "developer", "copyeditor", "requirements-analyst"],
        "suggestions": [
            {"title": "搭可点击原型并截高清图", "prompt": "按项目里的需求或方案章节，在 mock/ 下生成高保真可交互界面，逐模块截高清图存进 shots/"},
            {"title": "组装图文并茂 Word 方案", "prompt": "结合评分点要求与 shots/ 下的实截图，编写图号连续、图文并茂的技术方案 .docx"},
            {"title": "梳理 ▲ 项真机补拍清单", "prompt": "通读招标文件全部评分项与 ▲ 项，列出必须用真实生产系统证明的待补拍清单"},
        ],
    },
    "slides": {
        "label": "课件与路演",
        "desc": "16:9 画布预览 + 逐页口播讲稿",
        "placeholder": "例如：备注写成口语化的老讲师宣讲稿而非提纲，同级并列项保持统一配色…",
        "squad": ["ppt-designer", "intel-researcher", "content-writer", "video-editor"],
        "suggestions": [
            {"title": "补齐口语化逐页讲稿", "prompt": "通读项目里的幻灯片内容，按口语化宣讲风格补齐每一页的讲稿并估算整场时长"},
            {"title": "核查案例与数据出处", "prompt": "核对课件里引用的案例与关键数字，补齐最新公开出处"},
            {"title": "合成讲稿试听音频", "prompt": "将各页口播讲稿合成为试听音频文件，方便核对节奏与时长"},
        ],
    },
    "data": {
        "label": "数据与尽调",
        "desc": "数据网格 + 离线交互图表画布",
        "placeholder": "例如：所有数字严格引用原始报表行列，图表生成离线可打开的 HTML…",
        "squad": ["data-analyst", "intel-researcher", "report-writer"],
        "suggestions": [
            {"title": "盘点各表字段与口径", "prompt": "读取项目里的表格与数据文件，汇总每张表的字段、口径差异和异常值"},
            {"title": "清洗合表并出交互图表", "prompt": "清洗合表计算核心指标，生成一份带离线交互图表的分析报告"},
            {"title": "结合公开资料核实异动", "prompt": "针对数据里最明显的异常波动，检索公开资料查明原因并给出结论"},
        ],
    },
    "proposal": {
        "label": "审校与合规",
        "desc": "书稿/合同宽幅审阅 + 批注对照",
        "placeholder": "例如：严格排查文字差错、知识逻辑漏洞与前后数字矛盾，按「位置/问题/改为/依据」输出…",
        "squad": ["copyeditor", "intel-researcher", "document-clerk"],
        "suggestions": [
            {"title": "排查前后数字与专名矛盾", "prompt": "逐份通读项目文稿，重点核查全篇数字、金额、人名与专有名词前后是否一致"},
            {"title": "合同风险与不对等条款审查", "prompt": "逐条审查项目里的合同或协议，标出违约责任不对等、付款与验收模糊等风险条款"},
            {"title": "输出出版级三审三校清单", "prompt": "按「位置 / 问题 / 建议改为 / 依据」结构化输出全文差错排查清单"},
        ],
    },
    "general": {
        "label": "资料包治理",
        "desc": "批量重命名归档 + 文件台账视图",
        "placeholder": "例如：按「类别/日期-主题」规划重命名，改动前先列对照表等我确认，不删原文件…",
        "squad": ["file-keeper", "data-analyst", "meeting-secretary"],
        "suggestions": [
            {"title": "生成重命名与归档预览表", "prompt": "读取杂乱文件的内容与日期，给出一套清晰的分类重命名方案等我确认后执行"},
            {"title": "提取发票与合同建台账", "prompt": "从项目里的文档和扫描件中提取关键字段，汇总成一张 Excel 台账表"},
            {"title": "生成一页资料总览索引", "prompt": "盘点项目里的全部资料，按主题写一份一页能看懂的材料总览索引"},
        ],
    },
}


def _classify_dir(root: Path, tree: list[dict]) -> tuple[str, dict]:
    """规则秒判目录画像，返回 (kind, stats)。"""
    counts = {"code": 0, "media": 0, "slides": 0, "data": 0, "doc": 0, "writing": 0, "image": 0, "total": 0}
    markers: set[str] = set()
    names: list[str] = []

    def visit(nodes: list[dict]) -> None:
        for n in nodes:
            if n.get("dir"):
                visit(n.get("children") or [])
                continue
            counts["total"] += 1
            name = n["name"]
            names.append(name)
            if name in CODE_MARKERS:
                markers.add(name)
            suf = Path(name).suffix.lower()
            if suf in CODE_EXT:
                counts["code"] += 1
            elif suf in MEDIA_EXT:
                counts["media"] += 1
            elif suf in SLIDES_EXT:
                counts["slides"] += 1
            elif suf in DATA_EXT:
                counts["data"] += 1
            elif suf in DOC_EXT:
                counts["doc"] += 1
            elif suf in WRITING_EXT:
                counts["writing"] += 1
            elif suf in IMAGE_EXT:
                counts["image"] += 1

    visit(tree)
    has_git = (root / ".git").exists()
    has_mock_dir = (root / "mock").is_dir() or (root / "shots").is_dir()
    joined_names = f"{root.name} " + " ".join(names)

    if (root / ".yip" / "pipeline.json").is_file():  # 按出片流程搭的项目
        kind = "media"
    elif (has_mock_dir and counts["doc"] + counts["writing"] >= 1) or (
        re.search(r"招标|投标|标书|建设方案|技术方案|解决方案", joined_names) and not has_git
    ):
        kind = "solution"
    elif markers or (has_git and counts["code"] >= 1) or counts["code"] >= 3:
        kind = "code"
    elif counts["media"] >= 1:
        kind = "media"
    elif counts["slides"] >= 1 or (re.search(r"课件|路演|汇报|讲稿", joined_names) and counts["writing"] + counts["doc"] >= 1):
        kind = "slides"
    elif counts["data"] >= 2 or (counts["data"] >= 1 and counts["doc"] >= 1 and counts["writing"] == 0):
        kind = "data"
    elif counts["doc"] >= 2 or (counts["doc"] >= 1 and re.search(r"合同|协议|审校|三校|书稿|审查|合规|论文|开题", joined_names)):
        kind = "proposal"
    elif counts["writing"] >= 1:
        kind = "writing"
    else:
        kind = "general"
    return kind, counts


def _pick_squad(kind: str, limit: int = 4) -> list[str]:
    """按画像模板从当前在岗队员中挑选最对口的驻场小队。"""
    active = {c.id: c for c in registry.active()}
    pref = PROFILES.get(kind, PROFILES["general"])["squad"]
    picked = [wid for wid in pref if wid in active][:limit]
    if not picked and registry.GENERAL_ID in active:
        picked = [registry.GENERAL_ID]
    return picked


def _summary_line(kind: str, stats: dict) -> str:
    parts = [PROFILES.get(kind, PROFILES["general"])["label"]]
    if stats["total"] == 0:
        parts.append("空文件夹")
    else:
        parts.append(f"{stats['total']} 个文件")
        detail = []
        if stats["code"]:
            detail.append(f"{stats['code']} 份代码")
        if stats["media"]:
            detail.append(f"{stats['media']} 个音视频")
        if stats["slides"]:
            detail.append(f"{stats['slides']} 份演示")
        if stats["data"]:
            detail.append(f"{stats['data']} 张数据表")
        if stats["doc"]:
            detail.append(f"{stats['doc']} 份文档")
        if stats["writing"]:
            detail.append(f"{stats['writing']} 篇文稿")
        if detail:
            parts.append(" · ".join(detail[:3]))
    return " · ".join(parts)


def profiles_catalog() -> list[dict]:
    """返回 4×2 固定顺序的 8 类目录模式定义（含当前在岗推荐队员），供前端首次配置卡直接使用。"""
    return [
        {
            "kind": k,
            "label": PROFILES[k]["label"],
            "desc": PROFILES[k]["desc"],
            "placeholder": PROFILES[k]["placeholder"],
            "recommended_squad": _pick_squad(k),
        }
        for k in PROFILE_ORDER
    ]


def pick_primary_file(root: Path, kind: str, files: list[str]) -> str:
    """已配置过的目录打开时，自动挑出最贴合该工作面的默认首开文件。"""
    if not files:
        return ""
    low = [(f, f.lower()) for f in files]
    if kind == "media":
        hit = next((f for f, l in low if Path(l).suffix in {".mp4", ".mov", ".webm", ".mkv", ".mp3", ".m4a", ".wav"}), "")
        if hit:
            return hit
    elif kind == "solution":
        hit = next((f for f, l in low if Path(l).suffix in {".docx", ".md", ".pdf"} and not l.startswith("mock/")), "")
        if hit:
            return hit
    elif kind == "slides":
        hit = next((f for f, l in low if Path(l).suffix in SLIDES_EXT), "")
        if hit:
            return hit
    elif kind == "data":
        hit = next((f for f, l in low if Path(l).suffix in (DATA_EXT | {".html"})), "")
        if hit:
            return hit
    elif kind in ("writing", "proposal"):
        hit = next((f for f, l in low if Path(l).suffix in (WRITING_EXT | DOC_EXT)), "")
        if hit:
            return hit
    elif kind == "code":
        for prefer in ("readme.md", "src/app.tsx", "src/main.ts", "src/main.py", "main.py", "main.go", "index.html"):
            hit = next((f for f, l in low if l == prefer or l.endswith("/" + prefer)), "")
            if hit:
                return hit
        hit = next((f for f, l in low if Path(l).suffix in CODE_EXT), "")
        if hit:
            return hit
    return files[0]


def solution_assets(root: Path, files: list[str]) -> dict:
    """给「图文标书与原型」工作面提取原型网页入口与 shots/ 截图录屏素材篮。"""
    proto_rel = next(
        (f for f in files if f.lower() in ("mock/index.html", "prototype/index.html", "index.html") or (
            f.lower().startswith(("mock/", "prototype/")) and f.lower().endswith(".html")
        )),
        "",
    )
    shots = []
    for f in files:
        fl = f.lower()
        suf = Path(fl).suffix
        if (fl.startswith(("shots/", "screenshots/", "assets/shots/", "images/")) or "图" in Path(f).stem) and (
            suf in IMAGE_EXT or suf in {".mp4", ".mov", ".webm"}
        ):
            shots.append({"rel": f, "name": Path(f).name, "media": "video" if suf in {".mp4", ".mov", ".webm"} else "image"})
    return {"proto_rel": proto_rel, "shots": shots[:40]}


def _default_trace_mode(kind: str) -> str:
    return "detailed" if kind in ("code", "solution", "data") else "compact"


def open_project(raw_path: str) -> dict:
    """打开或切换一个目录工作台：扫描树、识别画像（尊重手动覆盖或智能自适应）、落库并激活变动监听。"""
    root = resolve_project(raw_path)
    key = str(root)
    tree = scan_tree(root)
    files = flat_files(tree)
    auto_kind, stats = _classify_dir(root, tree)
    row = db.q1("SELECT * FROM projects WHERE path=?", (key,))
    kind_mode = (row.get("kind_mode") or "auto") if row else "auto"
    kind = (row.get("kind") or auto_kind) if (row and kind_mode == "manual" and row.get("kind") in PROFILES) else auto_kind
    configured = int(row.get("configured") or 0) if row else 0
    rule_note = str(row.get("rule_note") or "") if row else ""
    saved_tm = str(row.get("trace_mode") or "") if row else ""
    trace_mode = saved_tm if saved_tm in ("detailed", "compact") else _default_trace_mode(kind)
    recommended = _pick_squad(kind)
    now = db.now()
    try:
        dmt = int(root.stat().st_mtime * 1000)
    except OSError:
        dmt = now

    defaults = PROFILES.get(kind, PROFILES["general"])["suggestions"]
    if row:
        saved_squad = [w for w in (row.get("squad") or []) if registry.get(w)]
        squad = (saved_squad or recommended) if configured else recommended
        suggestions = row.get("suggestions") or defaults
        db.ex("UPDATE projects SET name=?, kind=?, kind_mode=?, squad=?, dir_mtime=?, last_opened_at=? WHERE path=?",
              (root.name, kind, kind_mode, json.dumps(squad, ensure_ascii=False), dmt, now, key))
    else:
        squad = recommended
        suggestions = defaults
        db.insert("projects", path=key, name=root.name, kind=kind, kind_mode="auto", configured=0, rule_note="",
                  trace_mode="", squad=squad, suggestions=suggestions, dir_mtime=dmt, last_opened_at=now)

    if _auto_pipeline(root, kind):
        tree = scan_tree(root)
        files = flat_files(tree)
    _WATCHED[key] = dir_fingerprint(root)
    ensure_context_file(root, kind=kind, rule_note=rule_note)
    cst = context_stats(root)
    context_inited = bool(row.get("context_inited")) if row else False
    return {
        "project": {
            "path": key,
            "name": root.name,
            "kind": kind,
            "kind_mode": kind_mode,
            "auto_kind": auto_kind,
            "configured": bool(configured),
            "rule_note": rule_note,
            "trace_mode": trace_mode,
            "resident_worker": _resident_choice(key, kind),
            "resident_model": _resident_model(key),
            "context_inited": context_inited,
            "evolved_count": cst["evolved_count"],
            "label": PROFILES.get(kind, PROFILES["general"])["label"],
            "summary": _summary_line(kind, stats),
            "squad": squad,
            "recommended_squad": recommended,
            "suggestions": suggestions,
            "context_rel": context_file_rel(root),
            "primary_file": pick_primary_file(root, kind, files),
            "site": site_base(key),
            "solution": solution_assets(root, files),
            "last_opened_at": now,
            "goal": _goal_of(key),
            "goal_owned": _goal_owned(key),
            "pipeline": _pipeline_of(key),
        },
        "profiles": profiles_catalog(),
        "tree": tree,
        "files": files,
    }


RAW_MEDIA = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mp3", ".m4a", ".wav", ".flac", ".aac"}


def has_raw_media(root: Path) -> bool:
    """文件夹里有没有录好的音视频素材（出片流程自己的 drafts/、final/、audio/、assets/ 不算）。"""
    skip = {"drafts", "final", "audio", "assets", "scenes", "style_frames", ".yip", ".git", "node_modules"}
    stack = [root]
    seen = 0
    while stack and seen < 4000:
        d = stack.pop()
        try:
            items = list(d.iterdir())
        except OSError:
            continue
        for x in items:
            seen += 1
            if x.is_dir():
                if x.name not in skip and not x.name.startswith("."):
                    stack.append(x)
            elif x.suffix.lower() in RAW_MEDIA:
                return True
    return False


def _has_other_work(root: Path) -> bool:
    """文件夹里已经有别的活（代码、表格、幻灯片、文档）：不替主人搭出片流程，菜单里留着「按出片流程搭」。"""
    other = CODE_EXT | SLIDES_EXT | DATA_EXT | DOC_EXT
    for x in root.rglob("*"):
        rel = x.relative_to(root).parts
        if rel and (rel[0].startswith(".") or rel[0] in ("node_modules",)):
            continue
        if x.is_file() and (x.suffix.lower() in other or x.name in CODE_MARKERS):
            return True
    return False


def _auto_pipeline(root: Path, kind: str, topic: str = "") -> bool:
    """音视频项目、文件夹里又没有录好的素材：要做的是从选题出一条片，直接按出片流程搭。有素材的照旧用剪辑工作台。"""
    from . import pipeline
    if kind != "media" or pipeline.enabled(root) or has_raw_media(root) or _has_other_work(root):
        return False
    pipeline.scaffold(root, topic=topic or _topic_from_name(root.name))
    return True


def _topic_from_name(name: str) -> str:
    """文件夹名当选题的起点：去掉「02_」这类编号。"""
    return re.sub(r"^\d+[\s_\-.、]+", "", name or "").strip()


def _pipeline_of(key: str) -> dict | None:
    from . import pipeline
    try:
        return pipeline.status(key)
    except Exception:  # noqa: BLE001 — 流程文件坏了不挡项目打开
        return None


def _goal_owned(key: str) -> bool:
    from . import goals
    return goals.owned_dir(key)


def _goal_of(key: str) -> dict | None:
    from . import goals
    g = goals.for_project(key)
    return {"id": g["id"], "status": g["status"], "title": g["title"]} if g else None


def _resident_choice(key: str, kind: str) -> str:
    from . import resident
    return resident.choice(key, kind)


def _resident_model(key: str) -> str:
    from . import resident
    return resident.model_choice(key)


def configure_project(raw_path: str, kind: str, squad: list[str], rule_note: str = "", trace_mode: str = "") -> dict:
    """首次打开目录的「开工设定卡」或点齿轮修改目录配置：一步保存模式、驻场小队、过程展示模式与目录规矩。"""
    root = resolve_project(raw_path)
    key = str(root)
    if not db.q1("SELECT path FROM projects WHERE path=?", (key,)):
        open_project(key)
    tree = scan_tree(root)
    files = flat_files(tree)
    auto_kind, stats = _classify_dir(root, tree)
    if kind == "auto" or not kind:
        mode = "auto"
        final_kind = auto_kind
    elif kind in PROFILES:
        mode = "manual" if kind != auto_kind else "auto"
        final_kind = kind
    else:
        raise ValueError("不支持的项目类型")
    clean_squad = [w for w in dict.fromkeys(str(x).strip() for x in (squad or [])) if registry.get(w)] or _pick_squad(final_kind)
    clean_rule = (rule_note or "").strip()[:2000]
    row0 = db.q1("SELECT trace_mode FROM projects WHERE path=?", (key,)) or {}
    final_tm = trace_mode if trace_mode in ("detailed", "compact") else (
        row0.get("trace_mode") if row0.get("trace_mode") in ("detailed", "compact") else _default_trace_mode(final_kind)
    )
    suggestions = PROFILES[final_kind]["suggestions"]
    now = db.now()
    db.ex(
        "UPDATE projects SET kind=?, kind_mode=?, configured=1, rule_note=?, trace_mode=?, squad=?, suggestions=?, last_opened_at=? WHERE path=?",
        (final_kind, mode, clean_rule, final_tm, json.dumps(clean_squad, ensure_ascii=False),
         json.dumps(suggestions, ensure_ascii=False), now, key),
    )
    _sync_rule_to_context(root, clean_rule)
    if _auto_pipeline(root, final_kind):
        files = flat_files(scan_tree(root))
    row = db.q1("SELECT context_inited FROM projects WHERE path=?", (key,))
    cst = context_stats(root)
    events.publish("project_updated", {"path": key})
    return {
        "path": key,
        "name": root.name,
        "kind": final_kind,
        "kind_mode": mode,
        "auto_kind": auto_kind,
        "configured": True,
        "rule_note": clean_rule,
        "trace_mode": final_tm,
        "resident_worker": _resident_choice(key, final_kind),
        "resident_model": _resident_model(key),
        "context_inited": bool(row.get("context_inited")) if row else False,
        "evolved_count": cst["evolved_count"],
        "label": PROFILES[final_kind]["label"],
        "summary": _summary_line(final_kind, stats),
        "squad": clean_squad,
        "recommended_squad": _pick_squad(final_kind),
        "suggestions": suggestions,
        "context_rel": context_file_rel(root),
        "primary_file": pick_primary_file(root, final_kind, files),
        "site": site_base(key),
        "solution": solution_assets(root, files),
        "last_opened_at": now,
        "pipeline": _pipeline_of(key),
    }


def set_trace_mode(raw_path: str, trace_mode: str) -> dict:
    """快速切换本目录对话流的过程展示粒度：detailed（展开多队员过程）| compact（简洁隐藏明细）。"""
    if trace_mode not in ("detailed", "compact"):
        raise ValueError("trace_mode 只能是 detailed 或 compact")
    root = resolve_project(raw_path)
    key = str(root)
    if not db.q1("SELECT path FROM projects WHERE path=?", (key,)):
        open_project(key)
    db.ex("UPDATE projects SET trace_mode=? WHERE path=?", (trace_mode, key))
    events.publish("project_updated", {"path": key})
    return open_project(key)["project"]


def set_project_kind(raw_path: str, kind: str) -> dict:
    """切换目录工程类型：传 'auto' 恢复智能自适应，或传 7 类画像之一，并同步更新推荐驻场小队与起手建议。"""
    root = resolve_project(raw_path)
    key = str(root)
    tree = scan_tree(root)
    auto_kind, stats = _classify_dir(root, tree)
    if kind == "auto":
        mode = "auto"
        final_kind = auto_kind
    elif kind in PROFILES:
        mode = "manual"
        final_kind = kind
    else:
        raise ValueError("不支持的项目类型")
    squad = _pick_squad(final_kind)
    suggestions = PROFILES[final_kind]["suggestions"]
    now = db.now()
    if not db.q1("SELECT path FROM projects WHERE path=?", (key,)):
        open_project(key)
    db.ex(
        "UPDATE projects SET kind=?, kind_mode=?, squad=?, suggestions=?, last_opened_at=? WHERE path=?",
        (final_kind, mode, json.dumps(squad, ensure_ascii=False), json.dumps(suggestions, ensure_ascii=False), now, key),
    )
    _auto_pipeline(root, final_kind)
    events.publish("project_updated", {"path": key})
    return {
        "path": key,
        "name": root.name,
        "kind": final_kind,
        "kind_mode": mode,
        "auto_kind": auto_kind,
        "label": PROFILES[final_kind]["label"],
        "summary": _summary_line(final_kind, stats),
        "squad": squad,
        "recommended_squad": squad,
        "suggestions": suggestions,
        "context_rel": context_file_rel(root),
        "last_opened_at": now,
        "pipeline": _pipeline_of(key),
    }


def browse_dirs(raw_path: str = "") -> dict:
    """列出本机某个路径下的子文件夹，用于内置目录选择器（桌面端与浏览器通用）。"""
    base = Path(os.path.expanduser(raw_path.strip() or "~")).resolve()
    if not base.exists() or not base.is_dir():
        base = Path.home().resolve()
    dirs = []
    try:
        for entry in sorted(base.iterdir(), key=lambda x: x.name.lower()):
            if entry.is_dir() and not entry.name.startswith(".") and entry.name not in SKIP_DIRS:
                dirs.append({"name": entry.name, "path": str(entry)})
    except OSError:
        pass
    parent = str(base.parent) if base.parent != base and base.parent not in FORBIDDEN_ROOTS else ""
    return {"path": str(base), "parent": parent, "dirs": dirs[:200]}


RECENT_DONE_MS = 24 * 60 * 60 * 1000


def _calc_project_status(
    has_confirm: bool,
    has_live: bool,
    latest_done_at: int,
    last_opened_at: int,
    now_ms: int,
) -> str:
    if has_confirm:
        return "confirm"
    if has_live:
        return "working"
    if latest_done_at > last_opened_at and (now_ms - latest_done_at) <= RECENT_DONE_MS:
        return "done"
    return ""


def _project_has_pending_confirm(pp: str) -> bool:
    if db.q1(
        "SELECT 1 FROM approvals a JOIN tasks t ON t.id=a.main_id WHERE a.status='pending' AND t.project_path=? LIMIT 1",
        (pp,),
    ):
        return True
    if db.q1(
        "SELECT 1 FROM decisions d JOIN tasks t ON t.id=d.task_id WHERE d.status='pending_confirm' AND t.project_path=? LIMIT 1",
        (pp,),
    ):
        return True
    plan_wait = db.q1(
        "SELECT 1 FROM tasks WHERE parent_id IS NULL AND project_path=? AND status='running' AND note='等你点头' LIMIT 1",
        (pp,),
    )
    return bool(plan_wait)


def list_projects(limit: int = 12) -> list[dict]:
    """最近项目。Yip 为目标新建的文件夹不算项目，只从「目标」进。"""
    from . import goals
    now_ms = db.now()
    rows = db.q("SELECT * FROM projects ORDER BY last_opened_at DESC LIMIT ?", (limit * 3,))
    out = []
    for r in rows:
        p = Path(r["path"])
        if not p.is_dir() or goals.owned_dir(r["path"]):
            continue
        if len(out) >= limit:
            break
        opened_at = int(r["last_opened_at"] or 0)
        out.append({
            "path": r["path"],
            "name": r["name"],
            "kind": r.get("kind") or "general",
            "label": PROFILES.get(r.get("kind") or "general", PROFILES["general"])["label"],
            "squad": r.get("squad") or [],
            "last_opened_at": opened_at,
            **_activity(r["path"], opened_at, now_ms),
        })
    return out


def _activity(pp: str, last_opened_at: int, now_ms: int) -> dict:
    """项目卡第二行与下拉状态：最近一件事、谁在干、运行状态（在干活 / 等你确认 / 刚完成）；挂没挂目标。"""
    from . import goals
    from .workers import registry
    j = db.q1("SELECT id, title, status, note, worker_id, kind, updated_at FROM tasks WHERE parent_id IS NULL "
              "AND project_path=? AND COALESCE(kind,'') NOT IN ('trial') ORDER BY updated_at DESC LIMIT 1", (pp,))
    live_row = db.q1(
        "SELECT id FROM tasks WHERE parent_id IS NULL AND project_path=? "
        "AND COALESCE(kind,'') NOT IN ('trial') AND status NOT IN ('done','failed','cancelled') LIMIT 1",
        (pp,),
    )
    done_row = db.q1(
        "SELECT updated_at FROM tasks WHERE parent_id IS NULL AND project_path=? "
        "AND COALESCE(kind,'') NOT IN ('trial') AND status='done' ORDER BY updated_at DESC LIMIT 1",
        (pp,),
    )
    has_live = bool(live_row)
    has_confirm = _project_has_pending_confirm(pp)
    latest_done_at = int(done_row["updated_at"]) if done_row else 0
    run_status = _calc_project_status(has_confirm, has_live, latest_done_at, last_opened_at, now_ms)
    if not run_status:  # 没别的事，就看有没有服务开着
        from . import services, terminal
        if pp in terminal.service_projects() and services.any_running(pp):
            run_status = "serving"
    act: dict = {"live": has_live, "run_status": run_status, "last": None, "has_goal": bool(goals.for_project(pp))}
    if j:
        kid = db.q1("SELECT worker_id, title, status, note FROM tasks WHERE parent_id=? ORDER BY updated_at DESC LIMIT 1", (j["id"],)) or {}
        wid = j.get("worker_id") or kid.get("worker_id")
        card = registry.get(wid) if wid else None
        j_live = j["status"] not in db.TERMINAL
        act["last"] = {
            "title": (kid.get("title") if j_live and kid else None) or j["title"],
            "who": card.name if card else "", "worker_id": wid or "",
            "status": j["status"], "note": j.get("note") or "", "at": j["updated_at"],
        }
    return act


def update_squad(raw_path: str, squad: list[str]) -> dict:
    root = resolve_project(raw_path)
    key = str(root)
    clean = [w for w in dict.fromkeys(str(x).strip() for x in (squad or [])) if registry.get(w)]
    if not db.q1("SELECT path FROM projects WHERE path=?", (key,)):
        open_project(key)
    db.ex("UPDATE projects SET squad=?, last_opened_at=? WHERE path=?",
          (json.dumps(clean, ensure_ascii=False), db.now(), key))
    events.publish("project_updated", {"path": key})
    return {"path": key, "squad": clean}


def squad_for(project_path: str) -> list[str]:
    if not project_path:
        return []
    row = db.q1("SELECT squad FROM projects WHERE path=?", (project_path,))
    return list(row.get("squad") or []) if row else []


def project_kind(project_path: str) -> str:
    """获取目录画像类型（code / media / slides / data / proposal / writing / general）。"""
    if not project_path:
        return ""
    row = db.q1("SELECT kind FROM projects WHERE path=?", (project_path,))
    if row and row.get("kind"):
        return str(row["kind"])
    try:
        root = resolve_project(project_path)
        kind, _ = _classify_dir(root, scan_tree(root, max_depth=2, max_entries=120))
        return kind
    except ValueError:
        return "general"


def chat_context(project_path: str) -> str:
    """给目录协同对话注入当前项目的真实上下文（目录树、.yip/CONTEXT.md、工程说明文件）。"""
    try:
        root = resolve_project(project_path)
    except ValueError:
        return f"路径：{project_path}"
    kind = project_kind(str(root))
    label = PROFILES.get(kind, PROFILES["general"])["label"]
    tree = scan_tree(root, max_depth=2, max_entries=60)
    files = flat_files(tree, 40)
    parts = [
        f"项目名：{root.name}（{label}）",
        f"路径：{root}",
        "目录文件（节选）：\n" + ("\n".join(f"- {f}" for f in files) if files else "（空目录）"),
    ]
    from . import goals
    gb = goals.brief(str(root))
    if gb:
        parts.append(gb)
    ctx_p = root / context_file_rel(root)
    if ctx_p.is_file():
        try:
            txt = ctx_p.read_text("utf-8", errors="replace").strip()
            if txt:
                parts.append(f"项目上下文（{context_file_rel(root)}）：\n{txt[:2200]}")
        except OSError:
            pass
    # 代码/文档项目：顺带读 README / AGENTS / package.json / go.mod 摘要，确保闲聊问答言之有物
    for cand in ("README.md", "AGENTS.md", "CLAUDE.md", "package.json", "pyproject.toml", "go.mod"):
        fp = root / cand
        if fp.is_file():
            try:
                head = fp.read_text("utf-8", errors="replace").strip()[:1600]
                if head:
                    parts.append(f"参考文件 {cand}（节选）：\n{head}")
                    break
            except OSError:
                pass
    return "\n\n".join(parts)


_SUGGEST_DONE: dict[str, str] = {}  # 目录 → 上次生成建议时的文件清单签名；清单没变不再问模型
_SUGGEST_BUSY: set[str] = set()


async def refresh_suggestions_bg(raw_path: str) -> None:
    """后台用快模型结合真实文件名生成 3 条起手建议。同一份文件清单只生成一次，同一目录同时只跑一个。"""
    if not llm.configured():
        return
    try:
        root = resolve_project(raw_path)
    except ValueError:
        return
    key = str(root)
    tree = scan_tree(root, max_depth=2, max_entries=60)
    files = flat_files(tree, 40)
    if not files:
        return
    sig = "\n".join(files[:35])
    if key in _SUGGEST_BUSY or _SUGGEST_DONE.get(key) == sig:
        return
    _SUGGEST_BUSY.add(key)
    try:
        await _suggest(root, key, files)
        _SUGGEST_DONE[key] = sig
    finally:
        _SUGGEST_BUSY.discard(key)


async def _suggest(root: Path, key: str, files: list[str]) -> None:
    prompt = (
        f"你在帮用户看本地文件夹「{root.name}」，里面有这些文件：\n"
        + "\n".join(f"- {f}" for f in files[:35])
        + "\n请给出 3 条最实用、直接能开工的协作任务建议，结合上面的真实文件名。"
        "只输出 JSON：{\"suggestions\": [{\"title\": \"≤12 字动词短语\", \"prompt\": \"一句完整具体的任务指令\"}]}"
    )
    try:
        r = await asyncio.wait_for(llm.chat_json([{"role": "user", "content": prompt}], fast=True, timeout=20), 22)
        items = [
            {"title": str(x.get("title") or "").strip()[:18], "prompt": str(x.get("prompt") or "").strip()[:200]}
            for x in (r.get("suggestions") or [])
            if str(x.get("title") or "").strip() and str(x.get("prompt") or "").strip()
        ][:3]
        row = db.q1("SELECT suggestions FROM projects WHERE path=?", (key,)) or {}
        if items and items != row.get("suggestions"):  # 没变就不发「项目已更新」
            db.ex("UPDATE projects SET suggestions=? WHERE path=?", (json.dumps(items, ensure_ascii=False), key))
            events.publish("project_updated", {"path": key})
    except Exception:  # noqa: BLE001
        pass


REF_RE = re.compile(r"#([^\s#，。,；;！？!?]+)")


def expand_file_refs(raw_path: str, text: str) -> tuple[str, list[dict]]:
    """解析 #rel/path、#rel/path:L10-L25、#video.mp4@01:24 引用，拼成结构化上下文。"""
    if not raw_path or "#" not in (text or ""):
        return text, []
    try:
        root = resolve_project(raw_path)
    except ValueError:
        return text, []
    refs: list[dict] = []
    blocks: list[str] = []
    seen: set[str] = set()
    for m in REF_RE.finditer(text):
        token = m.group(1)
        if token in seen:
            continue
        seen.add(token)
        time_mark = ""
        line_range: tuple[int, int] | None = None
        rel = token
        if "@" in rel:
            rel, _, time_mark = rel.partition("@")
        else:
            lm = re.match(r"^(.+?):L?(\d+)(?:-L?(\d+))?$", rel, re.I)
            if lm:
                rel = lm.group(1)
                a = max(1, int(lm.group(2)))
                b = max(a, int(lm.group(3) or a))
                line_range = (a, b)
        try:
            p = safe_file(root, rel)
        except ValueError:
            continue
        if not p.exists():
            continue
        ref_info = {"rel": rel, "time": time_mark, "lines": list(line_range) if line_range else None}
        refs.append(ref_info)
        if time_mark:
            blocks.append(f"- 音视频时间点引用：`{rel}` 的 `{time_mark}` 附近")
        elif p.is_dir():
            kids = [c.name for c in sorted(p.iterdir())[:20] if not c.name.startswith(".")]
            blocks.append(f"- 目录引用：`{rel}/`（含：{'、'.join(kids) or '空'}）")
        elif is_text_editable(p):
            try:
                all_lines = p.read_text("utf-8", errors="replace").splitlines()
                if line_range:
                    a, b = line_range
                    seg = "\n".join(f"{i}: {ln}" for i, ln in enumerate(all_lines[a - 1:b], start=a))
                    blocks.append(f"- 文件片段 `{rel}`（第 {a}-{b} 行）：\n```\n{seg[:3000]}\n```")
                else:
                    head = "\n".join(all_lines[:80])
                    blocks.append(f"- 文件引用 `{rel}`（前 {min(len(all_lines), 80)} 行）：\n```\n{head[:2500]}\n```")
            except OSError:
                blocks.append(f"- 文件引用：`{rel}`")
        else:
            blocks.append(f"- 文件引用：`{rel}`（{file_kind(p)}）")
    if not blocks:
        return text, []
    return text + "\n\n## 主人引用的项目文件\n" + "\n".join(blocks), refs


def summary_for_plan(project_path: str, limit: int = 40) -> str:
    """给 Supervisor 拆解任务时提供的目录顶层文件清单。"""
    if not project_path:
        return ""
    try:
        root = resolve_project(project_path)
    except ValueError:
        return ""
    tree = scan_tree(root, max_depth=2, max_entries=limit)
    files = flat_files(tree, limit)
    if not files:
        return f"## 当前工作目录\n路径：{root}（目前是空目录）"
    return f"## 当前工作目录（所有队员直接在此目录原地读写，不要额外套建任务名子文件夹）\n路径：{root}\n已有文件：\n" + "\n".join(f"- {f}" for f in files)


# ---------- 新建项目（v14） ----------
KIND_WORDS = [  # 按句子猜类型：先命中的算
    ("media", r"视频|剪辑|音频|字幕|配音|口播|录屏|vlog|抖音|快手|视频号|出片"),
    ("slides", r"PPT|ppt|幻灯|课件|路演|讲稿|培训课"),
    ("solution", r"标书|投标|原型|方案书|解决方案|招标|白皮书|产品手册|使用手册|产品介绍文档"),
    ("proposal", r"审校|校对|合规|合同|审查|核查"),
    ("data", r"数据|表格|Excel|excel|尽调|报表|统计|分析"),
    ("code", r"代码|脚本|打包|安装包|接口|前端|后端|bug|Bug|程序|网页|网站|仓库|插件|App|app|部署|编译|测试"),
    ("writing", r"文章|公众号|写作|稿子|书稿|论文|作业|小说|周报|报告"),
    ("general", r"资料|整理|归档|台账|文件|收纳"),
]


CLIP_WORDS = (r"出片|爆款|科普|短视频|抖音|快手|视频号|B 站|B站|小红书视频|做一条|做条|一条.{0,8}视频|讲清|讲讲|聊聊|"
              r"的真相|揭秘|为什么|是什么|怎么回事|冷知识|盘点")


GENRE_CLIP = r"(?:产品|新品|新功能|功能).{0,10}(?:发布|介绍|宣传|演示)|发布(?:视频|片)|宣传片|演示视频|实操视频|教程视频|使用教程|录屏.{0,6}(?:剪|做成)"


def wants_pipeline(text: str) -> bool:
    """这句话是要做出一条片（走出片流程），不是剪已有素材。产品发布片、演示片也走出片流程，录屏当素材用。"""
    t = text or ""
    if re.search(GENRE_CLIP, t):
        return True
    return bool(re.search(CLIP_WORDS, t)) and not re.search(r"剪掉|粗剪|裁切|素材|录好的|已有", t)


def guess(text: str) -> dict:
    """「要做什么」一句话 → 名字、类型。名字去掉「帮我」这类开头，取前 16 个字以内，到第一个标点为止。"""
    import re as _re
    t = (text or "").strip()
    git = _re.search(r"(?:https?://|git@)\S+?(?:\.git)?(?=\s|$)", t)
    kind = "code" if git else ""
    if not kind:
        for k, pat in KIND_WORDS:
            if _re.search(pat, t):
                kind = k
                break
    body = _re.sub(r"^(?:请|帮我|帮忙|我想|我要|想要|给我|麻烦|给|为)+", "", _re.sub(r"(?:https?://|git@)\S+", "", t)).strip()
    body = _re.sub(r"(?:做|弄|搞|写|建|出)(?:一)?(?:个|份|套|版)", " ", body)
    head = _re.split(r"[，。,.!！?？;；\n：:]", body)[0].strip()
    name = head[:16]
    if len(head) > 16 and _re.match(r"[A-Za-z0-9]", head[16]) and _re.match(r"[A-Za-z0-9]", head[15]):
        name = name.rsplit(" ", 1)[0]  # 不把英文单词切断
    name = _re.sub(r"\s+", " ", name).strip() or "新项目"
    if git:
        name = _re.sub(r"\.git$", "", git.group(0).rstrip("/").split("/")[-1].split(":")[-1]) or name
    out_kind = kind or "general"
    from . import pipeline as _pl
    clip = (out_kind == "media" or bool(_re.search(GENRE_CLIP, t))) and wants_pipeline(t)
    return {"name": _re.sub(r'[\\/:*?"<>|]', "", name).strip() or "新项目", "kind": "media" if clip else out_kind,
            "pipeline": clip, "genre": _pl.guess_genre(t) if clip else ""}


def create_project(text: str, *, name: str = "", kind: str = "", parent: str = "", git: str = "",
                   pipeline: dict | None = None) -> dict:
    """建一个项目：在 parent（默认 工作文件夹/项目）下建文件夹，或把 git 仓库克隆进去；配好类型和推荐小队，返回打开后的信息。
    pipeline：{aspect, duration} 时按出片流程搭好文件夹。"""
    import re as _re
    import subprocess
    from . import settings
    g = guess(git or text)
    name = _re.sub(r'[\\/:*?"<>|]', "", (name or g["name"]).strip())[:40] or "新项目"
    base = Path(os.path.expanduser(parent)).resolve() if parent else (settings.workspace() / "项目")
    base.mkdir(parents=True, exist_ok=True)
    dst = base / name
    n = 1
    while dst.exists():
        n += 1
        dst = base / f"{name} {n}"
    if git:
        r = subprocess.run(["git", "clone", "--", git.strip(), str(dst)], capture_output=True, text=True, timeout=600)
        if r.returncode != 0:
            raise ValueError("克隆失败：" + ((r.stderr or "").strip().splitlines() or ["地址打不开"])[-1][:120])
    else:
        dst.mkdir(parents=True)
    k = kind if kind in PROFILES else ("code" if git else g["kind"])
    if k == "code" and not git:  # 新的代码工程先 git init：「改动」页按 git 比对
        subprocess.run(["git", "init", "-q"], cwd=dst, capture_output=True)
    if pipeline is not None and not git:
        from . import pipeline as pl
        k = "media"
        pl.scaffold(dst, topic=text, aspect=str(pipeline.get("aspect") or "9:16"),
                    duration=int(pipeline.get("duration") or 60), genre=str(pipeline.get("genre") or ""))
    info = open_project(str(dst))["project"]
    configure_project(str(dst), k, info.get("recommended_squad") or [])
    return open_project(str(dst))
