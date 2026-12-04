# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""微信远程对话（腾讯官方 iLink Bot 扫码长轮询协议，免公网 IP）。

能力闭环：
1. 扫码即连：调 ilink/bot/get_bot_qrcode 拿二维码链接，手机微信扫一扫确认即得 bot_token + account_id + owner_id；
2. 双向对话与派活：后台协程长轮询 ilink/bot/getupdates 收主人微信发来的文字、语音、图片与文件，走 Yip 统一入口 /api/say；
3. 快捷审批放行：有待确认项时直接回「允许」「本次都允许」「不行」「继续」「先交」即可远程拍板；
4. 交付与自拍回推：Yip 的闲聊回复、自拍图、自拍小视频、开工通知、任务完成产物文件（AES-128-ECB 加密走微信官方 CDN）自动推回手机微信。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import mimetypes
import secrets
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Coroutine
from urllib.parse import quote, urlparse

import certifi
import httpx

from . import artifacts, caps, db, events, remote_approval, settings, uploads
from .caps import secrets as cap_secrets
from .workers import registry

try:
    from cryptography.hazmat.backends import default_backend
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    HAS_CRYPTO = True
except Exception:  # noqa: BLE001
    Cipher = algorithms = modes = default_backend = None  # type: ignore[assignment]
    HAS_CRYPTO = False

ILINK_BASE_URL = "https://ilinkai.weixin.qq.com"
WEIXIN_CDN_BASE_URL = "https://novac2c.cdn.weixin.qq.com/c2c"
ILINK_APP_ID = "bot"
CHANNEL_VERSION = "2.2.0"
ILINK_APP_CLIENT_VERSION = (2 << 16) | (2 << 8) | 0

EP_GET_UPDATES = "ilink/bot/getupdates"
EP_SEND_MESSAGE = "ilink/bot/sendmessage"
EP_SEND_TYPING = "ilink/bot/sendtyping"
EP_GET_CONFIG = "ilink/bot/getconfig"
EP_GET_UPLOAD_URL = "ilink/bot/getuploadurl"
EP_GET_BOT_QR = "ilink/bot/get_bot_qrcode"
EP_GET_QR_STATUS = "ilink/bot/get_qrcode_status"

MEDIA_IMAGE, MEDIA_VIDEO, MEDIA_FILE, MEDIA_VOICE = 1, 2, 3, 4
ITEM_TEXT, ITEM_IMAGE, ITEM_VOICE, ITEM_FILE, ITEM_VIDEO = 1, 2, 3, 4, 5
MSG_TYPE_BOT, MSG_STATE_FINISH = 2, 2
TYPING_START, TYPING_STOP = 1, 2
SESSION_EXPIRED_ERRCODE, RATE_LIMIT_ERRCODE = -14, -2

_CDN_ALLOWLIST = frozenset({
    "novac2c.cdn.weixin.qq.com", "ilinkai.weixin.qq.com",
    "wx.qlogo.cn", "thirdwx.qlogo.cn", "res.wx.qq.com", "mmbiz.qpic.cn", "mmbiz.qlogo.cn",
})
MAX_PUSH_FILE_BYTES = 25 * 1024 * 1024


def config() -> dict:
    raw = settings.load().get("wechat") or {}
    sec = cap_secrets.get_service("wechat")
    return {
        "enabled": bool(raw.get("enabled", bool(sec.get("bot_token")))),
        "account_id": str(raw.get("account_id") or sec.get("account_id") or "").strip(),
        "owner_id": str(raw.get("owner_id") or sec.get("owner_id") or "").strip(),
        "allow_users": str(raw.get("allow_users") or "").strip(),
        "base_url": str(raw.get("base_url") or sec.get("base_url") or ILINK_BASE_URL).strip().rstrip("/"),
        "bot_token": str(sec.get("bot_token") or "").strip(),
        "push_deliveries": raw.get("push_deliveries", True) is not False,
        "push_approvals": raw.get("push_approvals", True) is not False,
    }


def _headers(token: str | None, body: str = "") -> dict[str, str]:
    uin = base64.b64encode(str(int.from_bytes(secrets.token_bytes(4), "big")).encode("utf-8")).decode("ascii")
    h = {
        "iLink-App-Id": ILINK_APP_ID,
        "iLink-App-ClientVersion": str(ILINK_APP_CLIENT_VERSION),
    }
    if body:
        h.update({
            "Content-Type": "application/json",
            "AuthorizationType": "ilink_bot_token",
            "Content-Length": str(len(body.encode("utf-8"))),
            "X-WECHAT-UIN": uin,
        })
    if token:
        h["Authorization"] = f"Bearer {token}"
    return h


