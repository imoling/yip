"""队员：单个子任务的工具调用循环，独立 compiled graph，thread_id = task:{id}。不感知全局。

配了模型（agent 模式）：

    load_context（读最新约束）→ agent（带工具调一次模型）→ gate（要不要问人）→ tools（执行）→ load_context …
                                    └─ 没有工具调用 / 到轮数上限 → finish

gate 要问人时落 approvals 记录，用 LangGraph interrupt() 停住；人在界面上点完，runner 用 Command(resume=…) 接着跑。
gate 本身没有副作用（记录按 tool_call id 去重），恢复时整节点重跑也安全；执行都在 tools 节点里。

没配模型（demo 模式）：保留原来的「选技能 → 跑演示脚本 → 汇总」，离线也能把插话流程走通。

约束以数据库为准：M1 实验证明运行中 update_state 会被正在跑的 run 覆盖，所以每轮开头从 DB 读约束。
"""
from __future__ import annotations

import asyncio
import json
import os
import random
import time
from pathlib import Path
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import context_file, db, events, guard, llm, memory, settings, team, textsim, verify
from .tools import Ctx, Tool, ToolError
from .tools import ask as t_ask
from .tools import files as t_files
from .tools import mail as t_mail
from .tools import mcp as t_mcp
from .tools import browser as t_browser
from .tools import office as t_office
from .tools import computer as t_computer
from .tools import page as t_page
from .tools import risk as t_risk
from .tools import shell as t_shell
from .tools import skills as t_skills
from .tools import todos as t_todos
from .tools import web as t_web
from .workers import registry, skill_exec


class WorkerState(TypedDict, total=False):
    task_id: str
    run_id: str
    worker_id: str
    goal: str
    constraints: list[str]
    seen: int                 # 已经用上的约束条数
    scratchpad: list[dict]    # demo 模式的过程记录
    step: int
    max_steps: int
    result: str | None
    mode: str                 # agent / demo
    messages: list[dict]      # agent 模式的对话（不含 system，system 每轮现拼）
    pending: list[dict]       # 这一轮要执行的 tool_calls
    reworks: int              # 验收没过、退回返工的次数
    verdict: dict | None      # 最近一次验收结果
    team_seen: int            # 小队频道里看到第几条了
    stuck: int                # 连着几轮工具全报错（卡住了）
    pro: bool                 # 已经换成难活模型
    call_hist: list[dict]     # 最近工具调用指纹（安全阀打转检测）
    budget_bonus: int         # 主人加额放宽的 Token 额度
    force_finish: bool        # 主人选择“先交现有成果”
    # deep 模式（worker_deep.py）
    inbox: list[str]          # 下次进 Deep Agent 要塞进去的话（返工意见、复查请求）
    wait: list[int]           # 等人放行的 approvals id
    again: bool               # 放行都已经有结果了，直接接着跑
    deep_thread: str          # Deep Agent 对话的 thread 后缀；推翻 / 改派换新的
    deep_secs: float


def step_delay() -> float:
    lo, _, hi = os.environ.get("SA_STEP_DELAY", "2,4").partition(",")
    return random.uniform(float(lo), float(hi or lo))


def _alive(s: WorkerState) -> bool:
    t = db.task(s["task_id"])
    return bool(t and t["run_id"] == s["run_id"])


def _main_of(task_id: str) -> dict:
    t = db.task(task_id) or {}
    return db.task(t["parent_id"]) if t.get("parent_id") else t


def ctx_of(s: WorkerState) -> Ctx:
    main = _main_of(s["task_id"])
    pp = (main.get("project_path") or "").strip()
    ws = Path(pp).expanduser().resolve() if pp else settings.workspace()
    return Ctx(task_id=s["task_id"], main_id=main.get("id", s["task_id"]), worker_id=s["worker_id"],
               workspace=ws, constraints=list(s.get("constraints") or []))


async def load_context(s: WorkerState) -> dict:
    main = _main_of(s["task_id"])
    if main.get("id"):
        context_file.pull_user_edits(main["id"])
    t = db.task(s["task_id"]) or {}
    cons = list(t.get("constraints") or [])
    out: dict = {"constraints": cons}
    if s.get("mode") == "agent":
        await toolset(registry.get(s["worker_id"]) or registry.general(), s, fresh=True)
        squashed = await squash_history(s)
        if squashed:
            s = {**s, "messages": squashed}
            out["messages"] = squashed
        new = cons[s.get("seen", 0):]
        if new:
            events.event(s["task_id"], "constraint_applied", f"这一轮起按新要求做：{'；'.join(new)}")
            out["messages"] = s["messages"] + [{"role": "user", "content": (
                "【插话补充，从现在起照这个做，和之前冲突的以这里为准】\n" + "\n".join(f"- {c}" for c in new))}]
            out["seen"] = len(cons)
        me = db.task(s["task_id"]) or {}
        if me.get("parent_id"):
            text, last = team.unread(me["parent_id"], s["task_id"], s.get("team_seen") or 0)
            if text:
                out["messages"] = out.get("messages", s["messages"]) + [{"role": "user", "content": text}]
                out["team_seen"] = last
    return out


# ---------- agent 模式 ----------
_TOOLSETS: dict[tuple[str, str], tuple[list[Tool], list]] = {}  # (task_id, run_id) → 这一轮的工具和技能


