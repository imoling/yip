# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""目录工作台：本地目录扫描、7 类目录画像与驻场小队推荐、#文件引用展开、文本轻编辑与变动监听。"""
from __future__ import annotations

import asyncio
import json
import os
import re
from pathlib import Path

from . import db, events, llm
from .workers import registry

SKIP_DIRS = {
    ".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "target",
    ".next", ".nuxt", ".cache", ".yip", ".pytest_cache", ".mypy_cache", ".ruff_cache",
    ".DS_Store", ".Trash",
}
FORBIDDEN_ROOTS = {Path("/"), Path("/System"), Path("/Library"), Path("/usr"), Path("/bin"), Path("/sbin"), Path("/etc")}

CODE_MARKERS = {"package.json", "pyproject.toml", "Cargo.toml", "go.mod", "pom.xml", "build.gradle", "Makefile", "CMakeLists.txt"}
CODE_EXT = {".py", ".ts", ".tsx", ".js", ".jsx", ".mjs", ".rs", ".go", ".java", ".c", ".cpp", ".h", ".swift", ".kt", ".rb", ".php", ".vue", ".css", ".scss", ".sql", ".sh"}
MEDIA_EXT = {".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".mp3", ".m4a", ".wav", ".flac", ".aac", ".srt", ".ass"}
SLIDES_EXT = {".pptx", ".ppt", ".key"}
DATA_EXT = {".csv", ".tsv", ".xlsx", ".xls", ".parquet"}
DOC_EXT = {".docx", ".doc", ".pdf"}
WRITING_EXT = {".md", ".markdown", ".txt", ".rst"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}
TEXT_EDIT_EXT = WRITING_EXT | CODE_EXT | {".json", ".yaml", ".yml", ".toml", ".xml", ".html", ".htm", ".csv", ".tsv", ".srt", ".ass", ".log", ".ini", ".env", ".gitignore"}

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
        "squad": ["video-editor", "content-writer", "copyeditor"],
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

# 运行期正在写入的文件路径映射（绝对路径 -> {"task_id", "worker_id", "worker_name"}）
ACTIVE_WRITES: dict[str, dict] = {}
_WATCHED: dict[str, dict[str, float]] = {}


def resolve_project(raw_path: str) -> Path:
    s = (raw_path or "").strip()
    if not s:
        raise ValueError("请先选择一个文件夹")
    p = Path(os.path.expanduser(s)).resolve()
    if p in FORBIDDEN_ROOTS:
        raise ValueError("不能直接把系统根目录当成工作目录")
    if not p.exists() or not p.is_dir():
        raise ValueError("文件夹不存在或已被移走")
    return p


def safe_file(root: Path, rel: str) -> Path:
    r = (rel or "").strip().lstrip("/")
    if not r:
        raise ValueError("缺少文件路径")
    p = (root / r).resolve()
    if p != root and root not in p.parents:
        raise ValueError("路径超出了当前项目范围")
    return p


def file_kind(p: Path) -> str:
    suf = p.suffix.lower()
    if suf in MEDIA_EXT:
        return "media"
    if suf in IMAGE_EXT:
        return "image"
    if suf in CODE_EXT:
        return "code"
    if suf in SLIDES_EXT:
        return "slides"
    if suf in DATA_EXT:
        return "sheet"
    if suf in DOC_EXT or suf in WRITING_EXT or suf in (".html", ".htm", ".json", ".yaml", ".yml"):
        return "doc"
    return "other"


def is_text_editable(p: Path) -> bool:
    if p.suffix.lower() in TEXT_EDIT_EXT:
        return True
    if not p.exists() or not p.is_file():
        return False
    if p.stat().st_size > 2 * 1024 * 1024:
        return False
    try:
        head = p.read_bytes()[:2048]
        return b"\x00" not in head
    except OSError:
        return False


def mark_write_start(path: Path, task_id: str, worker_id: str | None) -> str | None:
    """检查并发写冲突并登记正在写入的文件。返回冲突提示（无冲突返回 None）。"""
    key = str(path.resolve())
    cur = ACTIVE_WRITES.get(key)
    if cur and cur.get("task_id") != task_id:
        return f"队友「{cur.get('worker_name') or '其他队员'}」正在修改 {path.name}，请先在小队频道沟通或写到独立文件"
    card = registry.get(worker_id) if worker_id else None
    ACTIVE_WRITES[key] = {
        "task_id": task_id,
        "worker_id": worker_id or "",
        "worker_name": card.name if card else "队员",
    }
    events.publish("fs_changed", {"path": str(path.parent), "file": key, "active": True})
    return None


def mark_write_end(path: Path, task_id: str) -> None:
    key = str(path.resolve())
    cur = ACTIVE_WRITES.get(key)
    if cur and cur.get("task_id") == task_id:
        ACTIVE_WRITES.pop(key, None)
    events.publish("fs_changed", {"path": str(path.parent), "file": key, "active": False})


def scan_tree(root: Path, max_depth: int = 4, max_entries: int = 1500, sub: str = "") -> list[dict]:
    """扫描目录树，忽略噪音构建目录，附带文件类型和队员实时写入状态。

    按层扫：先把上一层扫全再往下钻，额度用完时浅层不会缺东西；没扫到孩子的文件夹标 partial，
    前端展开时用 sub 单独再要这一层。sub 是相对 root 的子文件夹，返回的 rel 仍相对 root。
    """
    base = (root / sub).resolve() if sub else root
    if sub:
        base.relative_to(root.resolve())  # 不许跳出项目
    count = 0
    top: list[dict] = []
    queue: list[tuple[Path, list[dict], int, dict | None]] = [(base, top, 0, None)]
    while queue:
        cur, out, depth, holder = queue.pop(0)
        try:
            items = sorted(cur.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except OSError:
            continue
        for entry in items:
            name = entry.name
            if name in SKIP_DIRS or name.startswith("._"):
                continue
            if count >= max_entries and depth > 0:
                break
            count += 1
            rel = str(entry.relative_to(root)) if not sub else str(Path(sub) / entry.relative_to(base))
            if entry.is_dir():
                node = {"name": name, "rel": rel, "dir": True, "children": [], "partial": True}
                out.append(node)
                if depth + 1 <= max_depth:
                    queue.append((entry, node["children"], depth + 1, node))
                continue
            try:
                st = entry.stat()
                sz, mt = st.st_size, int(st.st_mtime * 1000)
            except OSError:
                sz, mt = 0, 0
            active = ACTIVE_WRITES.get(str(entry.resolve()))
            out.append({
                "name": name,
                "rel": rel,
                "dir": False,
                "kind": file_kind(entry),
                "size": sz,
                "mtime": mt,
                "editable": entry.suffix.lower() in TEXT_EDIT_EXT or name.lower() in TEXT_EDIT_EXT,
                "active_worker": active["worker_name"] if active else "",
            })
        else:
            if holder is not None:  # 这一层扫全了
                holder.pop("partial", None)
    return top


def flat_files(tree: list[dict], limit: int = 200) -> list[str]:
    out: list[str] = []

    def rec(nodes: list[dict]) -> None:
        for n in nodes:
            if len(out) >= limit:
                return
            if n.get("dir"):
                rec(n.get("children") or [])
            else:
                out.append(n["rel"])

    rec(tree)
    return out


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

    if (has_mock_dir and counts["doc"] + counts["writing"] >= 1) or (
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


def dir_fingerprint(root: Path) -> dict[str, float]:
    out: dict[str, float] = {}
    try:
        for entry in root.iterdir():
            if entry.name in SKIP_DIRS or (entry.name.startswith(".") and entry.name != ".yip"):
                continue
            try:
                out[entry.name] = entry.stat().st_mtime
            except OSError:
                pass
    except OSError:
        pass
    return out


CTX_MARKER = "<!-- yip-project-context:v2 -->"
EVOLVE_HEADER = "## 演进沉淀"
EVOLVE_HINT = "<!-- 每次任务交付、代码审查或主人纠偏后自动提炼更新，去重保留最关键的 12 条 -->"
EVOLVE_EMPTY = "- 暂无演进记录（随任务执行自动沉淀架构认知、踩坑经验与口径结论）"
USER_HEADER = "## 主人手写补充"
USER_HINT = "<!-- 你可以在这里直接补充要求，保存后队员下一轮会自动照着做；系统刷新不会覆盖本区块 -->"
_INIT_RUNNING: set[str] = set()


def context_file_rel(root: Path) -> str:
    """目录上下文文件相对路径：兼容已有 YIP_CONTEXT.md，否则用 .yip/CONTEXT.md。"""
    if (root / "YIP_CONTEXT.md").is_file():
        return "YIP_CONTEXT.md"
    return ".yip/CONTEXT.md"


def _extract_md_section(text: str, header: str) -> str:
    m = re.search(rf"^{re.escape(header)}\s*$", text or "", re.M)
    if not m:
        return ""
    rest = text[m.end():]
    nxt = re.search(r"^##\s+", rest, re.M)
    body = rest[:nxt.start()] if nxt else rest
    lines = [
        ln for ln in body.splitlines()
        if ln.strip() and not ln.strip().startswith("<!--") and ln.strip() != EVOLVE_EMPTY
    ]
    return "\n".join(lines).strip()


def _parse_bullet_lines(body: str) -> list[str]:
    out: list[str] = []
    for raw in (body or "").splitlines():
        s = raw.strip()
        if not s or s.startswith("<!--") or s == EVOLVE_EMPTY:
            continue
        s = re.sub(r"^[-*•\d.\s]+", "", s).strip()
        if len(s) >= 3 and s not in out:
            out.append(s[:220])
    return out


def _needs_context_init(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return True
    if "（在这里写清这个目录要做什么" in t:
        return True
    # 旧版单次任务看板曾误覆盖目录上下文（含「## 队员分工」且无 v2 标记），自动迁移升级
    if CTX_MARKER not in t and ("## 队员分工" in t or "· 项目上下文" in t.splitlines()[0]):
        return True
    return False


def _scan_repo_signals(root: Path, kind: str) -> tuple[list[str], list[str], list[str]]:
    """毫秒级静态抽取目录结构、常用构建测试命令与已有工程规范（/init 用）。"""
    label = PROFILES.get(kind, PROFILES["general"])["label"]
    overview: list[str] = [f"工作面类型：{label}"]

    # 1. 读取 README 首段有效简介
    for rname in ("README.md", "README_CN.md", "readme.md", "README.txt"):
        rp = root / rname
        if rp.is_file():
            try:
                lines = rp.read_text("utf-8", errors="replace").splitlines()
                para: list[str] = []
                for ln in lines[:45]:
                    s = ln.strip()
                    if not s or s.startswith(("#", "!", "[!", "<", "```", "---", ">")):
                        if para:
                            break
                        continue
                    para.append(s)
                    if sum(len(x) for x in para) >= 160:
                        break
                if para:
                    overview.append("项目简介：" + " ".join(para)[:200])
                    break
            except OSError:
                pass

    # 2. 顶层关键子目录与核心入口文件
    top_dirs: list[str] = []
    top_files: list[str] = []
    try:
        for entry in sorted(root.iterdir(), key=lambda x: x.name.lower()):
            if entry.name in SKIP_DIRS or entry.name.startswith("."):
                continue
            if entry.is_dir():
                try:
                    sub_cnt = sum(1 for c in entry.iterdir() if not c.name.startswith("."))
                except OSError:
                    sub_cnt = 0
                top_dirs.append(f"`{entry.name}/`（{sub_cnt} 项）")
            elif entry.is_file():
                top_files.append(entry.name)
    except OSError:
        pass
    if top_dirs:
        overview.append("顶层模块：" + "、".join(top_dirs[:8]))
    if top_files:
        overview.append("根目录文件：" + "、".join(f"`{n}`" for n in top_files[:8]))

    # 3. 抽取常用构建 / 测试 / 工作流命令
    cmds: list[str] = []
    pkg_p = root / "package.json"
    if pkg_p.is_file():
        try:
            pkg = json.loads(pkg_p.read_text("utf-8", errors="replace"))
            if pkg.get("description") and not any(x.startswith("项目简介：") for x in overview):
                overview.insert(1, f"项目简介：{str(pkg['description']).strip()[:180]}")
            scripts = pkg.get("scripts") or {}
            for k in ("dev", "start", "build", "test", "lint", "typecheck", "check"):
                if k in scripts:
                    cmds.append(f"`npm run {k}`：{str(scripts[k])[:90]}")
        except Exception:  # noqa: BLE001
            pass

    gomod = root / "go.mod"
    if gomod.is_file():
        try:
            head = gomod.read_text("utf-8", errors="replace")
            m = re.search(r"^module\s+(\S+)", head, re.M)
            if m:
                overview.append(f"Go 模块：`{m.group(1)}`")
        except OSError:
            pass
        cmds.extend(["`go test ./...`：运行 Go 单元测试", "`go build ./...`：编译检查全量包"])

    pyproj = root / "pyproject.toml"
    if pyproj.is_file() or (root / "pytest.ini").is_file() or (root / "tests").is_dir() and any(f.endswith(".py") for f in top_files):
        py_bin = ".venv/bin/pytest" if (root / ".venv" / "bin" / "pytest").exists() else "pytest"
        cmds.append(f"`{py_bin} -q`：运行 Python 测试套件")

    if (root / "Cargo.toml").is_file():
        cmds.extend(["`cargo check`：Rust 类型与编译检查", "`cargo test`：运行 Rust 测试"])

    mk = root / "Makefile"
    if mk.is_file():
        try:
            targets = re.findall(r"^([a-zA-Z0-9_-]{2,20})\s*:(?!=)", mk.read_text("utf-8", errors="replace"), re.M)
            uniq_t = [t for t in dict.fromkeys(targets) if t not in ("PHONY", "all", "FORCE")][:5]
            if uniq_t:
                cmds.append("Makefile 目标：" + "、".join(f"`make {t}`" for t in uniq_t))
        except OSError:
            pass

    if (root / "app" / "package.json").is_file():
        cmds.append("前端子工程：`cd app && npx tsc --noEmit && npm run build`")

    if not cmds:
        workflow_defaults = {
            "writing": ["先核对素材与事实出处，成稿做去 AI 腔与标点一致性自检"],
            "media": ["保留原始音视频素材只读，字幕输出同名 `.srt`，粗剪另存新文件"],
            "solution": ["功能章节先在 `mock/` 搭高保真界面并截图入 `shots/`，招标 `▲` 证明项单独列真机补拍清单"],
            "slides": ["幻灯片正文提炼结论短句，口语化逐页讲稿写进备注并控时"],
            "data": ["所有统计口径标注源表与字段，可视化优先产出离线可交互 HTML"],
            "proposal": ["审校结果按「位置 / 问题 / 建议改为 / 依据」结构化输出，不直接覆盖原稿"],
            "general": ["批量重命名或归档前先输出新旧路径对照表，不删除原始文件"],
        }
        cmds.extend(workflow_defaults.get(kind, ["直接在当前目录原地读写交付，修改前先看清现有文件结构"]))

    # 4. 从仓库已有的 AGENTS.md / CLAUDE.md 提取前几条关键规矩（不复制整篇）
    rules: list[str] = []
    for ag_name in ("AGENTS.md", "CLAUDE.md"):
        ap = root / ag_name
        if ap.is_file():
            try:
                raw_ag = ap.read_text("utf-8", errors="replace")
                rules.append(f"目录内存在 `{ag_name}`，动手前优先遵守其中的术语与架构约束")
                for ln in raw_ag.splitlines():
                    s = ln.strip()
                    if s.startswith(("- ", "* ")) and 8 <= len(s) <= 120:
                        rules.append(s[2:].strip())
                        if len(rules) >= 5:
                            break
                break
            except OSError:
                pass
    if kind == "code" and not any("MD" in r or "文档" in r for r in rules):
        rules.append("代码工程默认直接修改源码并通过测试验证，不生成多余的总结 `.md` 报告污染仓库")

    return overview[:6], cmds[:6], rules[:6]


def _render_context_doc(
    name: str,
    overview: list[str],
    cmds: list[str],
    rules: list[str],
    evolved: list[str],
    user_body: str,
) -> str:
    ev_block = "\n".join(f"- {x}" for x in evolved[:12]) if evolved else EVOLVE_EMPTY
    ov_block = "\n".join(f"- {x}" for x in overview) if overview else "- 待扫描提取"
    cmd_block = "\n".join(f"- {x}" for x in cmds) if cmds else "- 按目录实际工具链执行"
    rule_block = "\n".join(f"- {x}" for x in rules) if rules else "- 在当前目录原地协作，保持既有命名与目录结构"
    parts = [
        CTX_MARKER,
        f"# {name} · 项目上下文",
        "## 项目定位与结构\n" + ov_block,
        "## 常用命令与工作流\n" + cmd_block,
        "## 协作约定与红线\n" + rule_block,
        f"{EVOLVE_HEADER}\n{EVOLVE_HINT}\n{ev_block}",
        f"{USER_HEADER}\n{USER_HINT}" + (f"\n{user_body}" if user_body.strip() else ""),
    ]
    return "\n\n".join(parts).rstrip() + "\n"


def _write_atomic(p: Path, content: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.yip.tmp")
    tmp.write_text(content, encoding="utf-8")
    tmp.replace(p)


def ensure_context_file(root: Path, kind: str = "", rule_note: str = "") -> Path:
    """确保目录上下文文件存在且为项目级 v2 结构（静态零延迟自动抽取，完整保留演进沉淀与手写补充）。"""
    rel = context_file_rel(root)
    p = root / rel
    if rel.startswith(".yip/"):
        p.parent.mkdir(parents=True, exist_ok=True)
        _ignore_yip_in_git(root)
    existing = ""
    if p.is_file():
        try:
            existing = p.read_text("utf-8", errors="replace")
        except OSError:
            existing = ""
    if existing and not _needs_context_init(existing):
        return p

    eff_kind = kind or project_kind(str(root)) or "general"
    user_body = _extract_md_section(existing, USER_HEADER)
    if rule_note and not user_body:
        user_body = "\n".join(f"- {ln.strip().lstrip('-*• ')}" for ln in rule_note.splitlines() if ln.strip())
    evolved = _parse_bullet_lines(_extract_md_section(existing, EVOLVE_HEADER))
    overview, cmds, rules = _scan_repo_signals(root, eff_kind)
    _write_atomic(p, _render_context_doc(root.name, overview, cmds, rules, evolved, user_body))
    return p


def context_stats(root: Path) -> dict:
    p = root / context_file_rel(root)
    if not p.is_file():
        return {"evolved_count": 0, "has_v2": False}
    try:
        txt = p.read_text("utf-8", errors="replace")
    except OSError:
        return {"evolved_count": 0, "has_v2": False}
    evolved = _parse_bullet_lines(_extract_md_section(txt, EVOLVE_HEADER))
    return {"evolved_count": len(evolved), "has_v2": CTX_MARKER in txt}


async def init_context_async(raw_path: str, *, extra_hint: str = "", force: bool = False) -> dict:
    """类 Claude Code `/init`：深度扫描目录结构、README、构建脚本与工程约定，生成/刷新 .yip/CONTEXT.md。
    完整保留已沉淀的「演进沉淀」和「主人手写补充」。
    """
    root = resolve_project(raw_path)
    key = str(root)
    if key in _INIT_RUNNING and not force:
        st = context_stats(root)
        return {"path": key, "rel": context_file_rel(root), "summary": "正在扫描提炼项目上下文", **st}
    _INIT_RUNNING.add(key)
    try:
        kind = project_kind(key) or "general"
        p = ensure_context_file(root, kind=kind)
        existing = p.read_text("utf-8", errors="replace") if p.is_file() else ""
        user_body = _extract_md_section(existing, USER_HEADER)
        evolved = _parse_bullet_lines(_extract_md_section(existing, EVOLVE_HEADER))
        overview, cmds, rules = _scan_repo_signals(root, kind)

        used_model = False
        if llm.configured():
            snippets: list[str] = []
            for cand in ("README.md", "AGENTS.md", "CLAUDE.md", "package.json", "pyproject.toml", "go.mod", "Cargo.toml", "Makefile"):
                fp = root / cand
                if fp.is_file():
                    try:
                        snippets.append(f"### {cand}\n{fp.read_text('utf-8', errors='replace')[:1800]}")
                    except OSError:
                        pass
                if len(snippets) >= 4:
                    break
            tree = scan_tree(root, max_depth=2, max_entries=80)
            files = flat_files(tree, 60)
            prompt = (
                f"你在执行类似 Claude Code `/init` 的项目上下文提炼，目标目录是 `{root.name}`（类型：{PROFILES.get(kind, PROFILES['general'])['label']}）。\n"
                + (f"主人额外提示：{extra_hint}\n" if extra_hint else "")
                + "目录文件树（节选）：\n" + ("\n".join(f"- {f}" for f in files) if files else "（空目录）")
                + ("\n\n关键文件内容节选：\n" + "\n\n".join(snippets) if snippets else "")
                + "\n\n请提炼出精炼、真实、可执行的项目底座信息（不要编造不存在的命令或模块），只输出 JSON：\n"
                '{"overview": ["项目定位、核心架构与关键目录职责（3~5 条）"], '
                '"commands": ["常用开发/测试/构建命令或标准作业流（2~5 条）"], '
                '"rules": ["协作约定、代码风格或交付红线（2~5 条）"], '
                '"brief": "一句话总结提炼了什么（≤60 字）"}'
            )
            try:
                r = await asyncio.wait_for(llm.chat_json([{"role": "user", "content": prompt}], fast=True, timeout=28), 30)
                m_ov = [str(x).strip().lstrip("-*• ") for x in (r.get("overview") or []) if str(x).strip()]
                m_cmd = [str(x).strip().lstrip("-*• ") for x in (r.get("commands") or []) if str(x).strip()]
                m_rl = [str(x).strip().lstrip("-*• ") for x in (r.get("rules") or []) if str(x).strip()]
                if m_ov:
                    overview = m_ov[:6]
                    used_model = True
                if m_cmd:
                    cmds = m_cmd[:6]
                if m_rl:
                    rules = m_rl[:6]
                brief = str(r.get("brief") or "").strip()[:100]
            except Exception:  # noqa: BLE001
                brief = ""
        else:
            brief = ""

        _write_atomic(p, _render_context_doc(root.name, overview, cmds, rules, evolved, user_body))
        db.ex("UPDATE projects SET context_inited=1 WHERE path=?", (key,))
        events.publish("fs_changed", {"path": key, "file": str(p)})
        events.publish("project_updated", {"path": key})
        summary = brief or f"已扫描「{root.name}」提炼 {len(overview)} 条结构定位、{len(cmds)} 条工作流命令与 {len(rules)} 条协作约定"
        return {
            "path": key,
            "rel": context_file_rel(root),
            "summary": summary,
            "used_model": used_model,
            "evolved_count": len(evolved),
        }
    finally:
        _INIT_RUNNING.discard(key)


def _norm_key(s: str) -> str:
    body = re.sub(r"^\[[^\]]+\]\s*", "", s or "")
    return re.sub(r"[\s，。,.！!？?；;：:、`\"'（）()\-]", "", body).lower()


def evolve_context_rule(raw_path: str, additions: list[str]) -> list[str]:
    """无需模型的确定性演进写入：把新规矩或纠偏去重合并进 .yip/CONTEXT.md 的「## 演进沉淀」。"""
    if not raw_path or not additions:
        return []
    try:
        root = resolve_project(raw_path)
    except ValueError:
        return []
    p = ensure_context_file(root)
    try:
        txt = p.read_text("utf-8", errors="replace")
    except OSError:
        return []
    ov = _parse_bullet_lines(_extract_md_section(txt, "## 项目定位与结构"))
    cmds = _parse_bullet_lines(_extract_md_section(txt, "## 常用命令与工作流"))
    rules = _parse_bullet_lines(_extract_md_section(txt, "## 协作约定与红线"))
    evolved = _parse_bullet_lines(_extract_md_section(txt, EVOLVE_HEADER))
    user_body = _extract_md_section(txt, USER_HEADER)

    seen = {_norm_key(x) for x in evolved}
    added: list[str] = []
    for raw in additions:
        item = str(raw or "").strip().lstrip("-*• ").rstrip("。")
        if len(item) < 5:
            continue
        k = _norm_key(item)
        if not k or any(k == old or (len(k) > 10 and (k in old or old in k)) for old in seen):
            continue
        seen.add(k)
        evolved.append(item[:200])
        added.append(item[:200])

    if not added:
        return []
    # 保持最近最关键的 12 条，避免上下文无限膨胀
    evolved = evolved[-12:]
    _write_atomic(p, _render_context_doc(root.name, ov, cmds, rules, evolved, user_body))
    events.publish("fs_changed", {"path": str(root), "file": str(p)})
    events.publish("project_updated", {"path": str(root)})
    return added


async def evolve_context_bg(
    raw_path: str,
    *,
    goal: str = "",
    result: str = "",
    decisions: list[dict] | None = None,
) -> list[str]:
    """Self-Improving 演进闭环：每次目录内任务交付或纠偏后，自动提炼可复用的项目架构认知、踩坑教训与口径规矩，
    去重更新进 .yip/CONTEXT.md 的「## 演进沉淀」。
    """
    if not raw_path:
        return []
    try:
        root = resolve_project(raw_path)
    except ValueError:
        return []
    decs = decisions or []
    # 1. 先提取明确的人工插话补充/推翻约束作为兜底
    rule_candidates: list[str] = []
    for d in decs:
        act = d.get("final_action") or d.get("intent")
        utt = str(d.get("utterance") or "").strip()
        if act in ("augment", "overturn") and 5 <= len(utt) <= 140:
            rule_candidates.append(f"[规矩] {utt}")

    if not llm.configured():
        return evolve_context_rule(str(root), rule_candidates[:2])

    p = ensure_context_file(root)
    try:
        txt = p.read_text("utf-8", errors="replace")
    except OSError:
        return []
    existing_evolved = _parse_bullet_lines(_extract_md_section(txt, EVOLVE_HEADER))
    prompt = (
        f"你在维护本地项目「{root.name}」的长期演进上下文（类似自演进的 CLAUDE.md）。\n"
        f"已有演进沉淀：\n" + ("\n".join(f"- {x}" for x in existing_evolved) if existing_evolved else "（暂无）")
        + f"\n\n刚刚完成的任务目标：{goal[:500]}\n"
        + (f"主人的中途插话纠偏：{json.dumps(decs, ensure_ascii=False)}\n" if decs else "")
        + f"执行结果与发现摘要：\n{(result or '')[:3200]}\n\n"
        "请判断这次执行中是否有**对本项目后续任务长期有用**的新增认知，只保留高信噪比条目（0~3 条）：\n"
        "- `[架构]` 关键文件职责、锁/状态边界、核心数据流事实（带具体文件名更好）\n"
        "- `[踩坑]` 环境/沙箱限制、易错点、验证有效的排查或构建方式\n"
        "- `[规矩]` 主人针对本项目强调的风格、口径或禁令\n"
        "- `[结论]` 本项目已拍板定案的技术方案或内容口径\n"
        "严禁记录「完成了几个子任务」「回答了什么闲聊」这类一次性过程流水账；若无值得长期沉淀的新发现，返回空数组。\n"
        "同时请把新条目与「已有演进沉淀」合并去重（淘汰过时或重复的说法，总数不超过 12 条）。\n"
        '只输出 JSON：{"added": ["新增条目的简短说明"], "merged": ["[架构|踩坑|规矩|结论] 合并去重后的完整列表（最多 12 条）"]}'
    )
    try:
        r = await asyncio.wait_for(llm.chat_json([{"role": "user", "content": prompt}], fast=True, timeout=25), 28)
        added = [str(x).strip().lstrip("-*• ") for x in (r.get("added") or []) if str(x).strip()]
        merged = [str(x).strip().lstrip("-*• ") for x in (r.get("merged") or []) if str(x).strip()]
        if not added and not merged:
            return evolve_context_rule(str(root), rule_candidates[:2])
        if merged:
            ov = _parse_bullet_lines(_extract_md_section(txt, "## 项目定位与结构"))
            cmds = _parse_bullet_lines(_extract_md_section(txt, "## 常用命令与工作流"))
            rules = _parse_bullet_lines(_extract_md_section(txt, "## 协作约定与红线"))
            user_body = _extract_md_section(txt, USER_HEADER)
            _write_atomic(p, _render_context_doc(root.name, ov, cmds, rules, merged[:12], user_body))
            events.publish("fs_changed", {"path": str(root), "file": str(p)})
            events.publish("project_updated", {"path": str(root)})
            return added or merged[-1:]
    except Exception:  # noqa: BLE001
        pass
    return evolve_context_rule(str(root), rule_candidates[:2])


def _ignore_yip_in_git(root: Path) -> None:
    exclude = root / ".git" / "info" / "exclude"
    if not exclude.is_file():
        return
    try:
        text = exclude.read_text("utf-8", errors="replace")
        if ".yip/" not in text.splitlines():
            sep = "" if not text or text.endswith("\n") else "\n"
            exclude.write_text(f"{text}{sep}.yip/\n", encoding="utf-8")
    except OSError:
        pass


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


def _sync_rule_to_context(root: Path, rule_note: str) -> None:
    p = ensure_context_file(root)
    clean = (rule_note or "").strip()
    if not clean:
        return
    try:
        txt = p.read_text("utf-8", errors="replace")
    except OSError:
        return
    marker = "## 主人手写补充"
    hint = "<!-- 你可以在这里直接补充要求，保存后队员下一轮会自动照着做；系统刷新不会覆盖本区块 -->"
    lines = [f"- {ln.strip().lstrip('-*• ')}" for ln in clean.splitlines() if ln.strip()]
    body = "\n".join(lines)
    if marker in txt:
        head, _, _ = txt.partition(marker)
        new_txt = f"{head.rstrip()}\n\n{marker}\n{hint}\n{body}\n"
    else:
        new_txt = f"{txt.rstrip()}\n\n{marker}\n{hint}\n{body}\n"
    p.write_text(new_txt, encoding="utf-8")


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
            "solution": solution_assets(root, files),
            "last_opened_at": now,
            "goal": _goal_of(key),
            "goal_owned": _goal_owned(key),
        },
        "profiles": profiles_catalog(),
        "tree": tree,
        "files": files,
    }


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
        "solution": solution_assets(root, files),
        "last_opened_at": now,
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


def list_projects(limit: int = 12) -> list[dict]:
    """最近项目。Yip 为目标新建的文件夹不算项目，只从「目标」进。"""
    from . import goals
    rows = db.q("SELECT * FROM projects ORDER BY last_opened_at DESC LIMIT ?", (limit * 3,))
    out = []
    for r in rows:
        p = Path(r["path"])
        if not p.is_dir() or goals.owned_dir(r["path"]):
            continue
        if len(out) >= limit:
            break
        out.append({
            "path": r["path"],
            "name": r["name"],
            "kind": r.get("kind") or "general",
            "label": PROFILES.get(r.get("kind") or "general", PROFILES["general"])["label"],
            "squad": r.get("squad") or [],
            "last_opened_at": r["last_opened_at"],
            **_activity(r["path"]),
        })
    return out


def _activity(pp: str) -> dict:
    """项目卡第二行：最近一件事、谁在干、是不是还在干；挂没挂目标。"""
    from . import goals
    from .workers import registry
    j = db.q1("SELECT id, title, status, note, worker_id, kind, updated_at FROM tasks WHERE parent_id IS NULL "
              "AND project_path=? AND COALESCE(kind,'') NOT IN ('trial') ORDER BY updated_at DESC LIMIT 1", (pp,))
    act: dict = {"live": False, "last": None, "has_goal": bool(goals.for_project(pp))}
    if j:
        kid = db.q1("SELECT worker_id, title, status, note FROM tasks WHERE parent_id=? ORDER BY updated_at DESC LIMIT 1", (j["id"],)) or {}
        wid = j.get("worker_id") or kid.get("worker_id")
        card = registry.get(wid) if wid else None
        live = j["status"] not in db.TERMINAL
        act.update(live=live, last={
            "title": (kid.get("title") if live and kid else None) or j["title"],
            "who": card.name if card else "", "worker_id": wid or "",
            "status": j["status"], "note": j.get("note") or "", "at": j["updated_at"]})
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


def read_text_file(raw_path: str, rel: str) -> dict:
    root = resolve_project(raw_path)
    p = safe_file(root, rel)
    if not p.is_file():
        raise FileNotFoundError(f"文件不存在：{rel}")
    if not is_text_editable(p):
        raise ValueError("这类文件不能按文本编辑")
    st = p.stat()
    return {
        "rel": rel,
        "name": p.name,
        "content": p.read_text("utf-8", errors="replace"),
        "mtime": int(st.st_mtime * 1000),
        "size": st.st_size,
    }


def write_text_file(raw_path: str, rel: str, content: str, expected_mtime: int | None = None) -> dict:
    root = resolve_project(raw_path)
    p = safe_file(root, rel)
    if expected_mtime is not None and p.is_file():
        cur_mt = int(p.stat().st_mtime * 1000)
        if abs(cur_mt - int(expected_mtime)) > 50:
            raise PermissionError("CONFLICT")
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f".{p.name}.yip.tmp")
    tmp.write_text(content or "", encoding="utf-8")
    tmp.replace(p)
    st = p.stat()
    events.publish("fs_changed", {"path": str(root), "file": str(p)})
    return {"rel": rel, "mtime": int(st.st_mtime * 1000), "size": st.st_size}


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


async def watch_loop() -> None:
    """后台轻量目录变动监听：外部工具或命令增删改文件时自动通知前端刷新。"""
    while True:
        await asyncio.sleep(1.5)
        for key in list(_WATCHED):
            p = Path(key)
            if not p.is_dir():
                _WATCHED.pop(key, None)
                continue
            now_fp = dir_fingerprint(p)
            if now_fp != _WATCHED.get(key):
                _WATCHED[key] = now_fp
                events.publish("fs_changed", {"path": key})



# ---------- 新建项目（v14） ----------
KIND_WORDS = [  # 按句子猜类型：先命中的算
    ("media", r"视频|剪辑|音频|字幕|配音|口播|录屏|vlog"),
    ("slides", r"PPT|ppt|幻灯|课件|路演|讲稿|培训课"),
    ("solution", r"标书|投标|原型|方案书|解决方案|招标"),
    ("proposal", r"审校|校对|合规|合同|审查|核查"),
    ("data", r"数据|表格|Excel|excel|尽调|报表|统计|分析"),
    ("code", r"代码|脚本|打包|安装包|接口|前端|后端|bug|Bug|程序|网页|网站|仓库|插件|App|app|部署|编译|测试"),
    ("writing", r"文章|公众号|写作|稿子|书稿|论文|作业|小说|周报|报告"),
    ("general", r"资料|整理|归档|台账|文件|收纳"),
]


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
    return {"name": _re.sub(r'[\\/:*?"<>|]', "", name).strip() or "新项目", "kind": kind or "general"}


def create_project(text: str, *, name: str = "", kind: str = "", parent: str = "", git: str = "") -> dict:
    """建一个项目：在 parent（默认 工作文件夹/项目）下建文件夹，或把 git 仓库克隆进去；配好类型和推荐小队，返回打开后的信息。"""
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
    info = open_project(str(dst))["project"]
    configure_project(str(dst), k, info.get("recommended_squad") or [])
    return open_project(str(dst))


def _unique_dest(dest: Path) -> Path:
    """目标路径已存在时自动追加编号，避免静默覆盖。"""
    if not dest.exists():
        return dest
    parent = dest.parent
    is_dotfile = dest.name.startswith(".") and dest.name.count(".") == 1
    stem = dest.name if is_dotfile else dest.stem
    suffix = "" if is_dotfile else dest.suffix
    i = 1
    while True:
        cand = parent / f"{stem} ({i}){suffix}"
        if not cand.exists():
            return cand
        i += 1


def safe_dir(root: Path, rel: str = "") -> Path:
    """解析项目内目标目录：空串为根目录；指向文件时取其父目录。"""
    r = (rel or "").strip().strip("/")
    if not r:
        return root
    target = safe_file(root, r)
    if target.is_file():
        return target.parent
    if not target.exists():
        raise ValueError("目标文件夹不存在")
    return target


def sanitize_rel_parts(rel_path: str) -> list[str]:
    """清理上传文件的相对路径，去掉越界和非法片段。"""
    cleaned = (rel_path or "").replace("\\", "/")
    parts: list[str] = []
    for seg in cleaned.split("/"):
        s = seg.strip()
        if not s or s in (".", ".."):
            continue
        if any(ord(ch) < 32 for ch in s):
            continue
        parts.append(s)
    if not parts:
        raise ValueError("文件名无效")
    return parts


def prepare_upload_dest(raw_path: str, rel_name: str, *, target_dir: str = "") -> tuple[Path, Path]:
    """校验并返回（项目根目录，最终唯一目标文件路径），自动建好父目录。"""
    root = resolve_project(raw_path)
    base = safe_dir(root, target_dir)
    parts = sanitize_rel_parts(rel_name)
    raw_dest = (base / Path(*parts)).resolve()
    if raw_dest != root and root not in raw_dest.parents:
        raise ValueError("路径超出了当前项目范围")
    dest = _unique_dest(raw_dest)
    if dest != root and root not in dest.parents:
        raise ValueError("路径超出了当前项目范围")
    dest.parent.mkdir(parents=True, exist_ok=True)
    return root, dest


def copy_paths_into(raw_path: str, sources: list[str], *, target_dir: str = "") -> list[dict]:
    """把本机已有文件或文件夹复制到项目目录内，重名自动编号。"""
    import shutil

    root = resolve_project(raw_path)
    base = safe_dir(root, target_dir)
    added: list[dict] = []
    for raw in sources:
        s = str(raw or "").strip()
        if not s:
            continue
        src = Path(os.path.expanduser(s)).resolve()
        if not src.exists():
            continue
        if src.is_dir():
            if base == src or src in base.parents:
                raise ValueError(f"不能把「{src.name}」复制到它自己里面")
            dest = _unique_dest(base / src.name)
            shutil.copytree(src, dest, symlinks=True)
            added.append({"rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": True})
        elif src.is_file():
            dest = _unique_dest(base / src.name)
            shutil.copy2(src, dest)
            added.append({"rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": False, "size": dest.stat().st_size})
    return added


def clipboard_file_paths() -> list[str]:
    """读取本机系统剪贴板里复制的文件/文件夹路径（macOS 访达 / Windows 资源管理器）。"""
    import subprocess
    import sys

    try:
        if sys.platform == "darwin":
            script = (
                'ObjC.import("AppKit");'
                'var pb = $.NSPasteboard.generalPasteboard;'
                'var urls = pb.readObjectsForClassesOptions($([$.NSURL]), $({NSPasteboardURLReadingFileURLsOnlyKey: true}));'
                'var out = [];'
                'if (urls) { for (var i = 0; i < urls.count; i++) out.push(ObjC.unwrap(urls.objectAtIndex(i).path)); }'
                'JSON.stringify(out);'
            )
            r = subprocess.run(["osascript", "-l", "JavaScript", "-e", script], capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and r.stdout.strip():
                data = json.loads(r.stdout.strip())
                if isinstance(data, list):
                    return [str(x) for x in data if x]
        elif sys.platform == "win32":
            ps = "Get-Clipboard -Format FileDropList | ForEach-Object { $_.FullName } | ConvertTo-Json -Compress"
            r = subprocess.run(["powershell", "-NoProfile", "-Command", ps], capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and r.stdout.strip():
                data = json.loads(r.stdout.strip())
                if isinstance(data, str):
                    return [data]
                if isinstance(data, list):
                    return [str(x) for x in data if x]
    except Exception:
        return []
    return []


def _validate_entry_name(name: str) -> str:
    s = (name or "").strip()
    if not s or s in (".", ".."):
        raise ValueError("名称不能为空")
    if "/" in s or "\\" in s or any(ord(ch) < 32 for ch in s):
        raise ValueError("名称不能包含斜杠或控制字符")
    return s


def create_folder(raw_path: str, name: str, *, parent: str = "") -> dict:
    """在项目内新建文件夹。"""
    root = resolve_project(raw_path)
    base = safe_dir(root, parent)
    clean = _validate_entry_name(name)
    dest = (base / clean).resolve()
    if root not in dest.parents:
        raise ValueError("路径超出了当前项目范围")
    if dest.exists():
        raise ValueError(f"「{clean}」已存在")
    dest.mkdir(parents=False, exist_ok=False)
    return {"rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": True}


def rename_entry(raw_path: str, rel: str, new_name: str) -> dict:
    """同目录重命名文件或文件夹。"""
    root = resolve_project(raw_path)
    src = safe_file(root, rel)
    if src == root or not src.exists():
        raise ValueError("文件或文件夹不存在")
    clean = _validate_entry_name(new_name)
    dest = (src.parent / clean).resolve()
    if root not in dest.parents:
        raise ValueError("路径超出了当前项目范围")
    if dest == src:
        return {"old_rel": src.relative_to(root).as_posix(), "rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": dest.is_dir()}
    if dest.exists():
        raise ValueError(f"「{clean}」已存在")
    old_rel = src.relative_to(root).as_posix()
    src.rename(dest)
    return {"old_rel": old_rel, "rel": dest.relative_to(root).as_posix(), "name": dest.name, "dir": dest.is_dir()}


def trash_entry(raw_path: str, rel: str) -> dict:
    """安全删除：移到系统废纸篓（macOS ~/.Trash），不直接物理清空。"""
    import shutil
    import sys

    root = resolve_project(raw_path)
    target = safe_file(root, rel)
    if target == root:
        raise ValueError("不能删除项目根目录")
    if not target.exists():
        raise ValueError("文件或文件夹不存在")
    old_rel = target.relative_to(root).as_posix()
    if sys.platform == "darwin":
        trash = Path.home() / ".Trash"
        trash.mkdir(parents=True, exist_ok=True)
        dest = _unique_dest(trash / target.name)
        shutil.move(str(target), str(dest))
    else:
        if target.is_dir():
            shutil.rmtree(target)
        else:
            target.unlink()
    return {"rel": old_rel, "trashed": True}
