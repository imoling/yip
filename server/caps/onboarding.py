# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""「丢给 Yip，它自己接」对话式服务接入引擎。

独立小会话（存在 data/adapters/_sessions/<sid>.json），不污染主对话流；
结束后在对应服务的详情里留一份接入记录。
支持：
1. 没大脑时自动退回简版：识别 OpenAI 兼容地址+密钥，或一键接本机 Switchboard / Ollama。
2. 已有大脑时：识别内置服务（如讯飞超拟人、DeepSeek、通义千问等）或任意新服务（写 data/adapters/<id>/）。
3. 短密钥/长密钥一律先打码成【密钥 …】，绝不明文进模型、进日志、进代码。
4. 高价接口（生视频或预估 > ¥0.5）试跑前先询问确认，避免自动重试烧钱；其余最多自修复试 3 轮。
"""
from __future__ import annotations

import json
import re
import time
import uuid
from pathlib import Path

from .. import db, llm, providers, settings, uploads
from . import adapters, builtin, secrets

ALLOWED_LIBS = "标准库、httpx、websockets、PIL"
URL_RE = re.compile(r"https?://[^\s<>\"'，。；）)]+")

CONNECT_PROMPT = """你是 Yip 的服务接入工程师。用户想接一个新的 AI / 多模态服务，可能丢给你：密钥（已打码成【密钥 …】）、控制台截图文字、文档链接、curl 示例或本机技能目录。

请分析当前所有信息，严格输出 JSON（不要 markdown 代码块，不要多余解释）：
- 如果还缺少必要信息（例如认不出是哪家，或缺某一项密钥），一次只问一样：
  {{"action": "ask", "service_name": "已认出的服务名或空串", "known": ["已收到的项"], "missing_slot": "缺少的字段名如 APISecret", "reply": "一句自然人话，指出缺哪一项、在控制台哪找"}}
- 如果这是内置支持的「讯飞超拟人」(APPID + APIKey + APISecret 三项都齐了)：
  {{"action": "builtin_xfyun", "secrets": {{"APPID": "【密钥 …】", "APIKey": "【密钥 …】", "APISecret": "【密钥 …】"}}, "reply": "简短说明"}}
- 如果这是 OpenAI 兼容的云端对话/看图/出图服务（地址 + 密钥都齐了）：
  {{"action": "builtin_openai", "provider_id": "deepseek/qwen/openai/kimi/zhipu/doubao/minimax/openrouter/custom", "base_url": "https://.../v1", "api_key": "【密钥 …】", "model": "推荐模型名或空串", "reply": "简短说明"}}
- 如果需要写一个新的自定义接入（非 OpenAI 兼容，例如可灵视频、自定义 TTS/生图接口，且所需密钥和接口文档已齐）：
  {{
    "action": "write_adapter",
    "id": "小写英文加短横线如 kling-video",
    "name": "中文显示名如 可灵 · 视频",
    "caps": ["hear/speak/see/draw/film 中的一项或多项"],
    "params": {{"option": ["选项1", "选项2"]}},
    "hosts": ["只允许连接的域名列表，不含 https://"],
    "secrets": {{"ENV_KEY_NAME": "【密钥 …】"}},
    "expensive": true/false,
    "cost_hint": "例如 约 ¥1.4 / 5秒",
    "run_py": "完整可运行的 Python 3 脚本源码（只许 import {libs}，通过 argparse 读取 cap 和 --json-args，从 os.environ 读取密钥，严禁硬编码密钥，最后 print(json.dumps({{'ok': True, ...}}, ensure_ascii=False))）",
    "notes": "接口要点",
    "reply": "一句话说明读了文档怎么接的"
  }}