async def toolset(card, s: WorkerState, *, fresh: bool = False) -> tuple[list[Tool], list]:
    """一轮只算一次：load_context 现算（fresh），agent、gate、tools 三个节点取缓存。"""
    key = (s["task_id"], s.get("run_id") or "")
    if not fresh and key in _TOOLSETS:
        return _TOOLSETS[key]
    if len(_TOOLSETS) > 200:
        _TOOLSETS.clear()
    _TOOLSETS[key] = got = await _build_toolset(card, s)
    return got


async def _build_toolset(card, s: WorkerState) -> tuple[list[Tool], list]:
    pref = registry.prefs(card.id)
    skills = t_skills.for_worker(card, pref["skills"])
    tools = (t_web.TOOLS + t_files.TOOLS + t_shell.TOOLS + t_ask.TOOLS + t_todos.TOOLS
             + t_skills.tools_for(card, skills))
    if verify.browser():
        tools += t_page.TOOLS
    tools += t_office.TOOLS
    from .tools import media as t_media
    tools += t_media.tools_for(card.id)
    from .tools import video as t_video
    tools += t_video.tools_for_task(s["task_id"])
    from .tools import service as t_service
    tools += t_service.tools_for_task(s["task_id"])
    if t_browser.available():
        tools += t_browser.TOOLS
    if t_computer.available():
        tools += t_computer.TOOLS
    if t_mail.configured():
        tools += t_mail.TOOLS
    me = db.task(s["task_id"]) or {}
    if me.get("parent_id") and len(db.children(me["parent_id"])) > 1:
        tools += team.TOOLS
    try:
        tools += await t_mcp.tools_for(pref["connectors"])
    except Exception as e:  # noqa: BLE001 — 连接器坏了不挡主流程
        events.event(s["task_id"], "error", f"连接器没连上：{type(e).__name__}")
    return tools, skills


def _relay(me: dict) -> str:
    """前面接力的人交了什么：结果摘要放进提示，文件让队员自己去项目文件夹里看。"""
    out = []
    for pid in me.get("prereqs") or []:
        t = db.task(pid)
        if not t:
            continue
        card = registry.get(t["worker_id"])
        state = {"done": "已交", "failed": "中断了", "cancelled": "取消了"}.get(t["status"], t["status"])
        out.append(f"### {t['label']} {t['title']}（{card.name if card else t['worker_id']}，{state}）\n"
                   f"{(t['result'] or '没有留下说明').strip()[:1500]}")
    return ("## 前面的人交了什么\n" + "\n\n".join(out)) if out else ""


def system_prompt(card, s: WorkerState, skills) -> str:
    """整份系统提示（deep 引擎和考题用）；自家循环用 prompt_parts 分两段发。"""
    stable, live = prompt_parts(card, s, skills)
    return stable + "\n\n" + live


