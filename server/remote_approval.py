"""远程异步审批（飞书长连接模式，免公网 IP）。

架构：
- 监听 Yip 内部 EventBus（approval / decision 事件），把待确认项构建成飞书互动卡片推送到指定 open_id / chat_id；
- 通过飞书官方 lark-oapi WebSocket 长连接客户端在后台守护线程接收：
  1. 互动卡片按钮点击回调（card.action.trigger）；
  2. 私聊/群聊快捷文本回复兜底（im.message.receive_v1，如「允许」「不行」「1」「2」）；
- 回调统一桥接回 FastAPI 主事件循环，调用幂等的审批/确认处理函数；
- 桌面端处理完毕后同步更新对应飞书卡片为「已处理」，两端状态一致；
- 未安装 lark-oapi 或未启用配置时完全静默，不影响本地运行与离线测试。
"""
from __future__ import annotations

import asyncio
import json
import re
import threading
from typing import Any, Callable, Coroutine

from . import db, events, settings
from .workers import registry

try:
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import (
        CreateMessageRequest,
        CreateMessageRequestBody,
        PatchMessageRequest,
        PatchMessageRequestBody,
    )
    HAS_LARK = True
except Exception:  # noqa: BLE001
    lark = None
    HAS_LARK = False

TEXT_ALLOW = re.compile(r"^(?:1|允许|可以|同意|通过|放行|行|好|ok|yes|y|加额|继续|推翻|确认)$", re.I)
TEXT_ALLOW_TASK = re.compile(r"^(?:本次都允许|都允许|同类都允许|全部允许)$", re.I)
TEXT_DENY = re.compile(r"^(?:2|3|不行|拒绝|否|取消|别|no|n|先排着|不改了)$", re.I)
TEXT_FINISH = re.compile(r"^(?:先交|先交现有成果|收口|结束|finish)$", re.I)


def config() -> dict:
    raw = settings.load().get("feishu") or {}
    return {
        "enabled": bool(raw.get("enabled")),
        "app_id": str(raw.get("app_id") or "").strip(),
        "app_secret": str(raw.get("app_secret") or "").strip(),
        "receive_id_type": raw.get("receive_id_type") if raw.get("receive_id_type") in ("open_id", "chat_id") else "open_id",
        "receive_id": str(raw.get("receive_id") or "").strip(),
    }


def _card_shell(title: str, template: str, body: str, buttons: list[dict] | None = None, footer: str = "") -> dict:
    elements: list[dict] = [{"tag": "markdown", "content": body}]
    if buttons:
        actions = []
        for b in buttons:
            actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": b["label"]},
                "type": b.get("style", "default"),
                "value": b["value"],
            })
        elements.append({"tag": "action", "actions": actions})
    if footer:
        elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": footer}]})
    return {
        "config": {"wide_screen_mode": True},
        "header": {"title": {"tag": "plain_text", "content": title}, "template": template},
        "elements": elements,
    }


def build_approval_card(row: dict) -> dict:
    """为审批记录构造飞书互动卡片 JSON。"""
    aid = int(row["id"])
    w = registry.get(row.get("worker_id") or "")
    who = w.name if w else "队员"
    summary = str(row.get("summary") or "需要你确认")
    tool = str(row.get("tool") or "")
    args = row.get("args") or {}

    if tool == "guard_pause":
        title = f"Yip 安全阀 · {who}暂停等你拍板"
        body = f"**原因**：{summary}\n\n点下面按钮决定下一步，或直接回复「继续」「先交」"
        kind = args.get("kind")
        buttons = [
            {"label": "加额继续" if kind == "budget" else "换思路再试", "style": "primary",
             "value": {"kind": "approval", "id": aid, "decision": "allow"}},
            {"label": "先交现有成果", "style": "default",
             "value": {"kind": "approval", "id": aid, "decision": "allow", "answer": "finish"}},
        ]
        return _card_shell(title, "orange", body, buttons, footer=f"请求 #{aid}")

    title = f"Yip 等你确认 · {who}"
    body = f"**操作**：{summary}\n\n点一下按钮即可放行或拒绝（也可以直接回复「允许」/「不行」）。"
    if tool == "mail_send":
        buttons = [
            {"label": "发", "style": "primary", "value": {"kind": "approval", "id": aid, "decision": "allow"}},
            {"label": "先别发", "style": "danger", "value": {"kind": "approval", "id": aid, "decision": "deny"}},
        ]
    else:
        buttons = [
            {"label": "允许", "style": "primary", "value": {"kind": "approval", "id": aid, "decision": "allow"}},
            {"label": "本次都允许", "style": "default", "value": {"kind": "approval", "id": aid, "decision": "allow_task"}},
            {"label": "不行", "style": "danger", "value": {"kind": "approval", "id": aid, "decision": "deny"}},
        ]
    return _card_shell(title, "blue", body, buttons, footer=f"请求 #{aid}")


