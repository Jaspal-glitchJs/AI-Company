"""App-hub connections (Composio, Zapier, any MCP server): storage, tool rules, who may use what.

Every external tool has a rule:
  allowed  - runs immediately (reading data)
  approval - waits for the owner to approve in the dashboard (send, post, create, update, delete, pay...)
  blocked  - never runs
"""
from __future__ import annotations

import json
import re

from .db import DB, now

RULES = ("allowed", "approval", "blocked")
READ_PREFIXES = ("GET", "LIST", "SEARCH", "FIND", "FETCH", "READ", "RETRIEVE", "DESCRIBE", "LOOKUP", "QUERY",
                 "COUNT", "CHECK", "VIEW", "SHOW", "EXPORT", "DOWNLOAD")
READ_WORDS = re.compile(r"(^|_)(" + "|".join(READ_PREFIXES) + r")(_|$)")
WRITE_WORDS = re.compile(r"(^|_)(SEND|POST|CREATE|UPDATE|DELETE|REMOVE|PUBLISH|UPLOAD|PAY|CHARGE|REFUND|TRANSFER|"
                         r"ADD|INSERT|EDIT|MODIFY|PATCH|PUT|SET|REPLY|FORWARD|SHARE|INVITE|ARCHIVE|MOVE|"
                         r"APPROVE|SUBMIT|EXECUTE|RUN|TRIGGER|SCHEDULE|CANCEL|VOID|WRITE)(_|$)")
BLOCKED_META = {"COMPOSIO_REMOTE_WORKBENCH", "COMPOSIO_REMOTE_BASH_TOOL", "COMPOSIO_REMOTE_BASH", "COMPOSIO_WORKBENCH"}
MULTI_EXECUTE = {"COMPOSIO_MULTI_EXECUTE_TOOL", "EXECUTE_ZAPIER_WRITE_ACTION"}
SAFE_META = {"COMPOSIO_SEARCH_TOOLS", "COMPOSIO_GET_TOOL_SCHEMAS", "COMPOSIO_MANAGE_CONNECTIONS",
             "COMPOSIO_WAIT_FOR_CONNECTIONS", "COMPOSIO_CHECK_ACTIVE_CONNECTION", "DISCOVER_ZAPIER_ACTIONS",
             "LIST_ZAPIER_CONNECTIONS", "EXECUTE_ZAPIER_READ_ACTION", "GET_CONFIGURATION_URL"}

ALL_DEPTS = ["Executive Leadership", "Marketing", "Sales & Business Development",
             "Revenue Operations & Client Success", "Accounting & Bookkeeping Services", "Tax Services",
             "Financial Services & Advisory", "Quality, Risk, Compliance & Legal",
             "Technology, Data, AI & Cybersecurity", "People, Talent & Learning",
             "Corporate Operations & Internal Finance"]
APP_DEPTS = [  # (keywords in tool names, departments that get them by default)
    (("LINKEDIN", "FACEBOOK", "INSTAGRAM", "TIKTOK", "TWITTER", "YOUTUBE", "CANVA", "BUFFER"),
     ["Marketing", "Executive Leadership"]),
    (("QUICKBOOKS", "XERO", "SAGE", "FRESHBOOKS", "ZOHO_BOOKS", "STRIPE", "BILL"),
     ["Accounting & Bookkeeping Services", "Tax Services", "Financial Services & Advisory",
      "Corporate Operations & Internal Finance", "Executive Leadership"]),
    (("HUBSPOT", "SALESFORCE", "PIPEDRIVE", "APOLLO"),
     ["Sales & Business Development", "Revenue Operations & Client Success", "Marketing", "Executive Leadership"]),
]


def default_rule(tool: dict) -> str:
    name = (tool.get("name") or "").upper()
    ann = tool.get("annotations") or {}
    if name in BLOCKED_META or "BASH" in name or "WORKBENCH" in name or "SANDBOX" in name:
        return "blocked"
    if name in SAFE_META:
        return "allowed"
    if name in MULTI_EXECUTE:
        return "approval"           # inspected per call; any write inside needs approval
    if ann.get("readOnlyHint") is True:
        return "allowed"
    if ann.get("destructiveHint") is True:
        return "approval"
    if READ_WORDS.search(name) and not WRITE_WORDS.search(name):
        return "allowed"
    return "approval"               # unsure -> ask the owner


def inner_slugs(arguments: dict) -> list[str]:
    items = arguments.get("tools") or arguments.get("actions") or []
    slugs = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict):
            slugs.append(str(it.get("tool_slug") or it.get("slug") or it.get("action") or it.get("name") or ""))
    for key in ("tool_slug", "action", "action_name", "entity", "endpoint"):
        if arguments.get(key):
            slugs.append(str(arguments[key]))
    return slugs


OWNER_ONLY = re.compile(r"PAY|TRANSFER|REFUND|DELETE|REMOVE|TRASH|PAYROLL|CHARGE|WITHDRAW|VOID|PURCHASE")


def owner_only(tool: str, arguments: dict) -> bool:
    """Money movement and deletions are never decided by an agent, not even the CEO."""
    from .accounting import destructive_args
    return destructive_args(arguments or {}) or         any(OWNER_ONLY.search(s.upper()) for s in [tool, *inner_slugs(arguments or {})])


def inner_slug_rule(arguments: dict) -> str:
    """For multi-execute meta-tools: 'allowed' only if every inner tool slug is clearly read-only."""
    slugs = inner_slugs(arguments)
    if not slugs:
        return "approval"
    return "allowed" if all(default_rule({"name": s}) == "allowed" for s in slugs) else "approval"