def prompt_parts(card, s: WorkerState, skills) -> tuple[str, str]:
    """（固定段，变化段）。固定段一件事里不变，放系统提示最前面，按前缀缓存的服务能命中；
    变化段（日期、要求、队友状态、记忆）每轮现拼，插在对话最后。"""
    y = settings.yip()
    main = _main_of(s["task_id"])
    in_project = bool((main.get("project_path") or "").strip())
    ws_dir = Path(main["project_path"]).expanduser().resolve() if in_project else settings.workspace()
    folder = (main.get("title") or "").replace("/", "-").strip()
    me = db.task(s["task_id"]) or {}
    title = (me.get("title") or "结果").replace("/", "-")
    mine = card.name.replace(" ", "")  # 笔记文件名带队员名：「整理成果-报告撰写员.md」，不用 A、B 代号
    cons = s.get("constraints") or []
    is_light = not me.get("hard") and (not me.get("parent_id") or len(db.children(me["parent_id"])) <= 1)
    if in_project:
        from . import project
        ctx_rel = project.context_file_rel(ws_dir)
        is_code_proj = project.project_kind(str(ws_dir)) == "code"
        ws_rules = (
            f"- 当前处于项目工作台模式，工作目录是 {ws_dir}，所有文件工具与命令都直接定位在这里；请原地读写目录里的文件，不要额外套建任务名子文件夹\n"
            + ("" if is_light else f"- 开工先 list_dir「.」看清目录现有结构（`{ctx_rel}` 里有项目最新上下文与约束）；接着已有文件改，不要另起一套\n")
        )
        code_rule = "- 代码、脚本、剪辑输出或网页直接写进当前目录合适的位置；写完自己检查能不能跑，有命令行就跑一下\n"
        doc_rule = (
            f"- 当前是软件工程代码仓：不要在代码仓里新建额外的 Markdown 汇报文件或工作笔记（如「{title}-{mine}.md」），"
            f"除非主人明确要求写文档（如 README / 设计文档）；工程结构与开发约定直接更新到「{ctx_rel}」，"
            "代码修改直接改源码并验证，最后在回复里简明交代改了哪些文件、跑了什么命令与结果；"
            "编译出的可执行文件、日志、补丁这类临时东西放到 `.yip/tmp/`，不要留在仓库里\n"
            if is_code_proj else
            f"- 文字类结果（需求、调研、测试报告、审查意见）写成 Markdown：「{title}-{mine}.md」（或直接按目录现有规范命名）；写完不要整篇复述\n"
        )
    else:
        ws_rules = (
            f"- 工作文件夹是 {ws_dir}，文件工具的路径都相对它；这件事的项目文件夹是「{folder}/」，大家都在里面干活\n"
            + ("" if is_light else f"- 开工先 list_dir「{folder}」看看已经有什么（`{context_file.FILENAME}` 里有项目最新上下文与约束）；接着前面的人的文件改，不要另起一套\n")
        )
        code_rule = (
            f"- 代码、网页这类能运行的东西直接写进项目文件夹（网页入口是「{folder}/index.html」，双击能打开，不依赖构建和联网）；"
            "写完要自己检查一遍能不能跑，有命令行就跑一下\n"
        )
        doc_rule = f"- 文字类结果（需求、调研、测试报告、审查意见）写成 Markdown：「{folder}/{title}-{mine}.md」；写完不要整篇复述\n"
    parts = [
        card.prompt[:4000],
        f"## 这次的活\n{s['goal']}",
        f"## 整件事\n{main.get('goal') or ''}",
        ("## 验收标准（交付后会逐条检查，不过会退回返工）\n" + "\n".join(f"- {a}" for a in me.get("accept") or []))
        if me.get("accept") else "",
        f"## 前任交接单（直接接着做，不要推倒重来）\n{me['handoff_note']}" if me.get("handoff_note") else "",
        _relay(me),
        "## 工作方式\n"
        + ws_rules
        + ("- 这是一件轻量单兵任务：直奔主题，拿到事实或完成目标就立刻交付，不要为了走流程额外去列目录、加载重型报告模板、截图或写长篇报告（除非主人明确要求写文档或截图）\n" if is_light else "")
        + "- 「附件/」里的文件只有任务里点名了才看\n"
        "- 公开信息先 web_search 再 web_fetch 看原文；只写查到的事实，不编数字，查不到写【待补充】\n"
        "- 报告、对比和文字类文档默认只写 Markdown（.md），不要额外生成 Word；只有主人或所用技能明确要求 PPT / Word / Excel / PDF 时，"
        "才用 make_pptx / make_docx / make_xlsx / make_pdf 直接生成对应格式（给了 Word 等真文件就不用再另写一份同内容的 .md）；"
        "不要自己写脚本；读这类文件用 read_file；改现有的 Word / PPT / Excel（按批注改、改几个字）先 office_outline 看位置，再 office_edit 按原文改，不要重新生成整份文件\n"
        "- web_fetch 读不出来、要点按钮翻页、要登录才能看的网站，用 browser_open 打开，按编号 browser_click / browser_type；"
        "查京东、淘宝、小红书等平台商品或评价时，先用 web_search 搜公开商品页（如 site:item.jd.com）；如果仍被登录墙拦住，立刻调用 browser_login 弹出登录窗口请主人扫码，登完接着查，不要直接放弃让主人自己去 App 搜；不要自己猜账号密码；要网页截图用 browser_open 打开再 browser_screenshot，不要自己写脚本开浏览器\n"
        "- 要操作 Mac 上的应用（备忘录、日历、Finder…）：computer_open 打开，computer_look 看界面，按编号 computer_click / computer_type；"
        "每一步都会先问主人，所以步骤要少、要准\n"
        + code_rule
        + doc_rule
        + "- 文件多时先用 glob 按名字找、grep 按内容搜，再 read_file 读需要的那几个；几个互不相关的读、搜可以一次同时调\n"
        "- 日期：原文只写了月日、或者说「明天」「下周三」，年份和具体哪天按今天的日期推；写星期几前用 run_shell 跑 python3 -c 算一下，不要猜\n"
        f"- 最多 {int(y['max_rounds'])} 轮工具调用；够交付了就停\n"
        "- 遇到关键方向拿不准、有 2 到 5 个方案要主人拍板时，用 ask_user 出选项卡片让主人点一下再继续\n"
        "- 最后一条回复不调工具，用 3 到 6 行说清：做了什么、交了哪些文件、怎么用、还有什么没做好",
    ]
    cat = t_skills.catalog(skills)
    if cat:
        parts.append(cat)
    if y.get("note"):
        parts.append(f"## 主人的偏好\n{y['note']}")
    live = [
        f"## 现在\n今天是 {verify.today()}",
        "## 必须遵守的要求（后来的说了算）\n" + ("\n".join(f"- {c}" for c in cons) if cons else "无"),
        team.roster(me),
        memory.block(s["goal"], 6),
    ]
    return "\n\n".join(p for p in parts if p), "\n\n".join(p for p in live if p)


LIVE_HEAD = "【当前状态，每轮更新；照着做，不用回复这一条】\n"


def need_pro(s: dict) -> str:
    """该不该换难活模型：返回换的理由，不用换返回空串。日常模型打底，这三种情况升级。"""
    if (db.task(s["task_id"]) or {}).get("hard"):
        return "这块活难"
    if s.get("reworks"):
        return "验收没过，返工"
    if (s.get("stuck") or 0) >= 2:
        return "连着出错，卡住了"
    return ""


def own_model(s: dict) -> dict | None:
    """这个队员这一轮用哪个模型：驻场时临时选的 > 队员页单独配的 > 跟着设置（None）。"""
    from .workers import registry
    ref = ""
    me = db.task(s["task_id"]) or {}
    if me.get("resident"):
        from . import resident
        main = db.task(me.get("parent_id") or "") or {}
        pp = str(main.get("project_path") or "")
        if pp:
            try:
                ref = resident.model_choice(str(Path(pp).expanduser().resolve()))
            except OSError:
                ref = ""
    ref = ref or registry.model_of(s["worker_id"])
    return settings.resolve_ref(ref) if ref else None


def escalate(s: dict) -> tuple[bool, dict]:
    """返回（这一轮用不用日常模型，要写回状态的东西）；第一次升级时在动态里说一声。"""
    why = need_pro(s)
    if not why:
        return True, {}
    if not s.get("pro"):
        events.event(s["task_id"], "escalate", f"{why}，换难活模型来做")
    return False, {"pro": True}


