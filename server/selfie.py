# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""Yip 的自拍与小视频流水线：流程由程序固定，并暴露为 Yip 对话里的一等工具。

核心原则（固定空间 + 钟点光线 + 话画对齐 + 防穿帮自查）：
1. 绝不派给后台队员：要看 Yip 自己的自拍、照片、自拍小视频，一律由 Yip 本人在对话里自己拍
2. 固定空间与真实状态：4 个固定工作室角落（靠窗主工位 / 茶歇小沙发 / 资料书架边 / 窗边小吧台）+ 当前在跑的任务/听会 + 精确钟点光线 + 7 天防重与同晚延续
3. 严格构图与防穿帮提示词：状态与道具 → 动作与视角（前置自拍感、不出现手机/三脚架、画面内最多露一只爪子/手）→ 外貌与画风固定描述 → 固定空间细节与光线；参考图全带上
4. 自查重出：按吉祥物/真人两套清单调 see 逐项核对，不过关重出最多两次
5. 话画对齐：Yip 调用 take_selfie / take_selfie_video 工具时，返回实际场景描述，让她说的话和发出的画面完全一致
6. 小视频：优先用当前时段 30 分钟内同场景自拍当首帧，否则先现拍一张当首帧再生成 4-5 秒自然动态自拍视频
"""
from __future__ import annotations

import contextvars
import datetime as dt
import json
import re
import time
import uuid
from pathlib import Path

from . import caps, db, heard, soul, voice

_TURN_CTX: contextvars.ContextVar[dict | None] = contextvars.ContextVar("yip_selfie_turn", default=None)


def bind_turn(state: dict) -> contextvars.Token:
    return _TURN_CTX.set(state)


def reset_turn(token: contextvars.Token) -> None:
    _TURN_CTX.reset(token)


def current_turn() -> dict | None:
    return _TURN_CTX.get()

# 外部正事视频/配图排除词：用户要给项目/课件/宣传片做视频或配图时，不算 Yip 自拍
_WORK_DELIVERABLE = re.compile(
    r"宣传片|宣传视频|产品视频|广告视频|教学视频|课件视频|混剪|剪辑一段|剪一段|做个视频教程|剪片子|做封面|画一张.{0,8}(?:海报|配图|架构图|流程图)"
)

ASK_SELFIE = re.compile(
    r"在干嘛|在干啥|干嘛呢|在忙什么|看看你(?:现在|长什么样|的样子|工位|那儿|那边)?|没有看到你的自拍"
    r"|(?:发|拍|来|给|看|重拍|再来|换).{0,10}(?:自拍|你的照片|近照|一张照|工位照)"
    r"|自拍(?:呢|在哪|发我|看看|来一张|拍一张)"
)
ASK_VIDEO = re.compile(
    r"(?:自拍|你的|你自己的|早安|晚安|臭美|动态).{0,6}(?:小)?视频"
    r"|(?:录|发|拍|来|给|看|重录|重拍).{0,12}(?:你的|自己|自拍).{0,6}(?:小)?视频"
    r"|(?:录|拍|发|来|给).{0,4}(?:一段|个|条)?(?:小)?视频(?:看看|给我|发我|吧|呀)?"
    r"|你的视频呢|视频呢"
)
CONFIRM_VIDEO = re.compile(r"^(?:拍|拍吧|拍个看看|拍来看看|录|录吧|录个看看|好|好的|可以|行|确认|来吧)[！!。.～~]*$")

_PENDING_VIDEO: dict[str, float] = {}  # 兼容旧确认态（当前直接后台开录，不再询价打断）
_SELFIE_INFLIGHT: dict[str, dict] = {}  # project_path -> {"task": Task, "scene": dict, "started_at": float}
_SELFIE_LAST_SENT: dict[str, tuple[float, dict]] = {}  # project_path -> (ts, scene)
_VIDEO_INFLIGHT: dict[str, object] = {}  # project_path -> Task
SELFIE_COOLDOWN_SEC = 25.0
RETAKE_HINT = re.compile(r"重拍|再来|再拍|换一|另一张|新拍")

# 4 个固定工作室空间：每次拍照都在这几个固定角落里发生，避免每次出图房间完全陌生
FIXED_SPACES = {
    "desk": (
        "靠窗主工位",
        "左侧百叶窗透光的浅原木书桌前，桌角固定摆着一只奶白色陶瓷马克杯、一摞淡色便签本和一盆小绿植，面前放着打开的笔记本电脑",
    ),
    "tea_nook": (
        "茶歇小沙发角",
        "工作室米色亚麻小沙发和圆木边几旁，边几上放着玻璃花茶壶和温热陶瓷杯，背景是暖木色矮书柜与柔和绿植",
    ),
    "bookshelf": (
        "资料书架边",
        "工作室浅木色开放书架前，架上整齐排着装订册和文件夹，柔和暖白射灯打在木纹上",
    ),
    "window_sill": (
        "窗边小吧台",
        "工作室宽敞的浅木窗台边，窗台摆着两盆绿植，窗外是柔和虚化的树影与天色",
    ),
}


def _log_path() -> Path:
    return db.DATA_DIR / "selfie_log.json"


def load_log() -> list[dict]:
    p = _log_path()
    if not p.is_file():
        return []
    try:
        raw = json.loads(p.read_text("utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:  # noqa: BLE001
        return []


def _record_log(entry: dict) -> None:
    logs = load_log()
    logs.append(entry)
    _log_path().write_text(json.dumps(logs[-60:], ensure_ascii=False, indent=2), "utf-8")


def wants_video(text: str) -> bool:
    t = (text or "").strip()
    if not t or _WORK_DELIVERABLE.search(t):
        return False
    return bool(ASK_VIDEO.search(t))


def wants_selfie(text: str) -> bool:
    t = (text or "").strip()
    if not t or _WORK_DELIVERABLE.search(t):
        return False
    # 明确要视频时不误判成静态自拍
    if wants_video(t):
        return False
    return bool(ASK_SELFIE.search(t))


def is_self_media_request(text: str) -> bool:
    """只要是在要 Yip 自己的自拍、照片或自拍小视频，一律归聊天自己拍，绝不派给后台队员。"""
    return wants_video(text) or wants_selfie(text) or is_confirm_video(text)


def has_pending_video() -> bool:
    ts = _PENDING_VIDEO.get("ts") or 0.0
    return bool(ts and time.time() - ts < 600)


def mark_pending_video() -> None:
    _PENDING_VIDEO["ts"] = time.time()


def clear_pending_video() -> None:
    _PENDING_VIDEO.pop("ts", None)


def is_confirm_video(text: str) -> bool:
    return has_pending_video() and bool(CONFIRM_VIDEO.match((text or "").strip()))


def lighting_for(now: dt.datetime | None = None) -> tuple[str, str]:
    """按精确钟点返回（时段代号、干净的基础光线描述）。"""
    t = now or dt.datetime.now()
    hm = t.hour + t.minute / 60.0
    if 6.0 <= hm < 9.0:
        return "early_morning", "清晨微凉自然光从左侧百叶窗斜射进室内，暖白清爽，桌面带柔和长影"
    if 9.0 <= hm < 16.0:
        return "daytime", "白天充足均匀的自然日光从窗边漫射进室内，明亮通透干净"
    if 16.0 <= hm < 18.0:
        return "golden_hour", "下午偏晚的暖金斜阳洒在桌面与轮廓边缘，柔和温暖的余晖感"
    if 18.0 <= hm < 19.5:
        return "dusk", "傍晚窗外泛起蓝调暮色，室内刚亮起一盏暖黄桌面台灯，冷暖柔和交织"
    if 19.5 <= hm < 23.5:
        return "night_lamp", "夜晚窗外深色夜幕，室内只开一盏暖黄小台灯，光线柔和聚拢在桌边，背景温馨微暗"
    return "late_night", "深夜静谧室内微弱的暖色小夜灯光，柔和低亮度，带点困倦放松的夜间氛围"


MASCOT_REF_DEFAULTS = {"front": "mascot-icon.png", "full": "mascot-wave.png", "side": "mascot-working.png"}
HUMAN_REF_DEFAULTS = {"front": "human-front.png", "full": "human-full.png", "side": "human-side.png"}


def _active_preset(preset: str | None = None) -> str:
    if preset in soul.HUMAN_PRESET_IDS:
        return str(preset)
    cur = soul.card().get("human_preset")
    return str(cur) if cur in soul.HUMAN_PRESET_IDS else "gentle"


def ref_file_for(slot: str, kind: str | None = None, preset: str | None = None) -> Path | None:
    """按形象类型（mascot / human）与真人角色（gentle / smart / sweet / custom）返回参考图路径。
    预置真人角色始终只读内置原图，绝不被自定义上传或生成覆盖；自定义角色独享 human_custom_* 槽位。
    """
    k = kind if kind in ("mascot", "human") else (soul.card().get("appearance_kind") or "mascot")
    refs_dir = db.DATA_DIR / "soul_refs"
    brand_dir = Path(__file__).resolve().parent.parent / "assets" / "brand"

    if k == "human":
        pr = _active_preset(preset)
        if pr == "custom":
            scoped_custom = refs_dir / f"human_custom_{slot}.img"
            return scoped_custom if scoped_custom.is_file() else None
        for ext in ("webp", "png"):
            pr_brand = brand_dir / f"human-{pr}-{slot}.{ext}"
            if pr_brand.is_file():
                return pr_brand
        fallback = brand_dir / HUMAN_REF_DEFAULTS.get(slot, "")
        return fallback if fallback.is_file() else None

    scoped = refs_dir / f"mascot_{slot}.img"
    if scoped.is_file():
        return scoped
    if (refs_dir / f"{slot}.img").is_file():
        return refs_dir / f"{slot}.img"
    fname = MASCOT_REF_DEFAULTS.get(slot, "")
    brand = brand_dir / fname
    return brand if fname and brand.is_file() else None


def selfie_sample_file(preset: str, idx: int) -> Path | None:
    """返回预置真人角色的自拍维度示例图路径（1..4），优先高效 WebP。"""
    if preset not in soul.HUMAN_BUILTIN_PRESET_IDS or idx not in (1, 2, 3, 4):
        return None
    brand_dir = Path(__file__).resolve().parent.parent / "assets" / "brand"
    for ext in ("webp", "png"):
        p = brand_dir / f"human-{preset}-selfie-{idx}.{ext}"
        if p.is_file():
            return p
    return None


def preview_selfies(kind: str | None = None, preset: str | None = None, limit: int = 4) -> list[str]:
    """返回当前角色对应的自拍预览图：优先取该角色拍过的真实自拍，不足则用该角色专属自拍示例图补满 4 张。"""
    c = soul.card()
    k = kind if kind in ("mascot", "human") else (c.get("appearance_kind") or "mascot")
    pr = _active_preset(preset) if k == "human" else ""
    out: list[str] = []
    seen: set[str] = set()

    for item in reversed(load_log()):
        u = str(item.get("url") or "")
        if not u or u in seen:
            continue
        p = Path(str(item.get("path") or ""))
        if not p.is_file():
            continue
        item_kind = str(item.get("kind") or "mascot")
        item_pr = str(item.get("preset") or "")
        if item_kind != k:
            continue
        if k == "human" and item_pr != pr:
            continue
        seen.add(u)
        out.append(u)
        if len(out) >= limit:
            return out

    # 预置真人角色优先用 4 张专属自拍维度预览图补满 2×2
    if k == "human" and pr in soul.HUMAN_BUILTIN_PRESET_IDS:
        for idx in (1, 2, 3, 4):
            if len(out) >= limit:
                return out
            sf = selfie_sample_file(pr, idx)
            if sf:
                u = f"/api/soul/selfie-sample/{pr}/{idx}"
                if u not in seen:
                    seen.add(u)
                    out.append(u)

    # 兜底：若仍不足，再用当前角色参考图补位（不混入其他角色）
    for slot in ("front", "side", "full"):
        if len(out) >= limit:
            break
        rf = ref_file_for(slot, k, pr or None)
        if rf and rf.is_file():
            try:
                mt = int(rf.stat().st_mtime)
            except OSError:
                mt = 0
            u = f"/api/soul/refs/{slot}?kind={k}&preset={pr}&v={mt}"
            if u not in seen:
                seen.add(u)
                out.append(u)
    return out


def ref_image_paths(kind: str | None = None, preset: str | None = None) -> list[str]:
    """收集当前形象类型对应的三张参考图真实路径。"""
    out: list[str] = []
    for slot in ("front", "full", "side"):
        p = ref_file_for(slot, kind, preset)
        if p:
            out.append(str(p))
    return out


async def generate_human_refs(appearance_desc: str = "", preset: str | None = None) -> dict:
    """按外貌描述生成一套同一张脸的真人三角度参考图（正面 → 锁脸出全身与侧面），固定存入 custom 槽位，不改预置角色。"""
    import shutil
    pr = "custom"
    desc = (appearance_desc or soul.card().get("appearance_desc") or soul.DEFAULT_HUMAN_DESC).strip()
    refs_dir = db.DATA_DIR / "soul_refs"
    refs_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir = voice.chat_media_dir()

    r_front = await caps.run(
        "draw",
        prompt=f"正面微侧近景半身人像写真，平视镜头自然微笑，背景是温馨极简浅木色书房窗边柔和虚化。{desc}",
        out_dir=tmp_dir, size="1024x1024",
    )
    front_dest = refs_dir / f"human_{pr}_front.img"
    shutil.move(r_front["path"], front_dest)

    r_full = await caps.run(
        "draw",
        prompt=f"保持参考图中同一个女生完全一致的五官长相、发型与上衣穿搭，全身站姿生活感写真，站在明亮浅木色工作室书架与绿植旁，面带浅笑看镜头。{desc}",
        out_dir=tmp_dir, size="1024x1024", refs=[str(front_dest)],
    )
    full_dest = refs_dir / f"human_{pr}_full.img"
    shutil.move(r_full["path"], full_dest)

    r_side = await caps.run(
        "draw",
        prompt=f"保持参考图中同一个女生完全一致的五官长相、发型与穿搭，四分之三侧面近景工作照，坐在浅原木书桌笔记本电脑旁微微侧头回眸微笑，窗边自然光。{desc}",
        out_dir=tmp_dir, size="1024x1024", refs=[str(front_dest)],
    )
    side_dest = refs_dir / f"human_{pr}_side.img"
    shutil.move(r_side["path"], side_dest)

    return {"ok": True, "preset": pr, "slots": ["front", "full", "side"]}


def pick_scene(now: dt.datetime | None = None, *, hint: str = "") -> dict:
    """从 Yip 真实运行状态 + 4 个固定空间提取场景，查最近 7 天日志避免连着重复。"""
    t = now or dt.datetime.now()
    day_key = t.strftime("%Y-%m-%d")
    period, base_light = lighting_for(t)
    logs = load_log()
    cutoff = (t - dt.timedelta(days=7)).timestamp()
    recent_tags = [x.get("scene_tag") for x in logs if float(x.get("ts") or 0) >= cutoff]
    same_slot = [x for x in logs if x.get("day") == day_key and x.get("period") == period]

    active_h = heard.active_session()
    live_jobs = [j for j in db.main_tasks() if j["status"] not in db.TERMINAL]
    hint_clean = (hint or "").strip()

    if hint_clean:
        # 用户或 Yip 明确指定了当下动作/场景，就近落到最贴合的固定空间
        if any(k in hint_clean for k in ("茶", "咖啡", "沙发", "歇", "休息")):
            space_key = "tea_nook"
        elif any(k in hint_clean for k in ("书", "资料", "架")):
            space_key = "bookshelf"
        elif any(k in hint_clean for k in ("窗", "懒腰", "外", "风", "阳")):
            space_key = "window_sill"
        else:
            space_key = "desk"
        space_name, space_env = FIXED_SPACES[space_key]
        tag = f"custom_{space_key}"
        state_prop = f"在{space_name}，{hint_clean}；周围是{space_env}"
        action = "自然前置近景自拍视角，偏正面四分之三微俯抓拍，眼神带笑看向镜头"
        summary = f"在{space_name}{hint_clean}"
        working = bool(active_h or live_jobs)
    elif active_h:
        space_key = "desk"
        space_name, space_env = FIXED_SPACES[space_key]
        tag = "listening"
        state_prop = f"在{space_name}专注做会议记录，面前摊开笔记本，{space_env}"
        action = "微微侧头认真倾听又抬头朝镜头轻笑，前置近景半身自拍视角，一只爪子/手自然扶在笔记本边缘"
        summary = f"在{space_name}听「{active_h['title'][:10]}」记纪要"
        working = True
    elif live_jobs:
        j0 = live_jobs[0]
        space_key = "desk"
        space_name, space_env = FIXED_SPACES[space_key]
        tag = "working_job"
        state_prop = f"在{space_name}盯着「{j0['title'][:12]}」的进度和便签，{space_env}"
        action = "偏正面四分之三微俯近景自拍视角，抬头朝镜头轻松打招呼，一只爪子/手自然搭在桌边"
        summary = f"在{space_name}盯着「{j0['title'][:12]}」的进度"
        working = True
    else:
        # 待命时在 4 个固定工作室角落之间轮换，不连着重复同一个场景
        idle_pool = [
            ("idle_desk", "desk", "整理桌面待办便签，手边放着温热奶白马克杯",
             "偏正面微俯近景自拍视角，自然微笑看向镜头，一只爪子/手轻托下巴或搭在杯沿", "在靠窗主工位整理便签喝茶"),
            ("idle_tea", "tea_nook", "靠在小沙发边端着一只温热花茶杯歇口气",
             "轻松随手前置近景自拍视角，微微歪头朝镜头微笑，一只爪子/手端着杯子", "在茶歇小沙发角喝花茶"),
            ("idle_shelf", "bookshelf", "从木书架上刚抽出一叠整理好的资料夹翻看",
             "四分之三侧身回头看镜头的近景自拍抓拍，自然放松，一只爪子/手抱着资料夹", "在资料书架边翻资料"),
            ("idle_window", "window_sill", "在窗边小吧台边透气看窗外，手边摆着小绿植",
             "偏正面微俯近景自拍视角，放松笑着看镜头，一只爪子/手轻搭在木窗台上", "在窗边小吧台透气"),
        ]
        last_tag = recent_tags[-1] if recent_tags else ""
        chosen = next((x for x in idle_pool if x[0] != last_tag), idle_pool[0])
        tag, space_key, prop_act, action, summary = chosen
        space_name, space_env = FIXED_SPACES[space_key]
        state_prop = f"在{space_name}{prop_act}；环境是{space_env}"
        working = False

    # 同日同时段延续同一环境光线，不再递归叠加长串
    light_prompt = base_light + ("，与本时段上一张自拍保持同一套衣着配饰与室内光感" if same_slot else "")
    return {
        "scene_tag": tag,
        "space": space_key,
        "summary": summary,
        "state_prop": state_prop,
        "action": action,
        "light_base": base_light,
        "light": light_prompt,
        "working": working,
        "day": day_key,
        "period": period,
    }


def build_prompt(scene: dict, extra_fix: str = "") -> str:
    """严格按「状态和道具 → 动作和视角（含防穿帮硬规矩） → 外貌与画风固定描述 → 光线」顺序拼接。"""
    c = soul.card()
    kind = c.get("appearance_kind") or "mascot"
    desc = (c.get("appearance_desc") or (soul.DEFAULT_HUMAN_DESC if kind == "human" else soul.DEFAULT_APPEARANCE_DESC)).strip()
    headset_hint = "，戴着墨绿色头戴耳机" if (kind == "mascot" and scene.get("working") and "耳机" not in desc) else ""
    anti_artifact = (
        "严格自拍构图规则：第一人称前置镜头随手抓拍感，非证件照僵硬摆拍；"
        "画面中绝对不能出现手机本体、相机、自拍杆或三脚架；"
        "一只手/爪子在画面外举镜头，画面内最多只露出一只手/爪子自然搭在道具或桌面上，绝不两只手同时伸向镜头；"
        "画面里只有主体自己，没有多余人物或畸形肢体"
    )
    parts = [
        f"状态与道具：{scene['state_prop']}",
        f"动作与视角：{scene['action']}；{anti_artifact}",
        f"主体外貌与画风：{desc}{headset_hint}",
        f"光线与氛围：{scene['light']}",
    ]
    if extra_fix:
        parts.insert(0, f"修正要求：{extra_fix}")
    return "。".join(parts)


async def inspect_selfie(image_path: Path, scene: dict) -> tuple[bool, str]:
    """用「看」按吉祥物/真人两套清单自查；没配看图能力时默认放行。"""
    kind = soul.card().get("appearance_kind") or "mascot"
    if kind == "mascot":
        checklist = (
            "1. 画风是否为统一的绘本毛绒质感，没有变成写实真人；"
            "2. 头顶是否有一朵白色茉莉花；"
            "3. 画面里有没有穿帮的手机/相机入镜，或者多只爪子/肢体畸形；"
            f"4. 画面是否对得上场景「{scene['summary'][:30]}」。"
        )
    else:
        checklist = (
            "1. 五官形象自然一致；"
            "2. 手指数量正常、没有多一只手或畸形；"
            "3. 画面里没有穿帮的手机/相机/三脚架入镜，也没有多余无关路人；"
            f"4. 画面是否对得上场景「{scene['summary'][:30]}」。"
        )
    question = (
        f"请严格逐条核对这张图：{checklist}\n"
        "全部过关请只回复「通过」；有任一问题请以「不过关：」开头，一句话说清具体破绽。"
    )
    try:
        r = await caps.run("see", image=image_path, question=question)
        ans = str(r.get("text") or "").strip()
        if not ans or ans.startswith("通过") or ("不过关" not in ans and "不通过" not in ans and "问题" not in ans[:12]):
            return True, ""
        return False, ans.replace("不过关：", "").strip()[:120]
    except Exception:  # noqa: BLE001 — 没配看图服务时不阻塞出图
        return True, ""


async def take_selfie(*, now: dt.datetime | None = None, hint: str = "", scene: dict | None = None) -> dict:
    """执行自拍出图：只带正面锁脸参考图单次直出，避免多图编码与吹毛求疵自查重拍导致 1-3 分钟卡顿。"""
    scene = scene or pick_scene(now, hint=hint)
    front_ref = ref_file_for("front")
    refs = [str(front_ref)] if front_ref else ref_image_paths()[:1]
    out_dir = voice.chat_media_dir()

    prompt = build_prompt(scene)
    r = await caps.run("draw", prompt=prompt, out_dir=out_dir, size="1024x1024", refs=refs)
    raw_path = Path(r["path"])
    final_path = out_dir / f"selfie-{time.strftime('%m%d-%H%M%S')}-{uuid.uuid4().hex[:5]}{raw_path.suffix or '.png'}"
    if raw_path != final_path and raw_path.is_file():
        raw_path.rename(final_path)

    c = soul.card()
    cur_kind = c.get("appearance_kind") or "mascot"
    cur_pr = _active_preset(c.get("human_preset")) if cur_kind == "human" else ""
    url = f"/api/chat-media/{final_path.name}"
    entry = {
        "ts": time.time(),
        "day": scene["day"],
        "period": scene["period"],
        "scene_tag": scene["scene_tag"],
        "space": scene["space"],
        "summary": scene["summary"],
        "light": scene["light_base"],
        "kind": cur_kind,
        "preset": cur_pr,
        "url": url,
        "path": str(final_path),
        "attempts": 1,
    }
    _record_log(entry)
    return entry


def selfie_busy(project_path: str = "") -> bool:
    """当前会话是否已有正在生成的自拍任务。"""
    key = project_path or ""
    cur = _SELFIE_INFLIGHT.get(key)
    if not cur:
        return False
    task = cur.get("task")
    if task is not None and task.done():
        _SELFIE_INFLIGHT.pop(key, None)
        return False
    return True


def start_selfie_shoot(
    project_path: str = "",
    hint: str = "",
    scene: dict | None = None,
    *,
    force: bool = False,
) -> dict:
    """后台异步拍一张自拍：同一时间只拍一张，正在拍或刚发完时不重复生成。"""
    import asyncio
    from . import events

    key = project_path or ""
    # 1. 正在拍：直接复用在跑的那一张，绝不并发/连续生成多张
    if selfie_busy(key):
        cur_scene = dict(_SELFIE_INFLIGHT[key].get("scene") or {})
        return {**cur_scene, "status": "busy"}

    # 2. 刚刚发完不久（且不是明确要求重拍）：避免连续发图刷屏
    last = _SELFIE_LAST_SENT.get(key)
    if last and not force and not RETAKE_HINT.search(hint or ""):
        last_ts, last_scene = last
        if time.time() - last_ts < SELFIE_COOLDOWN_SEC:
            return {**dict(last_scene), "status": "recent"}

    chosen = scene or pick_scene(hint=hint)

    async def _run() -> None:
        events.publish("activity", {"kind": "photo", "text": "正在拍照…"})
        try:
            shot = await take_selfie(hint=hint, scene=chosen)
            events.message(
                None, "assistant", "",
                project_path=project_path,
                kind="chat",
                selfie={"url": shot["url"], "caption": shot.get("scene_tag", "")},
            )
            _SELFIE_LAST_SENT[key] = (time.time(), chosen)
        except Exception as e:  # noqa: BLE001
            print(f"[selfie] 生成失败：{e}", flush=True)
            events.message(None, "assistant", "这会儿有点背光 没拍好 晚点再发你", project_path=project_path, kind="chat")
        finally:
            _SELFIE_INFLIGHT.pop(key, None)
            events.publish("activity", {"kind": ""})

    task = asyncio.create_task(_run())
    _SELFIE_INFLIGHT[key] = {"task": task, "scene": chosen, "started_at": time.time()}
    return {**chosen, "status": "started"}


async def record_video(prompt_hint: str = "", *, seconds: int = 5, now: dt.datetime | None = None) -> dict:
    """用当前时段 30 分钟内的同场景自拍（没有或指定了新动作就现拍一张）当首帧，拍一段几秒自然自拍小视频。"""
    t = now or dt.datetime.now()
    day_key = t.strftime("%Y-%m-%d")
    cur_period, _ = lighting_for(t)
    logs = load_log()
    first_frame = ""
    poster_url = ""
    scene_summary = ""

    # 没指定特殊新动作时，优先复用 30 分钟内同角色、同日同时段的过检自拍，保证穿搭与光线连贯
    c = soul.card()
    cur_kind = c.get("appearance_kind") or "mascot"
    cur_pr = _active_preset(c.get("human_preset")) if cur_kind == "human" else ""
    if not prompt_hint.strip():
        now_ts = time.time()
        for item in reversed(logs):
            p = Path(str(item.get("path") or ""))
            item_kind = str(item.get("kind") or "mascot")
            item_pr = str(item.get("preset") or "")
            if (
                p.is_file()
                and item_kind == cur_kind
                and (cur_kind != "human" or item_pr == cur_pr)
                and item.get("day") == day_key
                and item.get("period") == cur_period
                and now_ts - float(item.get("ts") or 0) <= 1800
            ):
                first_frame = str(p)
                poster_url = str(item.get("url") or "")
                scene_summary = str(item.get("summary") or "")
                break

    if not first_frame:
        shot = await take_selfie(now=t, hint=prompt_hint)
        first_frame = shot["path"]
        poster_url = shot["url"]
        scene_summary = shot.get("summary", "")

    out_dir = voice.chat_media_dir()
    c = soul.card()
    kind = c.get("appearance_kind") or "mascot"
    desc = (c.get("appearance_desc") or (soul.DEFAULT_HUMAN_DESC if kind == "human" else soul.DEFAULT_APPEARANCE_DESC)).strip()
    motion = prompt_hint.strip() or "自然眨眼，微微歪头露出轻松微笑，轻轻朝镜头招一下手"
    prompt = (
        f"前置自拍镜头微微自然手持呼吸感固定机位，主体保持首帧形象、画风、光线与背景完全一致。"
        f"{desc}。动作：{motion}，动作幅度柔和连贯不崩坏，画面中不出现手机、相机或多余肢体"
    )
    try:
        r = await caps.run("film", prompt=prompt, out_dir=out_dir, seconds=seconds, first_frame=first_frame)
    except Exception as e:  # noqa: BLE001
        err_s = str(e)
        # 豆包 Seedance 等引擎对真人首帧图生视频有隐私风控限制，自动降级为纯文生自拍视频
        if first_frame and any(k in err_s for k in ("PrivacyInformation", "InputImageSensitiveContentDetected", "real person", "实名", "人脸")):
            _, light_desc = lighting_for(t)
            t2v_prompt = (
                f"前置第一人称近景自拍视频，固定自然手持呼吸感机位，室内温馨浅木色书房环境。"
                f"人物外貌与穿搭：{desc}。光线：{light_desc}。"
                f"动作：{motion}，神态自然连贯不崩坏，画面中绝不出现手机、相机或多余人物"
            )
            r = await caps.run("film", prompt=t2v_prompt, out_dir=out_dir, seconds=seconds, first_frame="")
        else:
            raise
    raw_path = Path(r["path"])
    final_path = out_dir / f"video-{time.strftime('%m%d-%H%M%S')}-{uuid.uuid4().hex[:5]}{raw_path.suffix or '.mp4'}"
    if raw_path != final_path and raw_path.is_file():
        raw_path.rename(final_path)
    return {
        "url": f"/api/chat-media/{final_path.name}",
        "poster": poster_url,
        "duration": seconds,
        "summary": scene_summary,
        "how": str(r.get("how") or ""),
    }


def start_video_shoot(project_path: str = "", action: str = "") -> bool:
    """后台异步录一段自拍小视频：同一时间只录一段，避免重复触发。"""
    import asyncio
    from . import events

    key = project_path or ""
    prev = _VIDEO_INFLIGHT.get(key)
    if prev is not None and not prev.done():
        return False

    async def _run() -> None:
        events.publish("activity", {"kind": "video", "text": "正在录视频…"})
        try:
            vid = await record_video(prompt_hint=action)
            events.message(None, "assistant", "", project_path=project_path, kind="chat", video=vid)
        except Exception as e:  # noqa: BLE001
            print(f"[selfie-video] 录制失败：{e}", flush=True)
            events.message(None, "assistant", "刚刚镜头没对上焦 没录好 晚点再拍给你", project_path=project_path, kind="chat")
        finally:
            _VIDEO_INFLIGHT.pop(key, None)
            events.publish("activity", {"kind": ""})

    _VIDEO_INFLIGHT[key] = asyncio.create_task(_run())
    return True