"""


def _sessions_dir() -> Path:
    d = adapters.adapters_dir() / "_sessions"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _load_session(sid: str) -> dict:
    p = _sessions_dir() / f"{sid}.json"
    if p.is_file():
        try:
            return json.loads(p.read_text("utf-8"))
        except Exception:  # noqa: BLE001
            pass
    return {
        "id": sid,
        "hint_provider": "",
        "waiting_slot": "",
        "pending_expensive": None,
        "messages": [],
        "created_at": time.strftime("%m-%d %H:%M"),
    }


def _save_session(sess: dict) -> None:
    (_sessions_dir() / f"{sess['id']}.json").write_text(
        json.dumps(sess, ensure_ascii=False, indent=2), "utf-8"
    )


def start_session(hint_provider: str = "") -> dict:
    sid = uuid.uuid4().hex[:10]
    sess = _load_session(sid)
    sess["hint_provider"] = hint_provider
    _save_session(sess)
    return sess


def _try_simple_openai(text: str, hint_provider: str, placeholders: list[str]) -> dict | None:
    """没大脑时的简版接入：识别地址 + 密钥，或预设服务 + 密钥。"""
    urls = URL_RE.findall(text)
    base_url = urls[0].rstrip("/") if urls else ""
    pid = hint_provider if hint_provider in providers.BY_ID else (providers.guess(base_url) if base_url else "")
    if not pid and any(k in text.lower() for k in ("deepseek", "通义", "qwen", "openai", "kimi", "智谱", "glm", "豆包", "minimax")):
        for p in providers.PRESETS:
            if p.id in text.lower() or p.name.lower() in text.lower():
                pid = p.id
                break
    if not pid:
        return None
    preset = providers.BY_ID.get(pid)
    if not preset:
        return None
    if preset.managed or not preset.needs_key:
        settings.save({"providers": {pid: {}}, "model": f"{pid}:{preset.model}" if preset.model else settings.load().get("model", "")})
        return {
            "reply": f"{preset.name} 已接上",
            "steps": [{"state": "done", "text": f"已接上 {preset.name}"}],
            "connected": {"service_id": pid, "name": preset.name, "suggested_slots": ["daily"]},
        }
    key = secrets.unmask(placeholders[0]) if placeholders else ""
    if not key:
        return {
            "reply": f"已认出是 {preset.name}，把 API Key 贴进来就行",
            "waiting_slot": "APIKey",
            "steps": [{"state": "need", "text": f"还差 {preset.name} 的密钥"}],
        }
    use_base = base_url or preset.base_url
    patch: dict = {"providers": {pid: {"base_url": use_base, "api_key": key}}}
    if not settings.configured() and preset.model:
        patch["model"] = f"{pid}:{preset.model}"
    settings.save(patch)
    return {
        "reply": f"{preset.name} 已接上，随时可以用在日常或难活",
        "steps": [
            {"state": "done", "text": f"收到 {preset.name} 的密钥"},
            {"state": "done", "text": f"地址已保存：{use_base}"},
        ],
        "connected": {"service_id": pid, "name": preset.name, "suggested_slots": ["daily"]},
    }


async def _handle_xfyun(sess: dict, sec_map: dict[str, str], reply_prefix: str) -> dict:
    from . import try_once
    real = {k: secrets.unmask(v) for k, v in sec_map.items() if secrets.unmask(v)}
    missing = [k for k in ("APPID", "APIKey", "APISecret") if not real.get(k)]
    if missing:
        sess["waiting_slot"] = missing[0]
        return {
            "reply": f"这是讯飞超拟人合成，还差 {missing[0]}，在控制台同一页能看到",
            "steps": [
                *[{"state": "done", "text": f"{k} 收到了"} for k in ("APPID", "APIKey", "APISecret") if k in real],
                {"state": "need", "text": f"还差 {missing[0]}"},
            ],
        }
    secrets.set_service("xfyun-tts", real)
    steps = [{"state": "done", "text": f"照文档写好接入，连 {builtin.XFYUN_HOST}"}]
    test_res = await try_once("service:xfyun-tts")
    if not test_res.get("ok"):
        steps.append({"state": "need", "text": f"试念失败：{test_res.get('error', '请检查密钥')}"})
        return {"reply": f"密钥存好了，但试念没通：{test_res.get('error')}", "steps": steps}
    cost = test_res.get("cost") or "¥0.01"
    steps.append({"state": "done", "text": f"念了一句试试 · 花了 {cost}"})
    sess["waiting_slot"] = ""
    return {
        "reply": reply_prefix or f"有 {len(builtin.XFYUN_VOICES)} 个常用音色，默认挑了聆小璇，用在「说」吗",
        "steps": steps,
        "preview": test_res.get("preview"),
        "connected": {
            "service_id": "xfyun-tts",
            "name": "讯飞超拟人",
            "suggested_slots": ["speak"],
            "default_ref": "xfyun-tts:x6_lingxiaoxuan_pro",
        },
    }


async def send(sid: str, text: str = "", *, image_b64: str = "", image_mime: str = "image/png",
               confirm_expensive: bool = False) -> dict:
    """在「接一个新的」小会话里发一轮消息。"""
    sess = _load_session(sid)

    # 1. 确认高价接口试跑（如生视频 > ¥0.5）
    if confirm_expensive and sess.get("pending_expensive"):
        pe = sess["pending_expensive"]
        sess["pending_expensive"] = None
        _save_session(sess)
        res = await _test_adapter_with_retries(pe["id"], pe["cap"], pe.get("name") or pe["id"])
        sess["messages"].append({"role": "assistant", "content": res["reply"], "steps": res.get("steps", [])})
        _save_session(sess)
        return {"session_id": sid, **res}

    # 2. 先打码密钥（绝不让明文进会话存储或发给大模型）
    masked_text, placeholders = secrets.mask_connect_input(text, waiting_slot=sess.get("waiting_slot") or "")
    extra_notes: list[str] = []

    # 3. 如有截图，先读图（只抽服务名/地址/APPID，非密钥部分可见）
    if image_b64:
        try:
            desc = await uploads.look([{
                "role": "user",
                "content": [
                    {"type": "text", "text": "读取这张云服务控制台截图里的服务名称、接口地址、APPID、模型或音色名。只列客观字段，不要编造。"},
                    {"type": "image_url", "image_url": {"url": f"data:{image_mime};base64,{image_b64}"}},
                ],
            }], daily_first=True, timeout=40)
            if desc:
                desc_masked, ph2 = secrets.mask_connect_input(desc)
                placeholders += ph2
                extra_notes.append(f"【从截图读到】{desc_masked}")
        except Exception:  # noqa: BLE001
            extra_notes.append("【截图未读出文字，请直接文字补充】")

    # 4. 如有文档链接，抓一下正文（非单测真实网络或可读链接）
    for u in URL_RE.findall(masked_text)[:1]:
        if any(k in u.lower() for k in ("doc", "api", "wiki", "qingque", "github", "xfyun", "aliyun", "volc")):
            try:
                from ..tools import web
                doc_text = await web.fetch_simple(u)
                if doc_text:
                    extra_notes.append(f"【文档摘要 {u}】\n{doc_text[:2500]}")
            except Exception:  # noqa: BLE001
                pass

    user_content = "\n".join(p for p in [masked_text, *extra_notes] if p).strip()
    sess["messages"].append({"role": "user", "content": user_content, "has_image": bool(image_b64)})

    # 5. 没大脑时走简版接入
    if not llm.configured():
        simple = _try_simple_openai(text, sess.get("hint_provider") or "", placeholders)
        if simple:
            sess["waiting_slot"] = simple.get("waiting_slot", "")
            sess["messages"].append({"role": "assistant", "content": simple["reply"], "steps": simple.get("steps", [])})
            _save_session(sess)
            return {"session_id": sid, "masked_user": masked_text, **simple}
        reply = "还没配大脑，现在只能接 OpenAI 兼容服务（贴地址和密钥，或者点下方一键用 Switchboard / Ollama）"
        sess["messages"].append({"role": "assistant", "content": reply})
        _save_session(sess)
        return {"session_id": sid, "masked_user": masked_text, "reply": reply, "simple_mode": True}

    # 6. 有大脑时走 Yip 智能分析与自主写接入
    hint = f"\n用户点的是服务卡片：{sess['hint_provider']}" if sess.get("hint_provider") else ""
    prompt_msgs = [
        {"role": "system", "content": CONNECT_PROMPT.format(libs=ALLOWED_LIBS) + hint},
        *[{"role": m["role"], "content": m["content"]} for m in sess["messages"][-8:]],
    ]
    try:
        plan = await llm.chat_json(prompt_msgs, fast=False, timeout=60)
    except Exception as e:  # noqa: BLE001
        # 兜底尝试简版 OpenAI 识别
        simple = _try_simple_openai(text, sess.get("hint_provider") or "", placeholders)
        if simple:
            sess["messages"].append({"role": "assistant", "content": simple["reply"], "steps": simple.get("steps", [])})
            _save_session(sess)
            return {"session_id": sid, "masked_user": masked_text, **simple}
        reply = f"分析这次输入时出错了：{llm.human_reason(str(e))}"
        sess["messages"].append({"role": "assistant", "content": reply})
        _save_session(sess)
        return {"session_id": sid, "masked_user": masked_text, "reply": reply}

    action = str(plan.get("action") or "ask")
    if action == "ask":
        sess["waiting_slot"] = str(plan.get("missing_slot") or "")
        steps = [{"state": "done", "text": str(x)} for x in (plan.get("known") or [])]
        if plan.get("missing_slot"):
            steps.append({"state": "need", "text": f"还差 {plan['missing_slot']}"})
        reply = str(plan.get("reply") or "只凭这些还认不出是哪家，给我一个文档链接或控制台截图就行")
        sess["messages"].append({"role": "assistant", "content": reply, "steps": steps})
        _save_session(sess)
        return {"session_id": sid, "masked_user": masked_text, "reply": reply, "steps": steps}

    if action == "builtin_xfyun":
        res = await _handle_xfyun(sess, plan.get("secrets") or {}, str(plan.get("reply") or ""))
        sess["messages"].append({"role": "assistant", "content": res["reply"], "steps": res.get("steps", [])})
        _save_session(sess)
        return {"session_id": sid, "masked_user": masked_text, **res}

    if action == "builtin_openai":
        pid = str(plan.get("provider_id") or "custom")
        if pid not in providers.BY_ID:
            pid = "custom"
        preset = providers.BY_ID[pid]
        base = str(plan.get("base_url") or preset.base_url).strip()
        key = secrets.unmask(str(plan.get("api_key") or ""))
        if not key and placeholders:
            key = secrets.unmask(placeholders[0])
        model = str(plan.get("model") or preset.model).strip()
        patch: dict = {"providers": {pid: {"base_url": base, "api_key": key}}}
        if not settings.configured() and model:
            patch["model"] = f"{pid}:{model}"
        settings.save(patch)
        steps = [{"state": "done", "text": f"已接上 {preset.name}（{base}）"}]
        reply = str(plan.get("reply") or f"{preset.name} 已接上，要用在日常对话吗")
        sess["waiting_slot"] = ""
        sess["messages"].append({"role": "assistant", "content": reply, "steps": steps})
        _save_session(sess)
        return {
            "session_id": sid,
            "masked_user": masked_text,
            "reply": reply,
            "steps": steps,
            "connected": {
                "service_id": pid,
                "name": preset.name,
                "suggested_slots": ["daily"],
                "default_ref": f"{pid}:{model}" if model else "",
            },
        }

    if action == "write_adapter":
        aid = str(plan.get("id") or "custom-service")
        name = str(plan.get("name") or aid)
        caps_list = [c for c in (plan.get("caps") or []) if c in adapters.VALID_CAPS] or ["speak"]
        sec_in = plan.get("secrets") if isinstance(plan.get("secrets"), dict) else {}
        sec_keys = list(sec_in.keys())
        secrets.set_service(aid, {k: secrets.unmask(str(v)) for k, v in sec_in.items()})
        adapters.save_adapter(
            aid,
            {
                "name": name,
                "caps": caps_list,
                "params": plan.get("params") or {},
                "hosts": plan.get("hosts") or [],
                "secrets": sec_keys,
                "made_by": "yip",
                "cost_hint": str(plan.get("cost_hint") or ""),
                "connect_log": f"{time.strftime('%m-%d %H:%M')} 由 Yip 自主写接入",
            },
            str(plan.get("run_py") or ""),
            str(plan.get("notes") or ""),
        )
        first_cap = caps_list[0]
        # 高价接口（生视频或标记 expensive）先询问用户再真试跑
        if first_cap == "film" or bool(plan.get("expensive")):
            cost_hint = str(plan.get("cost_hint") or "约 ¥1.4")
            sess["pending_expensive"] = {"id": aid, "cap": first_cap, "name": name}
            reply = f"接入已写好（只连 {', '.join(plan.get('hosts') or [])}）。真试一次大概花 {cost_hint}，要现在试吗"
            steps = [{"state": "done", "text": "写好接入"}, {"state": "need", "text": f"等确认试跑（{cost_hint}）"}]
            sess["messages"].append({"role": "assistant", "content": reply, "steps": steps})
            _save_session(sess)
            return {
                "session_id": sid,
                "masked_user": masked_text,
                "reply": reply,
                "steps": steps,
                "need_confirm_expensive": {"service_id": aid, "name": name, "cost_hint": cost_hint},
            }

        res = await _test_adapter_with_retries(aid, first_cap, name)
        sess["waiting_slot"] = ""
        sess["messages"].append({"role": "assistant", "content": res["reply"], "steps": res.get("steps", [])})
        _save_session(sess)
        return {"session_id": sid, "masked_user": masked_text, **res}

    reply = str(plan.get("reply") or "没看明白要接哪家，把控制台截图或文档链接丢给我看看")
    sess["messages"].append({"role": "assistant", "content": reply})
    _save_session(sess)
    return {"session_id": sid, "masked_user": masked_text, "reply": reply}


async def _test_adapter_with_retries(aid: str, cap: str, name: str) -> dict:
    """真试一次，不通时把报错喂给 Yip 自动改 run.py，最多三轮。"""
    steps = [{"state": "done", "text": "写好接入"}]
    sample_payload = {
        "speak": {"text": "你好，我是茉莉", "out": str(db.DATA_DIR / "chat_media" / f"try-{aid}.mp3")},
        "draw": {"prompt": "一朵白色茉莉花简笔画，浅米色背景", "out_dir": str(db.DATA_DIR / "chat_media")},
        "film": {"prompt": "白色茉莉花微微晃动", "seconds": 5, "out_dir": str(db.DATA_DIR / "chat_media")},
        "hear": {"audio": ""},
        "see": {"question": "这是什么"},
    }.get(cap, {})

    last_err = ""
    for attempt in range(1, 4):
        try:
            res = await adapters.run_adapter(aid, cap, sample_payload, timeout=180)
            cost = f" · 花了 {res['cost']}" if res.get("cost") else ""
            steps.append({"state": "done", "text": f"第 {attempt} 次试通了{cost}"})
            adapters.update_meta(aid, {"connect_log": f"{time.strftime('%m-%d %H:%M')} 试了 {attempt} 次接通"})
            slot_label = {"hear": "听", "speak": "说", "see": "看", "draw": "画", "film": "拍"}.get(cap, cap)
            return {
                "reply": f"{name} 接通了，用在「{slot_label}」吗",
                "steps": steps,
                "preview": res,
                "connected": {"service_id": aid, "name": name, "suggested_slots": [cap], "default_ref": f"{aid}:"},
            }
        except Exception as e:  # noqa: BLE001
            last_err = str(e)
            steps.append({"state": "need", "text": f"第 {attempt} 次试失败：{last_err[:80]}"})
            if attempt >= 3 or not llm.configured():
                break
            # 让 Yip 根据报错改写 run.py
            code = adapters.read_code(aid)
            try:
                fix = await llm.chat_json([
                    {"role": "system", "content": f"修复下面的接入脚本 run.py（只许用 {ALLOWED_LIBS}，严禁硬编码密钥）。只返回 JSON：{{\"run_py\": \"完整新代码\", \"hosts\": [\"域名\"], \"note\": \"改了什么\"}}"},
                    {"role": "user", "content": f"adapter.json:\n{code['adapter_json']}\n\nrun.py:\n{code['run_py']}\n\n报错：\n{last_err}"},
                ], fast=False, timeout=45)
                if fix.get("run_py"):
                    meta = adapters.get_adapter(aid) or {}
                    if fix.get("hosts"):
                        meta["hosts"] = fix["hosts"]
                    adapters.save_adapter(aid, meta, str(fix["run_py"]), code.get("notes_md") or "")
                    steps.append({"state": "done", "text": f"改了接入（{str(fix.get('note') or '调整参数')[:40]}），再试一次"})
            except Exception:  # noqa: BLE001
                break

    return {
        "reply": f"试了三轮还没通，卡在：{last_err[:120]}。要换个文档链接或换一家服务吗",
        "steps": steps,
    }
