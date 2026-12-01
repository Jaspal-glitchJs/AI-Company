"""Thin wrapper around the Anthropic SDK so the runtime works on plain dicts (and tests can fake it)."""
from __future__ import annotations

import asyncio
import re

import os
from dataclasses import dataclass, field

import anthropic

# $ per million tokens: (input, output). Cache writes ~1.25x input, cache reads per model below.
PRICES = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
SEARCH_PRICE = 0.01   # $10 per 1,000 web searches
MAX_SEARCHES_PER_CALL = 3


def web_search_tool(model: str) -> dict:
    # The dynamic-filtering variant runs on Opus/Sonnet; Haiku gets the basic variant.
    kind = "web_search_20250305" if model.startswith("claude-haiku") else "web_search_20260209"
    return {"type": kind, "name": "web_search", "max_uses": MAX_SEARCHES_PER_CALL}


@dataclass
class Reply:
    content: list[dict]
    stop_reason: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write: int = 0
    cache_read: int = 0
    searches: int = 0
    stop_details: dict | None = None
    cost: float = field(default=0.0)

    def compute_cost(self) -> float:
        p_in, p_out, p_read = PRICES.get(self.model, PRICES["claude-opus-5-5"])
        self.cost = (self.input_tokens * p_in + self.cache_write * p_in * 1.25 + self.cache_read * p_read
                     + self.output_tokens * p_out) / 1_000_000 + self.searches * SEARCH_PRICE
        return self.cost


def api_configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


class ClaudeLLM:
    def __init__(self, api_key: str | None = None):
        self.client = anthropic.AsyncAnthropic(api_key=api_key, max_retries=4) if api_key else \
            anthropic.AsyncAnthropic(max_retries=4)
        self.no_search_models: set[str] = set()   # models that rejected the web search tool

    async def respond(self, *, model: str, effort: str, system: str, tools: list[dict],
                      messages: list[dict], web_search: bool = False) -> Reply:
        if web_search and model not in self.no_search_models:
            try:
                return await self._respond(model, effort, system, tools + [web_search_tool(model)], messages)
            except anthropic.BadRequestError as e:
                if "web_search" not in str(e):
                    raise
                self.no_search_models.add(model)   # fall back to no search for this model
        return await self._respond(model, effort, system, tools, messages)

    async def _respond(self, model, effort, system, tools, messages) -> Reply:
        kwargs = dict(
            model=model,
            max_tokens=32000,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            tools=tools,
            tool_choice={"type": "auto"},
            messages=strip_private(messages),
            thinking={"type": "adaptive"},
            output_config={"effort": effort},
            cache_control={"type": "ephemeral"},
        )
        if model.startswith("claude-haiku"):
            # Haiku has no server-side refusal fallback.
            async with self.client.messages.stream(**kwargs) as stream:
                msg = await stream.get_final_message()
        else:
            async with self.client.beta.messages.stream(
                    **kwargs, betas=[FALLBACK_BETA], fallbacks="default") as stream:
                msg = await stream.get_final_message()
        usage = msg.usage
        details = getattr(msg, "stop_details", None)
        reply = Reply(
            content=[b.model_dump(mode="json", exclude_none=True) for b in msg.content],
            stop_reason=msg.stop_reason or "end_turn",
            model=getattr(msg, "model", model) or model,
            input_tokens=usage.input_tokens or 0,
            output_tokens=usage.output_tokens or 0,
            cache_write=getattr(usage, "cache_creation_input_tokens", 0) or 0,
            cache_read=getattr(usage, "cache_read_input_tokens", 0) or 0,
            stop_details=details.model_dump(mode="json") if details is not None else None,
            searches=getattr(getattr(usage, "server_tool_use", None), "web_search_requests", 0) or 0,
        )
        reply.compute_cost()
        return reply


# ---------------------------------------------------------------------- OpenAI-compatible providers
import json as _json
import re as _re

import httpx

_ID_OK = _re.compile(r"[^a-zA-Z0-9_-]")


def _safe_id(i: str) -> str:
    """Tool-call ids must stay valid if the conversation later continues on Claude."""
    return _ID_OK.sub("_", i or "call")[:64] or "call"


def to_openai_tools(tools: list[dict]) -> list[dict]:
    return [{"type": "function", "function": {"name": t["name"], "description": t.get("description", ""),
                                              "parameters": t["input_schema"]}}
            for t in tools if "input_schema" in t]