def default_departments(tools: list[dict]) -> list[str]:
    names = " ".join((t.get("name") or "").upper() for t in tools)
    depts: set[str] = set()
    matched = False
    for keys, ds in APP_DEPTS:
        if any(k in names for k in keys):
            depts.update(ds)
            matched = True
    if not matched or any(k in names for k in ("GMAIL", "OUTLOOK", "GOOGLEDRIVE", "GOOGLE_DRIVE", "DRIVE",
                                               "SHEETS", "DOCS", "CALENDAR", "SLACK", "NOTION", "COMPOSIO_")):
        return list(ALL_DEPTS)
    return [d for d in ALL_DEPTS if d in depts]


def safe_name(conn_name: str, tool: str) -> str:
    prefix = re.sub(r"[^a-zA-Z0-9]", "", conn_name)[:12] or "app"
    return re.sub(r"[^a-zA-Z0-9_-]", "_", f"{prefix}__{tool}")[:64]


def mask_headers(headers: dict) -> dict:
    out = {}
    for k, v in headers.items():
        v = str(v)
        out[k] = ("••••" + v[-4:]) if len(v) > 8 else "••••"
    return out


class Connections:
    def __init__(self, db: DB):
        self.db = db

    # ---- storage -------------------------------------------------------
    def all(self) -> list[dict]:
        return [self._decode(r) for r in self.db.q("SELECT * FROM connections ORDER BY id")]

    def get(self, cid: int) -> dict | None:
        r = self.db.one("SELECT * FROM connections WHERE id=?", (cid,))
        return self._decode(r) if r else None

    @staticmethod
    def _decode(r: dict) -> dict:
        r = dict(r)
        for k, default in (("headers_json", {}), ("departments_json", []), ("tool_rules_json", {}),
                           ("tools_cache_json", [])):
            r[k[:-5]] = json.loads(r.pop(k) or json.dumps(default))
        r["enabled"] = bool(r["enabled"])
        return r

    def create(self, name: str, url: str, headers: dict) -> int:
        return self.db.insert(
            "INSERT INTO connections(name, url, headers_json, enabled, departments_json, tool_rules_json, "
            "tools_cache_json, updated_at) VALUES (?, ?, ?, 1, '[]', '{}', '[]', ?)",
            (name, url, json.dumps(headers), now()))

    def update(self, cid: int, **fields) -> None:
        cols, vals = [], []
        for k, v in fields.items():
            if k in ("headers", "departments", "tool_rules", "tools_cache"):
                k, v = k + "_json", json.dumps(v)
            if k == "enabled":
                v = int(bool(v))
            cols.append(f"{k}=?")
            vals.append(v)
        cols.append("updated_at=?")
        vals.append(now())
        self.db.x(f"UPDATE connections SET {', '.join(cols)} WHERE id=?", (*vals, cid))

    def delete(self, cid: int) -> None:
        self.db.x("DELETE FROM connections WHERE id=?", (cid,))

    def store_tools(self, cid: int, tools: list[dict], first_time: bool) -> None:
        conn = self.get(cid)
        rules = dict(conn["tool_rules"])
        for t in tools:                      # keep the owner's choices; add defaults for new tools
            rules.setdefault(t["name"], default_rule(t))
        fields = {"tools_cache": [{"name": t["name"], "description": (t.get("description") or "")[:1000],
                                   "input_schema": t.get("inputSchema") or t.get("input_schema")
                                   or {"type": "object", "properties": {}},
                                   "annotations": t.get("annotations") or {}} for t in tools],
                  "tool_rules": rules}
        if first_time or not conn["departments"]:
            fields["departments"] = default_departments(tools)
        self.update(cid, **fields)

    # ---- what an agent may use ----------------------------------------
    def tools_for_department(self, department: str) -> list[dict]:
        """Agent-facing tool definitions + routing info for every enabled, non-blocked tool."""
        out = []
        for c in self.all():
            if not c["enabled"] or department not in c["departments"]:
                continue
            for t in c["tools_cache"]:
                rule = c["tool_rules"].get(t["name"], "approval")
                if rule == "blocked":
                    continue
                schema = t["input_schema"] if isinstance(t["input_schema"], dict) else {"type": "object"}
                schema = {**schema, "type": "object"}
                note = " [Needs owner approval before it runs.]" if rule == "approval" else ""
                out.append({"name": safe_name(c["name"], t["name"]),
                            "description": f"{c['name']}: {t['description'] or t['name']}"[:1000] + note,
                            "input_schema": schema, "_conn": c["id"], "_tool": t["name"], "_rule": rule})
        return out

    def rule_for(self, cid: int, tool: str, arguments: dict) -> str:
        c = self.get(cid)
        if not c or not c["enabled"]:
            return "blocked"
        rule = c["tool_rules"].get(tool, "approval")
        if rule == "approval" and tool.upper() in MULTI_EXECUTE:
            return inner_slug_rule(arguments)
        return rule

    def apps_summary(self, department: str) -> list[tuple[str, int, int]]:
        """(connection name, tools usable directly, tools needing approval) for the prompt."""
        rows = []
        for c in self.all():
            if c["enabled"] and department in c["departments"]:
                rules = [c["tool_rules"].get(t["name"], "approval") for t in c["tools_cache"]]
                rows.append((c["name"], rules.count("allowed"), rules.count("approval")))
        return rows