def _pkcs7_pad(data: bytes, block_size: int = 16) -> bytes:
    pad_len = block_size - (len(data) % block_size)
    return data + bytes([pad_len] * pad_len)


def _aes128_ecb_encrypt(plaintext: bytes, key: bytes) -> bytes:
    enc = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend()).encryptor()
    return enc.update(_pkcs7_pad(plaintext)) + enc.finalize()


def _aes128_ecb_decrypt(ciphertext: bytes, key: bytes) -> bytes:
    dec = Cipher(algorithms.AES(key), modes.ECB(), backend=default_backend()).decryptor()
    padded = dec.update(ciphertext) + dec.finalize()
    pad_len = padded[-1] if padded else 0
    if 1 <= pad_len <= 16 and padded.endswith(bytes([pad_len]) * pad_len):
        return padded[:-pad_len]
    return padded


def _parse_aes_key(aes_key_b64: str) -> bytes:
    decoded = base64.b64decode(aes_key_b64)
    if len(decoded) == 16:
        return decoded
    txt = decoded.decode("ascii", errors="ignore") if len(decoded) == 32 else ""
    if txt and all(c in "0123456789abcdefABCDEF" for c in txt):
        return bytes.fromhex(txt)
    raise ValueError(f"invalid aes_key ({len(decoded)} bytes)")


def _sync_path() -> Path:
    return db.DATA_DIR / "wechat_state.json"


def _load_state() -> dict:
    p = _sync_path()
    if not p.is_file():
        return {"sync_buf": "", "ctx_tokens": {}}
    try:
        d = json.loads(p.read_text("utf-8"))
        return d if isinstance(d, dict) else {"sync_buf": "", "ctx_tokens": {}}
    except Exception:  # noqa: BLE001
        return {"sync_buf": "", "ctx_tokens": {}}


def _save_state(st: dict) -> None:
    try:
        _sync_path().write_text(json.dumps(st, ensure_ascii=False), "utf-8")
    except Exception:  # noqa: BLE001
        pass


def _extract_text(item_list: list[dict]) -> str:
    for item in item_list:
        if item.get("type") == ITEM_TEXT:
            text = str((item.get("text_item") or {}).get("text") or "")
            ref = item.get("ref_msg") or {}
            ref_item = ref.get("message_item") or {}
            if ref_item:
                ref_title = str(ref.get("title") or _extract_text([ref_item]) or "").strip()
                if ref_title:
                    return f"[引用：{ref_title[:80]}]\n{text}".strip()
            return text
    return ""


def _is_session_expired(resp: dict, ret: Any, errcode: Any) -> bool:
    msg = str(resp.get("errmsg") or resp.get("msg") or "").lower()
    if SESSION_EXPIRED_ERRCODE in (ret, errcode):
        return True
    return (ret == RATE_LIMIT_ERRCODE or errcode == RATE_LIMIT_ERRCODE) and msg in ("unknown error", "prepare failed")


def render_qr_data_url(content: str) -> str:
    """用 macOS CoreImage 原生生成高清二维码 data URI（零外部依赖，离线可用）。"""
    raw = (content or "").encode("utf-8")
    if not raw:
        return ""
    try:
        import Foundation
        import Quartz
        flt = Quartz.CIFilter.filterWithName_("CIQRCodeGenerator")
        flt.setValue_forKey_(Foundation.NSData.dataWithBytes_length_(raw, len(raw)), "inputMessage")
        flt.setValue_forKey_("M", "inputCorrectionLevel")
        img = flt.outputImage().imageByApplyingTransform_(Quartz.CGAffineTransformMakeScale(8, 8))
        ctx = Quartz.CIContext.context()
        png = ctx.PNGRepresentationOfImage_format_colorSpace_options_(
            img, Quartz.kCIFormatRGBA8, Quartz.CGColorSpaceCreateDeviceRGB(), {}
        )
        return "data:image/png;base64," + base64.b64encode(bytes(png)).decode("ascii")
    except Exception:  # noqa: BLE001
        return ""