def to_openai_messages(system: str, messages: list[dict]) -> list[dict]:
    """Our stored conversation uses Claude's block format; convert it for chat-completions APIs."""
    out: list[dict] = [{"role": "system", "content": system}]
    for m in messages:
        content = m["content"]
        if isinstance(content, str):
            out.append({"role": m["role"] if m["role"] in ("user", "assistant") else "user", "content": content})
            continue
        if m["role"] == "assistant":
            text = "\n\n".join(b.get("text", "") for b in content if b.get("type") == "text").strip()
            calls = [{"id": _safe_id(b["id"]), "type": "function",
                      "function": {"name": b["name"], "arguments": _json.dumps(b.get("input", {}))},
                      # Gemini needs its thought signature handed back with each tool call.
                      **({"extra_content": b["_extra"]} if b.get("_extra") else {})}
                     for b in content if b.get("type") == "tool_use"]
            msg = {"role": "assistant", "content": text or None}
            if calls:
                msg["tool_calls"] = calls
            if text or calls:
                out.append(msg)
        else:
            texts = []
            for b in content:
                if b.get("type") == "tool_result":
                    c = b.get("content", "")
                    if isinstance(c, list):
                        c = "\n".join(x.get("text", "") for x in c if isinstance(x, dict))
                    out.append({"role": "tool", "tool_call_id": _safe_id(b["tool_use_id"]), "content": str(c)})
                elif b.get("type") == "text":
                    texts.append(b["text"])
            if texts:
                out.append({"role": "user", "content": "\n\n".join(texts)})
    return out


def from_openai_message(msg: dict) -> list[dict]:
    blocks: list[dict] = []
    if msg.get("content"):
        blocks.append({"type": "text", "text": msg["content"]})
    for c in msg.get("tool_calls") or []:
        fn = c.get("function", {})
        try:
            args = _json.loads(fn.get("arguments") or "{}")
        except _json.JSONDecodeError:
            args = {}
        block = {"type": "tool_use", "id": _safe_id(c.get("id")), "name": fn.get("name", ""),
                 "input": args if isinstance(args, dict) else {}}
        if c.get("extra_content"):
            block["_extra"] = c["extra_content"]      # provider-private data, stripped before Claude sees it
        blocks.append(block)
    return blocks


def strip_private(messages: list[dict]) -> list[dict]:
    """Remove provider-private keys (starting with '_') so a conversation can move to Claude."""
    out = []
    for m in messages:
        c = m["content"]
        if isinstance(c, list):
            c = [{k: v for k, v in b.items() if not k.startswith("_")} if isinstance(b, dict) else b for b in c]
        out.append({**m, "content": c})
    return out


class ProviderError(Exception):
    """A provider answered with an error (bad key, unknown model, rate limit...)."""
    def __init__(self, message: str, status: int = 0):
        super().__init__(message)
        self.status = status


class QuotaExhausted(ProviderError):
    """A free plan's daily allowance is used up; `retry_after` is seconds until it resets (best guess)."""
    def __init__(self, message: str, retry_after: float = 3600):
        super().__init__(message, 429)
        self.retry_after = retry_after


_DAILY = re.compile(r"per ?day|PerDay|requests_per_day", re.I)
_RETRY_IN = re.compile(r"retry in (?:(\d+)h)?(?:(\d+)m)?(?:([\d.]+)s)?", re.I)


def daily_quota_error(r: httpx.Response) -> QuotaExhausted | None:
    if r.status_code != 429 or not _DAILY.search(r.text):
        return None
    m = _RETRY_IN.search(r.text)
    wait = (int(m.group(1) or 0) * 3600 + int(m.group(2) or 0) * 60 + float(m.group(3) or 0)) if m else 3600
    return QuotaExhausted(f"free daily limit reached ({r.text[:200]})", max(wait, 60))


