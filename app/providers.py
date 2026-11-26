"""AI providers the agents can use. Claude goes through the official Anthropic SDK; the others speak the
OpenAI-compatible chat-completions API (with function calling), so one adapter covers them all.

Model names change often, so the app asks each provider for its live model list ("Load models") instead of
hard-coding them. `suggested` is only a starting hint.
"""
from __future__ import annotations

PROVIDERS: list[dict] = [
    {"id": "anthropic", "name": "Claude (Anthropic)", "kind": "anthropic", "base_url": None,
     "env": "ANTHROPIC_API_KEY", "key_url": "https://console.anthropic.com/settings/keys", "free": False,
     "note": "Best quality for agent work. Web search and daily-cap cost tracking work fully here.",
     "suggested": ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]},
    {"id": "openai", "name": "ChatGPT (OpenAI)", "kind": "openai", "base_url": "https://api.openai.com/v1",
     "env": "OPENAI_API_KEY", "key_url": "https://platform.openai.com/api-keys", "free": False,
     "note": "Paid. Pick a model that supports tool/function calling.", "suggested": []},
    {"id": "gemini", "name": "Google Gemini", "kind": "openai",
     "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
     "env": "GEMINI_API_KEY", "key_url": "https://aistudio.google.com/apikey", "free": True,
     "note": "Has a free tier (low limits; free-tier data may be used by Google, so avoid client data).",
     "suggested": []},
    {"id": "nvidia", "name": "NVIDIA NIM", "kind": "openai", "base_url": "https://integrate.api.nvidia.com/v1",
     "env": "NVIDIA_API_KEY", "key_url": "https://build.nvidia.com", "free": True,
     "note": "Free developer credits for many open models (Llama, Qwen, DeepSeek, Nemotron...).",
     "suggested": []},
    {"id": "groq", "name": "Groq", "kind": "openai", "base_url": "https://api.groq.com/openai/v1",
     "env": "GROQ_API_KEY", "key_url": "https://console.groq.com/keys", "free": True,
     "note": "Free plan, very fast, but small per-minute limits.", "suggested": []},
    {"id": "openrouter", "name": "OpenRouter", "kind": "openai", "base_url": "https://openrouter.ai/api/v1",
     "env": "OPENROUTER_API_KEY", "key_url": "https://openrouter.ai/keys", "free": True,
     "note": "One key for hundreds of models. Models ending in ':free' cost nothing (daily limits apply).",
     "suggested": []},
    {"id": "cerebras", "name": "Cerebras", "kind": "openai", "base_url": "https://api.cerebras.ai/v1",
     "env": "CEREBRAS_API_KEY", "key_url": "https://cloud.cerebras.ai", "free": True,
     "note": "Free tier with generous token limits on open models.", "suggested": []},
    {"id": "mistral", "name": "Mistral", "kind": "openai", "base_url": "https://api.mistral.ai/v1",
     "env": "MISTRAL_API_KEY", "key_url": "https://console.mistral.ai/api-keys", "free": False,
     "note": "API access needs a paid/experiment plan.", "suggested": []},
    {"id": "deepseek", "name": "DeepSeek", "kind": "openai", "base_url": "https://api.deepseek.com/v1",
     "env": "DEEPSEEK_API_KEY", "key_url": "https://platform.deepseek.com/api_keys", "free": False,
     "note": "Low-cost paid API.", "suggested": []},
    {"id": "xai", "name": "xAI Grok", "kind": "openai", "base_url": "https://api.x.ai/v1",
     "env": "XAI_API_KEY", "key_url": "https://console.x.ai", "free": False, "note": "Paid.", "suggested": []},
    {"id": "together", "name": "Together AI", "kind": "openai", "base_url": "https://api.together.xyz/v1",
     "env": "TOGETHER_API_KEY", "key_url": "https://api.together.ai/settings/api-keys", "free": False,
     "note": "Many open models, paid per use.", "suggested": []},
    {"id": "ollama", "name": "Ollama (on this PC, free)", "kind": "openai", "base_url": "http://localhost:11434/v1",
     "env": None, "key_url": "https://ollama.com/download", "free": True, "needs_key": False,
     "note": "Runs open models on your own computer. No key needed, but needs a strong PC and is slow.",
     "suggested": []},
    {"id": "custom", "name": "Other (OpenAI-compatible)", "kind": "openai", "base_url": "",
     "env": None, "key_url": None, "free": None, "custom_url": True,
     "note": "Any service with an OpenAI-compatible API: enter its base URL (ending in /v1) and key.",
     "suggested": []},
]
BY_ID = {p["id"]: p for p in PROVIDERS}

# Old per-agent overrides ("opus"/"sonnet"/"haiku") keep working.
CLAUDE_TIERS = {"opus": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "haiku": "claude-haiku-5-5"}


def provider(pid: str) -> dict:
    if pid not in BY_ID:
        raise KeyError(f"Unknown provider '{pid}'")
    return BY_ID[pid]


def needs_key(pid: str) -> bool:
    return BY_ID[pid].get("needs_key", True)


def parse_model_ref(ref: str | None) -> tuple[str, str] | None:
    """'provider:model' -> (provider, model). Model ids may themselves contain ':' (e.g. OpenRouter ':free')."""
    if not ref:
        return None
    if ref in CLAUDE_TIERS:
        return "anthropic", CLAUDE_TIERS[ref]
    pid, sep, model = ref.partition(":")
    if not sep or pid not in BY_ID or not model.strip():
        return None
    return pid, model.strip()
