# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""项目上下文文件（.yip/CONTEXT.md）生成、仓库信号扫描、/init 异步提炼与执行后自演进沉淀。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import db, events, llm
from .project_fs import SKIP_DIRS, flat_files, resolve_project, scan_tree


def _proj_profiles() -> dict:
    from . import project as _proj
    return _proj.PROFILES


def _proj_kind(raw_path: str) -> str:
    from . import project as _proj
    return _proj.project_kind(raw_path)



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
    label = _proj_profiles().get(kind, _proj_profiles()["general"])["label"]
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

    eff_kind = kind or _proj_kind(str(root)) or "general"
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
        kind = _proj_kind(key) or "general"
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
                f"你在执行类似 Claude Code `/init` 的项目上下文提炼，目标目录是 `{root.name}`（类型：{_proj_profiles().get(kind, _proj_profiles()['general'])['label']}）。\n"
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