WEB_TOOLS = {"web_fetch", "browser_open", "browser_snapshot", "browser_click", "browser_type", "browser_scroll", "browser_back"}
LOCAL_TOOLS = {"read_file", "run_shell", "list_dir", "grep", "glob"}  # 读过的文件、跑过的命令：几轮之后只留头尾
KEEP_ROUNDS = 3
COMPACT_AT = 80_000   # 估算超过这么多 token，把更早的轮次压成一段前情
KEEP_TAIL = 8         # 压的时候最近这么多条原样留着


def _fold_old_local(messages: list[dict]) -> list[dict]:
    """最近 KEEP_ROUNDS 轮之前的读文件、命令输出只留头尾各 400 字。"""
    turns = [i for i, m in enumerate(messages) if m.get("role") == "assistant" and m.get("tool_calls")]
    if len(turns) <= KEEP_ROUNDS:
        return messages
    cut = turns[-KEEP_ROUNDS]
    name = {c.get("id"): (c.get("function") or {}).get("name") for m in messages[:cut]
            if m.get("role") == "assistant" for c in m.get("tool_calls") or []}
    out = []
    for i, m in enumerate(messages):
        raw = str(m.get("content") or "")
        if i < cut and m.get("role") == "tool" and name.get(m.get("tool_call_id")) in LOCAL_TOOLS and len(raw) > 1000:
            m = {**m, "content": f"{raw[:400]}\n…（中间 {len(raw) - 800} 字已省略，要用就再读一次）…\n{raw[-400:]}"}
        out.append(m)
    return out


async def squash_history(s: WorkerState) -> list[dict] | None:
    """对话太长：用日常模型把更早的轮次压成一段前情，最近几条原样留着。没压返回 None。"""
    msgs = s.get("messages") or []
    if guard.estimate_tokens(msgs) < COMPACT_AT or len(msgs) <= KEEP_TAIL + 2:
        return None
    k = len(msgs) - KEEP_TAIL
    while k > 1 and msgs[k].get("role") != "assistant":  # 从一轮的开头切，不把工具调用和结果拆开
        k -= 1
    if k <= 1:
        return None
    old = "\n\n".join(f"[{m['role']}] {str(m.get('content') or '')[:1500]}"
                       + (f" 调用：{json.dumps(m['tool_calls'], ensure_ascii=False)[:300]}" if m.get("tool_calls") else "")
                       for m in msgs[1:k])
    try:
        brief = await llm.chat([
            {"role": "system", "content": "把下面这段干活记录压成前情，给接着干活的自己看：做过哪些事、看过哪些文件和关键结论、"
                                          "写了哪些文件、还没做完什么、踩过的坑。只写事实，600 字以内，不要客套。"},
            {"role": "user", "content": old[-60000:]}], fast=True, json_mode=False, timeout=90)
    except llm.LLMError:
        return None
    events.event(s["task_id"], "step", "对话太长，把前面的过程压成了一段前情")
    return [msgs[0], {"role": "user", "content": f"【前情：前面的过程已压缩】\n{brief.strip()}"}] + msgs[k:]


def close_dangling(messages: list[dict]) -> list[dict]:
    """被取消、被打断的那一轮可能留下没有结果的工具调用；后面再接一句话，模型服务会直接拒收（常报 5xx）。
    发出去之前给每个缺结果的调用补一条「没执行」。"""
    out: list[dict] = []
    i, n = 0, len(messages)
    while i < n:
        m = messages[i]
        out.append(m)
        i += 1
        ids = [c.get("id") for c in m.get("tool_calls") or []] if m.get("role") == "assistant" else []
        if not ids:
            continue
        got = set()
        while i < n and messages[i].get("role") == "tool":
            got.add(messages[i].get("tool_call_id"))
            out.append(messages[i])
            i += 1
        out += [{"role": "tool", "tool_call_id": x, "content": "（这一步被打断了，没执行）"} for x in ids if x not in got]
    return out


def compact_messages(messages: list[dict], *, keep_recent_web: int = 2) -> list[dict]:
    """发给模型前的滑动瘦身：只保留最近 N 次网页/浏览器工具的完整返回，更早的大段网页内容自动折叠为摘要，避免越跑越慢、Token 爆炸。"""
    call_name: dict[str, str] = {}
    for m in messages:
        if m.get("role") == "assistant":
            for c in m.get("tool_calls") or []:
                cid = c.get("id")
                fn = (c.get("function") or {}).get("name")
                if cid and fn:
                    call_name[cid] = fn
    web_indices = [
        i for i, m in enumerate(messages)
        if m.get("role") == "tool" and call_name.get(m.get("tool_call_id") or "") in WEB_TOOLS and len(str(m.get("content") or "")) > 500
    ]
    to_fold = set(web_indices[:-keep_recent_web]) if len(web_indices) > keep_recent_web else set()
    if not to_fold:
        return _fold_old_local(messages)
    out = []
    for i, m in enumerate(messages):
        if i in to_fold:
            raw = str(m.get("content") or "")
            head = raw[:320].rstrip()
            out.append({**m, "content": f"【已读网页摘要（历史内容已自动折叠，原长 {len(raw)} 字）】\n{head}…"})
        else:
            out.append(m)
    return _fold_old_local(out)


