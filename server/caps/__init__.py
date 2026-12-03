# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""能力中心（server/caps/）：统一管理大脑（日常、难活）与多模态（听、说、看、画、拍）七项分工。

对外三个统一函数：
- status()：七项分工的当前配置、能不能用、为什么、右边操作按钮、可选候选列表
- try_once()：试一下某一项分工或某一家服务，返回人话结果与试听/预览
- run()：真正干活（hear / speak / see / draw / film），队员工具和 Yip 自己表达共用同一套入口
"""
from __future__ import annotations

import base64
import re
import time
from pathlib import Path

from .. import db, llm, media, providers, settings, uploads
from . import adapters, builtin, local_models, secrets
from .builtin import CapError

_RE_IMAGE = re.compile(r"image|flux|seedream|dall-e|imagen|ideogram|recraft|wanx|cogview|sdxl|kolors|midjourney", re.I)
_RE_VIDEO = re.compile(r"video|seedance|sora|veo|kling|runway|hailuo|wan2", re.I)
_RE_HEAR = re.compile(r"whisper|transcribe|asr|sensevoice|paraformer", re.I)
_RE_SPEAK = re.compile(r"(?:^|[-_/])tts(?:$|[-_/])|cosyvoice|audio-speech", re.I)
_RE_EMBED = re.compile(r"embed|rerank|moderation|bge-", re.I)


def cache_provider_models(pid: str, models: list[str]) -> None:
    """把某个服务的 /models 列表缓存进 settings.json，供分工页直接选用。"""
    clean = list(dict.fromkeys(str(m).strip() for m in models if str(m).strip()))[:200]
    if not clean:
        return
    data = settings.load()
    prov = data["providers"].setdefault(pid, {})
    if prov.get("models") != clean:
        prov["models"] = clean
        settings._write(data)


async def refresh_all_provider_models() -> None:
    """并发拉取已接通的 OpenAI 兼容服务（特别是自定义/中转网关）的 /models 列表。"""
    import asyncio
    data = settings.load()
    targets: list[str] = []
    for p in providers.PRESETS:
        if p.id in ("switchboard", "doubao") or not _provider_connected(p.id, data):
            continue
        targets.append(p.id)

    async def _one(pid: str) -> None:
        try:
            base, key = settings._creds(pid, (data.get("providers") or {}).get(pid, {}))
            if not base:
                return
            ms = await llm.list_models({"provider": pid, "base_url": base, "api_key": key}, timeout=6.0)
            if ms:
                cache_provider_models(pid, ms)
        except Exception:  # noqa: BLE001
            pass

    if targets:
        await asyncio.gather(*(_one(pid) for pid in targets))


def _known_models_of(pid: str, data: dict) -> list[str]:
    """合并一个服务的所有已知模型：手填的 + /models 缓存的 + 当前正在用的 + 预置的。"""
    p = providers.BY_ID.get(pid)
    prov = (data.get("providers") or {}).get(pid) or {}
    out: list[str] = []

    def add(m: str) -> None:
        s = (m or "").strip()
        if s and s not in out:
            out.append(s)

    saved_m = str(prov.get("model") or "")
    for cm in saved_m.replace("，", ",").split(","):
        add(cm)
    # 当前分工或旧设置里正在用这个服务的模型也保底收进来
    caps_cfg = _caps_cfg(data)
    for ref in (*caps_cfg.values(), data.get("model", ""), data.get("fast_model", ""),
                data.get("vision_model", ""), data.get("image_model", ""), data.get("video_model", "")):
        if isinstance(ref, str) and ref.startswith(f"{pid}:"):
            add(ref.split(":", 1)[1])
    for cm in (prov.get("models") or []):
        add(str(cm))
    if p:
        add(p.model)
        add(p.fast_model)
    return out


def _match_slot(slot: str, model_id: str) -> bool:
    """按模型名判断它适合哪一项分工。"""
    m = (model_id or "").strip()
    if not m or _RE_EMBED.search(m):
        return False
    is_img = bool(_RE_IMAGE.search(m))
    is_vid = bool(_RE_VIDEO.search(m))
    is_hear = bool(_RE_HEAR.search(m))
    is_spk = bool(_RE_SPEAK.search(m))
    if slot == "draw":
        return is_img
    if slot == "film":
        return is_vid
    if slot == "hear":
        return is_hear
    if slot == "speak":
        return is_spk
    # daily / hard / see：排除纯生图/纯生视频/纯语音模型
    return not (is_img or is_vid or is_hear or is_spk)

SLOTS = ("daily", "hard", "hear", "speak", "see", "draw", "film")

SLOT_META = {
    "daily": {"group": "brain", "icon": "日", "title": "日常", "sub": "聊天、拆活、队员干活"},
    "hard":  {"group": "brain", "icon": "难", "title": "难活", "sub": "复杂拆解、返工、验收"},
    "hear":  {"group": "media", "icon": "听", "title": "听",   "sub": "录音不出电脑"},
    "speak": {"group": "media", "icon": "说", "title": "说",   "sub": "按字计费"},
    "see":   {"group": "media", "icon": "看", "title": "看",   "sub": "主模型看不了图时才换"},
    "draw":  {"group": "media", "icon": "画", "title": "画",   "sub": "按张计费"},
    "film":  {"group": "media", "icon": "拍", "title": "拍",   "sub": "一段要几分钟，按秒计费"},
}

# 1x1 PNG 极小探测图，用于实测日常模型能不能原生看图
_TINY_PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="


def _caps_cfg(data: dict | None = None) -> dict:
    """读取七项分工，并从旧 settings.json 无损推导默认值。"""
    data = data or settings.load()
    raw = dict(data.get("caps") or {})

    # 大脑：旧设置同时有 fast_model 和 model → daily=fast_model, hard=model；只有 model → daily=model, hard=""
    if "daily" not in raw:
        raw["daily"] = data.get("fast_model") or data.get("model") or ""
    if "hard" not in raw:
        raw["hard"] = data.get("model") if (data.get("fast_model") and data.get("model") and data.get("fast_model") != data.get("model")) else ""

    # 听：默认本机 SenseVoice
    raw.setdefault("hear", "local:sensevoice")

    # 说：若讯飞超拟人已配密钥则默认它，否则空
    if "speak" not in raw:
        xf_ok, _ = builtin.xfyun_tts_ready()
        raw["speak"] = "xfyun-tts:x6_lingxiaoxuan_pro" if xf_ok else ""

    # 看：默认跟日常一样（""），旧设置配了 vision_model 则沿用
    if "see" not in raw:
        raw["see"] = data.get("vision_model") or ""

    # 画 / 拍：沿用 image_model / video_model
    if "draw" not in raw:
        im = data.get("image_model")
        raw["draw"] = "switchboard:auto" if (im is None or im == "auto") else ("off" if im == "" else im)
    if "film" not in raw:
        vm = data.get("video_model")
        raw["film"] = "switchboard:auto" if (vm is None or vm == "auto") else ("off" if vm == "" else vm)

    return {k: str(raw.get(k) or "") for k in SLOTS}


def save_slots(patch: dict[str, str]) -> dict:
    """更新一项或多项分工，并双向同步到顶层 model/fast_model/vision_model/image_model/video_model 保持全仓兼容。"""
    data = settings.load()
    cur = _caps_cfg(data)
    for k, v in (patch or {}).items():
        if k in SLOTS:
            cur[k] = str(v or "").strip()

    settings_patch: dict = {"caps": cur}
    # 双向同步大脑：保持现有 llm.chat(fast=True/False) 100% 语义一致
    if "daily" in patch or "hard" in patch:
        daily = cur["daily"]
        hard = cur["hard"]
        if hard and hard != daily:
            settings_patch["model"] = hard
            settings_patch["fast_model"] = daily
        else:
            settings_patch["model"] = daily
            settings_patch["fast_model"] = ""
    if "see" in patch:
        settings_patch["vision_model"] = "" if cur["see"] in ("", "same", "off") else cur["see"]
    if "draw" in patch:
        v = cur["draw"]
        settings_patch["image_model"] = "" if v in ("", "off") else ("auto" if v == "switchboard:auto" else v)
    if "film" in patch:
        v = cur["film"]
        settings_patch["video_model"] = "" if v in ("", "off") else ("auto" if v == "switchboard:auto" else v)

    settings.save(settings_patch)
    return status()


def _provider_connected(pid: str, data: dict) -> bool:
    p = providers.BY_ID.get(pid)
    if not p:
        return False
    if pid == "switchboard":
        return media.sb_available()
    if pid == "ollama":
        return local_models.ollama_status()["running"]
    if p.managed:
        mod = settings.managed(pid)
        return bool(mod and mod.creds()[0])
    saved = (data.get("providers") or {}).get(pid) or {}
    return bool(saved.get("api_key")) if p.needs_key else bool(saved.get("base_url"))


def _ref_label(slot: str, ref: str, data: dict) -> tuple[str, str]:
    """把内部引用转成 (显示文字, logo_id)。"""
    if not ref:
        if slot in ("hard", "see"):
            return ("跟日常一样", "") if _caps_cfg(data)["daily"] else ("还没接服务", "")
        return "还没接服务", ""
    if ref == "off":
        return "已关", ""
    if ref == "local:sensevoice":
        return "本机 · SenseVoice", "local"
    if ref.startswith("xfyun-tts:"):
        vcn = ref.split(":", 1)[1]
        return f"讯飞超拟人 · {builtin.XFYUN_LABEL_BY_VCN.get(vcn, vcn or '聆小璇')}", "xfyun"
    if ref.startswith("switchboard"):
        opt = ref.split(":", 1)[1] if ":" in ref else "auto"
        return f"Switchboard · {'自动' if opt in ('', 'auto') else opt}", "switchboard"

    pid, _, rest = ref.partition(":")
    if pid in providers.BY_ID:
        p = providers.BY_ID[pid]
        return f"{p.name} · {rest or p.model}", pid
    ad = adapters.get_adapter(pid)
    if ad:
        return f"{ad['name']}{f' · {rest}' if rest else ''}", pid
    return ref, pid


def _vision_cached_ok(data: dict) -> bool | None:
    """查缓存：日常模型能不能原生看图（True / False / None 没测过）。"""
    daily = _caps_cfg(data)["daily"]
    if not daily:
        return None
    cache = data.get("vision_probe") or {}
    if daily in cache:
        return bool(cache[daily])
    # 常见已知模型经验初值，真正切模型或点试一下时会实测写入缓存
    low = daily.lower()
    if any(x in low for x in ("gpt-4o", "gpt-5", "claude-3", "claude-4", "gemini", "vl", "vision", "glm-4v", "kimi-k2", "deepseek-flash")):
        return True
    if any(x in low for x in ("deepseek-chat", "deepseek-reasoner", "deepseek-v3", "deepseek-v4-pro")):
        return False
    return None


def _slot_row(slot: str, data: dict, caps_cfg: dict) -> dict:
    meta = SLOT_META[slot]
    ref = caps_cfg[slot]
    who_text, logo = _ref_label(slot, ref, data)
    state, text, action = "ok", "能用", "试一下"

    if ref == "off":
        state, text, action = "off", "已关", ""
    elif slot == "daily":
        if not ref:
            state, text, action = "off", "还没接服务", "接一个"
        else:
            pid, _ = settings.split_ref(ref, data)
            if not _provider_connected(pid, data):
                state, text, action = "warn", "服务未连接", "接一个"
    elif slot == "hard":
        if not caps_cfg["daily"] and not ref:
            state, text, action = "off", "跟日常一样", ""
        elif ref:
            pid, _ = settings.split_ref(ref, data)
            if not _provider_connected(pid, data):
                state, text, action = "warn", "服务未连接", "接一个"
    elif slot == "hear":
        if ref == "local:sensevoice":
            ok, why = builtin.sensevoice_ready()
            if not ok:
                state, text, action = "warn", why, "装一下"
        elif not ref:
            state, text, action = "off", "还没接服务", "接一个"
        else:
            pid = ref.partition(":")[0]
            if not (_provider_connected(pid, data) or adapters.get_adapter(pid)):
                state, text, action = "warn", "服务未接好", "接一个"
    elif slot == "speak":
        action = "试听"
        if not ref:
            state, text, action = "off", "还没接服务", "接一个"
        elif ref.startswith("xfyun-tts:"):
            ok, why = builtin.xfyun_tts_ready()
            if not ok:
                state, text, action = "warn", why, "接一个"
        else:
            pid = ref.partition(":")[0]
            if not (_provider_connected(pid, data) or adapters.get_adapter(pid)):
                state, text, action = "warn", "服务未接好", "接一个"
    elif slot == "see":
        if not ref:
            if not caps_cfg["daily"]:
                state, text, action = "off", "还没接服务", "接一个"
            else:
                v_ok = _vision_cached_ok(data)
                if v_ok is False:
                    state, text, action = "warn", "日常模型看不了图，换一个", "换一个"
        else:
            pid = ref.partition(":")[0]
            if not (_provider_connected(pid, data) or adapters.get_adapter(pid)):
                state, text, action = "warn", "服务未接好", "接一个"
    elif slot in ("draw", "film"):
        if not ref:
            state, text, action = "off", "还没接服务", "接一个"
        elif ref.startswith("switchboard"):
            if not media.sb_available():
                state, text, action = "warn", "本机没装 Switchboard", "接一个"
        else:
            pid = ref.partition(":")[0]
            if not (_provider_connected(pid, data) or adapters.get_adapter(pid)):
                state, text, action = "warn", "服务未接好", "接一个"

    return {
        "slot": slot,
        **meta,
        "ref": ref,
        "who": who_text,
        "logo": logo,
        "state": state,
        "text": text,
        "action": action,
    }


def candidates(slot: str, data: dict | None = None) -> list[dict]:
    """返回某一项分工的候选服务分组：只列已接上且能做这件事的服务，每家用自己的说法。"""
    data = data or settings.load()
    groups: list[dict] = []

    if slot in ("daily", "hard", "see"):
        if slot in ("hard", "see"):
            groups.append({"service_id": "", "name": "跟随", "logo": "", "items": [
                {"ref": "", "label": "跟日常一样", "note": "不用单独配"}
            ]})
        for p in providers.PRESETS:
            if not _provider_connected(p.id, data):
                continue
            opts = []
            for m in _known_models_of(p.id, data):
                if _match_slot(slot, m):
                    note = "主力" if m == p.model else ("快" if m == p.fast_model else "")
                    opts.append({"ref": f"{p.id}:{m}", "label": m, "note": note})
            if p.id == "qwen" and slot == "see" and not any(x["label"] == "qwen-vl-max" for x in opts):
                opts.insert(0, {"ref": "qwen:qwen-vl-max", "label": "qwen-vl-max", "note": "看图"})
            if p.id == "zhipu" and slot == "see" and not any(x["label"] == "glm-4v-plus" for x in opts):
                opts.insert(0, {"ref": "zhipu:glm-4v-plus", "label": "glm-4v-plus", "note": "看图"})
            if p.id == "ollama":
                for m in local_models.ollama_status().get("models") or []:
                    if not any(x["label"] == m for x in opts):
                        opts.append({"ref": f"ollama:{m}", "label": m, "note": "本机"})
            if opts:
                groups.append({"service_id": p.id, "name": p.name, "logo": p.id, "items": opts[:40]})

    elif slot == "hear":
        sv = local_models.locate("sensevoice")
        groups.append({"service_id": "local", "name": "本机", "logo": "local", "items": [
            {"ref": "local:sensevoice", "label": "SenseVoice",
             "note": "离线免费" if sv["state"] in ("installed", "shared") else "没装 · 228 MB"}
        ]})
        for p in providers.PRESETS:
            if p.id in ("switchboard", "ollama") or not _provider_connected(p.id, data):
                continue
            opts = [{"ref": f"{p.id}:{m}", "label": m, "note": "云端"} for m in _known_models_of(p.id, data) if _match_slot("hear", m)]
            if p.id == "openai" and not opts:
                opts = [{"ref": "openai:gpt-4o-transcribe", "label": "gpt-4o-transcribe", "note": "云端"}]
            if opts:
                groups.append({"service_id": p.id, "name": p.name, "logo": p.id, "items": opts})

    elif slot == "speak":
        xf_ok, _ = builtin.xfyun_tts_ready()
        if xf_ok:
            xf_items = [
                {"ref": f"xfyun-tts:{vcn}", "label": label, "note": desc}
                for vcn, label, desc in builtin.XFYUN_VOICES
            ]
            custom_vcn = secrets.get_service("xfyun-tts").get("default_vcn") or ""
            if custom_vcn and not any(it["ref"] == f"xfyun-tts:{custom_vcn}" for it in xf_items):
                xf_items.insert(0, {"ref": f"xfyun-tts:{custom_vcn}", "label": custom_vcn, "note": "自定义"})
            groups.append({"service_id": "xfyun-tts", "name": "讯飞超拟人", "logo": "xfyun", "items": xf_items})
        for p in providers.PRESETS:
            if p.id in ("switchboard", "ollama") or not _provider_connected(p.id, data):
                continue
            opts = [{"ref": f"{p.id}:{m}", "label": m, "note": "云端"} for m in _known_models_of(p.id, data) if _match_slot("speak", m)]
            if p.id == "openai" and not opts:
                opts = [{"ref": "openai:tts-1/alloy", "label": "tts-1 · alloy", "note": "云端"},
                        {"ref": "openai:tts-1/nova", "label": "tts-1 · nova", "note": "女声"}]
            if opts:
                groups.append({"service_id": p.id, "name": p.name, "logo": p.id, "items": opts})

    elif slot == "draw":
        if media.sb_available():
            groups.append({"service_id": "switchboard", "name": "Switchboard", "logo": "switchboard", "items": [
                {"ref": "switchboard:auto", "label": "自动", "note": "按你在 Switchboard 排的"},
                {"ref": "switchboard:gpt-image-2", "label": "gpt-image-2", "note": ""},
            ]})
        if _provider_connected("doubao", data):
            items = [
                {"ref": "doubao:doubao-seedream-5-0-flash-260915", "label": "Seedream 5.0 Flash", "note": "¥0.12/张"},
                {"ref": "doubao:doubao-seedream-5-0-pro-260628", "label": "Seedream 5.0 Pro", "note": "¥0.30/张"},
            ]
            saved_m = str(((data.get("providers") or {}).get("doubao") or {}).get("model") or "").strip()
            for cm in [x.strip() for x in saved_m.replace("，", ",").split(",") if x.strip()]:
                if not any(it["ref"] == f"doubao:{cm}" for it in items):
                    items.insert(0, {"ref": f"doubao:{cm}", "label": cm, "note": "已填"})
            groups.append({"service_id": "doubao", "name": "豆包（火山方舟）", "logo": "doubao", "items": items})
        for p in providers.PRESETS:
            if p.id in ("switchboard", "doubao", "ollama") or not _provider_connected(p.id, data):
                continue
            opts = [{"ref": f"{p.id}:{m}", "label": m, "note": ""} for m in _known_models_of(p.id, data) if _match_slot("draw", m)]
            if p.id == "openai" and not opts:
                opts = [{"ref": "openai:gpt-image-1", "label": "gpt-image-1", "note": "云端"}]
            if opts:
                groups.append({"service_id": p.id, "name": p.name, "logo": p.id, "items": opts})

    elif slot == "film":
        if media.sb_available():
            groups.append({"service_id": "switchboard", "name": "Switchboard", "logo": "switchboard", "items": [
                {"ref": "switchboard:auto", "label": "自动", "note": "按你在 Switchboard 排的"},
            ]})
        if _provider_connected("doubao", data):
            items = [
                {"ref": "doubao:doubao-seedance-2-0-fast-260128", "label": "Seedance 2.0 Fast", "note": "快"},
                {"ref": "doubao:doubao-seedance-2-0-260128", "label": "Seedance 2.0", "note": ""},
                {"ref": "doubao:doubao-seedance-2-5", "label": "Seedance 2.5", "note": ""},
            ]
            saved_m = str(((data.get("providers") or {}).get("doubao") or {}).get("model") or "").strip()
            for cm in [x.strip() for x in saved_m.replace("，", ",").split(",") if x.strip()]:
                if not any(it["ref"] == f"doubao:{cm}" for it in items):
                    items.insert(0, {"ref": f"doubao:{cm}", "label": cm, "note": "已填"})
            groups.append({"service_id": "doubao", "name": "豆包（火山方舟）", "logo": "doubao", "items": items})
        for p in providers.PRESETS:
            if p.id in ("switchboard", "doubao", "ollama") or not _provider_connected(p.id, data):
                continue
            opts = [{"ref": f"{p.id}:{m}", "label": m, "note": ""} for m in _known_models_of(p.id, data) if _match_slot("film", m)]
            if opts:
                groups.append({"service_id": p.id, "name": p.name, "logo": p.id, "items": opts})

    # 追加 Yip 自己接的自定义 adapter
    for ad in adapters.list_adapters():
        if slot in ad["caps"] and ad["secrets_ready"]:
            params = ad.get("params") or {}
            first_list = next((v for v in params.values() if isinstance(v, list) and v), None)
            if first_list:
                items = [{"ref": f"{ad['id']}:{opt}", "label": str(opt), "note": ""} for opt in first_list[:10]]
            else:
                items = [{"ref": f"{ad['id']}:", "label": "默认", "note": ad.get("cost_hint") or ""}]
            groups.append({"service_id": ad["id"], "name": ad["name"], "logo": "", "badge": "Yip 接的", "items": items})

    return groups


def services(data: dict | None = None) -> list[dict]:
    """「服务」页签的卡片列表：只表达接没接上，不塞能力标签。"""
    data = data or settings.load()
    cards: list[dict] = []

    # 1. 本机卡（聚合 SenseVoice / silero / 说话人 / 向量 / Ollama）
    lm = local_models.list_all()
    ready_cnt = sum(1 for m in lm["models"] if m["state"] in ("installed", "shared"))
    dl_cnt = sum(1 for m in lm["models"] if m["state"] == "downloading")
    sub = f"{ready_cnt} 个模型" + (f" · {dl_cnt} 个在装" if dl_cnt else "")
    cards.append({"id": "local", "name": "本机", "logo": "local", "connected": ready_cnt > 0 or lm["ollama"]["running"],
                  "status_text": sub, "builtin": True, "kind": "local"})

    # 2. 讯飞超拟人（内置语音合成）
    xf_ok, _ = builtin.xfyun_tts_ready()
    cards.append({"id": "xfyun-tts", "name": "讯飞超拟人", "logo": "xfyun", "connected": xf_ok,
                  "status_text": "已接上" if xf_ok else "没接", "builtin": True, "kind": "xfyun-tts"})

    # 3. Switchboard
    sb_ok = media.sb_available()
    cards.append({"id": "switchboard", "name": "Switchboard", "logo": "switchboard", "connected": sb_ok,
                  "status_text": "本机应用 · 已装" if sb_ok else "没装", "builtin": True, "kind": "provider"})

    # 4. Yip 自己接的自定义服务
    for ad in adapters.list_adapters():
        cards.append({
            "id": ad["id"],
            "name": ad["name"],
            "logo": "",
            "connected": ad["secrets_ready"],
            "status_text": "已接上" if ad["secrets_ready"] else "缺密钥",
            "badge": "Yip 接的" if ad["made_by"] == "yip" else "",
            "builtin": False,
            "kind": "adapter",
        })

    # 5. OpenAI 兼容预置服务（已接的排前面）
    for p in providers.PRESETS:
        if p.id in ("switchboard",) or p.egg:
            continue
        conn = _provider_connected(p.id, data)
        st = "已接上" if conn else ("装了 · 没开" if p.id == "ollama" and lm["ollama"]["installed"] else "没接")
        cards.append({
            "id": p.id, "name": p.name, "logo": p.id, "connected": conn,
            "status_text": st, "builtin": True, "kind": "provider",
        })

    # 已接上的排前面，未接的灰卡排后面
    cards.sort(key=lambda c: (0 if c["connected"] else 1))
    return cards


def service_detail(sid: str) -> dict:
    """点开一张服务卡的详情。"""
    data = settings.load()
    caps_cfg = _caps_cfg(data)
    used_in = [SLOT_META[k]["title"] for k, v in caps_cfg.items() if v.startswith(f"{sid}:") or (sid == "local" and v.startswith("local:"))]

    if sid == "local":
        return {"id": "local", "name": "本机", "kind": "local", "builtin": True, "used_in": used_in, **local_models.list_all()}

    if sid == "xfyun-tts":
        sec = secrets.summary("xfyun-tts", ["APPID", "APIKey", "APISecret"])
        raw_sec = secrets.get_service("xfyun-tts")
        cur_speak = caps_cfg.get("speak", "")
        cur_vcn = cur_speak.split(":", 1)[1] if cur_speak.startswith("xfyun-tts:") else (raw_sec.get("default_vcn") or "x6_lingxiaoxuan_pro")
        return {
            "id": "xfyun-tts", "name": "讯飞超拟人", "logo": "xfyun", "kind": "xfyun-tts", "builtin": True,
            "caps": ["说"], "used_in": used_in,
            "current_voice": cur_vcn,
            "speed": int(raw_sec.get("speed") or 58),
            "speeds": [{"value": v, "label": lb} for v, lb in builtin.XFYUN_SPEEDS],
            "voices": [{"id": vcn, "label": label, "note": desc} for vcn, label, desc in builtin.XFYUN_VOICES],
            "hosts": [builtin.XFYUN_HOST],
            "secrets": sec,
            "dir": "内置接入（server/caps/builtin.py）",
        }

    ad = adapters.get_adapter(sid)
    if ad:
        cap_names = [{"chat": "大脑", "hear": "听", "speak": "说", "see": "看", "draw": "画", "film": "拍"}.get(c, c) for c in ad["caps"]]
        return {**ad, "kind": "adapter", "cap_labels": cap_names, "used_in": used_in}

    p = providers.BY_ID.get(sid)
    if p:
        saved = (data.get("providers") or {}).get(sid) or {}
        return {
            "id": p.id, "name": p.name, "logo": p.id, "kind": "provider", "builtin": True,
            "base_url": settings._norm_base(saved.get("base_url")) or p.base_url,
            "has_key": bool(saved.get("api_key")),
            "needs_key": p.needs_key,
            "managed": p.managed,
            "key_url": p.key_url,
            "note": p.note,
            "model": saved.get("model") or p.model,
            "fast_model": p.fast_model,
            "used_in": used_in,
        }
    raise CapError(f"找不到服务：{sid}")


def status() -> dict:
    """设置 · 模型页的总状态：七行分工 + 服务卡片 + 发现的本机现成技能。"""
    data = settings.load()
    caps_cfg = _caps_cfg(data)
    rows = [_slot_row(s, data, caps_cfg) for s in SLOTS]
    svc = services(data)
    return {
        "rows": rows,
        "services": svc,
        "connected_count": sum(1 for c in svc if c["connected"]),
        "discovered": builtin.discover_local_skills(),
        "candidates": {s: candidates(s, data) for s in SLOTS},
        "has_brain": bool(caps_cfg["daily"]),
    }


def _remember_vision(daily_ref: str, ok: bool) -> None:
    data = settings.load()
    vp = dict(data.get("vision_probe") or {})
    vp[daily_ref] = bool(ok)
    data["vision_probe"] = vp
    settings._write(data)


async def run(cap: str, **kwargs) -> dict:
    """统一能力执行入口（hear / speak / see / draw / film）。"""
    data = settings.load()
    caps_cfg = _caps_cfg(data)
    ref = caps_cfg.get(cap, "")
    if ref == "off":
        raise CapError(f"「{SLOT_META[cap]['title']}」已关闭")

    if cap == "hear":
        audio = Path(kwargs["audio"])
        lang = str(kwargs.get("lang") or "auto")
        if ref == "local:sensevoice":
            return await builtin.hear_sensevoice(audio, lang=lang)
        pid, _, model = ref.partition(":")
        if adapters.get_adapter(pid):
            return await adapters.run_adapter(pid, "hear", {"audio": str(audio), "lang": lang})
        base, key = settings._creds(pid, (data.get("providers") or {}).get(pid, {}))
        return await builtin.hear_openai(base, key, model, audio)

    if cap == "speak":
        text = str(kwargs["text"])
        out_path = Path(kwargs["out"])
        if not ref:
            raise CapError("还没接语音合成服务，去设置 · 模型 · 分工里选一个")
        pid, _, opt = ref.partition(":")
        if pid == "xfyun-tts":
            return await builtin.speak_xfyun(text, out_path, voice=str(kwargs.get("voice") or opt),
                                             speed=int(kwargs.get("speed") or 58))
        if adapters.get_adapter(pid):
            return await adapters.run_adapter(pid, "speak", {"text": text, "out": str(out_path), "voice": opt})
        base, key = settings._creds(pid, (data.get("providers") or {}).get(pid, {}))
        return await builtin.speak_openai(base, key, opt, text, out_path)

    if cap == "see":
        image_path = kwargs.get("image")
        image_b64 = kwargs.get("image_b64") or ""
        mime = str(kwargs.get("mime") or "image/png")
        question = str(kwargs.get("question") or "描述这张图的内容")
        if image_path and not image_b64:
            p = Path(image_path)
            image_b64 = base64.b64encode(p.read_bytes()).decode("ascii")
            if p.suffix.lower() in (".jpg", ".jpeg"):
                mime = "image/jpeg"
            elif p.suffix.lower() == ".webp":
                mime = "image/webp"
        pid, _, _ = ref.partition(":")
        if pid and adapters.get_adapter(pid):
            return await adapters.run_adapter(pid, "see", {"image": str(image_path or ""), "question": question})
        msgs = [{"role": "user", "content": [
            {"type": "text", "text": question},
            {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{image_b64}"}},
        ]}]
        ans = await uploads.look(msgs, daily_first=True, timeout=60)
        if not ans:
            raise CapError("当前模型看不了图，去设置 · 模型 · 看里换一个支持视觉的模型")
        return {"text": ans}

    if cap == "draw":
        prompt = str(kwargs["prompt"])
        out_dir = Path(kwargs["out_dir"])
        pid, _, opt = ref.partition(":")
        if adapters.get_adapter(pid):
            return await adapters.run_adapter(pid, "draw", {
                "prompt": prompt, "out_dir": str(out_dir),
                "size": str(kwargs.get("size") or ""), "refs": list(kwargs.get("refs") or []),
            })
        got, how = await media.image(prompt, out_dir, size=str(kwargs.get("size") or ""), refs=kwargs.get("refs"))
        return {"paths": [str(p) for p in got], "path": str(got[0]), "how": how}

    if cap == "film":
        prompt = str(kwargs["prompt"])
        out_dir = Path(kwargs["out_dir"])
        pid, _, opt = ref.partition(":")
        if adapters.get_adapter(pid):
            return await adapters.run_adapter(pid, "film", {
                "prompt": prompt, "out_dir": str(out_dir),
                "seconds": int(kwargs.get("seconds") or 5), "first_frame": str(kwargs.get("first_frame") or ""),
            }, timeout=600)
        got, how = await media.video(prompt, out_dir, seconds=int(kwargs.get("seconds") or 5),
                                     first_frame=str(kwargs.get("first_frame") or ""), on_wait=kwargs.get("on_wait"))
        return {"paths": [str(p) for p in got], "path": str(got[0]), "how": how}

    raise CapError(f"不支持的能力：{cap}")


def _try_speak_sample() -> str:
    """按当前角色名字、称呼与性格生成一句自然的试听台词。"""
    from .. import soul
    c = soul.card()
    nm = soul.name()
    call = (c.get("call_me") or "").strip()
    hi = f"{call}，" if call else ""
    tone = c.get("tone") or "steady"
    if tone == "warm":
        return f"{hi}你好呀，我是{nm}，有事随时叫我"
    if tone == "cheeky":
        return f"{hi}嗨，我是{nm}，有什么活尽管扔过来吧"
    return f"{hi}你好，我是{nm}，随时待命"


async def try_once(target: str) -> dict:
    """试一下某一项分工（daily/hard/hear/speak/see/draw/film）或某个服务（service:<id>）。"""
    data = settings.load()
    caps_cfg = _caps_cfg(data)

    if target == "service:xfyun-tts" or (target == "speak" and caps_cfg["speak"].startswith("xfyun-tts:")):
        out_dir = db.DATA_DIR / "chat_media"
        out_file = out_dir / f"try-speak-{int(time.time())}.mp3"
        sample = _try_speak_sample()
        try:
            voice = caps_cfg["speak"].split(":", 1)[1] if caps_cfg["speak"].startswith("xfyun-tts:") else ""
            r = await builtin.speak_xfyun(sample, out_file, voice=voice)
            return {
                "ok": True,
                "text": f"通了 · 念了一句（{r['voice']}）· {r['cost']}",
                "cost": r["cost"],
                "preview": {"type": "audio", "url": f"/api/chat-media/{out_file.name}", "duration": r["duration"], "text": sample},
            }
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    if target in ("daily", "hard"):
        ref = caps_cfg[target] or caps_cfg["daily"]
        if not ref:
            return {"ok": False, "error": "还没接服务"}
        pid, model = settings.split_ref(ref, data)
        base, key = settings._creds(pid, (data.get("providers") or {}).get(pid, {}))
        try:
            await llm.chat([{"role": "user", "content": "回复 ok"}], json_mode=False, timeout=15,
                           override={"provider": pid, "base_url": base, "api_key": key, "model": model})
            return {"ok": True, "text": "已连上"}
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": f"连不上：{llm.human_reason(str(e))}"}

    if target == "hear":
        if caps_cfg["hear"] == "local:sensevoice":
            ok, why = builtin.sensevoice_ready()
            return {"ok": ok, "text": "本机 SenseVoice 就绪，离线免费" if ok else why, "error": "" if ok else why}
        return {"ok": bool(caps_cfg["hear"]), "text": "已配置" if caps_cfg["hear"] else "还没接服务"}

    if target == "speak":
        out_dir = db.DATA_DIR / "chat_media"
        out_file = out_dir / f"try-speak-{int(time.time())}.mp3"
        sample = _try_speak_sample()
        try:
            r = await run("speak", text=sample, out=out_file)
            return {
                "ok": True,
                "text": f"通了 · {r.get('cost') or '已试听'}",
                "preview": {"type": "audio", "url": f"/api/chat-media/{out_file.name}", "duration": r.get("duration", 2.0), "text": sample},
            }
        except Exception as e:  # noqa: BLE001
            return {"ok": False, "error": str(e)}

    if target == "see":
        try:
            r = await run("see", image_b64=_TINY_PNG_B64, mime="image/png", question="只回复两个字：看到")
            if not caps_cfg["see"] and caps_cfg["daily"]:
                _remember_vision(caps_cfg["daily"], True)
            return {"ok": True, "text": f"能看图（{r['text'][:20]}）"}
        except Exception as e:  # noqa: BLE001
            if not caps_cfg["see"] and caps_cfg["daily"]:
                _remember_vision(caps_cfg["daily"], False)
            return {"ok": False, "error": str(e)}

    if target == "draw":
        if caps_cfg["draw"].startswith("switchboard"):
            return {"ok": media.sb_available(), "text": "Switchboard 生图就绪" if media.sb_available() else "本机没装 Switchboard"}
        return {"ok": bool(caps_cfg["draw"] and caps_cfg["draw"] != "off"), "text": "已配置" if caps_cfg["draw"] else "还没接服务"}

    if target == "film":
        if caps_cfg["film"].startswith("switchboard"):
            return {"ok": media.sb_available(), "text": "Switchboard 生视频就绪" if media.sb_available() else "本机没装 Switchboard"}
        return {"ok": bool(caps_cfg["film"] and caps_cfg["film"] != "off"), "text": "已配置" if caps_cfg["film"] else "还没接服务"}

    if target.startswith("service:"):
        sid = target.split(":", 1)[1]
        ad = adapters.get_adapter(sid)
        if ad and ad["caps"]:
            try:
                r = await adapters.run_adapter(sid, ad["caps"][0], {"text": _try_speak_sample()})
                return {"ok": True, "text": "试跑通过", "preview": r}
            except Exception as e:  # noqa: BLE001
                return {"ok": False, "error": str(e)}
    return {"ok": False, "error": f"不支持测试：{target}"}
