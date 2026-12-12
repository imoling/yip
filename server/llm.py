"""OpenAI 兼容接口客户端。未配置时调用方自己走兜底。"""
from __future__ import annotations

import asyncio
import contextlib
import json
import re
import time
import uuid

import httpx

from . import settings

_REAL_ASYNC_CLIENT = httpx.AsyncClient
_POOL_CLIENT: httpx.AsyncClient | None = None
_POOL_LOOP: asyncio.AbstractEventLoop | None = None


@contextlib.asynccontextmanager
async def _http_client(timeout: float):
    """复用长连接池（减少 TCP/TLS 握手）；测试 monkeypatch httpx.AsyncClient 时自动回退为按次创建。"""
    global _POOL_CLIENT, _POOL_LOOP
    if httpx.AsyncClient is not _REAL_ASYNC_CLIENT:
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as c:
            yield c
        return
    loop = asyncio.get_running_loop()
    if _POOL_CLIENT is None or _POOL_CLIENT.is_closed or _POOL_LOOP is not loop:
        if _POOL_CLIENT is not None and not _POOL_CLIENT.is_closed and _POOL_LOOP is loop:
            await _POOL_CLIENT.aclose()
        _POOL_CLIENT = _REAL_ASYNC_CLIENT(
            trust_env=False,
            limits=httpx.Limits(max_connections=40, max_keepalive_connections=20, keepalive_expiry=60.0),
        )
        _POOL_LOOP = loop
    yield _POOL_CLIENT


async def aclose() -> None:
    """服务退出时关闭共享 HTTP 连接池。"""
    global _POOL_CLIENT, _POOL_LOOP
    c, _POOL_CLIENT, _POOL_LOOP = _POOL_CLIENT, None, None
    if c is not None and not c.is_closed:
        with contextlib.suppress(Exception):
            await c.aclose()


class LLMError(Exception):
    pass


STATUS = {"ok": None, "error": "", "at": 0}


def configured() -> bool:
    return settings.configured()


def status() -> dict:
    if not configured():
        return {"state": "off", "text": "未配置模型"}
    if STATUS["ok"] is False:
        return {"state": "error", "text": f"模型连不上：{human_reason(STATUS['error'])}", "detail": STATUS["error"]}
    return {"state": "ok", "text": "模型已连接"}


def _mark(ok: bool, err: str = ""):
    STATUS.update(ok=ok, error=err[:300], at=int(time.time()))


def _target(fast: bool, override: dict | None) -> dict:
    s = settings.resolve(fast)
    if override:
        s.update({k: v for k, v in override.items() if v})
        if settings.managed(override.get("provider", "")):
            s["api_key"] = override.get("api_key", "")
    if not (s["base_url"] and s["model"]):
        raise LLMError("未配置模型")
    url = s["base_url"].rstrip("/")
    if not url.endswith("/chat/completions"):
        url += "/chat/completions"
    s["url"] = url
    s["headers"] = {"Authorization": f"Bearer {s['api_key']}"} if s["api_key"] else {}
    return s


async def _ready(s: dict) -> None:
    """本机应用管的服务先确认它开着（没开在后台拉起来），再用现读的地址和密钥。"""
    mod = settings.managed(s.get("provider") or "")
    if not mod:
        return
    try:
        base, key = await mod.ensure()
    except Exception as e:  # 各模块的报错已经是人话
        _mark(False, str(e))
        raise LLMError(str(e)) from e
    url = base.rstrip("/") + "/chat/completions"
    s.update(base_url=base, api_key=key, url=url, headers={"Authorization": f"Bearer {key}"})


async def _post(s: dict, body: dict, timeout: float, retry_without: str | None = None) -> dict:
    """timeout 是整次调用的上限。httpx 的超时只管两次收到数据的间隔，DeepSeek 排队时会一直发空行保活，
    光靠它能挂好几分钟，所以外面再套一层总时长。"""
    await _ready(s)
    try:
        return await asyncio.wait_for(_post_once(s, body, timeout, retry_without), timeout + 5)
    except asyncio.TimeoutError as e:
        _mark(False, "总时长超时")
        raise LLMError(f"ReadTimeout: 超过 {int(timeout)} 秒没回完") from e


