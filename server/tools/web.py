"""联网：web_search 和 web_fetch。

搜索：平时用 Keenable（免 key，Hermes 内置的同一家，每个 IP 每小时 1000 次），搜不动换 DuckDuckGo，
再搜不动或者要挖得深，用 Tavily 连接器（接了才有）。读网页先直接取，取不到或者是前端渲染的空壳，换 Keenable 的抓取。
Keenable 免 key 的请求会记下查询词、IP 和应用名（X-Keenable-Title: iml-yip），不带主人的任何信息。

普通网页沿用环境代理；Keenable 优先直连，连接失败再尝试环境代理。
"""
from __future__ import annotations

import asyncio
import html
import logging
import re

import httpx

from .. import sentinel, settings
from . import READ, Ctx, Tool, ToolError, clip, obj

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"


def _fmt(rows: list[dict]) -> str:
    if not rows:
        return "没搜到结果，换个关键词再试"
    return "\n\n".join(f"{i}. {r['title']}\n{r['url']}\n{r['snippet']}" for i, r in enumerate(rows, 1))


async def _ddgs(q: str, n: int) -> list[dict]:
    from ddgs import DDGS

    def go():
        return DDGS(timeout=12).text(q, max_results=n, backend="auto") or []
    try:
        rows = await asyncio.to_thread(go)
    except Exception:  # noqa: BLE001 — 免费搜索偶尔限流，歇一下再试一次
        await asyncio.sleep(2)
        rows = await asyncio.to_thread(go)
    return [{"title": r.get("title", ""), "url": r.get("href", ""), "snippet": r.get("body", "")} for r in rows]


KEENABLE = "https://api.keenable.ai/v1"
KEENABLE_APP = {"X-Keenable-Title": "iml-yip"}
LOG = logging.getLogger("yip.web")


async def _keenable_request(method: str, path: str, timeout: float, **kw) -> httpx.Response:
    """Keenable 先直连，连接层失败再试环境代理；HTTP 4xx / 5xx 是服务给的结果，不换路径重复请求。"""
    last: httpx.TransportError | None = None
    for trust_env in (False, True):
        try:
            async with httpx.AsyncClient(timeout=timeout, trust_env=trust_env) as c:
                r = await c.request(method, f"{KEENABLE}{path}", headers=KEENABLE_APP, **kw)
            r.raise_for_status()
            return r
        except httpx.TransportError as e:
            last = e
            LOG.info("Keenable %s 失败：%s: %s", "代理" if trust_env else "直连", type(e).__name__, str(e)[:160])
    assert last is not None
    raise last


async def _keenable(q: str, n: int) -> list[dict]:
    r = await _keenable_request("POST", "/search/public", 25, json={"query": q, "max_results": n})
    return [{"title": x.get("title", ""), "url": x.get("url", ""),
             "snippet": (x.get("snippet") or x.get("description") or "")[:800]} for x in r.json().get("results", [])]


async def keenable_fetch(url: str) -> str:
    r = await _keenable_request("GET", "/fetch/public", 8, params={"url": url, "keenable_title": "iml-yip"})
    d = r.json()
    return f"# {d.get('title') or ''}\n\n{d.get('content') or ''}".strip()