def build_decision_card(dec: dict) -> dict:
    """为超过进度门槛的推翻确认构造飞书互动卡片 JSON。"""
    did = int(dec["id"])
    pct = f"{round(float(dec.get('progress') or 0) * 100)}%"
    detail = str(dec.get("detail") or dec.get("utterance") or "")
    body = f"当前进度已到 **{pct}**，推翻会丢掉现有进度。\n\n**你的原话**：{detail[:200]}"
    buttons = [
        {"label": "确认推翻重来", "style": "danger", "value": {"kind": "decision", "id": did, "action": "confirm"}},
        {"label": "先排在后面做", "style": "primary", "value": {"kind": "decision", "id": did, "action": "append"}},
    ]
    return _card_shell("Yip 等你确认 · 是否推翻重来", "orange", body, buttons, footer=f"判断 #{did}")


def build_resolved_card(title: str, status_text: str) -> dict:
    return _card_shell(title, "green", f"已处理：**{status_text}**", buttons=None, footer="Yip 已同步")


def parse_quick_reply(text: str) -> dict | None:
    """解析快捷文本回复兜底，返回统一指令 dict 或 None。"""
    s = (text or "").strip()
    if not s:
        return None
    if TEXT_FINISH.match(s):
        return {"decision": "allow", "answer": "finish"}
    if TEXT_ALLOW_TASK.match(s):
        return {"decision": "allow_task"}
    if TEXT_ALLOW.match(s):
        return {"decision": "allow"}
    if TEXT_DENY.match(s):
        return {"decision": "deny"}
    return None