async def _post_once(s: dict, body: dict, timeout: float, retry_without: str | None = None) -> dict:
    try:
        async with _http_client(timeout) as c:
            kw = {"timeout": timeout} if c is _POOL_CLIENT else {}
            r = await c.post(s["url"], json=body, headers=s["headers"], **kw)
            if r.status_code == 400 and retry_without and retry_without in body:
                body.pop(retry_without)
                r = await c.post(s["url"], json=body, headers=s["headers"], **kw)
        if r.status_code >= 400:
            raise LLMError(f"HTTP {r.status_code}: {r.text[:200]}")
        data = r.json()
    except LLMError as e:
        _mark(False, str(e))
        raise
    except Exception as e:  # 网络、超时、回包格式
        _mark(False, f"{type(e).__name__}: {e}")
        raise LLMError(f"{type(e).__name__}: {e}") from e
    _mark(True)
    return data


async def chat(messages: list[dict], *, fast: bool = False, json_mode: bool = True,
               timeout: float = 30.0, temperature: float = 0.2, override: dict | None = None) -> str:
    s = _target(fast, override)
    body = {"model": s["model"], "messages": messages, "temperature": temperature}
    if json_mode:
        body["response_format"] = {"type": "json_object"}
    data = await _post(s, body, timeout, "response_format" if json_mode else None)
    try:
        return data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError) as e:
        _mark(False, f"回包格式不对：{str(data)[:200]}")
        raise LLMError("回包格式不对") from e


# DeepSeek 偶尔不走 tool_calls 字段，把工具调用写成正文里的 DSML 标记：
# <｜DSML｜tool_calls><｜DSML｜invoke name="x"><｜DSML｜parameter name="k" string="true">v</｜DSML｜parameter>…
_B = r"[｜|]+\s*DSML\s*[｜|]+"
DSML_MARK = re.compile(r"<" + _B + r"(?:tool_calls|invoke)")
_INVOKE = re.compile(r"<" + _B + r'invoke\s+name="([^"]+)"\s*>(.*?)(?=</' + _B + r"invoke>|<" + _B + r"invoke\s|\Z)", re.S)
_PARAM = re.compile(r"<" + _B + r'parameter\s+name="([^"]+)"(?:\s+string="(true|false)")?\s*>(.*?)(?:</' + _B + r"parameter>|\Z)", re.S)


def parse_dsml(text: str) -> tuple[list[dict], str]:
    """把正文里的 DSML 工具调用拆成标准 tool_calls；返回（调用列表，去掉标记后的正文）。"""
    m = DSML_MARK.search(text)
    if not m:
        return [], text
    head, tail = text[:m.start()].strip(), text[m.start():]
    calls = []
    for i, inv in enumerate(_INVOKE.finditer(tail)):
        args = {}
        for pm in _PARAM.finditer(inv.group(2)):
            v = pm.group(3)
            if pm.group(2) == "false":
                try:
                    v = json.loads(v)
                except json.JSONDecodeError:
                    pass
            args[pm.group(1)] = v
        calls.append({"id": f"dsml_{uuid.uuid4().hex[:8]}_{i}", "type": "function",
                      "function": {"name": inv.group(1).strip(), "arguments": json.dumps(args, ensure_ascii=False)}})
    return calls, head


def _transient(err: str) -> bool:
    """偶发的网络抖动或上游网关瞬断：值得自动重试。"""
    return any(k in (err or "") for k in (
        "Timeout", "ConnectError", "ConnectTimeout", "ReadError", "RemoteProtocolError",
        "HTTP 502", "HTTP 503", "HTTP 504",
    ))


