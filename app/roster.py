"""The 100-role roster: loads company/roles.json, seeds the DB, answers org-chart questions."""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from .db import DB, ROOT

ROLES_FILE = ROOT / "company" / "roles.json"

MODELS = {
    "opus": "claude-opus-5-5",
    "sonnet": "claude-sonnet-5-5",
    "haiku": "claude-haiku-5-5",
}
EFFORT = {"opus": "high", "sonnet": "medium", "haiku": "low"}


@lru_cache(maxsize=1)
def roles() -> dict[int, dict]:
    data = json.loads(Path(ROLES_FILE).read_text(encoding="utf-8"))
    return {r["id"]: r for r in data}


def role(agent_id: int) -> dict:
    return roles()[agent_id]


def seed(db: DB) -> None:
    """Insert or refresh all agents in one statement; never touches user overrides, notes or enabled flags."""
    rows = [(r["id"], r["slug"], r["title"], r["department"], r["tier"], r["phase"], r["reports_to"], r["model_tier"])
            for r in roles().values()]
    values = ", ".join(["(?, ?, ?, ?, ?, ?, ?, ?)"] * len(rows))
    db.x("INSERT INTO agents(id, slug, title, department, tier, phase, reports_to, model_tier) VALUES " + values +
         " ON CONFLICT(id) DO UPDATE SET slug=excluded.slug, title=excluded.title,"
         " department=excluded.department, tier=excluded.tier, phase=excluded.phase,"
         " reports_to=excluded.reports_to, model_tier=excluded.model_tier",
         tuple(v for row in rows for v in row))


def direct_reports(agent_id: int) -> list[int]:
    return [r["id"] for r in roles().values() if r["reports_to"] == agent_id]


def subordinates(agent_id: int) -> list[int]:
    """Everyone below this agent in the org chart (depth-first)."""
    out: list[int] = []
    stack = direct_reports(agent_id)
    while stack:
        a = stack.pop(0)
        out.append(a)
        stack.extend(direct_reports(a))
    return out


def chain_of_command(agent_id: int) -> list[int]:
    out, cur = [], role(agent_id)["reports_to"]
    while cur is not None:
        out.append(cur)
        cur = role(cur)["reports_to"]
    return out


# Agents that keep a stronger model even in economy mode: the CEO and the owner's assistant.
ECONOMY_KEEP_SONNET = {1, 101}
COST_MODES = ("economy", "balanced", "single", "mix")
# single = one chosen model ("default_model") for everyone
# mix    = the CEO and the owner's assistant on Claude Sonnet, everyone else on "team_model" (e.g. a free local model)


def model_for(agent: dict, mode: str = "balanced") -> tuple[str, str]:
    """(model id, effort) for an agent row.

    balanced: the blueprint tiers (executives Opus, specialists Sonnet, juniors Haiku).
    economy:  Haiku for everyone except the CEO and the owner's assistant (Sonnet).
    A per-agent override always wins.
    """
    tier = agent["model_tier"]
    if mode == "economy":
        tier = "sonnet" if agent["id"] in ECONOMY_KEEP_SONNET else "haiku"
    override = agent.get("model_override")
    if override in MODELS:
        tier = override
    effort = EFFORT[tier]
    if mode == "economy" and tier == "haiku" and agent["model_tier"] != "haiku":
        effort = "medium"   # specialists moved down to Haiku think a little harder
    return MODELS[tier], effort


def _claude_effort(model: str) -> str:
    return "high" if "opus" in model else "low" if "haiku" in model else "medium"


def resolve_model(agent: dict, db) -> tuple[str, str, str]:
    """(provider, model, effort) for an agent.

    Order: the agent's own override ("provider:model" or opus/sonnet/haiku) > "single" mode's default model >
    the Claude economy/balanced tiers.
    """
    from .providers import parse_model_ref
    ref = parse_model_ref(agent.get("model_override"))
    if ref:
        return ref[0], ref[1], _claude_effort(ref[1]) if ref[0] == "anthropic" else "medium"
    mode = db.setting("cost_mode")
    if mode == "mix":
        ref = parse_model_ref(db.setting("team_model"))
        if not ref or (agent["id"] in ECONOMY_KEEP_SONNET and db.setting("leaders_free") != "true"):
            return "anthropic", MODELS["sonnet"], EFFORT["sonnet"]
        return ref[0], ref[1], _claude_effort(ref[1]) if ref[0] == "anthropic" else "medium"
    if mode == "single":
        ref = parse_model_ref(db.setting("default_model"))
        if ref:
            return ref[0], ref[1], _claude_effort(ref[1]) if ref[0] == "anthropic" else "medium"
        mode = "economy"
    model, effort = model_for({**agent, "model_override": None}, mode)
    return "anthropic", model, effort