class FeishuBridge:
    """管理事件监听、飞书卡片推送、长连接回调与双端状态同步。"""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._ev_task: asyncio.Task | None = None
        self._ws_thread: threading.Thread | None = None
        self._ws_client: Any = None
        self._api_client: Any = None
        self._stop = threading.Event()
        self._msg_ids: dict[str, str] = {}   # "approval:12" / "decision:5" -> feishu message_id
        self._connected = False
        self._error = ""
        self._on_approval: Callable[[int, str, Any], Coroutine[Any, Any, dict]] | None = None
        self._on_decision: Callable[[int, str], Coroutine[Any, Any, dict]] | None = None

    def status(self) -> dict:
        cfg = config()
        return {
            "enabled": cfg["enabled"],
            "has_sdk": HAS_LARK,
            "connected": self._connected,
            "error": self._error,
        }

    def configure_handlers(self, *, on_approval, on_decision) -> None:
        self._on_approval = on_approval
        self._on_decision = on_decision

    async def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        if self._ev_task is None or self._ev_task.done():
            self._ev_task = asyncio.create_task(self._watch_events())
        self.restart_client()

    async def stop(self) -> None:
        self._stop_ws()
        if self._ev_task and not self._ev_task.done():
            self._ev_task.cancel()
            try:
                await self._ev_task
            except asyncio.CancelledError:
                pass
        self._ev_task = None

    def _stop_ws(self) -> None:
        self._stop.set()
        self._connected = False
        self._ws_client = None
        self._api_client = None

    def restart_client(self) -> None:
        """按当前 settings 重新初始化飞书 API 客户端与长连接线程。"""
        self._stop_ws()
        self._error = ""
        cfg = config()
        if not cfg["enabled"]:
            return
        if not (cfg["app_id"] and cfg["app_secret"] and cfg["receive_id"]):
            self._error = "请填全 App ID、App Secret 和接收人 ID"
            return
        if not HAS_LARK:
            self._error = "未安装 lark-oapi（运行 pip install lark-oapi）"
            return
        self._api_client = lark.Client.builder().app_id(cfg["app_id"]).app_secret(cfg["app_secret"]).build()
        self._stop.clear()
        self._ws_thread = threading.Thread(target=self._run_ws, args=(cfg["app_id"], cfg["app_secret"]), daemon=True)
        self._ws_thread.start()

    def _run_ws(self, app_id: str, app_secret: str) -> None:
        try:
            handler = (
                lark.EventDispatcherHandler.builder("", "")
                .register_p2_card_action_trigger(self._handle_card_event)
                .register_p2_im_message_receive_v1(self._handle_text_event)
                .build()
            )
            cli = lark.ws.Client(app_id, app_secret, event_handler=handler, log_level=lark.LogLevel.WARNING)
            self._ws_client = cli
            self._connected = True
            self._error = ""
            cli.start()
        except Exception as e:  # noqa: BLE001
            self._connected = False
            self._error = f"长连接断开：{type(e).__name__}: {str(e)[:120]}"

    def _send_card(self, card: dict, *, receive_id: str | None = None, receive_id_type: str | None = None) -> tuple[bool, str]:
        cfg = config()
        rid = receive_id or cfg["receive_id"]
        rtype = receive_id_type or cfg["receive_id_type"]
        if not (HAS_LARK and rid and (self._api_client or (cfg["app_id"] and cfg["app_secret"]))):
            return False, self._error or "飞书未配置或未安装 lark-oapi"
        cli = self._api_client or lark.Client.builder().app_id(cfg["app_id"]).app_secret(cfg["app_secret"]).build()
        req = (
            CreateMessageRequest.builder()
            .receive_id_type(rtype)
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(rid)
                .msg_type("interactive")
                .content(json.dumps(card, ensure_ascii=False))
                .build()
            )
            .build()
        )
        resp = cli.im.v1.message.create(req)
        if not resp.success():
            err = f"发送失败（{resp.code}）：{resp.msg}"
            self._error = err
            return False, err
        mid = getattr(getattr(resp, "data", None), "message_id", "") or ""
        return True, mid

    def _patch_card(self, message_id: str, card: dict) -> None:
        if not (HAS_LARK and self._api_client and message_id):
            return
        try:
            req = (
                PatchMessageRequest.builder()
                .message_id(message_id)
                .request_body(PatchMessageRequestBody.builder().content(json.dumps(card, ensure_ascii=False)).build())
                .build()
            )
            self._api_client.im.v1.message.patch(req)
        except Exception:  # noqa: BLE001
            pass

    async def send_test(self, override: dict | None = None) -> dict:
        cfg = {**config(), **{k: v for k, v in (override or {}).items() if v is not None and v != settings.MASK}}
        if not HAS_LARK:
            return {"ok": False, "error": "本机未安装 lark-oapi，请先安装后再试"}
        if not (cfg["app_id"] and cfg["app_secret"] and cfg["receive_id"]):
            return {"ok": False, "error": "请填全 App ID、App Secret 和接收人 ID"}
        cli = lark.Client.builder().app_id(cfg["app_id"]).app_secret(cfg["app_secret"]).build()
        card = _card_shell("Yip 飞书审批连通测试", "green", "收到这条卡片说明 Yip 已经能推送审批消息到飞书。", footer="测试消息")
        req = (
            CreateMessageRequest.builder()
            .receive_id_type(cfg["receive_id_type"])
            .request_body(
                CreateMessageRequestBody.builder()
                .receive_id(cfg["receive_id"])
                .msg_type("interactive")
                .content(json.dumps(card, ensure_ascii=False))
                .build()
            )
            .build()
        )
        resp = await asyncio.to_thread(cli.im.v1.message.create, req)
        if not resp.success():
            return {"ok": False, "error": f"飞书返回错误（{resp.code}）：{resp.msg}"}
        return {"ok": True}

    async def _watch_events(self) -> None:
        qu = events.subscribe()
        try:
            while True:
                raw = await qu.get()
                if not config()["enabled"]:
                    continue
                try:
                    ev = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                et, data = ev.get("type"), ev.get("data") or {}
                if et == "approval":
                    await self._on_approval_event(data)
                elif et == "decision":
                    await self._on_decision_event(data)
        except asyncio.CancelledError:
            raise
        finally:
            events.unsubscribe(qu)

    async def _on_approval_event(self, data: dict) -> None:
        aid = data.get("id")
        if not aid:
            return
        key = f"approval:{aid}"
        st = data.get("status")
        if st == "pending":
            ok, mid = await asyncio.to_thread(self._send_card, build_approval_card(data))
            if ok and mid:
                self._msg_ids[key] = mid
        elif key in self._msg_ids and st in ("allow", "allow_task", "deny", "allowed", "denied", "cancelled"):
            mid = self._msg_ids.pop(key)
            label = {"allow": "已允许", "allowed": "已允许", "allow_task": "本次都允许",
                     "deny": "已拒绝", "denied": "已拒绝", "cancelled": "已取消"}.get(str(st), "已处理")
            await asyncio.to_thread(self._patch_card, mid, build_resolved_card("Yip 等你确认", f"{label}（桌面端同步）"))

    async def _on_decision_event(self, data: dict) -> None:
        did = data.get("id")
        if not did:
            return
        key = f"decision:{did}"
        st = data.get("status")
        if st == "pending_confirm":
            ok, mid = await asyncio.to_thread(self._send_card, build_decision_card(data))
            if ok and mid:
                self._msg_ids[key] = mid
        elif key in self._msg_ids and st in ("done", "failed"):
            mid = self._msg_ids.pop(key)
            await asyncio.to_thread(self._patch_card, mid, build_resolved_card("Yip 推翻确认", "已在桌面端处理"))

    async def dispatch_action(self, val: dict) -> tuple[bool, str]:
        """统一执行卡片按钮或快捷回复对应的审批动作（供测试和回调共用）。"""
        kind = val.get("kind")
        if kind == "approval" and self._on_approval:
            aid = int(val["id"])
            dec = str(val.get("decision") or "allow")
            ans = val.get("answer")
            try:
                await self._on_approval(aid, dec, ans)
                self._msg_ids.pop(f"approval:{aid}", None)
                label = "先交现有成果" if ans == "finish" else {"allow": "已允许", "allow_task": "本次都允许", "deny": "已拒绝"}.get(dec, "已处理")
                return True, label
            except Exception as e:  # noqa: BLE001
                return False, str(e)
        if kind == "decision" and self._on_decision:
            did = int(val["id"])
            act = str(val.get("action") or "confirm")
            try:
                await self._on_decision(did, act)
                self._msg_ids.pop(f"decision:{did}", None)
                return True, "已确认推翻" if act == "confirm" else "已改成排在后面"
            except Exception as e:  # noqa: BLE001
                return False, str(e)
        return False, "无效操作"

    async def dispatch_text(self, text: str) -> tuple[bool, str]:
        """快捷文本回复兜底：自动匹配最新一条待处理的 approval 或 pending_confirm decision。"""
        parsed = parse_quick_reply(text)
        if not parsed:
            return False, ""
        row = db.q1("SELECT id FROM approvals WHERE status='pending' ORDER BY id DESC LIMIT 1")
        if row:
            return await self.dispatch_action({"kind": "approval", "id": row["id"], **parsed})
        dec = db.q1("SELECT id FROM decisions WHERE status='pending_confirm' ORDER BY id DESC LIMIT 1")
        if dec:
            act = "confirm" if parsed["decision"] in ("allow", "allow_task") else "append"
            return await self.dispatch_action({"kind": "decision", "id": dec["id"], "action": act})
        return False, "当前没有待确认的请求"

    def _handle_card_event(self, event: Any) -> Any:
        val = {}
        try:
            val = dict(event.event.action.value or {})
        except Exception:  # noqa: BLE001
            val = {}
        if not self._loop or not val:
            return None
        fut = asyncio.run_coroutine_threadsafe(self.dispatch_action(val), self._loop)
        ok, msg = fut.result(timeout=15)
        if HAS_LARK:
            from lark_oapi.event.callback.model.p2_card_action_trigger import (
                CallBackCard,
                CallBackToast,
                P2CardActionTriggerResponse,
            )
            resp = P2CardActionTriggerResponse()
            resp.toast = CallBackToast()
            resp.toast.type = "success" if ok else "info"
            resp.toast.content = msg[:60]
            if ok:
                resp.card = CallBackCard()
                resp.card.type = "raw"
                resp.card.data = build_resolved_card("Yip 等你确认", f"{msg}（飞书已拍板）")
            return resp
        return {"ok": ok, "message": msg}

    def _handle_text_event(self, event: Any) -> None:
        try:
            raw_content = event.event.message.content
            text = json.loads(raw_content).get("text", "")
        except Exception:  # noqa: BLE001
            return
        if not self._loop or not text:
            return
        asyncio.run_coroutine_threadsafe(self.dispatch_text(text), self._loop)


BRIDGE = FeishuBridge()