async def chat_tools(messages: list[dict], tools: list[dict], *, timeout: float = 90.0,
                     temperature: float = 0.2, fast: bool = False, on_delta=None, total: float = 0,
                     override: dict | None = None) -> dict:
    """带工具定义调一次（OpenAI function calling）。返回 assistant 消息原样：content + tool_calls。

    给了 on_delta 就走流式：文字边出边回调，timeout 变成「多久没收到字」，total 是整次上限；
    还没收到字就断的偶发错误照样重试，上游不支持流式自动退回一次性调用。"""
    if on_delta is not None:
        for attempt in range(3):
            got = {"n": 0}

            def cb(x: str) -> None:
                got["n"] += 1
                on_delta(x)
            try:
                out = await chat_tools_stream(messages, tools, on_delta=cb, timeout=timeout, temperature=temperature,
                                              fast=fast, total=total or timeout * 5, override=override)
                break
            except LLMError as e:
                if got["n"] or attempt >= 2 or not _transient(str(e)):
                    raise
                await asyncio.sleep(1.5 * (attempt + 1))
            except (httpx.HTTPError, asyncio.TimeoutError) as e:
                if got["n"] or attempt >= 2:
                    raise LLMError(f"{type(e).__name__}: {str(e)[:120]}") from e
                await asyncio.sleep(1.5 * (attempt + 1))
        if "_usage" not in out:
            from . import guard
            out["_usage"] = guard.estimate_tokens(messages, out)
        return out
    s = _target(fast, override)
    body = {"model": s["model"], "messages": messages, "temperature": temperature}
    if tools:
        body["tools"] = tools
    data = None
    for attempt in range(3):
        try:
            data = await _post(s, body, timeout)
            break
        except LLMError as e:  # 偶尔一次卡住或瞬断：退避重试，大多马上就回
            if attempt >= 2 or not _transient(str(e)):
                raise
            await asyncio.sleep(1.5 * (attempt + 1))
    try:
        msg = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError) as e:
        raise LLMError("回包格式不对") from e
    out = {"role": "assistant", "content": msg.get("content") or ""}
    calls = msg.get("tool_calls") or []
    if calls:
        out["tool_calls"] = [{"id": c.get("id") or f"call_{i}", "type": "function",
                              "function": {"name": c["function"]["name"],
                                           "arguments": c["function"].get("arguments") or "{}"}}
                             for i, c in enumerate(calls)]
    usage = data.get("usage") or {}
    total = int(usage.get("total_tokens") or 0)
    if total <= 0:
        from . import guard
        total = guard.estimate_tokens(messages, out)
    out["_usage"] = total
    if not calls and tools and DSML_MARK.search(out["content"]):
        text_calls, rest = parse_dsml(out["content"])
        if text_calls:
            out["content"] = rest
            out["tool_calls"] = text_calls
    if msg.get("reasoning_content"):  # DeepSeek 思考模式：下一轮要原样带回
        out["reasoning_content"] = msg["reasoning_content"]
    return out


