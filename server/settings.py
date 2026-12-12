"""设置：data/settings.json（0600，不进 git）。

    {
      "providers": {"deepseek": {"base_url": "...", "api_key": "..."}, ...},   # 用过的模型服务
      "model": "deepseek:deepseek-v4-pro",        # 主模型：拆解、汇总、队员干活
      "fast_model": "deepseek:deepseek-flash",    # 快模型：判断插话；空 = 用主模型
      "yip": {...}                                # Yip 自己的设置，见 YIP_DEFAULTS
    }

旧格式（顶层 base_url / api_key / model / fast_model）读的时候自动迁移；环境变量 LLM_* 只作没有配置文件时的默认值。
"""
from __future__ import annotations

import copy
import json
import os
import shutil
import sys
import threading
import time
from pathlib import Path

from . import db, providers

_LOCK = threading.RLock()
_CACHE: tuple[str, int, int, dict] | None = None

MASK = "••••••"
FLAT = ("base_url", "api_key", "model", "fast_model")

YIP_DEFAULTS: dict = {
    "approval": "auto",             # 输入框里的模式：auto 自动 / plan 计划 / ask_writes 手动 / allow_all 全部放行（见 tools/risk.py）
    "overturn_confirm": 0.7,        # 推翻时进度超过它要先确认
    "classify_timeout": 3.0,        # 判断插话最多等快模型几秒
    "low_confidence": 0.6,          # 低于它算没把握，先排着
    "max_parallel": 4,              # 最多同时几个队员
    "max_rounds": 16,               # 每个子任务最多几轮工具调用
    "max_task_tokens": 300000,      # 单子任务 Token 软上限（0 表示不限）
    "workspace": "~/Documents/Yip",  # 读写和产出都限定在这里
    "heard_dir": "",                 # 「听到的」知识库目录；空 = 工作文件夹/听到的
    "recent_workspaces": [],         # 最近用过的工作文件夹（最多保留 6 个）
    # 平时搜索 provider：keenable（默认，免 key）/ ddgs（免 key）/ tavily、bocha（要 key）；深度搜索是 Tavily 连接器
    "search": {"provider": "keenable", "api_key": "", "deep_provider": "", "deep_key": ""},
    "note": "",                     # 给 Yip 的补充说明，拼进拆解和汇总的提示词
    "engine": "classic",            # 队员干活的引擎：classic 自己写的循环；deep 用 LangChain Deep Agents；sdk 用 Claude Agent SDK（都是试验）
    "icons": "simple",              # 侧栏、设置页签、分组标题的图标：simple 线条 / plush 毛绒（卡片和空状态两种都用毛绒）
    # 人设卡（server/soul.py）：名字、怎么称呼主人、性格、关系、表情、对外自我介绍、白天主动找主人
    "welcomed": False,              # 第一次的欢迎浮层走完或跳过了
    "welcome_chat": False,          # 主人选了在对话里聊着配：Yip 接下来几句把没配的问完（soul.onboarding_hint）
    "soul": {"name": "", "call_me": "", "tone": "steady", "relation": "assistant", "emoji": "few", "intro": "",
             "proactive": False, "asked": False,
             "appearance_kind": "mascot",
             "appearance_desc": "绘本毛绒质感，一只奶茶色的草原犬鼠，圆脸大眼，头顶别一朵白色茉莉花；干活时戴一副墨绿色头戴耳机",
             "selfie_on_ask": True, "selfie_proactive": False, "selfie_on_deliver": False,
             "voice_proactive": False},
}
APPROVAL = ("auto", "plan", "ask_writes", "allow_all", "ask_all")
ENGINES = ("classic", "deep", "sdk")
ICONS = ("simple", "plush")


def _path() -> Path:
    return db.DATA_DIR / "settings.json"


def _env_default() -> dict:
    base = os.environ.get("LLM_BASE_URL", "")
    model = os.environ.get("LLM_MODEL", "")
    if not (base and model):
        return {"providers": {}, "model": "", "fast_model": ""}
    pid = providers.guess(base)
    fast = os.environ.get("LLM_FAST_MODEL", "")
    return {"providers": {pid: {"base_url": base, "api_key": os.environ.get("LLM_API_KEY", "")}},
            "model": f"{pid}:{model}", "fast_model": f"{pid}:{fast}" if fast else ""}


def _migrate(raw: dict) -> dict:
    """旧的平铺格式 → providers + "服务:模型"。"""
    if "providers" in raw or not any(k in raw for k in FLAT):
        return raw
    pid = providers.guess(raw.get("base_url", ""))
    out = {k: v for k, v in raw.items() if k not in FLAT}
    out["providers"] = {pid: {"base_url": raw.get("base_url", ""), "api_key": raw.get("api_key", "")}}
    out["model"] = f"{pid}:{raw['model']}" if raw.get("model") else ""
    fast = raw.get("fast_model", "")
    out["fast_model"] = f"{pid}:{fast}" if fast and fast != raw.get("model") else ""
    return out