class OpenAICompatLLM:
    max_tokens = 8000

    def __init__(self, base_url: str, api_key: str = "", transport: httpx.AsyncBaseTransport | None = None):
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        self.transport = transport

    def _client(self, timeout: float = 300) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, headers=self.headers, transport=self.transport)

    @staticmethod
    def _error(r: httpx.Response) -> ProviderError:
        try:
            body = r.json()
            err = body.get("error", body)
            msg = err.get("message") if isinstance(err, dict) else str(err)
        except Exception:
            msg = r.text[:300]
        return ProviderError(f"HTTP {r.status_code}: {msg}", r.status_code)

    async def respond(self, *, model: str, effort: str, system: str, tools: list[dict], messages: list[dict],
                      web_search: bool = False) -> Reply:
        payload = {"model": model, "messages": to_openai_messages(system, messages), "max_tokens": self.max_tokens}
        if "generativelanguage.googleapis.com" in self.base_url:
            # Gemini 3 rejects tool calls without a thought signature, e.g. ones made earlier by another model.
            # Google documents this placeholder for histories it didn't produce.
            for m in payload["messages"]:
                for c in m.get("tool_calls") or []:
                    c.setdefault("extra_content", {"google": {"thought_signature": "skip_thought_signature_validator"}})
        if tools:
            payload["tools"] = to_openai_tools(tools)
            payload["tool_choice"] = "auto"
        async with self._client() as c:
            r = await c.post(f"{self.base_url}/chat/completions", json=payload)
            for _ in range(3):      # free tiers: wait out a per-minute limit or a busy spell instead of failing
                if r.status_code not in (429, 503) or daily_quota_error(r):     # 503 = provider busy
                    break
                try:
                    wait = float(r.headers.get("retry-after") or 20)
                except ValueError:
                    wait = 20
                await asyncio.sleep(min(max(wait, 1), 60))
                r = await c.post(f"{self.base_url}/chat/completions", json=payload)
            if r.status_code == 400 and "max_tokens" in r.text:      # some APIs want max_completion_tokens
                payload["max_completion_tokens"] = payload.pop("max_tokens")
                r = await c.post(f"{self.base_url}/chat/completions", json=payload)
        if r.status_code >= 400:
            raise daily_quota_error(r) or self._error(r)
        data = r.json()
        choice = (data.get("choices") or [{}])[0]
        content = from_openai_message(choice.get("message") or {})
        finish = choice.get("finish_reason")
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else \
            ("max_tokens" if finish == "length" else "refusal" if finish == "content_filter" else "end_turn")
        usage = data.get("usage") or {}
        return Reply(content=content, stop_reason=stop, model=data.get("model", model),
                     input_tokens=usage.get("prompt_tokens", 0) or 0,
                     output_tokens=usage.get("completion_tokens", 0) or 0, cost=0.0)   # cost not tracked

    async def list_models(self) -> list[str]:
        async with self._client(timeout=30) as c:
            r = await c.get(f"{self.base_url}/models")
        if r.status_code >= 400:
            raise self._error(r)
        data = r.json()
        items = data.get("data", data if isinstance(data, list) else [])
        return sorted({(m.get("id") or m.get("name", "")).removeprefix("models/") for m in items if isinstance(m, dict)}
                      - {""})


class OllamaLLM(OpenAICompatLLM):
    """Ollama's own /api/chat, so we can raise the context window (its OpenAI endpoint is stuck at the
    model's default, often 4096 tokens, which is smaller than an agent's instructions)."""
    NUM_CTX = 16384
    _gate = None

    async def respond(self, *, model: str, effort: str, system: str, tools: list[dict], messages: list[dict],
                      web_search: bool = False) -> Reply:
        import uuid
        msgs = []
        for m in to_openai_messages(system, messages):
            m = dict(m)
            if m.get("tool_calls"):
                m["tool_calls"] = [{"function": {"name": c["function"]["name"],
                                                 "arguments": _json.loads(c["function"]["arguments"] or "{}")}}
                                   for c in m["tool_calls"]]
            if m.get("content") is None:
                m["content"] = ""
            m.pop("tool_call_id", None)
            msgs.append(m)
        payload = {"model": model, "messages": msgs, "stream": False, "options": {"num_ctx": self.NUM_CTX}}
        if tools:
            payload["tools"] = to_openai_tools(tools)
        root = self.base_url.removesuffix("/v1")
        loop = asyncio.get_running_loop()
        if OllamaLLM._gate is None or OllamaLLM._gate[0] is not loop:
            OllamaLLM._gate = (loop, asyncio.Semaphore(1))
        async with OllamaLLM._gate[1]:       # one local request at a time; the others wait their turn
            async with self._client(timeout=900) as c:   # local models on a laptop can be slow
                r = await c.post(f"{root}/api/chat", json=payload)
        if r.status_code >= 400:
            raise self._error(r)
        data = r.json()
        msg = data.get("message") or {}
        content = []
        if msg.get("content"):
            content.append({"type": "text", "text": msg["content"]})
        for call in msg.get("tool_calls") or []:
            fn = call.get("function", {})
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = _json.loads(args)
                except _json.JSONDecodeError:
                    args = {}
            content.append({"type": "tool_use", "id": f"call_{uuid.uuid4().hex[:12]}", "name": fn.get("name", ""),
                            "input": args if isinstance(args, dict) else {}})
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else             ("max_tokens" if data.get("done_reason") == "length" else "end_turn")
        return Reply(content=content, stop_reason=stop, model=model,
                     input_tokens=data.get("prompt_eval_count", 0) or 0,
                     output_tokens=data.get("eval_count", 0) or 0, cost=0.0)