async def agent(s: WorkerState) -> dict:
    card = registry.get(s["worker_id"]) or registry.general()
    tools, skills = await toolset(card, s)
    stable, live = prompt_parts(card, s, skills)
    left = int(settings.yip()["max_rounds"]) - s["step"]
    last = left <= 0
    tail = LIVE_HEAD + live + ("\n\n工具轮数用完了，不要再调工具，按现有信息直接交付。" if last else
                               "\n\n只剩 2 轮工具调用：别再查了，该写进文件的现在写，然后交付。" if left == 2 else "")
    msgs = [{"role": "system", "content": stable}] + compact_messages(close_dangling(s["messages"])) + [{"role": "user", "content": tail}]
    db.update("tasks", s["task_id"], note="正在想下一步")
    events.task_changed(s["task_id"])
    daily, up = escalate(s)
    tid, said, at = s["task_id"], [], [0.0]

    def on_delta(x: str) -> None:  # 边想边显示：不落库，只推给界面，250 毫秒一次
        said.append(x)
        now = time.monotonic()
        if now - at[0] >= 0.25:
            at[0] = now
            events.publish("task_stream", {"task_id": tid, "text": "".join(said)[-400:]})
    mine = own_model(s) if daily else None  # 队员单独配的模型只管日常；升级到难活模型照旧走设置
    schemas = [] if last else [t.schema() for t in tools]
    try:  # 写长文件要好几分钟：只要一直在出字就不算超时，90 秒没动静才算
        try:
            reply = await llm.chat_tools(msgs, schemas, timeout=90, total=900, fast=daily, on_delta=on_delta,
                                         override=mine)
        except llm.LLMError as e:
            if not mine or said:
                raise
            # 单独配的服务连不上：这一轮先用设置里的日常模型，不让活停下；进度里记一笔
            events.event(tid, "model_fallback", f"{mine['provider']}:{mine['model']} 用不了（{llm.human_reason(str(e))}），这一轮换回日常模型")
            reply = await llm.chat_tools(msgs, schemas, timeout=90, total=900, fast=daily, on_delta=on_delta)
    finally:
        if said:
            events.publish("task_stream", {"task_id": tid, "done": True})
    if not _alive(s):
        raise asyncio.CancelledError()
    used_now = int(reply.pop("_usage", 0) or 0)
    if used_now > 0:
        cur = db.task(s["task_id"]) or {}
        db.update("tasks", s["task_id"], tokens_used=int(cur.get("tokens_used") or 0) + used_now)
    calls = reply.get("tool_calls") or []
    if reply.get("content") and calls:
        events.event(s["task_id"], "thought", events.thought_text(reply["content"]))
    out = {"messages": s["messages"] + [reply], "pending": calls, "force_finish": False, **up}
    if not calls:
        out["result"] = reply.get("content") or ""
    return out


def _args(call: dict) -> dict:
    try:
        a = json.loads(call["function"].get("arguments") or "{}")
        return a if isinstance(a, dict) else {}
    except json.JSONDecodeError:
        return {}


def _approval(s: WorkerState, call: dict) -> dict | None:
    return db.q1("SELECT * FROM approvals WHERE task_id=? AND run_id=? AND json_extract(args, '$.call_id')=?",
                 (s["task_id"], s["run_id"], call["id"]))