async def chat_tools_stream(
    messages: list[dict],
    tools: list[dict],
    *,
    on_delta=None,
    timeout: float = 60.0,
    temperature: float = 0.5,
    fast: bool = True,
    total: float = 0,
    override: dict | None = None,
) -> dict:
    """流式带工具调用：边收文本边回调 on_delta(chunk)，有 tool_calls 时自动拼装完整返回；上游不支持流式时自动回退 chat_tools。"""
    s = _target(fast, override)
    body: dict = {"model": s["model"], "messages": messages, "temperature": temperature, "stream": True}
    if tools:
        body["tools"] = tools

    content_parts: list[str] = []
    reasoning: list[str] = []
    usage: dict = {}
    calls_map: dict[int, dict] = {}
    got_sse = False

    async def _stream_once() -> None:
        nonlocal got_sse
        async with _http_client(timeout) as c:
            kw = {"timeout": timeout} if c is _POOL_CLIENT else {}
            async with c.stream("POST", s["url"], json=body, headers=s["headers"], **kw) as r:
                if r.status_code >= 400:
                    txt = (await r.aread()).decode("utf-8", "replace")[:200]
                    raise LLMError(f"HTTP {r.status_code}: {txt}")
                ctype = (r.headers.get("content-type") or "").lower()
                if "event-stream" not in ctype and "text/plain" not in ctype:
                    raw = json.loads((await r.aread()).decode("utf-8", "replace"))
                    msg = raw["choices"][0]["message"]
                    txt = msg.get("content") or ""
                    if txt:
                        content_parts.append(txt)
                        if on_delta:
                            on_delta(txt)
                    for i, tc in enumerate(msg.get("tool_calls") or []):
                        calls_map[i] = {
                            "id": tc.get("id") or f"call_{i}",
                            "type": "function",
                            "function": {"name": tc["function"]["name"], "arguments": tc["function"].get("arguments") or "{}"},
                        }
                    got_sse = True
                    return
                async for line in r.aiter_lines():
                    line = line.strip()
                    if not line or not line.startswith("data:"):
                        continue
                    payload = line[5:].strip()
                    if payload == "[DONE]":
                        break
                    try:
                        chunk = json.loads(payload)
                    except json.JSONDecodeError:
                        continue
                    got_sse = True
                    if chunk.get("usage"):
                        usage.update(chunk["usage"])
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    if delta.get("reasoning_content"):  # DeepSeek 思考模式：下一轮要原样带回
                        reasoning.append(delta["reasoning_content"])
                    piece = delta.get("content")
                    if piece:
                        content_parts.append(piece)
                        if on_delta:
                            on_delta(piece)
                    for tc in delta.get("tool_calls") or []:
                        idx = int(tc.get("index", 0))
                        entry = calls_map.setdefault(
                            idx,
                            {"id": tc.get("id") or f"call_{idx}", "type": "function", "function": {"name": "", "arguments": ""}},
                        )
                        if tc.get("id"):
                            entry["id"] = tc["id"]
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            entry["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            entry["function"]["arguments"] += fn["arguments"]

    await _ready(s)
    try:
        await asyncio.wait_for(_stream_once(), total or timeout + 5)
        _mark(True)
    except Exception:  # noqa: BLE001 — 流式失败则无感回退标准非流式
        if not got_sse:
            return await chat_tools(messages, tools, timeout=timeout, temperature=temperature, fast=fast, override=override)
        raise

    out: dict = {"role": "assistant", "content": "".join(content_parts)}
    if reasoning:
        out["reasoning_content"] = "".join(reasoning)
    if usage.get("total_tokens"):
        out["_usage"] = int(usage["total_tokens"])
    if calls_map:
        out["tool_calls"] = [calls_map[i] for i in sorted(calls_map)]
    elif tools and DSML_MARK.search(out["content"]):
        text_calls, rest = parse_dsml(out["content"])
        if text_calls:
            out["content"] = rest
            out["tool_calls"] = text_calls
    return out


async def list_models(target: dict, timeout: float = 10.0) -> list[str]:
    """服务的 /models 里有哪些模型名（OpenAI 兼容）。target 是 settings.override 给的地址、密钥、服务名。"""
    s = {"provider": target.get("provider", ""), "base_url": target.get("base_url", ""),
         "api_key": target.get("api_key", "")}
    # 只是打开设置页看一眼，不去拉起本机应用
    mod = settings.managed(s["provider"])
    if mod and not s["api_key"]:
        raise LLMError(f"{mod.NAME} 没打开：打开后就能列出模型")
    if not s["base_url"]:
        raise LLMError("未配置模型")
    url = s["base_url"].rstrip("/")
    url = url[: -len("/chat/completions")] if url.endswith("/chat/completions") else url
    headers = {"Authorization": f"Bearer {s['api_key']}"} if s["api_key"] else {}
    try:
        async with _http_client(timeout) as c:
            kw = {"timeout": timeout} if c is _POOL_CLIENT else {}
            r = await c.get(url + "/models", headers=headers, **kw)
    except Exception as e:  # noqa: BLE001
        raise LLMError(f"{type(e).__name__}: {e}") from e
    if r.status_code >= 400:
        raise LLMError(f"HTTP {r.status_code}: {r.text[:200]}")
    try:
        data = r.json()
    except ValueError as e:
        raise LLMError("回包格式不对") from e
    items = data.get("data") if isinstance(data, dict) else data
    if isinstance(data, dict) and items is None:
        items = data.get("models")  # Ollama 原生格式
    ids = [str(m.get("id") or m.get("name") or "") if isinstance(m, dict) else str(m) for m in items or []]
    return list(dict.fromkeys(i for i in ids if i))


def human_reason(err: str) -> str:
    """把底层报错翻成一句人话；原文放详情里。"""
    e = err or ""
    from . import apps
    if e.startswith(tuple(apps.PLAIN_ERRORS)):
        return e  # 本机应用模块给的已经是人话
    if "未配置" in e:
        return "还没填服务地址或模型"
    if "ConnectError" in e or "ConnectTimeout" in e or "NameResolution" in e:
        return "服务地址没有响应"
    if "Timeout" in e:
        return "等太久没有回应"
    if "HTTP 401" in e or "HTTP 403" in e:
        return "密钥不对或没有权限"
    if "HTTP 402" in e or "Insufficient Balance" in e or "余额" in e:
        return "模型账户余额不足，充值后再试"
    if "HTTP 404" in e:
        return "地址或模型名不对"
    if "HTTP 429" in e:
        return "调用太频繁或额度用完了"
    if "HTTP 5" in e:
        return "模型服务自己出错了"
    return "模型服务返回了看不懂的结果"


def parse_json(text: str) -> dict:
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    t = re.sub(r"<think>.*?</think>", "", t, flags=re.S).strip()
    try:
        return json.loads(t)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", t, re.S)
        if m:
            return json.loads(m.group(0))
        raise


async def chat_json(messages: list[dict], **kw) -> dict:
    return parse_json(await chat(messages, **kw))
