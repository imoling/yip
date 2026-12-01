"""Switchboard 模型服务：地址和门面密钥现读它自己的配置、不存设置；设置页的模型名列表。"""
from __future__ import annotations

import pytest

from server import llm, providers, settings


def test_switchboard_preset():
    sb = providers.BY_ID["switchboard"]
    assert sb.base_url == "http://127.0.0.1:18081/v1" and sb.managed and not sb.needs_key
    assert (sb.model, sb.fast_model) == ("router-high", "router-low")


def test_switchboard_reads_own_config(fresh_db, tmp_path, monkeypatch):
    from server import switchboard
    cfg = tmp_path / "sb.yaml"
    monkeypatch.setattr(switchboard, "config_file", lambda: cfg)
    monkeypatch.delenv("IMLS_ADDR", raising=False)
    assert switchboard.key() == ""
    cfg.write_text("version: 1\nsettings:\n    proxy: \"\"\n    facade_key: sbk-123\n", "utf-8")
    assert switchboard.creds() == ("http://127.0.0.1:18081/v1", "sbk-123.yip")
    monkeypatch.setenv("IMLS_ADDR", "127.0.0.1:19000")
    assert switchboard.base_url() == "http://127.0.0.1:19000/v1"
    settings.save({"providers": {"switchboard": {"api_key": "typed"}}, "model": "switchboard:router-high"})
    r = settings.resolve(False)
    assert (r["provider"], r["api_key"], r["model"]) == ("switchboard", "sbk-123.yip", "router-high")
    assert "sbk-123" not in (fresh_db / "settings.json").read_text("utf-8")


async def test_switchboard_not_installed_is_plain_words(fresh_db, tmp_path, monkeypatch):
    from server import switchboard
    monkeypatch.setattr(switchboard, "config_file", lambda: tmp_path / "none.yaml")
    settings.save({"providers": {"switchboard": {}}, "model": "switchboard:router-high"})
    with pytest.raises(llm.LLMError) as e:
        await llm.chat([{"role": "user", "content": "hi"}], json_mode=False)
    assert llm.human_reason(str(e.value)) == "本机没装 Switchboard，或还没打开过"


async def test_list_models_endpoint(fresh_db, tmp_path, monkeypatch):
    import httpx
    from fastapi.testclient import TestClient
    from server import main

    class FakeClient:
        def __init__(self, *a, **k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *a): return False
        async def get(self, url, headers=None):
            FakeClient.seen = (url, headers)
            return httpx.Response(200, json={"data": [{"id": "m-b"}, {"id": "m-a"}, {"id": "m-b"}]})
    monkeypatch.setattr(llm.httpx, "AsyncClient", FakeClient)
    from server import switchboard
    cfg = tmp_path / "sb.yaml"
    cfg.write_text("settings:\n    facade_key: sbk-9\n", "utf-8")
    monkeypatch.setattr(switchboard, "config_file", lambda: cfg)
    monkeypatch.delenv("IMLS_ADDR", raising=False)
    with TestClient(main.app) as c:
        r = c.post("/api/settings/models", json={"provider": "switchboard"}).json()
        assert r["models"] == ["m-b", "m-a"]
        assert FakeClient.seen == ("http://127.0.0.1:18081/v1/models", {"Authorization": "Bearer sbk-9.yip"})
        r = c.post("/api/settings/models", json={"provider": "custom", "base_url": "https://x.test/v1/chat/completions",
                                                 "api_key": "k"}).json()
        assert FakeClient.seen[0] == "https://x.test/v1/models"
        cfg.write_text("settings: {}\n", "utf-8")  # 读不到门面密钥：不去拉起 Switchboard，直接说
        r = c.post("/api/settings/models", json={"provider": "switchboard"}).json()
        assert r["models"] == [] and r["error"].startswith("Switchboard 没打开")
