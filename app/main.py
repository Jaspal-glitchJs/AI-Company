"""FastAPI app: REST API for the dashboard, plus the background worker and scheduler."""
from __future__ import annotations

import asyncio
import json
import logging
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth
from .db import DB, ROOT, today
from .llm import ClaudeLLM, api_configured
from .prompts import system_prompt
from .roster import COST_MODES, MODELS, chain_of_command, direct_reports, model_for, role, seed
from .runtime import Runtime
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


class Text(BaseModel):
    text: str = ""
    brief: str | None = None     # owner's edited brief (assistant tasks)
    title: str | None = None


class Settings(BaseModel):
    autopilot: bool | None = None
    paused: bool | None = None
    concurrency: int | None = Field(default=None, ge=1, le=20)
    daily_budget: float | None = Field(default=None, ge=0)
    max_turns_per_task: int | None = Field(default=None, ge=5, le=200)
    cost_mode: str | None = None
    web_search: bool | None = None


class _LazyLLM:
    """Creates the real client on first use so the app starts without a key."""
    def __init__(self):
        self._llm = None

    async def respond(self, **kw):
        if self._llm is None:
            self._llm = ClaudeLLM()
        return await self._llm.respond(**kw)


def build(db_path=None, llm=None, can_run=None, db_url=None):
    db = DB(url=db_url) if db_url else (DB(db_path) if db_path else DB.from_env())
    from .prompts import UPDATES_FILE
    if db.import_updates_file(UPDATES_FILE):
        logging.getLogger("company").info("Imported approved knowledge updates from %s", UPDATES_FILE)
    seed(db)
    runtime = Runtime(db, llm or _LazyLLM())
    worker = Worker(db, runtime, can_run or api_configured)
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
        order = ["running", "waiting_human", "needs_review", "waiting_delegate", "queued"]
        label = {"running": "working", "waiting_human": "needs_you", "needs_review": "review",
                 "waiting_delegate": "waiting", "queued": "queued"}
        out: dict[int, dict] = {}
        for t in rows:
            cur = out.get(t["agent_id"])
            if cur is None or order.index(t["status"]) < order.index(cur["_s"]):
                out[t["agent_id"]] = {"_s": t["status"], "status": label[t["status"]],
                                      "task_id": t["id"], "task_title": t["title"]}
        return out

    def open_tasks() -> list[dict]:
        return db.q("SELECT id, agent_id, title, status FROM tasks WHERE status IN "
                    "('running','waiting_human','needs_review','waiting_delegate','queued') ORDER BY id")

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
            "blocked": worker.blocked_reason(), "api_configured": api_configured(),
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
            model, _ = model_for(a, db.setting("cost_mode"))
            out.append({"id": a["id"], "title": a["title"], "department": a["department"], "tier": a["tier"],
                        "reports_to": a["reports_to"], "model": model, "enabled": bool(a["enabled"]),
                        "status": s["status"] if a["enabled"] else "disabled", "task_id": s["task_id"],
                        "task_title": s["task_title"], "done": (stats.get(a["id"]) or {}).get("done") or 0,
                        "cost": round(float((stats.get(a["id"]) or {}).get("cost") or 0), 4)})
        return out

    @app.get("/api/agents/{agent_id}")
    def agent(agent_id: int):
        a = db.agent(agent_id)
        if not a:
            raise HTTPException(404, "No such agent")
        r = role(agent_id)
        model, effort = model_for(a, db.setting("cost_mode"))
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


    @app.patch("/api/agents/{agent_id}")
    def patch_agent(agent_id: int, body: AgentPatch):
        if not db.agent(agent_id):
            raise HTTPException(404, "No such agent")
        if body.model_override is not None:
            if body.model_override not in ("", *MODELS):
                raise HTTPException(400, "model_override must be '', opus, sonnet or haiku")
            db.x("UPDATE agents SET model_override=? WHERE id=?", (body.model_override or None, agent_id))
        if body.enabled is not None:
            db.x("UPDATE agents SET enabled=? WHERE id=?", (int(body.enabled), agent_id))
        return agent(agent_id)

    # ------------------------------------------------------------------ tasks

    @app.post("/api/tasks")
    def new_task(body: NewTask):
        if not db.agent(body.agent_id):
            raise HTTPException(404, "No such agent")
        tid = db.create_task(body.agent_id, body.title.strip(), body.instructions.strip(), source="user")
        return task_out(db.task(tid), full=True)

    @app.get("/api/tasks")
    def tasks(status: str | None = None, agent_id: int | None = None, limit: int = 300):
        sql, args = "SELECT * FROM tasks WHERE 1=1", []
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
        return {**task_out(t, full=True), "events": db.q("SELECT * FROM events WHERE task_id=? ORDER BY id",
                                                         (task_id,)),
                "tree": tree(root["id"])}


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
        db.update_task(task_id, status="queued", error=None, attempts=0, nudges=0, turns=0, finished_at=None)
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
                "max_turns_per_task": int(db.setting("max_turns_per_task")), "api_configured": api_configured(),
                "cost_mode": db.setting("cost_mode"), "web_search": db.setting("web_search") == "true",
                "models": MODELS}

    @app.put("/api/settings")
    def put_settings(body: Settings):
        from .db import now
        if body.autopilot is not None:
            if body.autopilot and db.setting("autopilot") != "true":
                db.set_setting("autopilot_since", now())
            db.set_setting("autopilot", "true" if body.autopilot else "false")
            db.event(None, None, "system", f"Autopilot {'ON' if body.autopilot else 'OFF'}")
        if body.cost_mode is not None:
            if body.cost_mode not in COST_MODES:
                raise HTTPException(400, "cost_mode must be economy or balanced")
            db.set_setting("cost_mode", body.cost_mode)
        if body.web_search is not None:
            db.set_setting("web_search", "true" if body.web_search else "false")
        if body.paused is not None:
            db.set_setting("paused", "true" if body.paused else "false")
        for k in ("concurrency", "daily_budget", "max_turns_per_task"):
            v = getattr(body, k)
            if v is not None:
                db.set_setting(k, v)
        return get_settings()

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
