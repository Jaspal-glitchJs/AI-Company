"""Company settings tools for the Free AI Scouts (and the technology team).

A built-in connection ("builtin://company") on the Apps page, so the usual rules apply:
  - looking at the setup and testing a free model runs straight away;
  - changing the team model, the Gemini order or how often agents work needs approval, which the CEO gives
    (the owner is not asked) when "The CEO handles reviews" is on.
Only free providers whose key is already saved can be chosen, so a change can never add cost, new accounts
or new software.
"""
from __future__ import annotations

import json

from .providers import BY_ID, parse_model_ref

COMPANY_URL = "builtin://company"
SCOUT_DEPTS = ["Technology, Data, AI & Cybersecurity"]


def _obj(props: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": props, "required": required or []}


TOOLS = [
    {"name": "GET_FREE_SETUP", "annotations": {"readOnlyHint": True},
     "description": "The firm's current AI setup: team model, free providers with saved keys, Gemini fallback order, "
                    "how often agents work, and today's quota waits, failures and finished tasks.",
     "input_schema": _obj({})},
    {"name": "LIST_FREE_MODELS", "annotations": {"readOnlyHint": True},
     "description": "List the models a free provider offers right now (provider id, e.g. 'groq', 'gemini', "
                    "'openrouter'). Use these exact names with TEST_FREE_MODEL; don't guess names.",
     "input_schema": _obj({"provider": {"type": "string"}}, ["provider"])},
    {"name": "TEST_FREE_MODEL", "annotations": {"readOnlyHint": True},
     "description": "Send one short test request to a free model ('provider:model', e.g. 'groq:qwen/qwen3.8-27b') "
                    "and report whether it answered and how fast. Uses a little free quota.",
     "input_schema": _obj({"model": {"type": "string"}}, ["model"])},
    {"name": "SET_TEAM_MODEL",
     "description": "Switch the free model every team agent uses ('provider:model'). Only free providers with a saved "
                    "key. Needs approval.",
     "input_schema": _obj({"model": {"type": "string"}, "reason": {"type": "string"}}, ["model", "reason"])},
    {"name": "SET_GEMINI_ORDER",
     "description": "Change the order of free Gemini models tried when one runs out of its daily allowance. Needs approval.",
     "input_schema": _obj({"models": {"type": "array", "items": {"type": "string"}}, "reason": {"type": "string"}},
                          ["models", "reason"])},
    {"name": "SET_SESSION_HOURS",
     "description": "How many hours between work sessions for every agent (24 = once a day, 6 = four times a day). "
                    "More sessions use more free quota. Needs approval.",
     "input_schema": _obj({"hours": {"type": "integer"}, "reason": {"type": "string"}}, ["hours", "reason"])},
]


def free_providers_with_keys(db) -> list[str]:
    from .providers import needs_key
    return [pid for pid, p in BY_ID.items() if p.get("free") and (not needs_key(pid) or db.api_key(pid)[0])]


class CompanyTools:
    def __init__(self, db, llm):
        self.db, self.llm = db, llm

    async def call(self, tool: str, a: dict) -> tuple[str, bool]:
        db = self.db
        if tool == "GET_FREE_SETUP":
            from .llm import GEMINI_FREE_CHAIN
            today = db.q("SELECT status, COUNT(*) n FROM tasks WHERE substr(created_at,1,10)=date('now') GROUP BY status")
            waits = db.q("SELECT COUNT(*) n FROM events WHERE kind='retry' AND message LIKE '%daily limit%' "
                         "AND substr(ts,1,10)=date('now')")[0]["n"]
            return json.dumps({
                "cost_mode": db.setting("cost_mode"), "team_model": db.setting("team_model"),
                "ceo_and_assistant_free": db.setting("leaders_free") == "true",
                "free_providers_with_keys": free_providers_with_keys(db),
                "gemini_order": json.loads(db.setting("gemini_order") or "null") or GEMINI_FREE_CHAIN,
                "session_every_hours": int(db.setting("session_hours") or 24),
                "agents_working_at_once": int(db.setting("concurrency") or 2),
                "today_tasks_by_status": {r["status"]: r["n"] for r in today}, "today_daily_limit_waits": waits,
            }, indent=1), False
        if tool == "LIST_FREE_MODELS":
            pid = str(a.get("provider", "")).strip().lower()
            if pid not in free_providers_with_keys(db):
                return f"'{pid}' is not a free provider with a saved key: {', '.join(free_providers_with_keys(db))}", True
            try:
                models = await self.llm.list_models(pid)
            except Exception as e:
                return f"Could not list {pid} models: {str(e)[:200]}", True
            if pid == "openrouter":
                models = [m for m in models if m.endswith(":free")] or models
            return f"{pid} models ({len(models)}): " + ", ".join(models[:150]), False
        if tool == "TEST_FREE_MODEL":
            ok, msg = self._check_ref(a.get("model", ""))
            if not ok:
                return msg, True
            prov, model = parse_model_ref(a["model"])
            import time
            t = time.time()
            try:
                r = await self.llm.respond(provider=prov, model=model, effort="low", system="Answer in one word.",
                                           tools=[], messages=[{"role": "user", "content": "Say OK."}])
            except Exception as e:
                return f"{a['model']} failed: {str(e)[:300]}", True
            text = " ".join(b.get("text", "") for b in r.content if b.get("type") == "text").strip()
            return f"{a['model']} answered '{text[:40]}' in {time.time() - t:.1f}s.", False
        if tool == "SET_TEAM_MODEL":
            ok, msg = self._check_ref(a.get("model", ""))
            if not ok:
                return msg, True
            old = db.setting("team_model")
            db.set_setting("team_model", a["model"])
            db.event(None, None, "system", f"Team model changed {old} -> {a['model']}: {a.get('reason', '')[:200]}")
            return f"Team model is now {a['model']} (was {old}).", False
        if tool == "SET_GEMINI_ORDER":
            models = [str(m).strip() for m in a.get("models") or [] if str(m).strip().startswith("gemini")][:10]
            if not models:
                return "Give a list of Gemini model names.", True
            db.set_setting("gemini_order", json.dumps(models))
            db.event(None, None, "system", f"Gemini order changed: {', '.join(models)}")
            return "Gemini order saved: " + ", ".join(models), False
        if tool == "SET_SESSION_HOURS":
            h = int(a.get("hours") or 0)
            if h not in (2, 3, 4, 6, 8, 12, 24):
                return "hours must be 2, 3, 4, 6, 8, 12 or 24", True
            db.set_setting("session_hours", str(h))
            db.event(None, None, "system", f"Agents now work every {h} hours: {a.get('reason', '')[:200]}")
            return f"Agents now start a work session every {h} hours.", False
        return f"Unknown tool {tool}", True

    def _check_ref(self, ref: str) -> tuple[bool, str]:
        pr = parse_model_ref(ref)
        if not pr:
            return False, "Model must look like 'provider:model'."
        if pr[0] not in free_providers_with_keys(self.db):
            return False, (f"'{pr[0]}' is not a free provider with a saved key. Free providers ready now: "
                           f"{', '.join(free_providers_with_keys(self.db))}. Ask the owner to add a key for others.")
        return True, ""