SMALL_TPM = {"groq", "cerebras"}
# Free Gemini models, each with its own daily allowance (checked Dec 2026). Tried in this order after the chosen one.
GEMINI_FREE_CHAIN = ["gemini-3.1-flash-lite", "gemini-3.5-flash-lite", "gemini-3-flash-preview", "gemini-3.6-flash",
                     "gemini-3.5-flash", "gemini-2.5-flash"]


class Router:
    """Sends each request to the right provider, using keys saved in the app (or .env)."""
    def __init__(self, db, transport: httpx.AsyncBaseTransport | None = None):
        self.db = db
        self.transport = transport
        self._claude: dict[str, ClaudeLLM] = {}
        self._exhausted: dict[str, float] = {}     # gemini model -> time its free daily allowance resets

    def client_for(self, pid: str):
        from .providers import provider, needs_key
        p = provider(pid)
        key, _ = self.db.api_key(pid)
        if needs_key(pid) and not key:
            raise ProviderError(f"No API key saved for {p['name']}. Add it on the Models page.")
        if p["kind"] == "anthropic":
            if key not in self._claude:
                self._claude[key] = ClaudeLLM(key)
            return self._claude[key]
        url = self.db.base_url(pid)
        if not url:
            raise ProviderError(f"No base URL set for {p['name']}. Add it on the Models page.")
        cls = OllamaLLM if pid == "ollama" else OpenAICompatLLM
        client = cls(url, key, self.transport)
        if pid in SMALL_TPM:
            client.max_tokens = 2500      # Groq/Cerebras free tiers count max_tokens against an ~8k tokens/minute limit
        return client

    async def respond(self, *, provider: str = "anthropic", **kw) -> Reply:
        if provider != "gemini":
            return await self.client_for(provider).respond(**kw)
        return await self._gemini_with_fallback(**kw)

    async def _gemini_with_fallback(self, *, model: str, **kw) -> Reply:
        """Google's free plan gives each model its own small daily allowance. When one model's allowance is
        used up (or it stays busy), move on to the next free model instead of stopping the task."""
        import time
        client = self.client_for("gemini")
        try:
            order = _json.loads(self.db.setting("gemini_order") or "null") or GEMINI_FREE_CHAIN
        except (ValueError, AttributeError):
            order = GEMINI_FREE_CHAIN
        chain = [model] + [m for m in order if m != model]
        now = time.time()
        soonest, last = None, None
        for m in chain:
            until = self._exhausted.get(m, 0)
            if until > now:
                soonest = until if soonest is None else min(soonest, until)
                continue
            try:
                return await client.respond(model=m, **kw)
            except QuotaExhausted as e:
                self._exhausted[m] = now + e.retry_after
                soonest = self._exhausted[m] if soonest is None else min(soonest, self._exhausted[m])
                last = e
            except ProviderError as e:
                if e.status not in (503, 404):     # busy or retired: try the next model; anything else is real
                    raise
                last = e
        if soonest is not None:
            raise QuotaExhausted("every free Gemini model has used today's allowance", max(soonest - now, 60))
        raise last or ProviderError("no Gemini model available")

    async def list_models(self, pid: str) -> list[str]:
        client = self.client_for(pid)
        if isinstance(client, ClaudeLLM):
            return sorted([m.id async for m in client.client.models.list()])
        return await client.list_models()