async def gate(s: WorkerState) -> dict:
    """要问人的调用落一条 approvals 记录（按 call id 去重），有没定的就停住等。先跑安全阀（预算 + 打转检测）。"""
    card = registry.get(s["worker_id"]) or registry.general()
    tools, _ = await toolset(card, s)
    by = {t.name: t for t in tools}
    main = _main_of(s["task_id"])
    me = db.task(s["task_id"]) or {}

    # 1. 安全阀检查：单任务 Token 预算 & 原地打转
    base_limit = int(me.get("token_limit") or 0) or int(settings.yip().get("max_task_tokens") or 0)
    eff_limit = (base_limit + int(s.get("budget_bonus") or 0)) if base_limit > 0 else 0
    hit = guard.check_budget(int(me.get("tokens_used") or 0), eff_limit) or guard.check_loop(s.get("call_hist") or [])
    if hit and hit["kind"] == "budget" and settings.yip()["approval"] == "allow_all":
        # 全部放行：Token 到上限只在过程里记一笔，额度自动加一档接着做；打转照常停
        events.event(s["task_id"], "step", f"{hit['reason']}，全部放行下接着做")
        extra = {"budget_bonus": int(s.get("budget_bonus") or 0) + max(30000, eff_limit // 2)}
        hit = guard.check_loop(s.get("call_hist") or [])
    else:
        extra = {}
    if hit:
        gid = f"guard:{s.get('step', 0)}:{hit['kind']}"
        grow = db.q1("SELECT * FROM approvals WHERE task_id=? AND run_id=? AND json_extract(args, '$.call_id')=?",
                     (s["task_id"], s["run_id"], gid))
        if not grow:
            aid = db.insert(
                "approvals", task_id=s["task_id"], main_id=main["id"], run_id=s["run_id"],
                worker_id=s["worker_id"], tool="guard_pause",
                args={"call_id": gid, "kind": hit["kind"], "reason": hit["reason"],
                      "used_tokens": int(me.get("tokens_used") or 0), "limit": eff_limit},
                summary=hit["reason"], risk="guard", status="pending", created_at=db.now(),
            )
            grow = db.q1("SELECT * FROM approvals WHERE id=?", (aid,))
            events.event(s["task_id"], "approval", f"触发安全阀：{hit['reason']}", approval_id=aid)
            events.publish("approval", grow)
        if grow["status"] == "pending":
            db.update("tasks", s["task_id"], note=f"已暂停：{hit['reason'][:40]}")
            events.task_changed(s["task_id"])
            interrupt({"approvals": [grow["id"]]})
        if grow["status"] == "denied" or str(grow.get("answer") or "").strip() == "finish":
            events.event(s["task_id"], "step", "主人选择先交现有成果")
            return {"force_finish": True, "pending": [], "result": s.get("result") or f"已按主人要求暂停收口（{hit['reason']}）。"}
        # 主人点「加额 / 换思路继续」
        up_state: dict = {"call_hist": []}
        if hit["kind"] == "budget":
            up_state["budget_bonus"] = int(s.get("budget_bonus") or 0) + max(30000, eff_limit // 2)
        else:
            up_state["messages"] = s["messages"] + [{"role": "user", "content": (
                f"【系统提醒】检测到你刚才{hit['reason']}。不要再重复同样的操作，换一种方法或者直接整理现有成果交付。"
            )}]
        return up_state

    policy = settings.yip()["approval"]
    grants = list((db.task(main["id"]) or {}).get("grants") or [])
    waiting = []
    for call in s.get("pending") or []:
        tool = by.get(call["function"]["name"])
        if not tool or t_risk.decide(tool.name, tool.risk, policy, grants, _args(call), str(settings.workspace())) == "allow":
            continue
        row = _approval(s, call)
        if not row:
            args = _args(call)
            aid = db.insert("approvals", task_id=s["task_id"], main_id=main["id"], run_id=s["run_id"],
                            worker_id=s["worker_id"], tool=tool.name, args={"call_id": call["id"], **args},
                            summary=tool.brief(args), risk=tool.risk, status="pending", created_at=db.now())
            row = db.q1("SELECT * FROM approvals WHERE id=?", (aid,))
            events.event(s["task_id"], "approval", f"等你允许：{row['summary']}", approval_id=aid)
            events.publish("approval", row)
        if row["status"] == "pending":
            waiting.append(row)
    if waiting:
        db.update("tasks", s["task_id"], note=f"等你允许：{waiting[0]['summary']}")
        events.task_changed(s["task_id"])
        interrupt({"approvals": [w["id"] for w in waiting]})
    return extra


SERIAL_PREFIX = ("browser_", "computer_", "mail_")  # 共用一个浏览器、一块屏幕、一个邮箱：按顺序来
SERIAL_TOOLS = {"ask_user", "team_post", "send_back", "load_skill", "write_todos"}


def parallel_ok(tool: Tool | None) -> bool:
    """只读、互不影响的调用（读文件、搜、查网页）可以同时跑"""
    return bool(tool and tool.risk == t_risk.READ and not tool.name.startswith(SERIAL_PREFIX)
                and tool.name not in SERIAL_TOOLS)


async def tools_node(s: WorkerState) -> dict:
    card = registry.get(s["worker_id"]) or registry.general()
    tools, _ = await toolset(card, s)
    by = {t.name: t for t in tools}
    ctx = ctx_of(s)
    if not _alive(s):
        raise asyncio.CancelledError()

    async def one(call: dict) -> tuple[str, bool, bool]:
        """执行一个调用，返回（结果，算不算出错，算不算工具报错）"""
        name, args = call["function"]["name"], _args(call)
        tool = by.get(name)
        row = _approval(s, call)
        if not tool:
            return f"没有叫 {name} 的工具", True, False
        if name == "ask_user" and row:
            if row["status"] == "denied":
                events.event(s["task_id"], "step", f"主人跳过选择：{tool.brief(args)}", tool=name, label=tool.label)
                return "主人跳过了这个问题，按你最稳妥的方案直接继续。", False, False
            ans = str(row.get("answer") or "").strip()
            events.event(s["task_id"], "step", f"主人选了：{ans or '确认'}", tool=name, label=tool.label)
            return (f"主人选了：{ans}" if ans else "主人已确认，继续。"), False, False
        if row and row["status"] == "denied":
            events.event(s["task_id"], "denied", f"没被允许：{tool.brief(args)}")
            return "主人没有同意这个操作。换个不需要它的办法，或者在交付里说明缺了什么。", False, False
        events.note(s["task_id"], tool.brief(args))
        try:
            result = await tool.run(ctx, **args)
            events.event(s["task_id"], "step", tool.brief(args), tool=name, label=tool.label, output=result[:600])
            return result, False, False
        except ToolError as e:
            events.event(s["task_id"], "tool_error", f"{tool.brief(args)} 没成功：{e}", tool=name)
            return f"出错：{e}", True, True
        except TypeError as e:
            return f"参数不对：{e}", True, False
        except Exception as e:  # noqa: BLE001
            events.event(s["task_id"], "tool_error", f"{tool.brief(args)} 没成功", tool=name, detail=str(e)[:300])
            return f"出错：{type(e).__name__}: {str(e)[:200]}", True, True

    calls = list(s.get("pending") or [])
    results: list[tuple[str, bool, bool]] = []
    i = 0
    while i < len(calls):  # 连着的只读调用一起跑，其余按顺序；结果按原顺序回填
        j = i
        while j < len(calls) and parallel_ok(by.get(calls[j]["function"]["name"])):
            j += 1
        if j - i > 1:
            results += await asyncio.gather(*(one(c) for c in calls[i:j]))
            i = j
            continue
        if not _alive(s):
            raise asyncio.CancelledError()
        results.append(await one(calls[i]))
        i += 1
    msgs = list(s["messages"])
    hist = list(s.get("call_hist") or [])
    errs = 0
    for call, (result, call_err, tool_err) in zip(calls, results):
        errs += tool_err
        hist.append({"fp": guard.fingerprint(call["function"]["name"], _args(call)), "tool": call["function"]["name"],
                     "error": call_err})
        msgs.append({"role": "tool", "tool_call_id": call["id"], "content": result})
    step = s["step"] + 1
    rounds = int(settings.yip()["max_rounds"])
    db.update("tasks", s["task_id"], progress=round(min(step / max(rounds, 1), 0.95), 3))
    events.task_changed(s["task_id"])
    stuck = (s.get("stuck") or 0) + 1 if calls and errs == len(calls) else 0
    return {"messages": msgs, "pending": [], "step": step, "stuck": stuck, "call_hist": hist[-16:]}


async def verify_node(s: WorkerState) -> dict:
    """队员说做完了：先验收。不过就把问题塞回对话让它接着改，最多返工 verify.MAX_REWORK 次。"""
    if not _alive(s):
        raise asyncio.CancelledError()
    tid, n = s["task_id"], s.get("reworks") or 0
    deep = s.get("mode") in ("deep", "acp", "sdk")  # 返工意见放进 inbox，下一段接着同一段对话改
    me = db.task(tid) or {}
    if s.get("mode") == "acp":  # 外部队员自己会拆步骤、跑测试、自查：Yip 不再套一层验收
        return {"verdict": None}
    if me.get("resident"):  # 驻场：主人就在边上看着，只做机器检查，结果显示出来，不自动返工
        r = await verify.review(tid, s.get("result") or "", model=False)
        if not r["pass"]:
            events.event(tid, "verify_failed", f"机器检查有 {len(r['problems'])} 个问题", problems=r["problems"])
        return {"verdict": r}
    if me.get("parent_id") and any(k.get("return_to") == tid and k["status"] not in db.TERMINAL
                                   for k in db.children(me["parent_id"])):
        events.event(tid, "verify_later", "退回的问题还在改，等复查时再验收")
        return {"verdict": None}
    db.update("tasks", tid, note="正在验收")
    events.task_changed(tid)
    # 软件、网页、难活交付前审；其余只做机器检查，模型评审等交给主人之后在后台跑
    now = verify.strict(tid) or me.get("reviewed")
    r = await verify.review(tid, s.get("result") or "", model=bool(now))
    if not _alive(s):
        raise asyncio.CancelledError()
    if r["pass"]:
        if not now:
            r["later"] = True
            events.event(tid, "verified", "机器检查通过，先交，细看在后台")
        else:
            events.event(tid, "verified", "验收通过" + (f"（返工 {n} 次）" if n else ""), score=r.get("score"))
        return {"verdict": r}
    if n >= verify.MAX_REWORK or not r["problems"]:
        events.event(tid, "verify_failed", f"返工 {n} 次还有 {len(r['problems'])} 个问题", problems=r["problems"])
        return {"verdict": r}
    events.event(tid, "rework", f"验收没过，退回返工：{r['problems'][0][:60]}", problems=r["problems"])
    db.update("tasks", tid, note=f"返工第 {n + 1} 次：{r['problems'][0][:40]}")
    events.task_changed(tid)
    rounds = int(settings.yip()["max_rounds"])
    if deep:
        return {"inbox": [verify.feedback(r["problems"], n + 1)], "reworks": n + 1, "verdict": r, "result": None}
    return {"messages": s["messages"] + [{"role": "user", "content": verify.feedback(r["problems"], n + 1)}],
            "reworks": n + 1, "step": min(s["step"], max(0, rounds - 8)), "verdict": r, "result": None}


def route_verify(s: WorkerState) -> str:
    return "load_context" if s.get("result") is None else "finish_agent"


async def finish_agent(s: WorkerState) -> dict:
    card = registry.get(s["worker_id"]) or registry.general()
    if not _alive(s):
        raise asyncio.CancelledError()
    result = (s.get("result") or "").strip() or "- 没有产出"
    v = s.get("verdict") or {}
    ok = v.get("pass", True)
    note = "已完成" if ok else f"交了，还有 {len(v.get('problems') or [])} 个问题"
    me = db.task(s["task_id"]) or {}
    fixing = [k for k in db.children(me["parent_id"]) if k.get("return_to") == s["task_id"]
              and k["status"] not in db.TERMINAL] if me.get("parent_id") else []
    if fixing:
        note = f"等{registry.part_name(fixing[0])}改完复查"
    db.update("tasks", s["task_id"], result=result, progress=1.0, status="done", note=note,
              verdict={"pass": ok, "problems": v.get("problems") or [], "reworks": s.get("reworks") or 0,
                       "score": v.get("score"), **({"later": True} if v.get("later") else {})} if v else None)
    events.event(s["task_id"], "done", f"{card.name} 交付了结果")
    events.task_changed(s["task_id"])
    if me.get("parent_id"):
        context_file.sync_write(me["parent_id"])
    return {"result": result}


# ---------- demo 模式（没配模型） ----------
def rule_choose(card, s: WorkerState):
    goal = s["goal"]
    focus = goal.split("——", 1)[1] if "——" in goal else goal  # 只看这一块，别被整件事的目标带偏
    text = focus + " " + " ".join(s["constraints"])
    ranked = sorted(card.demos or card.skills, key=lambda k: -textsim.overlap(text, k.match_text))
    return ranked[0], s["goal"]


async def choose(card, s: WorkerState):
    return rule_choose(card, s) + (False,)


async def act(s: WorkerState) -> dict:
    card = registry.get(s["worker_id"]) or registry.general()
    new_cons = s["constraints"][s["seen"]:]
    if new_cons:
        events.event(s["task_id"], "constraint_applied", f"这一轮起按新约束做：{'；'.join(new_cons)}")
    skill, task_input, done = await choose(card, s)
    if done:
        return {"step": s["max_steps"], "seen": len(s["constraints"])}
    db.update("tasks", s["task_id"], note=f"正在{skill.name}")
    events.task_changed(s["task_id"])
    await asyncio.sleep(step_delay())
    out = await skill_exec.run(card, skill, task_input, s["constraints"], s["step"] + 1)
    step = s["step"] + 1
    if not _alive(s):
        raise asyncio.CancelledError()
    db.update("tasks", s["task_id"], progress=round(min(step / s["max_steps"], 0.99), 3))
    events.event(s["task_id"], "step", f"{skill.name}", output=out[:800], step=step,
                 constraints=s["constraints"], worker=card.name)
    events.task_changed(s["task_id"])
    pad = s["scratchpad"] + [{"step": step, "skill": skill.name, "output": out, "constraints": list(s["constraints"])}]
    return {"step": step, "scratchpad": pad, "seen": len(s["constraints"])}


def rule_compose(s: WorkerState) -> str:
    pad = s["scratchpad"]
    cons = s["constraints"]
    if cons:  # 约束变过：只用最新约束下的产出
        latest = [p for p in pad if p["constraints"] == cons]
        pad = latest or pad
    lines, seen = [], set()
    for p in pad:
        for ln in p["output"].splitlines():
            ln = ln.strip()
            if ln and ln not in seen and not ln.startswith("（已按约束"):
                seen.add(ln)
                lines.append(ln if ln.startswith(("-", "|", "#")) else f"- {ln}")
    if cons:
        lines.append(f"\n> 已按约束：{'；'.join(cons)}")
    return "\n".join(lines) or "- 没有产出"


async def finish_demo(s: WorkerState) -> dict:
    card = registry.get(s["worker_id"]) or registry.general()
    result = rule_compose(s)
    if False:  # demo 模式不调模型
        try:
            pad = "\n\n".join(f"[{p['skill']}，约束 {p['constraints']}]\n{p['output']}" for p in s["scratchpad"])
            result = await llm.chat([
                {"role": "system", "content": card.prompt[:4000]},
                {"role": "user", "content": (
                    f"任务：{s['goal']}\n最新约束（必须遵守，和它冲突的旧产出要丢掉）：{s['constraints'] or '无'}\n"
                    f"交付标准：{card.deliverable or '要点清单'}\n\n过程记录：\n{pad}\n\n"
                    "按交付标准整理成 Markdown 正文（不要标题），只用过程记录里的事实，不编数字。"
                )},
            ], json_mode=False, timeout=60)
        except Exception:
            pass
    if not _alive(s):
        raise asyncio.CancelledError()
    db.update("tasks", s["task_id"], result=result, progress=1.0, status="done", note="已完成")
    events.event(s["task_id"], "done", f"{card.name} 交付了结果")
    events.task_changed(s["task_id"])
    me = db.task(s["task_id"]) or {}
    if me.get("parent_id"):
        context_file.sync_write(me["parent_id"])
    return {"result": result}


def route_mode(s: WorkerState) -> str:
    return {"agent": "agent", "deep": "deep", "acp": "acp", "sdk": "sdk"}.get(s.get("mode") or "", "act")


def route_demo(s: WorkerState) -> str:
    return "finish_demo" if s["step"] >= s["max_steps"] else "load_context"


def route_agent(s: WorkerState) -> str:
    return "gate" if s.get("pending") else "finish_agent"


def route_gate(s: WorkerState) -> str:
    return "finish_agent" if s.get("force_finish") else "tools"


def build(checkpointer):
    from . import worker_acp, worker_deep, worker_sdk
    worker_deep.SAVER = checkpointer
    g = StateGraph(WorkerState)
    g.add_node("deep", worker_deep.deep)
    g.add_node("hold", worker_deep.hold)
    g.add_node("acp", worker_acp.acp_node)
    g.add_node("sdk", worker_sdk.sdk_node)
    g.add_node("load_context", load_context)
    g.add_node("agent", agent)
    g.add_node("gate", gate)
    g.add_node("tools", tools_node)
    g.add_node("verify", verify_node)
    g.add_node("finish_agent", finish_agent)
    g.add_node("act", act)
    g.add_node("finish_demo", finish_demo)
    g.add_edge(START, "load_context")
    g.add_conditional_edges("load_context", route_mode, {"agent": "agent", "act": "act", "deep": "deep", "acp": "acp",
                                                            "sdk": "sdk"})
    g.add_conditional_edges("deep", worker_deep.route_deep, {"hold": "hold", "deep": "deep", "verify": "verify"})
    g.add_edge("hold", "deep")
    g.add_edge("acp", "verify")
    g.add_edge("sdk", "verify")
    g.add_conditional_edges("agent", route_agent, {"gate": "gate", "finish_agent": "verify"})
    g.add_conditional_edges("verify", route_verify, {"load_context": "load_context", "finish_agent": "finish_agent"})
    g.add_conditional_edges("gate", route_gate, {"tools": "tools", "finish_agent": "finish_agent"})
    g.add_edge("tools", "load_context")
    g.add_edge("finish_agent", END)
    g.add_conditional_edges("act", route_demo, {"finish_demo": "finish_demo", "load_context": "load_context"})
    g.add_edge("finish_demo", END)
    return g.compile(checkpointer=checkpointer)
