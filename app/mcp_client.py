"""Minimal MCP client (streamable HTTP, JSON-RPC 2.0) on httpx.

Enough for app hubs like Composio or Zapier: initialize, list tools, call a tool. Pure Python on purpose
(the official SDK pulls in Windows DLLs that this PC's security policy may block).
"""
from __future__ import annotations

import itertools
import json

import httpx

PROTOCOL_VERSION = "2025-06-18"
RESULT_LIMIT = 8000


class MCPError(Exception):
    pass


def _parse(resp: httpx.Response, want_id: int) -> dict:
    """A response is either plain JSON or an SSE stream of `data:` lines; return the message for our id."""
    ctype = resp.headers.get("content-type", "")
    if "text/event-stream" in ctype:
        messages = []
        data_lines: list[str] = []
        for line in resp.text.splitlines() + [""]:
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            elif not line.strip() and data_lines:
                try:
                    messages.append(json.loads("\n".join(data_lines)))
                except json.JSONDecodeError:
                    pass
                data_lines = []
    else:
        body = resp.json() if resp.content else {}
        messages = body if isinstance(body, list) else [body]
    for m in messages:
        if isinstance(m, dict) and m.get("id") == want_id:
            if "error" in m:
                err = m["error"]
                raise MCPError(err.get("message", str(err)) if isinstance(err, dict) else str(err))
            return m.get("result") or {}
    raise MCPError("The app hub sent no answer for this request")


def flatten_result(result: dict) -> tuple[str, bool]:
    """MCP tool result -> (text for the agent, is_error)."""
    parts = []
    for c in result.get("content") or []:
        if c.get("type") == "text":
            parts.append(c.get("text", ""))
        elif c.get("type") == "resource":
            r = c.get("resource") or {}
            parts.append(r.get("text") or f"[resource {r.get('uri', '')}]")
        else:
            parts.append(f"[{c.get('type', 'content')} omitted]")
    if not parts and result.get("structuredContent") is not None:
        parts.append(json.dumps(result["structuredContent"], ensure_ascii=False))
    text = "\n".join(p for p in parts if p).strip() or "(no output)"
    if len(text) > RESULT_LIMIT:
        text = text[:RESULT_LIMIT] + f"\n[...truncated, {len(text) - RESULT_LIMIT} more characters]"
    return text, bool(result.get("isError"))


class MCPClient:
    def __init__(self, url: str, headers: dict | None = None, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 300):
        self.url = url
        self.headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                        **(headers or {})}
        self.transport = transport
        self.timeout = timeout
        self.session_id: str | None = None
        self._ids = itertools.count(1)

    async def __aenter__(self) -> "MCPClient":
        self.http = httpx.AsyncClient(timeout=self.timeout, transport=self.transport)
        await self._initialize()
        return self

    async def __aexit__(self, *exc) -> None:
        if self.session_id:
            try:
                await self.http.delete(self.url, headers=self._headers())
            except Exception:
                pass
        await self.http.aclose()

    def _headers(self) -> dict:
        h = dict(self.headers)
        if self.session_id:
            h["Mcp-Session-Id"] = self.session_id
        return h

    async def _post(self, payload: dict) -> httpx.Response:
        r = await self.http.post(self.url, json=payload, headers=self._headers())
        if r.status_code in (401, 403):
            raise MCPError(f"The app hub refused the key (HTTP {r.status_code}). Check the URL and API key.")
        if r.status_code == 404 and self.session_id:
            raise MCPError("The app hub session expired. Try again.")
        if r.status_code >= 400:
            raise MCPError(f"App hub error HTTP {r.status_code}: {r.text[:300]}")
        return r

    async def request(self, method: str, params: dict | None = None) -> dict:
        rid = next(self._ids)
        r = await self._post({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        return _parse(r, rid)

    async def notify(self, method: str, params: dict | None = None) -> None:
        await self._post({"jsonrpc": "2.0", "method": method, "params": params or {}})

    async def _initialize(self) -> None:
        rid = next(self._ids)
        r = await self._post({"jsonrpc": "2.0", "id": rid, "method": "initialize", "params": {
            "protocolVersion": PROTOCOL_VERSION, "capabilities": {},
            "clientInfo": {"name": "ai-company", "version": "1.0"}}})
        self.session_id = r.headers.get("mcp-session-id") or self.session_id
        self.server_info = _parse(r, rid)
        await self.notify("notifications/initialized")

    async def list_tools(self) -> list[dict]:
        tools, cursor = [], None
        for _ in range(20):   # pagination guard
            res = await self.request("tools/list", {"cursor": cursor} if cursor else {})
            tools += res.get("tools") or []
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return tools

    async def call_tool(self, name: str, arguments: dict) -> tuple[str, bool]:
        return flatten_result(await self.request("tools/call", {"name": name, "arguments": arguments or {}}))