async def _tavily(q: str, n: int, key: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post("https://api.tavily.com/search", json={"api_key": key, "query": q, "max_results": n})
        r.raise_for_status()
    return [{"title": x.get("title", ""), "url": x.get("url", ""), "snippet": x.get("content", "")}
            for x in r.json().get("results", [])]


async def _bocha(q: str, n: int, key: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.post("https://api.bochaai.com/v1/web-search", headers={"Authorization": f"Bearer {key}"},
                         json={"query": q, "count": n, "summary": True})
        r.raise_for_status()
    pages = ((r.json().get("data") or {}).get("webPages") or {}).get("value") or []
    return [{"title": x.get("name", ""), "url": x.get("url", ""), "snippet": x.get("summary") or x.get("snippet", "")}
            for x in pages]


PROVIDERS = {"keenable": "Keenable", "ddgs": "DuckDuckGo", "tavily": "Tavily", "bocha": "博查"}


async def search_with(provider: str, key: str, q: str, n: int) -> list[dict]:
    if provider == "tavily" and key:
        return await _tavily(q, n, key)
    if provider == "bocha" and key:
        return await _bocha(q, n, key)
    if provider == "keenable":
        return await _keenable(q, n)
    return await _ddgs(q, n)


def deep_search() -> tuple[str, str]:
    """深度搜索：接了 Tavily 连接器就用它的 key；老设置里的 deep_provider / deep_key 兜底。"""
    from urllib.parse import parse_qs, urlparse
    from . import mcp
    for cfg in mcp.load().values():
        if cfg.get("preset") != "tavily" or cfg.get("enabled") is False:
            continue
        key = (parse_qs(urlparse(cfg.get("url") or "").query).get("tavilyApiKey") or [""])[0] \
            or (cfg.get("env") or {}).get("TAVILY_API_KEY", "")
        if key:
            return "tavily", key
    s = settings.yip()["search"]
    return s.get("deep_provider") or "", s.get("deep_key") or ""


async def web_search(ctx: Ctx, query: str, max_results: int = 6, deep: bool = False) -> str:
    """日常用 provider；deep=True 或者日常的搜失败了，换深度搜索（Tavily 连接器，接了才有）。"""
    s = settings.yip()["search"]
    n = max(1, min(int(max_results or 6), 10))
    daily = (s.get("provider") or "keenable", s.get("api_key") or "")
    strong = deep_search()
    free = [p for p in [("keenable", ""), ("ddgs", "")] if p[0] != daily[0]]  # 免费的两家互为备份
    has_strong = bool(strong[0] and strong[1])
    order = ([strong] if deep and has_strong else []) + [daily] + free + ([strong] if has_strong and not deep else [])
    last: Exception | None = None
    failed: list[str] = []
    for prov, key in order:
        try:
            return _fmt(await search_with(prov, key, query, n))
        except Exception as e:  # noqa: BLE001
            last = e
            failed.append(f"{PROVIDERS.get(prov, prov)}：{type(e).__name__}: {str(e)[:160]}")
    if failed:
        LOG.warning("搜索失败：%s", "；".join(failed))
    raise ToolError("搜索失败：几个搜索服务都没连上，稍后再试；常失败的话换个搜索服务") from last


def html_to_text(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</(p|div|li|tr|h[1-6]|section|article)>", "\n", raw)
    raw = re.sub(r"<[^>]+>", " ", raw)
    raw = html.unescape(raw)
    raw = re.sub(r"[ \t\r\f\v]+", " ", raw)
    raw = re.sub(r"\n\s*\n+", "\n\n", raw)
    return raw.strip()


NEEDS_BROWSER = re.compile(
    r"^https?://(?:[\w.-]+\.)?(?:mp\.weixin\.qq\.com|xiaohongshu\.com|xhslink\.com|zhihu\.com"
    r"|jd\.com|jd\.hk|taobao\.com|tmall\.com|bilibili\.com|weibo\.com|douyin\.com|1688\.com|pinduoduo\.com)/",
    re.I,
)
LOGIN_URL = re.compile(
    r"(?:passport|plogin|login|signin|auth)\.(?:jd|taobao|tmall|weibo|zhihu|xiaohongshu|douyin|bilibili)\.com"
    r"|/(?:login|signin|passport)(?:[/?#]|$)",
    re.I,
)
LOGIN_TEXT = re.compile(r"扫码登录|请先登录|登录后查看|立即登录|账号登录|手机号登录|密码登录|京东登录|淘宝登录")


def _with_login_hint(final_url: str, text: str) -> str:
    if LOGIN_URL.search(final_url or "") or (len(text or "") < 1200 and LOGIN_TEXT.search(text or "")):
        return (
            text
            + "\n\n【提示：该页面要求登录。查电商商品可先用 web_search 搜 site:item.jd.com 等公开页；"
            "仍需登录查看时，请直接调用 browser_login(url=..., site=...) 弹出登录窗口请主人扫码，不要直接放弃。】"
        )
    return text


async def _browser_fetch(ctx: Ctx, url: str) -> str | None:
    from . import browser
    if not browser.available():
        return None
    text = await browser.B.fetch_text(url, key=ctx.task_id or "fetch")
    text = _with_login_hint(url, text)
    out, _ = sentinel.wrap(clip(text, 6000), source=f"网页 {url[:60]}", task_id=ctx.task_id)
    return out


async def web_fetch(ctx: Ctx, url: str) -> str:
    if not re.match(r"^https?://", url or ""):
        raise ToolError("只支持 http / https 地址")
    if NEEDS_BROWSER.match(url):
        got = await _browser_fetch(ctx, url)
        if got:
            return got
    why = ""
    try:
        async with httpx.AsyncClient(timeout=12, follow_redirects=True, headers={"User-Agent": UA}) as c:
            r = await c.get(url)
        ctype = r.headers.get("content-type", "")
        if r.status_code >= 400:
            why = f"HTTP {r.status_code}"
        elif "html" in ctype or r.text.lstrip().startswith("<"):
            text = html_to_text(r.text)
            final_url = str(r.url)
            if LOGIN_URL.search(final_url) or (len(text) < 1200 and LOGIN_TEXT.search(text)):
                body = _with_login_hint(final_url, f"{final_url}\n\n{text}")
                out, _ = sentinel.wrap(clip(body, 6000), source=f"网页 {url[:60]}", task_id=ctx.task_id)
                return out
            if len(text) >= 300:  # 太短多半是前端渲染的空壳
                out, _ = sentinel.wrap(clip(f"{url}\n\n{text}", 6000), source=f"网页 {url[:60]}", task_id=ctx.task_id)
                return out
            why = "页面是空壳"
        elif ctype.startswith("text/") or "json" in ctype:
            out, _ = sentinel.wrap(clip(f"{url}\n\n{r.text}", 6000), source=f"网页 {url[:60]}", task_id=ctx.task_id)
            return out
        else:
            raise ToolError(f"不是网页（{ctype or '未知类型'}），读不了")
    except ToolError:
        raise
    except Exception as e:  # noqa: BLE001
        why = type(e).__name__
    # 优先走本机浏览器（1~2 秒），比海外 Keenable 快得多；浏览器也打不开（断网、被拦）就接着换 Keenable
    try:
        got = await _browser_fetch(ctx, url)
        if got:
            return got
    except Exception:  # noqa: BLE001
        pass
    try:
        out, _ = sentinel.wrap(clip(f"{url}\n\n{await keenable_fetch(url)}", 6000), source=f"网页 {url[:60]}", task_id=ctx.task_id)
        return out
    except Exception:  # noqa: BLE001
        pass
    raise ToolError(f"打不开：{why}") from None


TOOLS = [
    Tool("web_search", "联网搜索，返回标题、链接和摘要（摘要常带正文片段）。查公开信息时先用它。",
         obj({"query": {"type": "string", "description": "搜索关键词"},
              "max_results": {"type": "integer", "description": "最多几条，默认 6"},
              "deep": {"type": "boolean", "description": "要挖得深、查得准（冷门、最新数据、要出处）时设 true，走深度搜索服务"}},
             ["query"]),
         web_search, READ, lambda a: f"{'深度' if a.get('deep') else ''}搜索「{a.get('query', '')}」", "搜索"),
    Tool("web_fetch", "读取一个网页的正文（纯文本）。搜到链接后要看详情时用它。",
         obj({"url": {"type": "string", "description": "完整网址"}}),
         web_fetch, READ, lambda a: f"读网页 {re.sub(r'^https?://', '', a.get('url', ''))[:60]}", "读网页"),
]
