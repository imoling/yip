# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""聊天语音收发与分寸控制：
- 语音条、录音存 SA_DATA_DIR/chat_media/，与工作文件夹产物（artifacts）彻底隔离
- 主动/情绪回复发语音的分寸：早安晚安、累了不开心、明确要求发语音；正事/清单/长文不发；
  深夜静音时段（23:30–07:30）不主动发；一天最多 5 条；每条 ≤ 10 秒。
"""
from __future__ import annotations

import datetime as dt
import re
import time
import uuid
from pathlib import Path

from . import caps, db, soul

MAX_DAILY_VOICE = 5
EXPLICIT_VOICE = re.compile(
    r"(?:发|来|给|录).{0,5}语音|用语音(?:说|回|讲)|念给我听|语音回复|"
    r"听(?:一?下|听|见)?你(?:的)?(?:声音|说话|嗓音)|(?:能|会)说话吗|说句话|讲两句|开口说|声音听"
)
EMOTION_GREET = re.compile(r"早安|晚安|早上好|晚上好|睡了|好累|太累|累死|辛苦|不开心|难受|烦死了|崩溃|委屈|抱抱")
FORMAL_OR_LIST = re.compile(r"```|https?://|(?:^|\n)\s*(?:[-*+]|\d+[.)、])\s|[~/][\w.\-/]{4,}")


def chat_media_dir() -> Path:
    d = db.DATA_DIR / "chat_media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def is_late_night(t: dt.datetime | None = None) -> bool:
    """深夜静音时段（23:30–07:30）：怕吵到主人，除非明确点名要语音，否则只回文字。"""
    t = t or dt.datetime.now()
    mins = t.hour * 60 + t.minute
    return mins >= 23 * 60 + 30 or mins < 7 * 60 + 30


def voices_today(t: dt.datetime | None = None) -> int:
    t = t or dt.datetime.now()
    start = int(dt.datetime(t.year, t.month, t.day).timestamp() * 1000)
    rows = db.q(
        "SELECT id FROM messages WHERE role='assistant' AND meta LIKE '%\"voice\":%' AND created_at>=?",
        (start,),
    )
    return len(rows)


def should_reply_voice(user_text: str, reply_text: str, *, now: dt.datetime | None = None) -> bool:
    """判断这句回复该不该附带语音条。"""
    u = (user_text or "").strip()
    r = (reply_text or "").strip()
    if not r or len(r) > 100 or FORMAL_OR_LIST.search(r):
        return False

    explicit = bool(EXPLICIT_VOICE.search(u))
    if explicit:
        return True

    card = soul.card()
    if not card.get("voice_proactive"):
        return False
    if is_late_night(now):
        return False
    if voices_today(now) >= MAX_DAILY_VOICE:
        return False
    return bool(EMOTION_GREET.search(u))


async def synthesize_chat_voice(text: str) -> dict:
    """把一句短话合成成聊天语音条，存 SA_DATA_DIR/chat_media/。"""
    fname = f"voice-{time.strftime('%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}.mp3"
    out = chat_media_dir() / fname
    r = await caps.run("speak", text=text, out=out)
    return {
        "url": f"/api/chat-media/{out.name}",
        "duration": float(r.get("duration") or 2.0),
        "voice": str(r.get("voice") or ""),
        "cost": str(r.get("cost") or ""),
        "text": text,
    }


async def transcribe_user_voice(raw: bytes, ext: str = ".webm", *, lang: str = "auto") -> dict:
    """保存用户发来的语音并用「听」转成文字。"""
    suffix = ext if ext.startswith(".") else f".{ext}"
    if suffix.lower() not in (".webm", ".wav", ".m4a", ".mp3", ".ogg", ".mp4", ".mov"):
        suffix = ".webm"
    fname = f"uvoice-{time.strftime('%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}{suffix}"
    dest = chat_media_dir() / fname
    dest.write_bytes(raw)
    r = await caps.run("hear", audio=dest, lang=lang)
    return {
        "url": f"/api/chat-media/{dest.name}",
        "duration": float(r.get("duration") or 1.5),
        "text": str(r.get("text") or "").strip(),
        "segments": r.get("segments") or [],
    }