def load() -> dict:
    global _CACHE
    p = _path()
    data: dict | None = None
    with _LOCK:
        if p.exists():
            try:
                st = p.stat()
                key = (str(p), st.st_mtime_ns, st.st_size)
                if _CACHE and _CACHE[:3] == key:
                    data = copy.deepcopy(_CACHE[3])
                else:
                    raw = _migrate(json.loads(p.read_text("utf-8")))
                    _CACHE = (*key, copy.deepcopy(raw))
                    data = raw
            except json.JSONDecodeError as e:
                backup = p.with_name(f"{p.name}.corrupt.{int(time.time())}")
                try:
                    shutil.copy2(p, backup)
                except OSError:
                    pass
                print(f"[yip] settings.json 解析失败（已尝试备份至 {backup.name}）：{e}", file=sys.stderr)
                _CACHE = None
            except OSError:
                _CACHE = None
    if data is None:
        data = _env_default()
    data.setdefault("providers", {})
    data.setdefault("model", "")
    data.setdefault("fast_model", "")
    yip = copy.deepcopy(YIP_DEFAULTS)
    for k, v in (data.get("yip") or {}).items():
        if k == "search" and isinstance(v, dict):
            yip["search"].update(v)
        elif k == "soul" and isinstance(v, dict):
            yip["soul"].update(v)
        elif k in yip:
            yip[k] = v
    data["yip"] = yip
    return data


def _write(data: dict) -> None:
    global _CACHE
    with _LOCK:
        db.DATA_DIR.mkdir(parents=True, exist_ok=True)
        target = _path()
        tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        payload = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(payload)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, target)
            if os.name != "nt":
                os.chmod(target, 0o600)
        except Exception:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        finally:
            _CACHE = None


def split_ref(ref: str, data: dict | None = None) -> tuple[str, str]:
    """"deepseek:deepseek-v4-pro" → ("deepseek", "deepseek-v4-pro")；模型名里也可能有冒号（qwen3:8b）。"""
    data = data or load()
    if not ref:
        return "", ""
    head, sep, rest = ref.partition(":")
    if sep and (head in data["providers"] or head in providers.BY_ID):
        return head, rest
    first = next(iter(data["providers"]), "")
    return first, ref


def managed(pid: str):
    """地址和密钥由本机应用管的服务：返回对应模块，别的返回 None。"""
    from . import apps
    return apps.managed(pid)


def _creds(pid: str, prov: dict) -> tuple[str, str]:
    """一个服务的地址和密钥。本机应用管的不存设置，每次从它们自己那里现读。"""
    mod = managed(pid)
    if mod:
        return mod.creds()
    base = _norm_base(prov.get("base_url")) or (providers.BY_ID[pid].base_url if pid in providers.BY_ID else "")
    return base, prov.get("api_key", "")


def resolve(fast: bool = False, data: dict | None = None) -> dict:
    """给 llm.chat 用的平铺配置：base_url / api_key / model。"""
    data = data or load()
    ref = (data["fast_model"] if fast else "") or data["model"]
    pid, model = split_ref(ref, data)
    base, key = _creds(pid, data["providers"].get(pid, {}))
    return {"provider": pid, "base_url": base, "api_key": key, "model": model}


def remember_anthropic(pid: str, base: str, url: str) -> None:
    """记下这个服务在这个地址上有没有 Anthropic 入口（url 为空就是没有）；worker_sdk.probe 测完调"""
    data = load()
    prov = data["providers"].setdefault(pid, {})
    prov["anthropic"] = {"base": base, "url": url}
    _write(data)


def anthropic_of(pid: str, data: dict | None = None) -> dict | None:
    """测过的结果：base 是当时的服务地址，url 是 Anthropic 入口；服务地址改了算没测过"""
    data = data or load()
    rec = (data["providers"].get(pid) or {}).get("anthropic")
    base, _ = _creds(pid, data["providers"].get(pid, {}))
    return rec if isinstance(rec, dict) and rec.get("base") == base else None


def resolve_ref(ref: str, data: dict | None = None) -> dict | None:
    """「provider:model」→ 平铺配置（给队员单独配的模型用）；服务没配、地址空着返回 None。"""
    data = data or load()
    if not ref:
        return None
    head = ref.partition(":")[0]
    if head not in data["providers"] and head not in providers.BY_ID:  # 明说的服务名不认识：不猜成别家
        return None
    pid, model = split_ref(ref, data)
    if not pid or not model:
        return None
    if pid not in data["providers"] and not managed(pid):
        return None
    base, key = _creds(pid, data["providers"].get(pid, {}))
    if not base:
        return None
    return {"provider": pid, "base_url": base, "api_key": key, "model": model}


