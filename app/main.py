"""FastAPI app: REST API for the dashboard, plus the background worker and scheduler."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from urllib.parse import parse_qs, quote

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth
from .db import DB, ROOT, today
from .connections import ALL_DEPTS, RULES, mask_headers
from .llm import ProviderError, Router
from .mcp_client import MCPClient, MCPError
from .youtube import YOUTUBE_DEPTS
from .accounting import ACCOUNTING_DEPTS, KINDS as ACC_KINDS, AccountingError, kind_of, tools_for as acc_tools
from .prompts import system_prompt
from .providers import BY_ID, PROVIDERS, needs_key, parse_model_ref
from .roster import COST_MODES, MODELS, chain_of_command, direct_reports, resolve_model, role, seed
from .runtime import HOLDS, Runtime
from . import examples
from .worker import Scheduler, Worker

load_dotenv(ROOT / ".env")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


class AgentPatch(BaseModel):
    model_override: str | None = None
    enabled: bool | None = None


class NewTask(BaseModel):
    agent_id: int
    title: str = Field(min_length=1, max_length=200)
    instructions: str = Field(min_length=1, max_length=20000)
    client_id: int | None = None
    file_ids: list[int] = []


class ServiceIn(BaseModel):
    key: str | None = Field(default=None, max_length=500)
    account: str | None = Field(default=None, max_length=100)
    contact: str | None = Field(default=None, max_length=200)


class ClientIn(BaseModel):
    name: str | None = Field(default=None, max_length=120)
    country: str | None = Field(default=None, max_length=60)
    industry: str | None = Field(default=None, max_length=80)
    services: str | None = Field(default=None, max_length=300)
    notes: str | None = Field(default=None, max_length=4000)


class Text(BaseModel):
    text: str = ""
    brief: str | None = None     # owner's edited brief (assistant tasks)
    title: str | None = None


class AccountingIn(BaseModel):
    kind: str
    client_id: str = ""
    client_secret: str = ""
    environment: str = "sandbox"
    name: str | None = None
    scopes: str | None = None


class Settings(BaseModel):
    autopilot: bool | None = None
    paused: bool | None = None
    concurrency: int | None = Field(default=None, ge=1, le=20)
    daily_budget: float | None = Field(default=None, ge=0)
    max_turns_per_task: int | None = Field(default=None, ge=5, le=200)
    cost_mode: str | None = None
    web_search: bool | None = None
    ceo_handles: bool | None = None
    team_model: str | None = None
    default_model: str | None = None
    daily_work: bool | None = None
    daily_start: str | None = None
    timezone: str | None = None
    company_goal: str | None = Field(default=None, max_length=2000)
    leaders_free: bool | None = None
    session_hours: int | None = Field(default=None, ge=1, le=24)
    youtube_daily: bool | None = None
    youtube_time: str | None = None
    youtube_format: str | None = None
    youtube_privacy: str | None = None
    youtube_topic: str | None = Field(default=None, max_length=500)


class ConnIn(BaseModel):
    name: str | None = Field(default=None, max_length=40)
    url: str | None = Field(default=None, max_length=500)
    header_name: str | None = Field(default=None, max_length=60)
    api_key: str | None = Field(default=None, max_length=2000)
    departments: list[str] | None = None
    enabled: bool | None = None


class RuleIn(BaseModel):
    rule: str


class ActionIn(BaseModel):
    arguments: dict | None = None
    reason: str = ""


class KeyIn(BaseModel):
    api_key: str | None = Field(default=None, max_length=500)
    base_url: str | None = Field(default=None, max_length=300)


def any_provider_ready(db) -> bool:
    """True if at least one provider can be used (a saved/.env key, or a keyless one like Ollama chosen)."""
    if any(db.api_key(p["id"])[0] for p in PROVIDERS if needs_key(p["id"])):
        return True
    refs = [parse_model_ref(db.setting(k)) for k in ("default_model", "team_model")]
    return any(r and not needs_key(r[0]) for r in refs)


def mask(key: str) -> str:
    return "" if not key else ("••••" + key[-4:] if len(key) > 8 else "••••")


def build(db_path=None, llm=None, can_run=None, db_url=None):
    db = DB(url=db_url) if db_url else (DB(db_path) if db_path else DB.from_env())
    from .prompts import UPDATES_FILE
    if db.import_updates_file(UPDATES_FILE):
        logging.getLogger("company").info("Imported approved knowledge updates from %s", UPDATES_FILE)
    seed(db)
    runtime = Runtime(db, llm or Router(db))
    runtime.ensure_company_connection()
    worker = Worker(db, runtime, can_run or (lambda: any_provider_ready(db)))
    return db, runtime, worker, Scheduler(db)


def create_app(db_path=None, llm=None, can_run=None, background=True, db_url=None) -> FastAPI:
    db, runtime, worker, scheduler = build(db_path, llm, can_run, db_url)

    @asynccontextmanager
    async def lifespan(app):
        tasks = []
        if background:
            tasks = [asyncio.create_task(worker.loop()), asyncio.create_task(scheduler.loop())]
        yield
        worker.stop()
        scheduler._stop = True
        for t in tasks:
            t.cancel()

    app = FastAPI(title="AI Company", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.middleware("http")(auth.require_login)
    if not auth.login_enabled():
        logging.getLogger("company").warning("OWNER_PASSWORD is not set: login is OFF. Only do this on your own PC.")
    app.state.db, app.state.runtime, app.state.worker, app.state.scheduler = db, runtime, worker, scheduler

    # ------------------------------------------------------------------ helpers
    def agent_status(rows: list[dict]) -> dict[int, dict]:
        """Per agent: status + headline task, derived from its open tasks."""
        order = ["running", "waiting_approval", "waiting_human", "needs_review", "with_ceo", "waiting_delegate",
                 "queued"]
        label = {"running": "working", "waiting_approval": "needs_you", "waiting_human": "needs_you",
                 "needs_review": "review", "with_ceo": "with_ceo",
                 "waiting_delegate": "waiting", "queued": "queued"}
        out: dict[int, dict] = {}
        for t in rows:
            s = t["status"]
            if s in HOLDS and t.get("handler") == "ceo":
                s = "with_ceo"
            cur = out.get(t["agent_id"])
            if cur is None or order.index(s) < order.index(cur["_s"]):
                out[t["agent_id"]] = {"_s": s, "status": label[s], "task_id": t["id"], "task_title": t["title"]}
        return out

    def open_tasks() -> list[dict]:
        return db.q("SELECT id, agent_id, title, status, handler, parent_id, decides FROM tasks WHERE status IN "
                    "('running','waiting_approval','waiting_human','needs_review','waiting_delegate','queued') ORDER BY id")

    def task_out(t: dict, full: bool = False) -> dict:
        t = dict(t)
        t.pop("pending", None)
        msgs = t.pop("messages", "[]")
        t["agent_title"] = role(t["agent_id"])["title"]
        if not full:
            t.pop("deliverable", None)
        else:
            t["message_count"] = len(json.loads(msgs))
        return t

    # ------------------------------------------------------------------ summary
    @app.get("/api/summary")
    def summary():
        counts = {r["status"]: r["n"] for r in db.q("SELECT status, COUNT(*) n FROM tasks GROUP BY status")}
        st = agent_status(open_tasks())
        agent_counts: dict[str, int] = {}
        for s in st.values():
            agent_counts[s["status"]] = agent_counts.get(s["status"], 0) + 1
        agent_counts["idle"] = len(db.agents()) - len(st)
        done_today = db.one("SELECT COUNT(*) n FROM tasks WHERE status='done' AND finished_at >= ?", (today(),))["n"]
        return {
            "task_counts": counts, "agent_counts": agent_counts, "done_today": done_today,
            "spent_today": round(db.spent_today(), 4), "daily_budget": float(db.setting("daily_budget")),
            "total_spend": round(float(db.one("SELECT COALESCE(SUM(cost),0) c FROM spend")["c"]), 4),
            "blocked": worker.blocked_reason(), "api_configured": worker.can_run(),
            "autopilot": db.setting("autopilot") == "true", "running": len([t for t in worker.running.values()
                                                                             if not t.done()]),
        }

    # ------------------------------------------------------------------ agents
    @app.get("/api/agents")
    def agents():
        st = agent_status(open_tasks())
        stats = {r["agent_id"]: r for r in db.q(
            "SELECT agent_id, SUM(CASE WHEN status='done' THEN 1 ELSE 0 END) done, COUNT(*) total, SUM(cost) cost "
            "FROM tasks GROUP BY agent_id")}
        out = []
        for a in db.agents():
            s = st.get(a["id"], {"status": "idle", "task_id": None, "task_title": None})
            prov, model, _ = resolve_model(a, db)
            model = model if prov == "anthropic" else f"{prov}:{model}"
            out.append({"id": a["id"], "title": a["title"], "department": a["department"], "tier": a["tier"],
                        "reports_to": a["reports_to"], "model": model, "enabled": bool(a["enabled"]),
                        "status": s["status"] if a["enabled"] else "disabled", "task_id": s["task_id"],
                        "task_title": s["task_title"], "done": (stats.get(a["id"]) or {}).get("done") or 0,
                        "cost": round(float((stats.get(a["id"]) or {}).get("cost") or 0), 4)})
        return out

    @app.get("/api/office")
    def office():
        """Who is talking to whom right now, so the 3D office can walk them into a meeting room."""
        rows = open_tasks()
        by_id = {t["id"]: t for t in rows}
        parent: dict[int, int] = {}
        topic: dict[int, tuple[int, str]] = {}

        def find(a: int) -> int:
            while parent.setdefault(a, a) != a:
                parent[a] = parent[parent[a]]
                a = parent[a]
            return a

        def link(a: int, b: int, tid: int, title: str) -> None:
            ra, rb = find(a), find(b)
            if ra != rb:
                parent[rb] = ra
            r = find(a)
            best = min([x for x in (topic.get(ra), topic.get(rb), (tid, title)) if x])
            topic[r] = best

        for t in rows:
            p = by_id.get(t["parent_id"]) if t["parent_id"] else None
            if p and p["status"] == "waiting_delegate" and p["agent_id"] != t["agent_id"]:
                link(p["agent_id"], t["agent_id"], p["id"], p["title"])
            o = by_id.get(t["decides"]) if t["decides"] else None
            if o and o["agent_id"] != t["agent_id"]:
                link(t["agent_id"], o["agent_id"], o["id"], "CEO review: " + o["title"])
        groups: dict[int, list[int]] = {}
        for a in list(parent):
            groups.setdefault(find(a), []).append(a)
        meetings = [{"agents": sorted(g), "topic": (topic.get(r) or (0, ""))[1], "task_id": (topic.get(r) or (0, ""))[0]}
                    for r, g in groups.items() if len(g) >= 2]
        meetings.sort(key=lambda m: -len(m["agents"]))
        return {"meetings": meetings}

    @app.get("/api/agents/{agent_id}")
    def agent(agent_id: int):
        a = db.agent(agent_id)
        if not a:
            raise HTTPException(404, "No such agent")
        r = role(agent_id)
        prov, model, effort = resolve_model(a, db)
        model = model if prov == "anthropic" else f"{BY_ID[prov]['name']}: {model}"
        tasks = [task_out(t) for t in db.q("SELECT * FROM tasks WHERE agent_id=? ORDER BY id DESC LIMIT 50",
                                           (agent_id,))]
        return {**r, "model": model, "effort": effort, "model_override": a["model_override"],
                "enabled": bool(a["enabled"]), "notes": json.loads(a["notes"]),
                "direct_reports": [{"id": i, "title": role(i)["title"]} for i in direct_reports(agent_id)],
                "chain": [{"id": i, "title": role(i)["title"]} for i in chain_of_command(agent_id)],
                "status": agent_status(open_tasks()).get(agent_id, {"status": "idle"}), "tasks": tasks}

    @app.get("/api/agents/{agent_id}/prompt")
    def agent_prompt(agent_id: int):
        return {"prompt": system_prompt(agent_id, db.latest_updates_text())}


    async def check_model(ref: str) -> None:
        """Refuse a provider:model pair the provider doesn't offer (e.g. an Ollama model under Gemini)."""
        pr = parse_model_ref(ref)
        if not pr or pr[0] == "anthropic" and pr[1] in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"):
            return
        if not isinstance(runtime.llm, Router):
            return
        try:
            models = await runtime.llm.list_models(pr[0])
        except Exception:
            return          # can't check right now (offline, no key yet): allow it
        if models and pr[1] not in models:
            close = [m for m in models if pr[1].split(":")[0].split("-")[0].lower() in m.lower()][:5]
            raise HTTPException(400, f"{BY_ID[pr[0]]['name']} has no model called '{pr[1]}'. "
                                     + (f"Similar: {', '.join(close)}. " if close else "")
                                     + "Click 'Load models' and pick one from the list.")

    @app.patch("/api/agents/{agent_id}")
    async def patch_agent(agent_id: int, body: AgentPatch):
        if not db.agent(agent_id):
            raise HTTPException(404, "No such agent")
        if body.model_override is not None:
            if body.model_override and not parse_model_ref(body.model_override):
                raise HTTPException(400, "Model must be opus, sonnet, haiku or 'provider:model'")
            if body.model_override:
                await check_model(body.model_override)
            db.x("UPDATE agents SET model_override=? WHERE id=?", (body.model_override or None, agent_id))
        if body.enabled is not None:
            db.x("UPDATE agents SET enabled=? WHERE id=?", (int(body.enabled), agent_id))
        return agent(agent_id)

    # ------------------------------------------------------------------ tasks

    @app.post("/api/tasks")
    def new_task(body: NewTask):
        if not db.agent(body.agent_id):
            raise HTTPException(404, "No such agent")
        if body.client_id and not db.one("SELECT id FROM clients WHERE id=?", (body.client_id,)):
            raise HTTPException(404, "No such client")
        tid = db.create_task(body.agent_id, body.title.strip(), body.instructions.strip(), source="user",
                             client_id=body.client_id)
        for fid in body.file_ids:   # attach files uploaded just before
            db.x("UPDATE files SET task_id=?, client_id=COALESCE(client_id, ?) WHERE id=? AND task_id IS NULL",
                 (tid, body.client_id, fid))
        return task_out(db.task(tid), full=True)

    @app.get("/api/tasks")
    def tasks(status: str | None = None, agent_id: int | None = None, limit: int = 300, for_owner: bool = False):
        sql, args = "SELECT * FROM tasks WHERE 1=1", []
        if for_owner:   # the owner's inbox: only what the CEO escalated (or what is not the CEO's to decide)
            sql += " AND COALESCE(handler, 'owner') <> 'ceo'"
        if status:
            sql += f" AND status IN ({','.join('?' * len(status.split(',')))})"
            args += status.split(",")
        if agent_id:
            sql += " AND agent_id=?"
            args.append(agent_id)
        sql += " ORDER BY id DESC LIMIT ?"
        args.append(min(limit, 1000))
        return [task_out(t) for t in db.q(sql, tuple(args))]

    def tree(task_id: int) -> dict:
        t = db.task(task_id)
        return {"id": t["id"], "title": t["title"], "status": t["status"], "agent_id": t["agent_id"],
                "agent_title": role(t["agent_id"])["title"], "children": [tree(k["id"]) for k in db.children(task_id)]}

    @app.get("/api/tasks/{task_id}")
    def task(task_id: int):
        t = db.task(task_id)
        if not t:
            raise HTTPException(404, "No such task")
        root = t
        while root["parent_id"]:
            root = db.task(root["parent_id"])
        client = db.one("SELECT id, name FROM clients WHERE id=?", (t["client_id"],)) if t.get("client_id") else None
        return {**task_out(t, full=True), "events": db.q("SELECT * FROM events WHERE task_id=? ORDER BY id",
                                                         (task_id,)),
                "tree": tree(root["id"]), "client": client, "example": examples.is_example(db, task_id),
                "files": [file_out(f) for f in runtime.files.for_task(task_id)]}


    @app.post("/api/tasks/{task_id}/example")
    def set_example(task_id: int, body: dict):
        if not db.task(task_id):
            raise HTTPException(404, "No such task")
        db.update_task(task_id, no_example=0 if body.get("use", True) else 1)
        return {"example": examples.is_example(db, task_id)}

    @app.get("/api/training")
    def training_info():
        return {"examples": examples.count(db)}

    @app.get("/api/training/export")
    def training_export():
        return PlainTextResponse(examples.training_jsonl(db), media_type="application/jsonl",
                                 headers={"Content-Disposition": 'attachment; filename="ai-company-training.jsonl"'})

    def act(fn, task_id: int, *args):
        if not db.task(task_id):
            raise HTTPException(404, "No such task")
        try:
            fn(task_id, *args)
        except ValueError as e:
            raise HTTPException(409, str(e))
        return task(task_id)

    @app.post("/api/tasks/{task_id}/approve")
    def approve(task_id: int, body: Text):
        return act(runtime.approve, task_id, body.text, body.brief, body.title)

    @app.post("/api/tasks/{task_id}/reject")
    def reject(task_id: int, body: Text):
        if not body.text.strip():
            raise HTTPException(400, "Feedback is required")
        return act(runtime.reject, task_id, body.text.strip())

    @app.post("/api/tasks/{task_id}/answer")
    def answer(task_id: int, body: Text):
        if not body.text.strip():
            raise HTTPException(400, "Answer is required")
        return act(runtime.answer, task_id, body.text.strip())

    @app.post("/api/tasks/{task_id}/cancel")
    def cancel(task_id: int):
        return act(runtime.cancel, task_id)

    @app.post("/api/tasks/{task_id}/retry")
    def retry(task_id: int):
        t = db.task(task_id)
        if not t or t["status"] != "failed":
            raise HTTPException(409, "Only failed tasks can be retried")
        db.update_task(task_id, status="queued", error=None, attempts=0, nudges=0, turns=0, finished_at=None,
                       not_before=None)
        db.event(task_id, t["agent_id"], "retry", "Retried by owner")
        return task(task_id)

    @app.get("/api/events")
    def events(limit: int = 60):
        rows = db.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (min(limit, 500),))
        for r in rows:
            r["agent_title"] = role(r["agent_id"])["title"] if r["agent_id"] else "System"
        return rows

    # ------------------------------------------------------------------ settings

    @app.get("/api/settings")
    def get_settings():
        return {"autopilot": db.setting("autopilot") == "true", "paused": db.setting("paused") == "true",
                "concurrency": int(db.setting("concurrency")), "daily_budget": float(db.setting("daily_budget")),
                "max_turns_per_task": int(db.setting("max_turns_per_task")), "api_configured": worker.can_run(),
                "default_model": db.setting("default_model"),
                "cost_mode": db.setting("cost_mode"), "web_search": db.setting("web_search") == "true",
                "ceo_handles": db.setting("ceo_handles") != "false",
                "team_model": db.setting("team_model") or "", "examples": examples.count(db), "models": MODELS,
                "daily_work": db.setting("daily_work") != "false", "daily_start": db.setting("daily_start") or "10:00",
                "timezone": db.setting("timezone") or "", "company_goal": db.setting("company_goal") or "",
                "leaders_free": db.setting("leaders_free") == "true",
                "session_hours": int(db.setting("session_hours") or 24),
                "youtube_daily": db.setting("youtube_daily") == "true", "youtube_time": db.setting("youtube_time") or "09:00",
                "youtube_format": db.setting("youtube_format") or "vertical",
                "youtube_privacy": db.setting("youtube_privacy") or "private",
                "youtube_topic": db.setting("youtube_topic") or ""}

    @app.put("/api/settings")
    async def put_settings(body: Settings):
        from .db import now
        if body.autopilot is not None:
            if body.autopilot and db.setting("autopilot") != "true":
                db.set_setting("autopilot_since", now())
            db.set_setting("autopilot", "true" if body.autopilot else "false")
            db.event(None, None, "system", f"Autopilot {'ON' if body.autopilot else 'OFF'}")
        if body.cost_mode is not None:
            if body.cost_mode not in COST_MODES:
                raise HTTPException(400, "cost_mode must be economy, balanced or single")
            db.set_setting("cost_mode", body.cost_mode)
        if body.default_model is not None:
            if body.default_model and not parse_model_ref(body.default_model):
                raise HTTPException(400, "Default model must look like 'provider:model'")
            if body.default_model:
                await check_model(body.default_model)
            db.set_setting("default_model", body.default_model)
        if body.web_search is not None:
            db.set_setting("web_search", "true" if body.web_search else "false")
        if body.team_model is not None:
            if body.team_model and not parse_model_ref(body.team_model):
                raise HTTPException(400, "Team model must look like 'provider:model'")
            if body.team_model:
                await check_model(body.team_model)
            db.set_setting("team_model", body.team_model)
        if body.ceo_handles is not None:
            db.set_setting("ceo_handles", "true" if body.ceo_handles else "false")
        if body.daily_work is not None:
            db.set_setting("daily_work", "true" if body.daily_work else "false")
        if body.daily_start is not None:
            import re as _re
            if not _re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", body.daily_start.strip()):
                raise HTTPException(400, "Daily start must look like 10:00 (24-hour clock)")
            db.set_setting("daily_start", body.daily_start.strip())
        if body.timezone is not None:
            tz = body.timezone.strip()
            if tz:
                try:
                    from zoneinfo import ZoneInfo
                    ZoneInfo(tz)
                except Exception:
                    raise HTTPException(400, f"Unknown time zone '{tz}'. Use a name like Asia/Kolkata or Europe/London.")
            db.set_setting("timezone", tz)
        if body.leaders_free is not None:
            db.set_setting("leaders_free", "true" if body.leaders_free else "false")
        if body.session_hours is not None:
            db.set_setting("session_hours", str(body.session_hours))
        if body.youtube_daily is not None:
            db.set_setting("youtube_daily", "true" if body.youtube_daily else "false")
        if body.youtube_time is not None:
            import re as _re
            if not _re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", body.youtube_time.strip()):
                raise HTTPException(400, "YouTube time must look like 09:00 (24-hour clock)")
            db.set_setting("youtube_time", body.youtube_time.strip())
        if body.youtube_format is not None:
            if body.youtube_format not in ("vertical", "landscape"):
                raise HTTPException(400, "YouTube format must be vertical or landscape")
            db.set_setting("youtube_format", body.youtube_format)
        if body.youtube_privacy is not None:
            if body.youtube_privacy not in ("private", "unlisted", "public"):
                raise HTTPException(400, "YouTube privacy must be private, unlisted or public")
            db.set_setting("youtube_privacy", body.youtube_privacy)
        if body.youtube_topic is not None:
            db.set_setting("youtube_topic", body.youtube_topic.strip())
        if body.company_goal is not None:
            db.set_setting("company_goal", body.company_goal.strip())
        if body.paused is not None:
            db.set_setting("paused", "true" if body.paused else "false")
        for k in ("concurrency", "daily_budget", "max_turns_per_task"):
            v = getattr(body, k)
            if v is not None:
                db.set_setting(k, v)
        return get_settings()

    # ------------------------------------------------------------------ providers & API keys
    def provider_out(p: dict) -> dict:
        key, source = db.api_key(p["id"])
        return {**{k: p.get(k) for k in ("id", "name", "kind", "key_url", "free", "note", "custom_url")},
                "needs_key": needs_key(p["id"]), "key_saved": bool(key), "key_source": source, "key_hint": mask(key),
                "base_url": db.base_url(p["id"]), "suggested": p.get("suggested", [])}

    @app.get("/api/providers")
    def providers():
        return [provider_out(p) for p in PROVIDERS]

    def _prov(pid: str) -> dict:
        if pid not in BY_ID:
            raise HTTPException(404, "Unknown provider")
        return BY_ID[pid]

    @app.put("/api/providers/{pid}/key")
    def save_key(pid: str, body: KeyIn):
        p = _prov(pid)
        key = body.api_key.strip() if body.api_key is not None else None
        url = body.base_url.strip().rstrip("/") if body.base_url is not None else None
        if url and not url.startswith(("http://", "https://")):
            raise HTTPException(400, "Base URL must start with http:// or https://")
        if p.get("custom_url") is not True and pid != "ollama":
            url = None   # fixed URL for known providers
        db.save_api_key(pid, key, url)
        db.event(None, None, "system", f"API key saved for {p['name']}")   # never log the key itself
        return provider_out(p)

    @app.delete("/api/providers/{pid}/key")
    def delete_key(pid: str):
        p = _prov(pid)
        db.delete_api_key(pid)
        db.event(None, None, "system", f"API key removed for {p['name']}")
        return provider_out(p)

    async def _models(pid: str) -> list[str]:
        _prov(pid)
        if not isinstance(runtime.llm, Router):
            return []
        try:
            return await runtime.llm.list_models(pid)
        except ProviderError as e:
            raise HTTPException(400, str(e))
        except Exception as e:  # network problems, bad URL...
            raise HTTPException(400, f"Could not reach the provider: {type(e).__name__}: {str(e)[:200]}")

    @app.get("/api/providers/{pid}/models")
    async def provider_models(pid: str):
        return {"models": await _models(pid)}

    @app.post("/api/providers/{pid}/test")
    async def test_provider(pid: str):
        try:
            models = await _models(pid)
        except HTTPException as e:
            return {"ok": False, "message": e.detail}
        return {"ok": True, "message": f"Works. {len(models)} models available.", "models": models[:500]}

    # ------------------------------------------------------------------ free online tools
    from .services import BY_ID as SVC_BY_ID, DEPTS as SVC_DEPTS, SERVICES as SVC_LIST

    def service_out(sv: dict) -> dict:
        cfg = runtime.services.config(sv["id"])
        return {**{k: sv[k] for k in ("id", "name", "tool", "needs", "key_url", "free", "about")},
                "ready": runtime.services.ready(sv["id"]), "key_hint": mask(cfg.get("key", "")),
                "account": cfg.get("account", ""), "contact": cfg.get("contact", ""),
                "departments": SVC_DEPTS[sv["tool"]]}

    @app.get("/api/services")
    def services():
        return [service_out(sv) for sv in SVC_LIST]

    @app.get("/api/media")
    def media_status():
        from .media import find_ffmpeg, find_tesseract, kokoro_ready, piper_ready
        a = runtime.media.available()
        return {"ffmpeg": bool(find_ffmpeg()), "voice": piper_ready() or kokoro_ready(), "kokoro": kokoro_ready(), "tesseract": bool(find_tesseract()),
                "captions": a["transcribe"], "tools": a}

    @app.put("/api/services/{sid}")
    async def save_service(sid: str, body: ServiceIn):
        if sid not in SVC_BY_ID:
            raise HTTPException(404, "Unknown tool")
        runtime.services.save(sid, body.key or None, body.account, body.contact)
        db.event(None, None, "system", f"Tool settings saved: {SVC_BY_ID[sid]['name']}")
        ok, msg = await runtime.services.test(sid)
        return {"ok": ok, "message": msg, "service": service_out(SVC_BY_ID[sid])}

    @app.post("/api/services/{sid}/test")
    async def test_service(sid: str):
        if sid not in SVC_BY_ID:
            raise HTTPException(404, "Unknown tool")
        ok, msg = await runtime.services.test(sid)
        return {"ok": ok, "message": msg}

    @app.delete("/api/services/{sid}")
    def remove_service(sid: str):
        if sid not in SVC_BY_ID:
            raise HTTPException(404, "Unknown tool")
        runtime.services.remove(sid)
        return service_out(SVC_BY_ID[sid])

    # ------------------------------------------------------------------ clients & files
    store = runtime.files

    def file_out(f: dict) -> dict:
        return {k: f[k] for k in ("id", "name", "mime", "size", "source", "task_id", "client_id", "created_at")} | {
            "agent_title": role(f["agent_id"])["title"] if f.get("agent_id") else None,
            "url": f"/api/files/{f['id']}/download"}

    @app.get("/api/clients")
    def clients():
        rows = db.q("SELECT * FROM clients ORDER BY name")
        counts = {r["client_id"]: r for r in db.q("SELECT client_id, COUNT(*) n FROM tasks WHERE client_id IS NOT NULL "
                                                    "GROUP BY client_id")}
        fcounts = {r["client_id"]: r["n"] for r in db.q("SELECT client_id, COUNT(*) n FROM files WHERE client_id IS NOT "
                                                        "NULL GROUP BY client_id")}
        return [{**c, "tasks": (counts.get(c["id"]) or {}).get("n", 0), "files": fcounts.get(c["id"], 0)} for c in rows]

    @app.post("/api/clients")
    def add_client(body: ClientIn):
        if not (body.name or "").strip():
            raise HTTPException(400, "Client name is required")
        from .db import now as _now
        cid = db.insert("INSERT INTO clients(name, country, industry, services, notes, created_at) VALUES (?,?,?,?,?,?)",
                        (body.name.strip(), body.country or "", body.industry or "", body.services or "",
                         body.notes or "", _now()))
        return client_detail(cid)

    @app.get("/api/clients/{cid}")
    def client_detail(cid: int):
        c = db.one("SELECT * FROM clients WHERE id=?", (cid,))
        if not c:
            raise HTTPException(404, "No such client")
        return {**c, "files": [file_out(f) for f in db.q("SELECT * FROM files WHERE client_id=? ORDER BY id DESC",
                                                         (cid,))],
                "tasks": [task_out(t) for t in db.q("SELECT * FROM tasks WHERE client_id=? ORDER BY id DESC LIMIT 100",
                                                    (cid,))]}

    @app.put("/api/clients/{cid}")
    def edit_client(cid: int, body: ClientIn):
        client_detail(cid)
        for k, v in body.model_dump().items():
            if v is not None:
                db.x(f"UPDATE clients SET {k}=? WHERE id=?", (v.strip() if isinstance(v, str) else v, cid))
        return client_detail(cid)

    @app.post("/api/files")
    async def upload(file: UploadFile = File(...), client_id: int | None = Form(None), task_id: int | None = Form(None)):
        data = await file.read()
        try:
            f = store.save(file.filename or "upload", data, source="owner", client_id=client_id, task_id=task_id)
        except ValueError as e:
            raise HTTPException(400, str(e))
        db.event(task_id, None, "system", f"File uploaded: {f['name']}")
        return file_out(f)

    @app.get("/api/files/{fid}/download")
    def download(fid: int):
        f = store.get(fid)
        if not f:
            raise HTTPException(404, "No such file")
        if store.in_database(f):
            from fastapi.responses import Response
            return Response(store.data(f), media_type=f["mime"] or "application/octet-stream",
                            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(f['name'])}"})
        return FileResponse(store.path(f), filename=f["name"], media_type=f["mime"] or "application/octet-stream")

    @app.delete("/api/files/{fid}")
    def delete_file(fid: int):
        if not store.get(fid):
            raise HTTPException(404, "No such file")
        store.delete(fid)
        return {"ok": True}

    # ------------------------------------------------------------------ app connections (MCP hubs)
    conns = runtime.conns

    def conn_out(c: dict) -> dict:
        rules = c["tool_rules"]
        kind = kind_of(c["url"])
        shown = {k: v for k, v in c["headers"].items() if k in ("client_id", "client_secret")} if kind else c["headers"]
        return {"id": c["id"], "name": c["name"], "url": c["url"], "enabled": c["enabled"], "kind": kind,
                "signed_in": bool(c["headers"].get("refresh_token")) if kind else None,
                "org": (c["headers"].get("tenant_name") or c["headers"].get("realm_id")) if kind else None,
                "headers": mask_headers(shown), "departments": c["departments"], "updated_at": c["updated_at"],
                "tools": [{"name": t["name"], "description": t["description"][:300],
                           "rule": rules.get(t["name"], "approval")} for t in c["tools_cache"]],
                "counts": {r: sum(1 for t in c["tools_cache"] if rules.get(t["name"], "approval") == r) for r in RULES}}

    async def refresh_tools(cid: int, first_time: bool) -> tuple[bool, str]:
        c = conns.get(cid)
        if kind_of(c["url"]):
            conns.store_tools(cid, acc_tools(kind_of(c["url"])), first_time=False)
            return True, "Built-in connection."
        try:
            async with MCPClient(c["url"], c["headers"], transport=runtime.mcp_transport, timeout=60) as m:
                tools = await m.list_tools()
        except MCPError as e:
            return False, str(e)
        except Exception as e:
            return False, f"Could not reach the app hub: {type(e).__name__}: {str(e)[:200]}"
        conns.store_tools(cid, tools, first_time)
        return True, f"Connected. {len(tools)} tools found."

    def _conn(cid: int) -> dict:
        c = conns.get(cid)
        if not c:
            raise HTTPException(404, "No such connection")
        return c

    @app.get("/api/connections")
    def list_connections():
        return {"connections": [conn_out(c) for c in conns.all()], "departments": ALL_DEPTS}

    @app.post("/api/connections")
    async def add_connection(body: ConnIn):
        if not body.url or not body.url.startswith(("https://", "http://")):
            raise HTTPException(400, "Paste the MCP server URL (starts with https://)")
        name = (body.name or "Composio").strip() or "Composio"
        headers = {}
        if body.api_key:
            hn = (body.header_name or "x-api-key").strip()
            headers[hn] = ("Bearer " + body.api_key.strip()) if hn.lower() == "authorization" and \
                not body.api_key.strip().lower().startswith("bearer ") else body.api_key.strip()
        cid = conns.create(name, body.url.strip(), headers)
        ok, msg = await refresh_tools(cid, first_time=True)
        db.event(None, None, "system", f"App connection added: {name} ({'ok' if ok else 'not working yet'})")
        return {"ok": ok, "message": msg, "connection": conn_out(conns.get(cid))}

    @app.put("/api/connections/{cid}")
    async def edit_connection(cid: int, body: ConnIn):
        c = _conn(cid)
        fields = {}
        if body.name:
            fields["name"] = body.name.strip()
        if body.url:
            fields["url"] = body.url.strip()
        if body.api_key:
            hn = (body.header_name or next(iter(c["headers"]), "x-api-key")).strip()
            fields["headers"] = {hn: ("Bearer " + body.api_key.strip()) if hn.lower() == "authorization" and
                                 not body.api_key.strip().lower().startswith("bearer ") else body.api_key.strip()}
        if body.departments is not None:
            fields["departments"] = [d for d in body.departments if d in ALL_DEPTS]
        if body.enabled is not None:
            fields["enabled"] = body.enabled
        if fields:
            conns.update(cid, **fields)
        msg = ""
        if body.url or body.api_key:
            _, msg = await refresh_tools(cid, first_time=False)
        return {"message": msg, "connection": conn_out(conns.get(cid))}

    @app.post("/api/connections/{cid}/refresh")
    async def refresh_connection(cid: int):
        _conn(cid)
        ok, msg = await refresh_tools(cid, first_time=False)
        return {"ok": ok, "message": msg, "connection": conn_out(conns.get(cid))}

    # ---- built-in accounting connections (QuickBooks Online, Xero) ------------
    def redirect_uri(request: Request) -> str:
        return str(request.base_url).rstrip("/") + "/api/oauth/callback"

    @app.post("/api/connections/accounting")
    def add_accounting(body: AccountingIn, request: Request):
        if body.kind not in ACC_KINDS:
            raise HTTPException(400, "kind must be quickbooks, xero or youtube")
        if not body.client_id.strip() or not body.client_secret.strip():
            raise HTTPException(400, "Paste the Client ID and Client Secret from your developer app")
        env = "production" if body.environment == "production" else "sandbox"
        url = f"builtin://{body.kind}" + (f"?env={env}" if body.kind == "quickbooks" else "")
        headers = {"client_id": body.client_id.strip(), "client_secret": body.client_secret.strip()}
        if body.scopes and body.scopes.strip():
            headers["scopes"] = body.scopes.strip()
        name = (body.name or ACC_KINDS[body.kind]["name"]).strip()
        cid = conns.create(name, url, headers)
        conns.store_tools(cid, acc_tools(body.kind), first_time=True)
        conns.update(cid, departments=list(YOUTUBE_DEPTS if body.kind == "youtube" else ACCOUNTING_DEPTS))
        db.event(None, None, "system", f"App connection added: {name} (sign-in needed)")
        return {"connection": conn_out(conns.get(cid)), "redirect_uri": redirect_uri(request)}

    @app.get("/api/connections/{cid}/signin")
    def accounting_signin(cid: int, request: Request):
        c = _conn(cid)
        if not kind_of(c["url"]):
            raise HTTPException(400, "Only QuickBooks, Xero and YouTube connections sign in here")
        return RedirectResponse(runtime.accounting.auth_link(c, redirect_uri(request)))

    @app.get("/api/oauth/callback")
    async def oauth_callback(request: Request, code: str = "", state: str = "", realmId: str = "",
                             error: str = ""):
        cid = runtime.accounting.conn_for_state(state)
        if error or not code or cid is None:
            msg = error or "the sign-in link expired; try again"
            return RedirectResponse("/#/apps?signin=" + quote(f"failed: {msg}"))
        try:
            org = await runtime.accounting.finish_connect(cid, code, redirect_uri(request), realmId)
        except AccountingError as e:
            return RedirectResponse("/#/apps?signin=" + quote(f"failed: {e}"))
        db.event(None, None, "system", f"App connection signed in: {conns.get(cid)['name']} ({org})")
        return RedirectResponse("/#/apps?signin=ok")

    @app.put("/api/connections/{cid}/tools/{tool}")
    def set_tool_rule(cid: int, tool: str, body: RuleIn):
        c = _conn(cid)
        if body.rule not in RULES:
            raise HTTPException(400, "Rule must be allowed, approval or blocked")
        conns.update(cid, tool_rules={**c["tool_rules"], tool: body.rule})
        return conn_out(conns.get(cid))

    @app.delete("/api/connections/{cid}")
    def delete_connection(cid: int):
        c = _conn(cid)
        conns.delete(cid)
        db.event(None, None, "system", f"App connection removed: {c['name']}")
        return {"ok": True}

    # ------------------------------------------------------------------ actions waiting for approval
    def action_out(a: dict) -> dict:
        c = conns.get(a["connection_id"])
        return {**a, "arguments": json.loads(a["arguments"]), "app": c["name"] if c else "(removed)",
                "agent_title": role(a["agent_id"])["title"], "task_title": (db.task(a["task_id"]) or {}).get("title")}

    @app.get("/api/actions")
    def list_actions(status: str | None = None, task_id: int | None = None):
        sql, args = "SELECT * FROM actions WHERE 1=1", []
        if status:
            sql += " AND status=?"
            args.append(status)
        if task_id:
            sql += " AND task_id=?"
            args.append(task_id)
        return [action_out(a) for a in db.q(sql + " ORDER BY id DESC LIMIT 200", tuple(args))]

    @app.post("/api/actions/{aid}/approve")
    async def approve_action(aid: int, body: ActionIn):
        try:
            a = await runtime.approve_action(aid, body.arguments)
        except ValueError as e:
            raise HTTPException(409, str(e))
        return action_out(a)

    @app.post("/api/actions/{aid}/decline")
    def decline_action(aid: int, body: ActionIn):
        try:
            runtime.decline_action(aid, body.reason.strip())
        except ValueError as e:
            raise HTTPException(409, str(e))
        return action_out(db.one("SELECT * FROM actions WHERE id=?", (aid,)))

    # ------------------------------------------------------------------ login
    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/login")
    def login_form():
        if not auth.login_enabled():
            return RedirectResponse("/", status_code=303)
        return auth.login_page()

    @app.post("/login")
    async def login(request: Request):
        ip = request.client.host if request.client else "?"
        if auth.locked_out(ip):
            return auth.login_page("Too many attempts. Wait 5 minutes and try again.")
        form = parse_qs((await request.body()).decode())
        user, pw = form.get("username", [""])[0], form.get("password", [""])[0]
        if not auth.check_credentials(user, pw):
            auth.record_failure(ip)
            return auth.login_page("Wrong username or password.")
        resp = RedirectResponse("/", status_code=303)
        auth.set_session(resp, request)
        return resp

    @app.get("/logout")
    def logout():
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(auth.COOKIE)
        return resp

    @app.get("/api/me")
    def me():
        return {"login_enabled": auth.login_enabled(), "username": auth.owner_username()}

    # ------------------------------------------------------------------ dashboard
    dash = ROOT / "dashboard"
    app.mount("/static", StaticFiles(directory=dash), name="static")

    @app.get("/")
    def index():
        return FileResponse(dash / "index.html")

    return app


app = create_app() if os.environ.get("COMPANY_NO_AUTOAPP") != "1" else None
