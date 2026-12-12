"""Keenable：先直连，连接失败才试环境代理；服务回了 HTTP 错误不换路径重复打；全挂了界面只给一句话。"""
import httpx
import pytest

from server.tools import ToolError, web


class _Client:
    seen: list[bool] = []
    plan: list = []

    def __init__(self, *, timeout, trust_env):
        self.trust_env = trust_env

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def request(self, method, url, **kw):
        _Client.seen.append(self.trust_env)
        step = _Client.plan.pop(0)
        if isinstance(step, Exception):
            raise step
        return httpx.Response(step, json={"results": [{"title": "t", "url": "u", "snippet": "s"}]},
                              request=httpx.Request(method, url))


@pytest.fixture
def fake(monkeypatch):
    _Client.seen, _Client.plan = [], []
    monkeypatch.setattr(web.httpx, "AsyncClient", _Client)
    return _Client


async def test_direct_first(fake):
    fake.plan = [200]
    assert (await web._keenable("q", 2))[0]["title"] == "t"
    assert fake.seen == [False], "直连通了就不走代理"


async def test_proxy_when_direct_breaks(fake):
    fake.plan = [httpx.RemoteProtocolError("Server disconnected"), 200]
    assert await web._keenable("q", 2)
    assert fake.seen == [False, True]


async def test_http_error_not_retried(fake):
    fake.plan = [429]
    with pytest.raises(httpx.HTTPStatusError):
        await web._keenable("q", 2)
    assert fake.seen == [False], "限流这类服务回的错，换代理也没用"


async def test_all_fail_one_line(monkeypatch, caplog):
    async def boom(prov, key, q, n):
        raise RuntimeError(f"{prov} down")
    monkeypatch.setattr(web, "search_with", boom)
    monkeypatch.setattr(web, "deep_search", lambda: ("", ""))
    with caplog.at_level("WARNING", logger="yip.web"), pytest.raises(ToolError) as e:
        await web.web_search(None, "q")
    assert "DDGS" not in str(e.value) and "RuntimeError" not in str(e.value)
    assert "Keenable" in caplog.text and "DuckDuckGo" in caplog.text, "每家的原因都进日志"