class WeChatBridge:
    """腾讯 iLink 微信扫码登录 + 长轮询收发 + Yip 事件双向桥。"""

    def __init__(self) -> None:
        self._poll_task: asyncio.Task | None = None
        self._ev_task: asyncio.Task | None = None
        self._qr_task: asyncio.Task | None = None
        self._client: httpx.AsyncClient | None = None
        self._connected = False
        self._error = ""
        self._qr: dict[str, Any] = {"status": "idle", "qr_url": "", "qrcode": "", "error": ""}
        self._dedup: dict[str, float] = {}
        self._typing_tickets: dict[str, tuple[str, float]] = {}
        self._active_wx_ts: float = 0.0  # 最近一次从微信发来消息的时间戳
        self._last_peer: str = ""
        self._on_say: Callable[[dict], Coroutine[Any, Any, Any]] | None = None
        self._on_approval: Callable[[int, str, Any], Coroutine[Any, Any, dict]] | None = None
        self._on_decision: Callable[[int, str], Coroutine[Any, Any, dict]] | None = None

    def configure_handlers(self, *, on_say, on_approval, on_decision) -> None:
        self._on_say = on_say
        self._on_approval = on_approval
        self._on_decision = on_decision

    def status(self) -> dict:
        cfg = config()
        paired = bool(cfg["account_id"] and cfg["bot_token"])
        return {
            "enabled": cfg["enabled"],
            "paired": paired,
            "connected": bool(self._connected and paired and cfg["enabled"]),
            "account_id": cfg["account_id"],
            "owner_id": cfg["owner_id"],
            "allow_users": cfg["allow_users"],
            "push_deliveries": cfg["push_deliveries"],
            "push_approvals": cfg["push_approvals"],
            "has_crypto": HAS_CRYPTO,
            "error": self._error,
            "qr": dict(self._qr),
        }

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(verify=certifi.where(), timeout=45.0, trust_env=False)
        return self._client

    async def _post(self, base_url: str, endpoint: str, payload: dict, token: str | None, timeout: float = 20.0) -> dict:
        body = json.dumps({**payload, "base_info": {"channel_version": CHANNEL_VERSION}}, ensure_ascii=False, separators=(",", ":"))
        r = await self._http().post(f"{base_url.rstrip('/')}/{endpoint}", content=body.encode("utf-8"),
                                    headers=_headers(token, body), timeout=timeout)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:160]}")
        return r.json() or {}

    async def _get(self, base_url: str, endpoint: str, timeout: float = 35.0) -> dict:
        r = await self._http().get(f"{base_url.rstrip('/')}/{endpoint}", headers=_headers(None), timeout=timeout)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:160]}")
        return r.json() or {}

    async def start(self) -> None:
        if self._ev_task is None or self._ev_task.done():
            self._ev_task = asyncio.create_task(self._watch_events())
        self.restart_client()

    async def stop(self) -> None:
        for t in (self._poll_task, self._qr_task, self._ev_task):
            if t and not t.done():
                t.cancel()
                try:
                    await t
                except asyncio.CancelledError:
                    pass
        self._poll_task = self._qr_task = self._ev_task = None
        self._connected = False
        if self._client and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    def restart_client(self) -> None:
        if self._poll_task and not self._poll_task.done():
            self._poll_task.cancel()
        self._poll_task = None
        self._connected = False
        self._error = ""
        cfg = config()
        if not cfg["enabled"] or not (cfg["account_id"] and cfg["bot_token"]):
            return
        if not HAS_CRYPTO:
            self._error = "缺少 cryptography 库"
            return
        try:
            loop = asyncio.get_running_loop()
            self._poll_task = loop.create_task(self._poll_loop())
        except RuntimeError:
            pass

    async def disconnect_account(self) -> dict:
        """解除绑定：停掉收发，删掉令牌和同步游标，设置里只留推送偏好。"""
        for t in (self._poll_task, self._qr_task):
            if t and not t.done():
                t.cancel()
                try:
                    await t
                except (asyncio.CancelledError, Exception):  # noqa: BLE001
                    pass
        self._poll_task = self._qr_task = None
        self._connected = False
        self._error = ""
        self._qr = {"status": "idle", "qr_url": "", "qrcode": "", "error": ""}
        self._last_peer = ""
        self._typing_tickets.clear()
        cap_secrets.remove_service("wechat")
        settings.save({"wechat": {"enabled": False, "account_id": "", "owner_id": "", "base_url": ""}})
        _sync_path().unlink(missing_ok=True)
        st = self.status()
        events.publish("settings", {"wechat": st})
        return st

    # ---------- 扫码绑定 ----------
    async def start_qr_login(self) -> dict:
        if self._qr_task and not self._qr_task.done():
            self._qr_task.cancel()
        self._qr = {"status": "loading", "qr_url": "", "qrcode": "", "error": ""}
        try:
            resp = await self._get(ILINK_BASE_URL, f"{EP_GET_BOT_QR}?bot_type=3", timeout=15.0)
            qrcode = str(resp.get("qrcode") or "")
            qr_url = str(resp.get("qrcode_img_content") or "")
            if not (qrcode and qr_url):
                raise RuntimeError("微信没有返回二维码，请稍后再试")
            self._qr = {"status": "wait", "qr_url": qr_url, "qr_image": render_qr_data_url(qr_url), "qrcode": qrcode, "error": ""}
            self._qr_task = asyncio.create_task(self._poll_qr_loop(qrcode))
        except Exception as e:  # noqa: BLE001
            self._qr = {"status": "error", "qr_url": "", "qrcode": "", "error": str(e)[:160]}
        return self.status()

    async def _poll_qr_loop(self, initial_qr: str) -> None:
        qrcode = initial_qr
        cur_base = ILINK_BASE_URL
        refreshes = 0
        deadline = time.monotonic() + 300.0
        while time.monotonic() < deadline:
            try:
                resp = await self._get(cur_base, f"{EP_GET_QR_STATUS}?qrcode={qrcode}", timeout=36.0)
            except asyncio.CancelledError:
                return
            except Exception:  # noqa: BLE001 — 长轮询正常超时继续
                await asyncio.sleep(1.0)
                continue

            st = str(resp.get("status") or "wait")
            if st == "scaned":
                self._qr["status"] = "scanned"
            elif st == "scaned_but_redirect" and resp.get("redirect_host"):
                cur_base = f"https://{resp['redirect_host']}"
            elif st == "expired":
                refreshes += 1
                if refreshes > 3:
                    self._qr = {"status": "expired", "qr_url": "", "qrcode": "", "error": "二维码已过期，点一下重新获取"}
                    return
                try:
                    nr = await self._get(ILINK_BASE_URL, f"{EP_GET_BOT_QR}?bot_type=3", timeout=15.0)
                    qrcode = str(nr.get("qrcode") or "")
                    nurl = str(nr.get("qrcode_img_content") or "")
                    self._qr = {"status": "wait", "qr_url": nurl, "qr_image": render_qr_data_url(nurl), "qrcode": qrcode, "error": ""}
                    cur_base = ILINK_BASE_URL
                except Exception as e:  # noqa: BLE001
                    self._qr = {"status": "error", "qr_url": "", "qrcode": "", "error": str(e)[:120]}
                    return
            elif st == "confirmed":
                account_id = str(resp.get("ilink_bot_id") or "").strip()
                bot_token = str(resp.get("bot_token") or "").strip()
                base_url = str(resp.get("baseurl") or cur_base or ILINK_BASE_URL).strip().rstrip("/")
                owner_id = str(resp.get("ilink_user_id") or "").strip()
                if not (account_id and bot_token):
                    self._qr = {"status": "error", "qr_url": "", "qrcode": "", "error": "扫码确认未返回有效凭证"}
                    return
                cap_secrets.set_service("wechat", {
                    "bot_token": bot_token,
                    "account_id": account_id,
                    "base_url": base_url,
                    "owner_id": owner_id,
                })
                settings.save({
                    "wechat": {
                        "enabled": True,
                        "account_id": account_id,
                        "owner_id": owner_id,
                        "base_url": base_url,
                        "push_deliveries": True,
                        "push_approvals": True,
                    }
                })
                if owner_id:
                    self._last_peer = owner_id
                self._qr = {"status": "confirmed", "qr_url": "", "qrcode": "", "error": ""}
                self.restart_client()
                events.publish("settings", {"wechat": self.status()})
                return
            await asyncio.sleep(1.0)
        self._qr = {"status": "expired", "qr_url": "", "qrcode": "", "error": "二维码已超时，点一下刷新"}

    # ---------- 长轮询收消息 ----------
    def _seen_before(self, key: str, ttl: float = 180.0) -> bool:
        now = time.monotonic()
        for k in [k for k, ts in self._dedup.items() if now - ts > ttl]:
            self._dedup.pop(k, None)
        if key in self._dedup:
            return True
        self._dedup[key] = now
        return False

    def _allowed_sender(self, sender_id: str, cfg: dict) -> bool:
        if not sender_id or sender_id == cfg["account_id"]:
            return False
        allowed = {x.strip() for x in (cfg["allow_users"] or "").split(",") if x.strip()}
        if cfg["owner_id"]:
            allowed.add(cfg["owner_id"])
        if not allowed:
            # 首次扫码未带 user_id 时自动绑定第一位私聊主人
            settings.save({"wechat": {"owner_id": sender_id}})
            cap_secrets.set_service("wechat", {"owner_id": sender_id})
            return True
        return sender_id in allowed

    async def _poll_loop(self) -> None:
        cfg = config()
        st_disk = _load_state()
        sync_buf = str(st_disk.get("sync_buf") or "")
        timeout_s = 36.0
        failures = 0
        self._connected = True
        self._error = ""

        while True:
            cfg = config()
            if not cfg["enabled"] or not cfg["bot_token"]:
                self._connected = False
                return
            try:
                resp = await self._post(
                    cfg["base_url"], EP_GET_UPDATES,
                    {"get_updates_buf": sync_buf},
                    cfg["bot_token"],
                    timeout=timeout_s + 8.0,
                )
                sug = resp.get("longpolling_timeout_ms")
                if isinstance(sug, int) and 5000 <= sug <= 60000:
                    timeout_s = sug / 1000.0
                ret, errcode = resp.get("ret", 0), resp.get("errcode", 0)
                if ret not in (0, None) or errcode not in (0, None):
                    if _is_session_expired(resp, ret, errcode):
                        self._connected = False
                        self._error = "微信登录态已过期，请重新扫码连接"
                        return
                    failures += 1
                    await asyncio.sleep(15.0 if failures >= 3 else 2.0)
                    continue
                self._connected = True
                self._error = ""
                failures = 0
                for msg in resp.get("msgs") or []:
                    asyncio.create_task(self._handle_inbound(msg))
                new_buf = str(resp.get("get_updates_buf") or "")
                if new_buf and new_buf != sync_buf:
                    sync_buf = new_buf
                    cur = _load_state()
                    cur["sync_buf"] = sync_buf
                    _save_state(cur)
            except asyncio.CancelledError:
                self._connected = False
                return
            except (httpx.TimeoutException, asyncio.TimeoutError):
                self._connected = True
                continue
            except Exception as e:  # noqa: BLE001
                failures += 1
                if failures >= 3:
                    self._error = f"连接波动：{str(e)[:100]}"
                    if self._client and not self._client.is_closed:
                        await self._client.aclose()
                    self._client = None
                    await asyncio.sleep(10.0)
                else:
                    await asyncio.sleep(2.0)

    async def _download_inbound_media(self, item: dict) -> tuple[bytes | None, str, str]:
        """下载并解密入站媒体，返回（原始字节、文件名、mime）。"""
        t = item.get("type")
        key_map = {
            ITEM_IMAGE: ("image_item", "微信图片.jpg", "image/jpeg"),
            ITEM_VIDEO: ("video_item", "微信视频.mp4", "video/mp4"),
            ITEM_FILE: ("file_item", "微信文件.bin", ""),
            ITEM_VOICE: ("voice_item", "微信语音.silk", "audio/silk"),
        }
        if t not in key_map or not HAS_CRYPTO:
            return None, "", ""
        ikey, def_name, def_mime = key_map[t]
        payload = item.get(ikey) or {}
        media = payload.get("media") or {}
        fname = str(payload.get("file_name") or def_name)
        mime = def_mime or mimetypes.guess_type(fname)[0] or "application/octet-stream"
        aes_b64 = media.get("aes_key")
        if ikey == "image_item" and payload.get("aeskey"):
            try:
                aes_b64 = base64.b64encode(bytes.fromhex(str(payload["aeskey"]))).decode("ascii")
            except Exception:  # noqa: BLE001
                pass
        enc_q = media.get("encrypt_query_param")
        full_u = media.get("full_url")
        if enc_q:
            url = f"{WEIXIN_CDN_BASE_URL}/download?encrypted_query_param={quote(str(enc_q), safe='')}"
        elif full_u and (urlparse(str(full_u)).hostname or "") in _CDN_ALLOWLIST:
            url = str(full_u)
        else:
            return None, fname, mime
        r = await self._http().get(url, timeout=60.0)
        r.raise_for_status()
        data = _aes128_ecb_decrypt(r.content, _parse_aes_key(str(aes_b64))) if aes_b64 else r.content
        return data, fname, mime

    async def _handle_inbound(self, message: dict) -> None:
        try:
            cfg = config()
            sender_id = str(message.get("from_user_id") or "").strip()
            msg_id = str(message.get("message_id") or "").strip()
            if not self._allowed_sender(sender_id, cfg):
                return
            if msg_id and self._seen_before(f"id:{msg_id}"):
                return

            item_list = message.get("item_list") or []
            text = _extract_text(item_list).strip()
            if text and self._seen_before(f"txt:{sender_id}:{hashlib.md5(text.encode()).hexdigest()}", ttl=8.0):
                return

            ctx_tok = str(message.get("context_token") or "").strip()
            if ctx_tok:
                st = _load_state()
                ct = dict(st.get("ctx_tokens") or {})
                ct[sender_id] = ctx_tok
                st["ctx_tokens"] = ct
                _save_state(st)

            self._last_peer = sender_id
            self._active_wx_ts = time.time()

            # 解析语音、图片、文档附件
            att_ids: list[int] = []
            for item in item_list:
                itype = item.get("type")
                if itype == ITEM_VOICE:
                    voice_txt = str(((item.get("voice_item") or {}).get("text")) or "").strip()
                    if not text and voice_txt:
                        text = voice_txt
                    elif not text:
                        raw, _, _ = await self._download_inbound_media(item)
                        if raw:
                            try:
                                import tempfile
                                with tempfile.NamedTemporaryFile(suffix=".silk", delete=False) as tf:
                                    tf.write(raw)
                                    tp = Path(tf.name)
                                try:
                                    hr = await caps.run("hear", audio=tp)
                                    text = str(hr.get("text") or "").strip()
                                finally:
                                    tp.unlink(missing_ok=True)
                            except Exception:  # noqa: BLE001
                                pass
                elif itype in (ITEM_IMAGE, ITEM_FILE, ITEM_VIDEO):
                    try:
                        raw, fname, mime = await self._download_inbound_media(item)
                        if raw:
                            saved = uploads.save(fname, raw, mime)
                            att_ids.append(int(saved["id"]))
                    except Exception as e:  # noqa: BLE001
                        print(f"[wechat] 附件下载失败：{e}", flush=True)

            if not text and not att_ids:
                return

            # 1. 先看是不是对当前挂起审批 / 推翻确认的快捷回复
            cmd = remote_approval.parse_quick_reply(text) if not att_ids else None
            if cmd:
                if self._on_approval:
                    ap = db.q1("SELECT id FROM approvals WHERE status='pending' ORDER BY id DESC LIMIT 1")
                    if ap:
                        await self._on_approval(int(ap["id"]), cmd["decision"], cmd.get("answer"))
                        await self.send_text(f"已处理：{text}", to_user=sender_id)
                        return
                if self._on_decision:
                    dec = db.q1("SELECT id FROM decisions WHERE status='pending_confirm' ORDER BY id DESC LIMIT 1")
                    if dec:
                        act = "confirm" if cmd["decision"] in ("allow", "allow_task") else "append"
                        await self._on_decision(int(dec["id"]), act)
                        await self.send_text("已确认推翻重来" if act == "confirm" else "已排在后面做", to_user=sender_id)
                        return

            # 2. 走 Yip 统一对话/派活入口（打上 source=wechat 上下文，让落库与异步回复自动归入「Yip 手机消息」）
            await self._set_typing(sender_id, TYPING_START)
            src_tok = events.set_message_source("wechat")
            try:
                if self._on_say:
                    await self._on_say({"text": text, "attachments": att_ids, "_source": "wechat"})
            finally:
                events.reset_message_source(src_tok)
                await self._set_typing(sender_id, TYPING_STOP)
        except Exception as e:  # noqa: BLE001
            print(f"[wechat] 处理入站消息失败：{e}", flush=True)

    # ---------- 发消息 / 发图片 / 发文件 ----------
    def _target_peer(self, to_user: str = "") -> tuple[str, str]:
        cfg = config()
        peer = to_user or self._last_peer or cfg["owner_id"]
        ctx = (_load_state().get("ctx_tokens") or {}).get(peer, "")
        return peer, str(ctx or "")

    async def _set_typing(self, user_id: str, status: int) -> None:
        cfg = config()
        if not (cfg["bot_token"] and user_id):
            return
        cached = self._typing_tickets.get(user_id)
        ticket = cached[0] if cached and time.time() - cached[1] < 500 else ""
        if not ticket:
            try:
                _, ctx = self._target_peer(user_id)
                pl: dict[str, Any] = {"ilink_user_id": user_id}
                if ctx:
                    pl["context_token"] = ctx
                r = await self._post(cfg["base_url"], EP_GET_CONFIG, pl, cfg["bot_token"], timeout=8.0)
                ticket = str(r.get("typing_ticket") or "")
                if ticket:
                    self._typing_tickets[user_id] = (ticket, time.time())
            except Exception:  # noqa: BLE001
                return
        if ticket:
            try:
                await self._post(cfg["base_url"], EP_SEND_TYPING,
                                 {"ilink_user_id": user_id, "typing_ticket": ticket, "status": status},
                                 cfg["bot_token"], timeout=8.0)
            except Exception:  # noqa: BLE001
                pass

    async def send_text(self, text: str, *, to_user: str = "") -> tuple[bool, str]:
        cfg = config()
        peer, ctx = self._target_peer(to_user)
        clean = (text or "").strip()
        if not clean:
            return True, ""
        if not (cfg["bot_token"] and peer):
            return False, "还没绑定微信接收人，请先用手机微信扫码连接（并在微信里给它发一句话激活会话）"
        # 微信单条上限约 2000 字，分段发送
        chunks = [clean[i:i + 1800] for i in range(0, len(clean), 1800)]
        for ch in chunks:
            msg: dict[str, Any] = {
                "from_user_id": "",
                "to_user_id": peer,
                "client_id": f"yip-wx-{uuid.uuid4().hex}",
                "message_type": MSG_TYPE_BOT,
                "message_state": MSG_STATE_FINISH,
                "item_list": [{"type": ITEM_TEXT, "text_item": {"text": ch}}],
            }
            if ctx:
                msg["context_token"] = ctx
            resp = await self._post(cfg["base_url"], EP_SEND_MESSAGE, {"msg": msg}, cfg["bot_token"], timeout=18.0)
            ret, errcode = resp.get("ret"), resp.get("errcode")
            if (ret not in (0, None) or errcode not in (0, None)) and _is_session_expired(resp, ret, errcode) and ctx:
                msg.pop("context_token", None)
                resp = await self._post(cfg["base_url"], EP_SEND_MESSAGE, {"msg": msg}, cfg["bot_token"], timeout=18.0)
                ret, errcode = resp.get("ret"), resp.get("errcode")
            if ret not in (0, None) or errcode not in (0, None):
                return False, f"发送失败：{resp.get('errmsg') or resp.get('msg') or errcode or ret}（请先在微信里给机器人发一句话激活会话）"
        return True, "已发送到微信"

    async def send_file(self, path: Path, *, to_user: str = "") -> tuple[bool, str]:
        cfg = config()
        peer, ctx = self._target_peer(to_user)
        if not (cfg["bot_token"] and peer and path.is_file() and HAS_CRYPTO):
            return False, "无法发送文件"
        size = path.stat().st_size
        if size > MAX_PUSH_FILE_BYTES:
            return await self.send_text(f"文件《{path.name}》（{size // (1024 * 1024)} MB）较大，已保存在电脑：{path}", to_user=peer)

        plaintext = path.read_bytes()
        mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        if mime.startswith("image/"):
            media_type, item_type = MEDIA_IMAGE, ITEM_IMAGE
        elif mime.startswith("video/"):
            media_type, item_type = MEDIA_VIDEO, ITEM_VIDEO
        else:
            media_type, item_type = MEDIA_FILE, ITEM_FILE

        filekey = secrets.token_hex(16)
        aes_key = secrets.token_bytes(16)
        rawmd5 = hashlib.md5(plaintext).hexdigest()
        ciphertext = _aes128_ecb_encrypt(plaintext, aes_key)

        up = await self._post(cfg["base_url"], EP_GET_UPLOAD_URL, {
            "filekey": filekey,
            "media_type": media_type,
            "to_user_id": peer,
            "rawsize": len(plaintext),
            "rawfilemd5": rawmd5,
            "filesize": len(ciphertext),
            "no_need_thumb": True,
            "aeskey": aes_key.hex(),
        }, cfg["bot_token"], timeout=20.0)
        upload_url = str(up.get("upload_full_url") or "") or (
            up.get("upload_param") and f"{WEIXIN_CDN_BASE_URL}/upload?encrypted_query_param={quote(str(up['upload_param']), safe='')}&filekey={quote(filekey, safe='')}"
        )
        if not upload_url:
            return False, "未拿到微信 CDN 上传地址"

        r_up = await self._http().post(str(upload_url), content=ciphertext, headers={"Content-Type": "application/octet-stream"}, timeout=90.0)
        enc_param = r_up.headers.get("x-encrypted-param") if r_up.status_code == 200 else None
        if not enc_param:
            return False, f"微信 CDN 上传失败（HTTP {r_up.status_code}）"

        media_block = {
            "encrypt_query_param": enc_param,
            "aes_key": base64.b64encode(aes_key.hex().encode("ascii")).decode("ascii"),
            "encrypt_type": 1,
        }
        if item_type == ITEM_IMAGE:
            item_obj = {"type": ITEM_IMAGE, "image_item": {"media": media_block, "mid_size": len(ciphertext)}}
        elif item_type == ITEM_VIDEO:
            item_obj = {"type": ITEM_VIDEO, "video_item": {"media": media_block, "video_size": len(ciphertext), "play_length": 5, "video_md5": rawmd5}}
        else:
            item_obj = {"type": ITEM_FILE, "file_item": {"media": media_block, "file_name": path.name, "len": str(len(plaintext))}}

        msg: dict[str, Any] = {
            "from_user_id": "",
            "to_user_id": peer,
            "client_id": f"yip-wx-{uuid.uuid4().hex}",
            "message_type": MSG_TYPE_BOT,
            "message_state": MSG_STATE_FINISH,
            "item_list": [item_obj],
        }
        if ctx:
            msg["context_token"] = ctx
        resp = await self._post(cfg["base_url"], EP_SEND_MESSAGE, {"msg": msg}, cfg["bot_token"], timeout=20.0)
        ret, errcode = resp.get("ret"), resp.get("errcode")
        if ret not in (0, None) or errcode not in (0, None):
            return False, f"媒体发送失败：{resp.get('errmsg') or errcode or ret}"
        return True, "已发送文件"

    async def send_test(self) -> dict:
        ok, msg = await self.send_text(f"你好，我是 {settings.load().get('yip', {}).get('soul', {}).get('name') or 'Yip'}，微信远程对话已经连上啦，出门在外直接给我发消息就行")
        return {"ok": ok, "text": msg if ok else "", "error": "" if ok else msg}

    # ---------- 监听 Yip 内部事件推回微信 ----------
    async def _watch_events(self) -> None:
        q = events.subscribe()
        try:
            while True:
                raw = await q.get()
                try:
                    ev_obj = json.loads(raw) if isinstance(raw, str) else raw
                    ev_name = ev_obj.get("type") if isinstance(ev_obj, dict) else ""
                    data = ev_obj.get("data") if isinstance(ev_obj, dict) else None
                except Exception:  # noqa: BLE001
                    continue

                cfg = config()
                if not (cfg["enabled"] and cfg["bot_token"]):
                    continue
                peer, _ = self._target_peer()
                if not peer:
                    continue

                try:
                    if ev_name == "approval" and cfg["push_approvals"] and isinstance(data, dict) and data.get("status") == "pending":
                        w = registry.get(data.get("worker_id") or "")
                        who = w.name if w else "队员"
                        txt = f"⏳ 等你确认 · {who}\n{data.get('summary') or '需要放行'}\n\n直接回「允许」「本次都允许」或「不行」"
                        await self.send_text(txt, to_user=peer)

                    elif ev_name == "decision" and cfg["push_approvals"] and isinstance(data, dict) and data.get("status") == "pending_confirm":
                        pct = round(float(data.get("progress") or 0) * 100)
                        txt = f"⏳ 当前进度已到 {pct}%，推翻会重头再来。\n你的原话：{str(data.get('utterance') or '')[:120]}\n\n回「确认」重来，或回「先排着」排在后面做"
                        await self.send_text(txt, to_user=peer)

                    elif ev_name == "message" and isinstance(data, dict) and data.get("role") == "assistant":
                        meta = data.get("meta") if isinstance(data.get("meta"), dict) else {}
                        if meta.get("kind") == "memory":
                            continue
                        is_wx_msg = meta.get("source") == "wechat"
                        is_final = bool(meta.get("final"))
                        # 手机发起的远程对话必推回手机；电脑本地对话只推最终交付产物，避免与电脑闲聊重合刷屏
                        if not (is_wx_msg or (is_final and cfg["push_deliveries"])):
                            continue

                        body = str(data.get("content") or "").strip()
                        if body:
                            ok, err = await self.send_text(body, to_user=peer)
                            if not ok:
                                print(f"[wechat] 推文字失败：{err}", flush=True)

                        # 自拍图片 / 自拍小视频 / 语音条回推微信
                        selfie_info = meta.get("selfie") or {}
                        if isinstance(selfie_info, dict) and selfie_info.get("url"):
                            sp = db.DATA_DIR / "chat_media" / Path(str(selfie_info["url"])).name
                            if sp.is_file():
                                await self.send_file(sp, to_user=peer)
                        vid_info = meta.get("video") or {}
                        if isinstance(vid_info, dict) and vid_info.get("url"):
                            vp = db.DATA_DIR / "chat_media" / Path(str(vid_info["url"])).name
                            if vp.is_file():
                                await self.send_file(vp, to_user=peer)
                        voice_info = meta.get("voice") or {}
                        if isinstance(voice_info, dict) and voice_info.get("url"):
                            ap = db.DATA_DIR / "chat_media" / Path(str(voice_info["url"])).name
                            if ap.is_file():
                                await self.send_file(ap, to_user=peer)

                        # 最终交付产物文件回推手机微信
                        if is_final and cfg["push_deliveries"]:
                            ids = [i for i in [meta.get("artifact_id"), *(meta.get("files") or [])] if isinstance(i, int)]
                            for aid in dict.fromkeys(ids):
                                row = db.q1("SELECT path, name FROM artifacts WHERE id=?", (aid,))
                                if row and row.get("path") and not artifacts.is_note(row.get("name") or ""):
                                    fp = Path(str(row["path"]))
                                    if fp.is_file():
                                        await self.send_file(fp, to_user=peer)
                except Exception as e:  # noqa: BLE001
                    print(f"[wechat] 推送事件 {ev_name} 失败：{e}", flush=True)
        except asyncio.CancelledError:
            pass
        finally:
            events.unsubscribe(q)


BRIDGE = WeChatBridge()
