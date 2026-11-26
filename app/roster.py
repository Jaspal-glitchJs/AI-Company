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
    """Insert any missing agents; never overwrites user overrides or notes."""
    for r in roles().values():
        db.x(
            "INSERT INTO agents(id, slug, title, department, tier, phase, reports_to, model_tier)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET slug=excluded.slug, title=excluded.title,"
            " department=excluded.department, tier=excluded.tier, phase=excluded.phase,"
            " reports_to=excluded.reports_to, model_tier=excluded.model_tier",
            (r["id"], r["slug"], r["title"], r["department"], r["tier"], r["phase"], r["reports_to"],
             r["model_tier"]))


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


def model_for(agent: dict) -> tuple[str, str]:
    """(model id, effort) for an agent row, honouring a per-agent override."""
    tier = agent["model_tier"]
    override = agent.get("model_override")
    if override in MODELS:
        tier = override
    return MODELS[tier], EFFORT[tier]