def resolve_vision(data: dict | None = None) -> dict | None:
    """看图模型（可选）：主模型看不了图时用它把图读成文字。没配返回 None。"""
    data = data or load()
    ref = data.get("vision_model") or ""
    if not ref:
        return None
    pid, model = split_ref(ref, data)
    base, key = _creds(pid, data["providers"].get(pid, {}))
    if not (base and model):
        return None
    return {"provider": pid, "base_url": base, "api_key": key, "model": model}


def get() -> dict:
    """兼容旧调用：主模型的地址、密钥、模型名，外加快模型名。"""
    main, fast = resolve(False), resolve(True)
    return {"base_url": main["base_url"], "api_key": main["api_key"], "model": main["model"],
            "fast_model": fast["model"] or main["model"]}


def yip() -> dict:
    return load()["yip"]


def workspace() -> Path:
    """SA_WORKSPACE 优先（测试和演示用），否则读设置。"""
    raw = os.environ.get("SA_WORKSPACE") or yip()["workspace"] or "~/Documents/Yip"
    return Path(os.path.expanduser(raw)).resolve()


def configured() -> bool:
    m = resolve(False)
    return bool(m["base_url"] and m["model"])


def public() -> dict:
    data = load()
    provs = {}
    for pid, p in data["providers"].items():
        provs[pid] = {"base_url": p.get("base_url", ""), "api_key": MASK if p.get("api_key") else "",
                      "has_key": bool(p.get("api_key"))}
    y = copy.deepcopy(data["yip"])
    for k in ("api_key", "deep_key"):
        if y["search"].get(k):
            y["search"][k] = MASK
    main = resolve(False, data)
    mail = dict(data.get("mail") or {})
    if mail.get("password"):
        mail["password"] = MASK
    feishu = dict(data.get("feishu") or {})
    if feishu.get("app_secret"):
        feishu["app_secret"] = MASK
    wechat = dict(data.get("wechat") or {})
    return {"providers": provs, "model": data["model"], "fast_model": data["fast_model"], "mail": mail,
            "feishu": feishu, "wechat": wechat, "vision_model": data.get("vision_model", ""),
            "image_model": data.get("image_model", "auto"), "video_model": data.get("video_model", "auto"),
            "caps": dict(data.get("caps") or {}),
            "presets": providers.public(), "yip": y, "configured": configured(),
            "provider": main["provider"], "model_name": main["model"]}


def _clean(v) -> str:
    return str(v if v is not None else "").strip()


def _norm_base(url: str) -> str:
    """把用户从文档误粘进来的具体接口后缀清掉，保留到 /v1 或 /v3 根路径。"""
    u = _clean(url).rstrip("/")
    for suf in ("/contents/generations/tasks", "/images/generations", "/chat/completions", "/audio/speech", "/audio/transcriptions", "/models"):
        if u.lower().endswith(suf):
            u = u[: -len(suf)].rstrip("/")
    return u


