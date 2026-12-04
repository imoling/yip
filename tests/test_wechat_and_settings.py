# Copyright (c) 2026 imoling <imoling.cn@gmail.com>. Apache License 2.0, see LICENSE.
"""微信远程对话（iLink 扫码、AES-128-ECB 加解密、快捷审批与双向对话桥）与新设置状态单测。"""
from __future__ import annotations

import base64
from pathlib import Path

import pytest

from server import db, memory, settings, wechat
from server.caps import secrets as cap_secrets


@pytest.fixture
def isolated_wx(fresh_db, tmp_path, monkeypatch):
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("SA_WORKSPACE", str(ws_dir))
    settings.save({"yip": {"workspace": str(ws_dir)}})
    yield db.DATA_DIR


def test_aes128_ecb_roundtrip_and_qr_png():
    key = b"0123456789abcdef"
    plain = "你好 Yip，这是一份测试文件正文！".encode("utf-8")
    cipher = wechat._aes128_ecb_encrypt(plain, key)
    assert cipher != plain and len(cipher) % 16 == 0

    # 支持 raw 16B base64 与 hex-string base64 两种 iLink key 形态
    b64_raw = base64.b64encode(key).decode("ascii")
    b64_hex = base64.b64encode(key.hex().encode("ascii")).decode("ascii")
    assert wechat._aes128_ecb_decrypt(cipher, wechat._parse_aes_key(b64_raw)) == plain
    assert wechat._aes128_ecb_decrypt(cipher, wechat._parse_aes_key(b64_hex)) == plain

    qr_uri = wechat.render_qr_data_url("https://liteapp.weixin.qq.com/q/test123")
    assert qr_uri.startswith("data:image/png;base64,") and len(qr_uri) > 200


@pytest.mark.asyncio
async def test_wechat_inbound_dispatches_say_and_quick_approval(isolated_wx):
    br = wechat.WeChatBridge()
    cap_secrets.set_service("wechat", {
        "bot_token": "tok_test_123",
        "account_id": "bot_acc@im.bot",
        "owner_id": "wxid_owner",
    })
    settings.save({"wechat": {"enabled": True, "account_id": "bot_acc@im.bot", "owner_id": "wxid_owner"}})

    said: list[dict] = []
    approved: list[tuple[int, str]] = []
    sent_texts: list[str] = []

    async def fake_say(body: dict):
        said.append(body)
        return {"kind": "chat"}

    async def fake_approval(aid: int, decision: str, answer=None):
        approved.append((aid, decision))
        return {"ok": True}

    async def fake_decision(did: int, action: str):
        return {"ok": True}

    async def fake_send_text(text: str, *, to_user: str = ""):
        sent_texts.append(text)
        return True, "ok"

    async def noop_typing(uid: str, status: int):
        return None

    br.configure_handlers(on_say=fake_say, on_approval=fake_approval, on_decision=fake_decision)
    br.send_text = fake_send_text  # type: ignore[method-assign]
    br._set_typing = noop_typing  # type: ignore[method-assign]

    # 1. 陌生微信号发来的消息直接拦截，不触发任务
    await br._handle_inbound({
        "from_user_id": "wxid_stranger",
        "message_id": "m1",
        "item_list": [{"type": wechat.ITEM_TEXT, "text_item": {"text": "在干嘛"}}],
    })
    assert said == []

    # 2. 绑定主人发来普通话语 -> 记下 context_token 并送入 Yip /api/say
    await br._handle_inbound({
        "from_user_id": "wxid_owner",
        "message_id": "m2",
        "context_token": "ctx_abc_999",
        "item_list": [{"type": wechat.ITEM_TEXT, "text_item": {"text": "帮我查一下今天的日程"}}],
    })
    assert len(said) == 1 and said[0]["text"] == "帮我查一下今天的日程"
    assert br._target_peer("wxid_owner") == ("wxid_owner", "ctx_abc_999")

    # 3. 挂起审批时主人回「允许」-> 走快捷放行不进普通闲聊
    aid = db.insert("approvals", task_id="t1", worker_id="researcher", tool="bash",
                    summary="执行脚本", args={}, status="pending", created_at=db.now())
    await br._handle_inbound({
        "from_user_id": "wxid_owner",
        "message_id": "m3",
        "item_list": [{"type": wechat.ITEM_TEXT, "text_item": {"text": "允许"}}],
    })
    assert approved == [(aid, "allow")]
    assert any("已处理" in x for x in sent_texts)


@pytest.mark.asyncio
async def test_settings_public_voices_and_human_refs(isolated_wx):
    from server import main as srv_main, selfie
    row = memory.add("persona", "说话别带句号", source="feedback")
    pub = settings.public()
    assert "wechat" in pub

    ex = await srv_main.get_soul_examples()
    # 验证音色列表是 {id, label, note} 字典而非裸 tuple，前端胶囊不再只剩圆点
    assert ex["xfyun_voices"] and isinstance(ex["xfyun_voices"][0], dict)
    assert ex["xfyun_voices"][0]["label"] == "聆小璇"
    assert any(it["id"] == row["id"] and it["content"] == "说话别带句号" for it in ex["rule_items"])

    # 验证三套默认真人美女角色与吉祥物各自读取独立的三角度参考图
    for pr in ("gentle", "smart", "sweet"):
        p_refs = selfie.ref_image_paths("human", preset=pr)
        assert len(p_refs) == 3 and all(f"human-{pr}-" in Path(p).name for p in p_refs)
    m_refs = selfie.ref_image_paths("mascot")
    assert len(m_refs) == 3 and all("mascot-" in Path(p).name for p in m_refs)


@pytest.mark.asyncio
async def test_disconnect_clears_binding(isolated_wx, monkeypatch):
    """解除绑定：令牌、同步游标、账号都清掉，状态回到未绑定；再次解绑也不报错"""
    cap_secrets.set_service("wechat", {"bot_token": "tok-123", "account_id": "bot@im", "owner_id": "me@im"})
    settings.save({"wechat": {"enabled": True, "account_id": "bot@im", "owner_id": "me@im", "push_deliveries": False}})
    wechat._sync_path().write_text('{"sync_buf": "x"}', "utf-8")
    bridge = wechat.WeChatBridge()
    monkeypatch.setattr(bridge, "_poll_loop", lambda: __import__("asyncio").sleep(3600))
    bridge.restart_client()
    assert bridge.status()["paired"] is True

    st = await bridge.disconnect_account()
    assert st["paired"] is False and st["connected"] is False and st["enabled"] is False
    assert st["account_id"] == "" and st["owner_id"] == ""
    assert cap_secrets.get_service("wechat") == {}
    assert not wechat._sync_path().exists()
    assert bridge._poll_task is None
    assert settings.load()["wechat"]["push_deliveries"] is False  # 推送偏好留着

    assert (await bridge.disconnect_account())["paired"] is False
