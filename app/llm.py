"""Thin wrapper around the Anthropic SDK so the runtime works on plain dicts (and tests can fake it)."""
from __future__ import annotations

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


@dataclass
class Reply:
    content: list[dict]
    stop_reason: str
    model: str
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write: int = 0
    cache_read: int = 0
    stop_details: dict | None = None
    cost: float = field(default=0.0)

    def compute_cost(self) -> float:
        p_in, p_out, p_read = PRICES.get(self.model, PRICES["claude-opus-5-5"])
        self.cost = (self.input_tokens * p_in + self.cache_write * p_in * 1.25 + self.cache_read * p_read
                     + self.output_tokens * p_out) / 1_000_000
        return self.cost


def api_configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


class ClaudeLLM:
    def __init__(self):
        self.client = anthropic.AsyncAnthropic(max_retries=4)

    async def respond(self, *, model: str, effort: str, system: str, tools: list[dict],
                      messages: list[dict]) -> Reply:
        kwargs = dict(
            model=model,
            max_tokens=32000,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            tools=tools,
            tool_choice={"type": "auto"},
            messages=messages,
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
        )
        reply.compute_cost()
        return reply