def save(patch: dict) -> dict:
    """接受三种写法：providers / model / fast_model / yip 的新格式，或旧的平铺四个字段。"""
    data = load()
    flat = ("base_url" in patch or "api_key" in patch) and "providers" not in patch
    if flat:
        pid = patch.get("provider") or providers.guess(_clean(patch.get("base_url")))
        prov = data["providers"].setdefault(pid, {})
        if "base_url" in patch:
            prov["base_url"] = _clean(patch["base_url"])
        if "api_key" in patch and _clean(patch["api_key"]) != MASK:
            prov["api_key"] = _clean(patch["api_key"])
        if _clean(patch.get("model")):
            data["model"] = f"{pid}:{_clean(patch['model'])}"
        if "fast_model" in patch:
            f = _clean(patch["fast_model"])
            data["fast_model"] = f"{pid}:{f}" if f else ""
    for pid, p in (patch.get("providers") or {}).items():
        if p is None:  # 删掉这个服务
            data["providers"].pop(pid, None)
            continue
        prov = data["providers"].setdefault(pid, {})
        if managed(pid):  # 地址和密钥都现读本机应用自己的配置，这里一个字也不存
            prov.clear()
            continue
        if "base_url" in p:
            prov["base_url"] = _norm_base(p["base_url"])
        if "model" in p:
            prov["model"] = _clean(p["model"])
        if "api_key" in p and _clean(p["api_key"]) != MASK:
            if _clean(p["api_key"]) != prov.get("api_key"):
                prov.pop("anthropic", None)  # 换了密钥：Anthropic 入口要重新测
            prov["api_key"] = _clean(p["api_key"])
    if not flat:
        for k in ("model", "fast_model", "vision_model", "image_model", "video_model"):
            if k in patch:
                data[k] = _clean(patch[k])
        if isinstance(patch.get("caps"), dict):
            cur_caps = dict(data.get("caps") or {})
            for ck, cv in patch["caps"].items():
                cur_caps[str(ck)] = _clean(cv)
            data["caps"] = cur_caps
    if isinstance(patch.get("mail"), dict):
        mail = dict(data.get("mail") or {})
        for k, v in patch["mail"].items():
            if k in ("provider", "address", "name", "imap_host", "smtp_host"):
                mail[k] = _clean(v)
            elif k in ("imap_port", "smtp_port"):
                mail[k] = int(v or 0)
            elif k == "password" and _clean(v) and _clean(v) != MASK:
                mail[k] = _clean(v)
        data["mail"] = mail
    if isinstance(patch.get("feishu"), dict):
        fs = dict(data.get("feishu") or {})
        for k, v in patch["feishu"].items():
            if k == "enabled":
                fs[k] = bool(v)
            elif k in ("app_id", "receive_id"):
                fs[k] = _clean(v)
            elif k == "receive_id_type" and v in ("open_id", "chat_id"):
                fs[k] = v
            elif k == "app_secret" and _clean(v) and _clean(v) != MASK:
                fs[k] = _clean(v)
        data["feishu"] = fs
    if isinstance(patch.get("wechat"), dict):
        wx = dict(data.get("wechat") or {})
        for k, v in patch["wechat"].items():
            if k in ("enabled", "push_deliveries", "push_approvals"):
                wx[k] = bool(v)
            elif k in ("account_id", "owner_id", "allow_users", "base_url"):
                wx[k] = _clean(v)
        data["wechat"] = wx
    if isinstance(patch.get("yip"), dict):
        y = data["yip"]
        for k, v in patch["yip"].items():
            if k == "search" and isinstance(v, dict):
                v = {kk: vv for kk, vv in v.items() if not (kk in ("api_key", "deep_key") and vv == MASK)}
                y["search"].update(v)
            elif k == "approval" and v in APPROVAL:
                y[k] = v
            elif k == "engine" and v in ENGINES:
                y[k] = v
            elif k == "icons" and v in ICONS:
                y[k] = v
            elif k in ("overturn_confirm", "low_confidence"):
                y[k] = min(max(float(v), 0.0), 1.0)
            elif k == "classify_timeout":
                y[k] = min(max(float(v), 0.5), 30.0)
            elif k in ("max_parallel", "max_rounds"):
                y[k] = max(1, min(int(v), 50))
            elif k == "max_task_tokens":
                y[k] = max(0, min(int(v or 0), 2_000_000))
            elif k == "workspace":
                old_ws = _clean(y.get("workspace")) or YIP_DEFAULTS["workspace"]
                new_ws = _clean(v) or YIP_DEFAULTS["workspace"]
                y["workspace"] = new_ws
                rec = [str(Path(os.path.expanduser(p)).resolve()) for p in (y.get("recent_workspaces") or []) if str(p).strip()]
                for cand in (old_ws, new_ws):
                    rp = str(Path(os.path.expanduser(cand)).resolve())
                    rec = [x for x in rec if x != rp]
                    rec.insert(0, rp)
                y["recent_workspaces"] = rec[:6]
            elif k in ("note", "heard_dir"):
                y[k] = _clean(v)
            elif k in ("welcomed", "welcome_chat"):
                y[k] = bool(v)
            elif k == "soul" and isinstance(v, dict):
                from . import soul
                y["soul"].update(soul.clean_card(v))
    _write(data)
    return public()


def override(body: dict) -> dict:
    """「测试连接」用：界面上还没保存的值，拼成 llm.chat 的平铺 override。"""
    pid = body.get("provider") or ""
    if managed(pid):
        base, key = managed(pid).creds()
        return {"provider": pid, "base_url": base, "api_key": key, "model": _clean(body.get("model"))}
    data = load()
    saved = data["providers"].get(pid, {})
    key = _clean(body.get("api_key"))
    if not key or key == MASK:
        key = saved.get("api_key", "")
    base = _norm_base(body.get("base_url")) or _norm_base(saved.get("base_url")) or (
        providers.BY_ID[pid].base_url if pid in providers.BY_ID else "")
    return {"provider": pid, "base_url": base, "api_key": key, "model": _clean(body.get("model"))}
