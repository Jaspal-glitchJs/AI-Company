import base64
import asyncio
import re
from datetime import datetime, timezone

import pytest

from app.db import DB
from app.llm import Reply
from app.roster import chain_of_command, roles, seed, subordinates
from app.runtime import Runtime
from app.worker import Scheduler, Worker, last_daily, last_due


def tu(name, i=0, **inp):
    return {"type": "tool_use", "id": f"toolu_{name}_{i}", "name": name, "input": inp}


class FakeLLM:
    """Scripted model: script(agent_id, messages) -> list of content blocks."""
    def __init__(self, script, cost=0.01):
        self.script, self.cost, self.calls = script, cost, []

    async def respond(self, *, model, effort, system, tools, messages, web_search=False, provider="anthropic"):
        self.last_tools, self.last_web_search = [t["name"] for t in tools], web_search
        agent_id = int(re.search(r"\(agent #(\d+)\)", system).group(1))
        self.calls.append((agent_id, model))
        content = self.script(agent_id, messages)
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
        if content and content[-1].get("type") == "server_tool_use":
            stop = "pause_turn"
        return Reply(content=content, stop_reason=stop, model=model, input_tokens=100, output_tokens=50,
                     cost=self.cost)


def setup(tmp_path, script, cost=0.01, ceo=False):
    db = DB(tmp_path / "t.db")
    seed(db)
    db.set_setting("ceo_handles", "true" if ceo else "false")   # most tests exercise the owner's own review path
    llm = FakeLLM(script, cost)
    rt = Runtime(db, llm)
    return db, rt, Worker(db, rt), llm


def last_text(messages):
    c = messages[-1]["content"]
    return c if isinstance(c, str) else " ".join(b.get("text", "") + str(b.get("content", "")) for b in c)


def test_roster_has_101_agents_and_valid_tree(tmp_path):
    db = DB(tmp_path / "t.db")
    seed(db)
    assert len(db.agents()) == 103
    roots = [r for r in roles().values() if r["reports_to"] is None]
    assert [r["id"] for r in roots] == [1, 101]      # CEO, and the owner's assistant
    for r in roles().values():  # no cycles; every chain ends at the CEO
        chain = chain_of_command(r["id"])
        assert r["id"] in (1, 101) or chain[-1] == 1
    assert len(subordinates(1)) == 101
    tiers = [r["model_tier"] for r in roles().values()]
    assert tiers.count("opus") == 9 and tiers.count("haiku") == 13


def test_simple_task_completes(tmp_path):
    db, rt, worker, llm = setup(tmp_path, lambda a, m: [
        {"type": "text", "text": "Categorising."}, tu("complete_task", summary="done", deliverable="# Result")])
    tid = db.create_task(52, "Categorise", "Categorise 10 transactions")
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "done" and t["deliverable"] == "# Result"
    assert llm.calls == [(52, "claude-haiku-5-5")]
    assert db.spent_today() == pytest.approx(0.01)


def test_delegation_chain_resumes_manager(tmp_path):
    def script(agent, messages):
        txt = last_text(messages)
        if agent == 1:
            if "Results from the work you delegated" in txt:
                return [tu("submit_for_review", summary="plan", deliverable="CEO plan with " + ("CMO" if "CMO-part" in txt else "?"), reason="public")]
            return [tu("delegate_task", agent_id=4, title="Marketing part", instructions="do it")]
        if agent == 4:
            if "Results from the work you delegated" in txt:
                return [tu("complete_task", summary="cmo", deliverable="CMO-part incl. " + ("content" if "CONTENT" in txt else "?"))]
            return [tu("delegate_task", agent_id=11, title="Content", instructions="write")]
        if agent == 11:
            return [tu("complete_task", summary="content", deliverable="CONTENT")]
        raise AssertionError(agent)

    db, rt, worker, llm = setup(tmp_path, script)
    tid = db.create_task(1, "Growth plan", "Make a plan")
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "needs_review"
    assert t["deliverable"] == "CEO plan with CMO"
    kids = db.children(tid)
    assert [k["agent_id"] for k in kids] == [4]
    assert db.children(kids[0]["id"])[0]["agent_id"] == 11
    assert db.task(kids[0]["id"])["deliverable"] == "CMO-part incl. content"
    rt.approve(tid)
    assert db.task(tid)["status"] == "done"


def test_delegation_outside_reporting_line_is_refused(tmp_path):
    seen = {}

    def script(agent, messages):
        if len(messages) == 1:
            return [tu("delegate_task", agent_id=60, title="x", instructions="y")]  # Head of Tax is not under CMO
        seen["result"] = last_text(messages)
        return [tu("complete_task", summary="ok", deliverable="did it myself")]

    db, rt, worker, _ = setup(tmp_path, script)
    tid = db.create_task(4, "t", "i")
    asyncio.run(worker.drain())
    assert db.task(tid)["status"] == "done"
    assert "Not allowed" in seen["result"]
    assert db.children(tid) == []


def test_reject_sends_back_with_feedback_then_resubmits(tmp_path):
    def script(agent, messages):
        txt = last_text(messages)
        if "REJECTED" in txt:
            return [tu("submit_for_review", 1, summary="v2", deliverable="v2 " + txt.split("Feedback: ")[1], reason="r")]
        return [tu("submit_for_review", summary="v1", deliverable="v1", reason="client-facing")]

    db, rt, worker, _ = setup(tmp_path, script)
    tid = db.create_task(15, "Posts", "Write posts")
    asyncio.run(worker.drain())
    assert db.task(tid)["status"] == "needs_review"
    rt.reject(tid, "shorter please")
    assert db.task(tid)["status"] == "queued"
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "needs_review" and t["deliverable"] == "v2 shorter please"


def test_question_and_answer(tmp_path):
    def script(agent, messages):
        txt = last_text(messages)
        if "Owner's answer" in txt:
            return [tu("complete_task", 1, summary="s", deliverable="Using " + txt.split("Owner's answer: ")[1])]
        return [tu("ask_for_info", question="Which country?")]

    db, rt, worker, _ = setup(tmp_path, script)
    tid = db.create_task(10, "Positioning", "Write positioning")
    asyncio.run(worker.drain())
    assert db.task(tid)["status"] == "waiting_human" and db.task(tid)["question"] == "Which country?"
    rt.answer(tid, "UK")
    asyncio.run(worker.drain())
    assert db.task(tid)["deliverable"] == "Using UK"


def test_nudge_then_plain_text_completes(tmp_path):
    answer = ("Here is my answer. " * 10).strip()
    db, rt, worker, _ = setup(tmp_path, lambda a, m: [{"type": "text", "text": answer}])
    tid = db.create_task(18, "t", "i")
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "done" and t["deliverable"] == answer and t["turns"] == 2


def test_junk_plain_text_fails_instead_of_done(tmp_path):
    db, rt, worker, _ = setup(tmp_path, lambda a, m: [{"type": "text", "text": "ask_for_info"}])
    tid = db.create_task(18, "t", "i")
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "failed" and "usable answer" in t["error"]


def test_budget_cap_stops_work(tmp_path):
    db, rt, worker, llm = setup(tmp_path, lambda a, m: [tu("complete_task", summary="s", deliverable="d")], cost=5.0)
    db.set_setting("daily_budget", 4)
    a = db.create_task(52, "a", "i")
    b = db.create_task(51, "b", "i")
    asyncio.run(worker.drain())
    assert db.task(a)["status"] == "done"          # first task runs, spends $5
    assert db.task(b)["status"] == "queued"        # cap reached: second waits
    assert worker.blocked_reason() == "Daily budget reached"


def test_notes_persist(tmp_path):
    def script(agent, messages):
        if len(messages) == 1:
            return [tu("save_note", note="Client prefers UK spelling")]
        return [tu("complete_task", 1, summary="s", deliverable="d")]

    db, rt, worker, _ = setup(tmp_path, script)
    db.create_task(11, "t", "i")
    asyncio.run(worker.drain())
    assert "Client prefers UK spelling" in db.notes(11)[0]


def test_scheduler_only_with_autopilot(tmp_path):
    db = DB(tmp_path / "t.db")
    seed(db)
    s = Scheduler(db)
    monday_noon = datetime(2026, 11, 30, 12, tzinfo=timezone.utc)
    assert s.tick(monday_noon) == []
    db.set_setting("autopilot", "true")
    db.set_setting("autopilot_since", datetime(2026, 11, 30, 0, tzinfo=timezone.utc).isoformat())
    created = s.tick(monday_noon)
    titles = {db.task(t)["title"] for t in created}
    assert "Weekly business briefing" in titles     # CEO, Monday 07:00
    assert "Daily bookkeeping checklist" in titles  # daily 06:00
    assert s.tick(monday_noon) == []                # not duplicated


def test_daily_work_sessions_at_local_time(tmp_path):
    db = DB(tmp_path / "t.db")
    seed(db)
    db.set_setting("timezone", "Asia/Kolkata")
    db.set_setting("daily_start", "10:00")              # 04:30 UTC
    db.set_setting("company_goal", "Win CPA firms as clients")
    db.set_setting("autopilot", "true")
    db.set_setting("autopilot_since", datetime(2026, 12, 1, 0, tzinfo=timezone.utc).isoformat())
    s = Scheduler(db)
    daily = lambda ids: [t for t in ids if db.task(t)["title"] == "Daily work session"]
    assert daily(s.tick(datetime(2026, 12, 1, 4, 20, tzinfo=timezone.utc))) == []    # 09:50 in India
    made = daily(s.tick(datetime(2026, 12, 1, 4, 35, tzinfo=timezone.utc)))         # 10:05 in India
    assert len(made) == 102                                                          # everyone except the assistant
    assert 101 not in {db.task(t)["agent_id"] for t in made}
    assert "Win CPA firms as clients" in db.task(made[0])["instructions"]
    assert daily(s.tick(datetime(2026, 12, 1, 9, tzinfo=timezone.utc))) == []        # once a day
    for t in made:
        db.x("UPDATE tasks SET status='done' WHERE id=?", (t,))
    assert len(daily(s.tick(datetime(2026, 12, 2, 4, 31, tzinfo=timezone.utc)))) == 102   # next morning
    db.set_setting("daily_work", "false")
    assert daily(s.tick(datetime(2026, 12, 3, 5, tzinfo=timezone.utc))) == []


def test_last_daily():
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Asia/Kolkata")
    assert last_daily("10:00", tz, datetime(2026, 12, 1, 10, 38, tzinfo=timezone.utc)).isoformat() == "2026-12-01T04:30:00+00:00"
    assert last_daily("10:00", tz, datetime(2026, 12, 1, 3, tzinfo=timezone.utc)).day == 30


def test_last_due():
    at = datetime(2026, 11, 27, 10, tzinfo=timezone.utc)  # Friday
    assert last_due("weekly:mon", 7, at).day == 23
    assert last_due("daily", 11, at).day == 26
    assert last_due("monthly:3", 8, at).day == 3


def test_api_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPANY_NO_AUTOAPP", "1")
    from fastapi.testclient import TestClient
    from app.main import create_app
    fake = FakeLLM(lambda a, m: [tu("complete_task", summary="s", deliverable="d")])
    app = create_app(tmp_path / "api.db", llm=fake, can_run=lambda: True, background=False)
    with TestClient(app) as c:
        assert len(c.get("/api/agents").json()) == 103
        t = c.post("/api/tasks", json={"agent_id": 52, "title": "Hi", "instructions": "Do"}).json()
        assert c.get("/api/agents").json()[51]["status"] == "queued"
        asyncio.run(app.state.worker.drain())
        assert c.get(f"/api/tasks/{t['id']}").json()["status"] == "done"
        s = c.get("/api/summary").json()
        assert s["task_counts"]["done"] == 1 and s["agent_counts"]["idle"] == 103
        assert c.put("/api/settings", json={"autopilot": True}).json()["autopilot"] is True
        assert c.get("/").status_code == 200
        assert "Bookkeeper" in c.get("/api/agents/52/prompt").json()["prompt"]


def test_assistant_rephrases_then_owner_approves_and_ceo_gets_it(tmp_path):
    def script(agent, messages):
        txt = last_text(messages)
        if agent == 101:
            budget = "2000" if "budget 2000" in txt else "small (assumed)"
            return [tu("propose_brief", title="Win UK accounting-firm clients",
                       brief=f"## Goal\nGet new UK clients\n## Budget\n{budget}",
                       plain_summary="You want more UK clients.", changes_needed="Budget unclear")]
        if agent == 1:
            assert "Owner's original words" in txt and "rewritten and approved" in txt
            return [tu("complete_task", summary="plan", deliverable="CEO plan")]
        raise AssertionError(agent)

    db, rt, worker, llm = setup(tmp_path, script)
    tid = db.create_task(101, "Owner request", "need more client uk, accounting firm, linkedin")
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "needs_review" and t["forward_title"] == "Win UK accounting-firm clients"
    assert "small (assumed)" in t["deliverable"] and t["review_reason"] == "Budget unclear"
    assert [c for c, _ in llm.calls] == [101]           # nothing reached the CEO yet

    rt.reject(tid, "budget 2000 dollar")                # owner corrects in broken words
    asyncio.run(worker.drain())
    assert "2000" in db.task(tid)["deliverable"]

    rt.approve(tid, brief=db.task(tid)["deliverable"] + "\n## Deadline\nMarch")   # owner edits, then approves
    t = db.task(tid)
    assert t["status"] == "done" and t["forwarded_task_id"]
    ceo = db.task(t["forwarded_task_id"])
    assert ceo["agent_id"] == 1 and ceo["source"] == "assistant" and ceo["parent_id"] == tid
    assert ceo["title"] == "Win UK accounting-firm clients" and "Deadline" in ceo["instructions"]
    asyncio.run(worker.drain())
    assert db.task(ceo["id"])["status"] == "done"
    assert db.task(tid)["status"] == "done"             # assistant task is not reopened


def test_assistant_only_has_brief_tools():
    from app.runtime import tools_for
    names = {t["name"] for t in tools_for(101)}
    assert names == {"propose_brief", "ask_for_info", "save_note", "read_notes", "list_files", "read_file"}
    assert "propose_brief" not in {t["name"] for t in tools_for(1)}


def test_cost_modes():
    from app.roster import model_for
    ceo, cmo, bk, asst = ({"id": i, "model_tier": t, "model_override": None}
                          for i, t in ((1, "opus"), (4, "opus"), (52, "haiku"), (101, "sonnet")))
    assert model_for(ceo, "economy")[0] == "claude-sonnet-5-5"
    assert model_for(asst, "economy")[0] == "claude-sonnet-5-5"
    assert model_for(cmo, "economy") == ("claude-haiku-5-5", "medium")
    assert model_for(bk, "economy") == ("claude-haiku-5-5", "low")
    assert model_for(cmo, "balanced")[0] == "claude-opus-5-5"
    assert model_for({**cmo, "model_override": "sonnet"}, "economy")[0] == "claude-sonnet-5-5"


def test_economy_is_default_and_web_search_passed(tmp_path):
    db, rt, worker, llm = setup(tmp_path, lambda a, m: [tu("complete_task", summary="s", deliverable="d")])
    assert db.setting("cost_mode") == "economy"
    db.create_task(4, "t", "i")
    asyncio.run(worker.drain())
    assert llm.calls == [(4, "claude-haiku-5-5")] and llm.last_web_search is True


def test_pause_turn_resumes_without_nudge(tmp_path):
    def script(agent, messages):
        if len(messages) == 1:
            return [{"type": "server_tool_use", "id": "srv_1", "name": "web_search", "input": {"query": "x"}}]
        return [tu("complete_task", summary="s", deliverable="d")]

    db, rt, worker, llm = setup(tmp_path, script)
    tid = db.create_task(60, "t", "i")
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "done" and t["nudges"] == 0 and t["turns"] == 2


def test_daily_knowledge_check_updates_everyone(tmp_path):
    import app.prompts as prompts

    def script(agent, messages):
        return [tu("propose_knowledge_update", topic="UK VAT threshold",
                   update="Threshold is now £X from 1 April.", sources="https://www.gov.uk/x")]

    db, rt, worker, llm = setup(tmp_path, script)
    assert "propose_knowledge_update" in {t["name"] for t in __import__("app.runtime").runtime.tools_for(60)}
    assert "propose_knowledge_update" not in {t["name"] for t in __import__("app.runtime").runtime.tools_for(52)}
    tid = db.create_task(60, "Daily knowledge check", "check")
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "needs_review" and t["kind"] == "knowledge_update"
    assert "UK VAT threshold" not in prompts.system_prompt(52, db.latest_updates_text())   # not before approval
    rt.approve(tid, title="UK VAT threshold", brief=t["deliverable"] + " (edited)")
    assert db.task(tid)["status"] == "done"
    for agent in (1, 52, 101):                                         # every agent now sees it
        p = prompts.system_prompt(agent, db.latest_updates_text())
        assert "UK VAT threshold" in p and "(edited)" in p and p.rstrip().endswith("(edited)")


def test_four_daily_knowledge_duties():
    import json
    from app.worker import DUTIES_FILE
    daily = [d for d in json.loads(DUTIES_FILE.read_text(encoding="utf-8")) if d["cadence"] == "daily"]
    assert sorted(d["agent_id"] for d in daily) == [7, 11, 52, 60, 78, 102, 103]


def test_login_protects_everything_when_password_set(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPANY_NO_AUTOAPP", "1")
    monkeypatch.setenv("OWNER_USERNAME", "jaspal")
    monkeypatch.setenv("OWNER_PASSWORD", "s3cret-pass")
    import app.auth as auth
    auth._fails.clear()
    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app(tmp_path / "a.db", llm=FakeLLM(lambda a, m: []), can_run=lambda: True, background=False)
    with TestClient(app) as c:
        assert c.get("/api/agents").status_code == 401
        r = c.get("/", follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        assert c.get("/healthz").status_code == 200
        assert c.post("/login", data={"username": "jaspal", "password": "wrong"}).status_code == 401
        r = c.post("/login", data={"username": "jaspal", "password": "s3cret-pass"}, follow_redirects=False)
        assert r.status_code == 303 and auth.COOKIE in r.cookies
        assert len(c.get("/api/agents").json()) == 103
        c.get("/logout")
        c.cookies.clear()
        assert c.get("/api/agents").status_code == 401
        for _ in range(5):
            c.post("/login", data={"username": "jaspal", "password": "nope"})
        r = c.post("/login", data={"username": "jaspal", "password": "s3cret-pass"})
        assert "Too many attempts" in r.text   # brute-force lockout


def test_tampered_token_rejected(monkeypatch):
    monkeypatch.setenv("OWNER_PASSWORD", "pw")
    import app.auth as auth
    good = auth.make_token("owner")
    assert auth.valid_token(good)
    raw = base64.urlsafe_b64decode(good).decode().replace("owner|", "admin|")
    assert not auth.valid_token(base64.urlsafe_b64encode(raw.encode()).decode())
    assert not auth.valid_token(auth.make_token("owner", now=0))   # expired


def test_postgres_sql_translation_and_url_parsing():
    from app.db import pg_connect_args, pg_schema, pg_sql
    assert pg_sql("SELECT * FROM t WHERE a=? AND b LIKE '5%'") == "SELECT * FROM t WHERE a=%s AND b LIKE '5%%'"
    assert "BIGSERIAL PRIMARY KEY" in pg_schema("id INTEGER PRIMARY KEY AUTOINCREMENT,")
    assert "DOUBLE PRECISION" in pg_schema("cost REAL NOT NULL")
    a = pg_connect_args("postgresql://postgres.abc:p%40ss@aws-0-eu-central-1.pooler.supabase.com:5432/postgres")
    assert (a["user"], a["password"], a["port"], a["database"]) == ("postgres.abc", "p@ss", 5432, "postgres")
    assert "ssl_context" in a
    with pytest.raises(ValueError):
        pg_connect_args("mysql://x")


def test_insert_returns_id_and_updates_import(tmp_path):
    db = DB(tmp_path / "t.db")
    seed(db)
    assert db.create_task(52, "a", "b") == 1 and db.create_task(52, "c", "d") == 2
    f = tmp_path / "updates.md"
    f.write_text(chr(10).join(["# Latest approved updates", "intro", "", "## 2026-11-25 · New topic",
                             "_Proposed by Compliance Manager_", "", "New body", "", "## 2026-11-20 · Old topic",
                             "_Proposed by Head of Tax_", "", "Old body", ""]), encoding="utf-8")
    assert db.import_updates_file(f) == 2
    assert db.import_updates_file(f) == 0                       # only once
    text = db.latest_updates_text()
    assert text.index("Old topic") > text.index("New topic") and "_Proposed by Head of Tax_" in text
    assert "2026-11-20 · Old topic" in text                     # original date kept
    seed(db)                                                    # re-seeding keeps owner changes
    db.x("UPDATE agents SET model_override='opus', enabled=0 WHERE id=5")
    seed(db)
    assert db.agent(5)["model_override"] == "opus" and db.agent(5)["enabled"] == 0


@pytest.mark.skipif(not __import__("os").environ.get("TEST_DATABASE_URL"), reason="set TEST_DATABASE_URL to run")
def test_postgres_end_to_end():
    import os
    from fastapi.testclient import TestClient
    from app.main import create_app
    url = os.environ["TEST_DATABASE_URL"]
    fake = FakeLLM(lambda a, m: [tu("complete_task", summary="s", deliverable="d")])
    app = create_app(llm=fake, can_run=lambda: True, background=False, db_url=url)
    db = app.state.db
    assert db.pg and len(db.agents()) == 103
    with TestClient(app) as c:
        t = c.post("/api/tasks", json={"agent_id": 52, "title": "pg smoke", "instructions": "x"}).json()
        asyncio.run(app.state.worker.drain())
        assert c.get(f"/api/tasks/{t['id']}").json()["status"] == "done"
        assert c.get("/api/summary").json()["spent_today"] > 0
        assert c.put("/api/settings", json={"daily_budget": 10}).json()["daily_budget"] == 10
        assert len(c.get("/api/agents").json()) == 103
    db.add_knowledge_update("pg test topic", "body", "tester")
    assert "pg test topic" in db.latest_updates_text()
    # clean up only what this test created
    db.x("DELETE FROM knowledge_updates WHERE topic='pg test topic'")
    db.x("DELETE FROM events WHERE task_id=?", (t["id"],))
    db.x("DELETE FROM tasks WHERE id=?", (t["id"],))


# ---------------------------------------------------------------- multi-provider support
import json as _json

import httpx


def openai_transport(replies, seen):
    """Fake OpenAI-compatible server: returns queued chat replies, lists two models."""
    def handler(request: httpx.Request):
        if request.url.path.endswith("/models"):
            if request.headers.get("authorization") != "Bearer good-key":
                return httpx.Response(401, json={"error": {"message": "Invalid API key"}})
            return httpx.Response(200, json={"data": [{"id": "model-b"}, {"id": "models/model-a"}]})
        body = _json.loads(request.content)
        seen.append(body)
        return httpx.Response(200, json=replies.pop(0))
    return httpx.MockTransport(handler)


def chat(content=None, calls=None, finish="stop"):
    msg = {"role": "assistant", "content": content}
    if calls:
        msg["tool_calls"] = [{"id": f"call_{i}", "type": "function",
                              "function": {"name": n, "arguments": _json.dumps(a)}} for i, (n, a) in enumerate(calls)]
    return {"model": "m", "choices": [{"message": msg, "finish_reason": finish}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5}}


def test_openai_message_conversion():
    from app.llm import from_openai_message, to_openai_messages, to_openai_tools
    from app.runtime import TOOLS
    msgs = to_openai_messages("SYS", [
        {"role": "user", "content": "task"},
        {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "signature": "x"},
                                          {"type": "text", "text": "Working"},
                                          {"type": "tool_use", "id": "toolu_01", "name": "list_team", "input": {}}]},
        {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "toolu_01", "content": "#2 COO"},
                                     {"type": "text", "text": "Results from delegates"}]}])
    assert [m["role"] for m in msgs] == ["system", "user", "assistant", "tool", "user"]
    assert msgs[2]["tool_calls"][0]["function"]["name"] == "list_team" and msgs[3]["tool_call_id"] == "toolu_01"
    blocks = from_openai_message(chat("hi", [("save_note", {"note": "x"})])["choices"][0]["message"])
    assert blocks == [{"type": "text", "text": "hi"},
                      {"type": "tool_use", "id": "call_0", "name": "save_note", "input": {"note": "x"}}]
    tools = to_openai_tools(TOOLS)
    assert tools[0]["type"] == "function" and "parameters" in tools[0]["function"]


def test_resolve_model_precedence(tmp_path):
    from app.roster import resolve_model
    db = DB(tmp_path / "t.db")
    seed(db)
    a = db.agent(4)
    assert resolve_model(a, db) == ("anthropic", "claude-haiku-5-5", "medium")          # economy default
    db.set_setting("cost_mode", "single"); db.set_setting("default_model", "groq:llama-x")
    assert resolve_model(a, db) == ("groq", "llama-x", "medium")
    assert resolve_model({**a, "model_override": "openrouter:meta/llama:free"}, db) == \
        ("openrouter", "meta/llama:free", "medium")                                        # ':' inside model id
    assert resolve_model({**a, "model_override": "opus"}, db)[1] == "claude-opus-5-5"


def test_other_provider_runs_a_task_end_to_end(tmp_path):
    from app.llm import Router
    db = DB(tmp_path / "t.db")
    seed(db)
    db.save_api_key("nvidia", "good-key")
    db.x("UPDATE agents SET model_override='nvidia:model-a' WHERE id=52")
    seen = []
    replies = [chat("Let me note that", [("save_note", {"note": "prefers UK"})]),
               chat(None, [("complete_task", {"summary": "done", "deliverable": "# Books categorised"})], "tool_calls")]
    rt = Runtime(db, Router(db, transport=openai_transport(replies, seen)))
    w = Worker(db, rt)
    tid = db.create_task(52, "Categorise", "do it")
    asyncio.run(w.drain())
    t = db.task(tid)
    assert t["status"] == "done" and t["deliverable"] == "# Books categorised"
    assert seen[0]["model"] == "model-a" and seen[0]["messages"][0]["role"] == "system"
    assert seen[1]["messages"][-1] == {"role": "tool", "tool_call_id": "call_0", "content": "Saved."}
    assert "prefers UK" in db.notes(52)[0]


def test_missing_key_fails_with_clear_message(tmp_path):
    from app.llm import Router
    db = DB(tmp_path / "t.db")
    seed(db)
    db.x("UPDATE agents SET model_override='openai:gpt-x' WHERE id=52")
    rt = Runtime(db, Router(db))
    tid = db.create_task(52, "t", "i")
    asyncio.run(Worker(db, rt).drain())
    t = db.task(tid)
    assert t["status"] == "failed" and "No API key saved for ChatGPT" in t["error"]


def test_api_keys_saved_masked_and_tested(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPANY_NO_AUTOAPP", "1")
    monkeypatch.delenv("OWNER_PASSWORD", raising=False)
    from fastapi.testclient import TestClient
    from app.llm import Router
    from app.main import create_app
    app = create_app(tmp_path / "k.db", background=False)
    app.state.runtime.llm = Router(app.state.db, transport=openai_transport([], []))
    with TestClient(app) as c:
        provs = {p["id"]: p for p in c.get("/api/providers").json()}
        assert {"anthropic", "openai", "nvidia", "gemini", "groq", "openrouter", "ollama", "custom"} <= set(provs)
        assert not provs["groq"]["key_saved"]
        r = c.put("/api/providers/groq/key", json={"api_key": "bad-key-123456"}).json()
        assert r["key_saved"] and r["key_hint"] == "••••3456" and "bad-key" not in _json.dumps(r)
        assert c.post("/api/providers/groq/test").json() == {"ok": False, "message": "HTTP 401: Invalid API key"}
        c.put("/api/providers/groq/key", json={"api_key": "good-key"})
        t = c.post("/api/providers/groq/test").json()
        assert t["ok"] and t["models"] == ["model-a", "model-b"]
        assert c.get("/api/summary").json()["api_configured"] is True     # any provider key unblocks agents
        assert c.patch("/api/agents/7", json={"model_override": "groq:model-a"}).status_code == 200
        assert c.get("/api/agents").json()[6]["model"] == "groq:model-a"
        assert c.patch("/api/agents/7", json={"model_override": "nonsense"}).status_code == 400
        assert c.put("/api/settings", json={"cost_mode": "single", "default_model": "groq:model-b"}).status_code == 200
        assert c.get("/api/agents").json()[0]["model"] == "groq:model-b"
        c.put("/api/providers/custom/key", json={"api_key": "k", "base_url": "https://llm.example.com/v1/"})
        assert c.get("/api/providers").json()[-1]["base_url"] == "https://llm.example.com/v1"
        assert c.delete("/api/providers/groq/key").json()["key_saved"] is False
        assert all("good-key" not in e["message"] for e in c.get("/api/events").json())   # keys never logged


# ---------------------------------------------------------------- app connections (MCP hub)
FAKE_TOOLS = [
    {"name": "GMAIL_LIST_LABELS", "description": "List Gmail labels", "inputSchema": {"type": "object", "properties": {}}},
    {"name": "GMAIL_CREATE_EMAIL_DRAFT", "description": "Create a draft",
     "inputSchema": {"$schema": "http://json-schema.org/draft-07/schema#", "type": "object",
                     "properties": {"to": {"type": "string"}, "body": {"type": "string"}}}},
    {"name": "LINKEDIN_CREATE_POST", "description": "Post on LinkedIn", "inputSchema": {"type": "object"}},
    {"name": "COMPOSIO_REMOTE_BASH_TOOL", "description": "Run bash", "inputSchema": {"type": "object"}},
    {"name": "COMPOSIO_MULTI_EXECUTE_TOOL", "description": "Run tools", "inputSchema": {"type": "object"}},
    {"name": "SAFE_THING", "description": "annotated read", "inputSchema": {"type": "object"},
     "annotations": {"readOnlyHint": True}},
]


def mcp_transport(calls, sse=False, key="secret-key-9999"):
    """Fake MCP hub. Records tools/call requests in `calls`."""
    def handler(request: httpx.Request):
        if request.method == "DELETE":
            return httpx.Response(200)
        if request.headers.get("x-api-key") != key:
            return httpx.Response(401, text="bad key")
        msg = _json.loads(request.content)
        if "id" not in msg:                      # notification
            return httpx.Response(202)
        method = msg["method"]
        if method == "initialize":
            result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}, "serverInfo": {"name": "fake"}}
        elif method == "tools/list":
            result = {"tools": FAKE_TOOLS}
        elif method == "tools/call":
            calls.append(msg["params"])
            result = {"content": [{"type": "text", "text": f"ran {msg['params']['name']} with "
                                                           f"{_json.dumps(msg['params']['arguments'])}"}]}
        else:
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": msg["id"], "error": {"message": "nope"}})
        body = {"jsonrpc": "2.0", "id": msg["id"], "result": result}
        headers = {"mcp-session-id": "sess-1"}
        if sse:
            return httpx.Response(200, text=f"event: message\ndata: {_json.dumps(body)}\n\n",
                                  headers={**headers, "content-type": "text/event-stream"})
        return httpx.Response(200, json=body, headers=headers)
    return httpx.MockTransport(handler)


@pytest.mark.parametrize("sse", [False, True])
def test_mcp_client_list_and_call(sse):
    from app.mcp_client import MCPClient, MCPError

    async def go():
        calls = []
        async with MCPClient("https://hub.test/mcp", {"x-api-key": "secret-key-9999"},
                             transport=mcp_transport(calls, sse=sse)) as c:
            tools = await c.list_tools()
            out, err = await c.call_tool("GMAIL_LIST_LABELS", {})
        assert len(tools) == 6 and out.startswith("ran GMAIL_LIST_LABELS") and not err
        with pytest.raises(MCPError, match="refused the key"):
            async with MCPClient("https://hub.test/mcp", {"x-api-key": "wrong"}, transport=mcp_transport([])):
                pass
    asyncio.run(go())


def test_default_rules_and_departments():
    from app.connections import default_departments, default_rule, inner_slug_rule, safe_name
    rules = {t["name"]: default_rule(t) for t in FAKE_TOOLS}
    assert rules == {"GMAIL_LIST_LABELS": "allowed", "GMAIL_CREATE_EMAIL_DRAFT": "approval",
                     "LINKEDIN_CREATE_POST": "approval", "COMPOSIO_REMOTE_BASH_TOOL": "blocked",
                     "COMPOSIO_MULTI_EXECUTE_TOOL": "approval", "SAFE_THING": "allowed"}
    assert inner_slug_rule({"tools": [{"tool_slug": "GMAIL_FETCH_EMAILS"}]}) == "allowed"
    assert inner_slug_rule({"tools": [{"tool_slug": "GMAIL_FETCH_EMAILS"}, {"tool_slug": "GMAIL_SEND_EMAIL"}]}) == "approval"
    assert inner_slug_rule({}) == "approval"
    social = default_departments([{"name": "LINKEDIN_CREATE_POST"}, {"name": "INSTAGRAM_POST_IG_USER_MEDIA"}])
    assert set(social) == {"Marketing", "Executive Leadership"}
    assert len(default_departments([{"name": "GMAIL_SEND_EMAIL"}])) == 11
    assert safe_name("My Hub!", "GMAIL.SEND/EMAIL") == "MyHub__GMAIL_SEND_EMAIL"


def setup_with_hub(tmp_path, script, ceo=False):
    from app.connections import Connections
    db = DB(tmp_path / "t.db")
    seed(db)
    db.set_setting("ceo_handles", "true" if ceo else "false")
    calls = []
    llm = FakeLLM(script)
    rt = Runtime(db, llm, mcp_transport=mcp_transport(calls))
    conns = Connections(db)
    cid = conns.create("Composio", "https://hub.test/mcp", {"x-api-key": "secret-key-9999"})
    conns.store_tools(cid, FAKE_TOOLS, first_time=True)
    return db, rt, Worker(db, rt), llm, calls, cid


def test_agent_reads_app_data_without_approval(tmp_path):
    seen = {}

    def script(agent, messages):
        if len(messages) == 1:
            return [tu("Composio__GMAIL_LIST_LABELS")]
        seen["result"] = last_text(messages)
        return [tu("complete_task", 1, summary="s", deliverable="labels listed")]

    db, rt, w, llm, calls, cid = setup_with_hub(tmp_path, script)
    tid = db.create_task(11, "Check labels", "x")          # Marketing: has access (Gmail -> all departments)
    asyncio.run(w.drain())
    assert db.task(tid)["status"] == "done" and calls == [{"name": "GMAIL_LIST_LABELS", "arguments": {}}]
    assert "ran GMAIL_LIST_LABELS" in seen["result"]
    assert "Composio__COMPOSIO_REMOTE_BASH_TOOL" not in llm.last_tools        # blocked tools are hidden
    assert "Composio__GMAIL_CREATE_EMAIL_DRAFT" in llm.last_tools


def test_write_action_waits_for_approval_then_runs_with_edits(tmp_path):
    seen = {}

    def script(agent, messages):
        txt = last_text(messages)
        if len(messages) == 1:
            return [tu("Composio__GMAIL_CREATE_EMAIL_DRAFT", to="me@example.com", body="Hello drfat")]
        seen["result"] = txt
        return [tu("complete_task", 1, summary="s", deliverable="draft created")]

    db, rt, w, llm, calls, cid = setup_with_hub(tmp_path, script)
    tid = db.create_task(11, "Draft email", "x")
    asyncio.run(w.drain())
    t = db.task(tid)
    assert t["status"] == "waiting_approval" and calls == []           # nothing ran yet
    a = db.one("SELECT * FROM actions WHERE task_id=?", (tid,))
    assert a["status"] == "pending" and a["tool"] == "GMAIL_CREATE_EMAIL_DRAFT"
    asyncio.run(rt.approve_action(a["id"], {"to": "me@example.com", "body": "Hello draft"}))
    assert calls == [{"name": "GMAIL_CREATE_EMAIL_DRAFT", "arguments": {"to": "me@example.com", "body": "Hello draft"}}]
    asyncio.run(w.drain())
    assert db.task(tid)["status"] == "done"
    assert "approved this action (with the owner's edits)" in seen["result"] and "Hello draft" in seen["result"]
    assert db.one("SELECT status FROM actions WHERE id=?", (a["id"],))["status"] == "done"


def test_declined_action_is_not_run(tmp_path):
    seen = {}

    def script(agent, messages):
        if len(messages) == 1:
            return [tu("Composio__LINKEDIN_CREATE_POST", text="Big news!")]
        seen["result"] = last_text(messages)
        return [tu("complete_task", 1, summary="s", deliverable="not posted")]

    db, rt, w, llm, calls, cid = setup_with_hub(tmp_path, script)
    tid = db.create_task(15, "Post", "x")                  # Social Media Manager (Marketing)
    asyncio.run(w.drain())
    a = db.one("SELECT * FROM actions WHERE task_id=?", (tid,))
    rt.decline_action(a["id"], "Not today")
    asyncio.run(w.drain())
    assert calls == [] and db.task(tid)["status"] == "done" and "DECLINED" in seen["result"]


def test_departments_limit_who_sees_social_tools(tmp_path):
    from app.connections import Connections
    db = DB(tmp_path / "t.db")
    seed(db)
    conns = Connections(db)
    cid = conns.create("Social", "https://hub.test/mcp", {})
    conns.store_tools(cid, [t for t in FAKE_TOOLS if t["name"].startswith("LINKEDIN")], first_time=True)
    rt = Runtime(db, FakeLLM(lambda a, m: []))
    assert rt.external_tools(db.agent(15))                     # marketing: yes
    assert not rt.external_tools(db.agent(52))                 # bookkeeper: no
    assert not rt.external_tools(db.agent(101))                # owner's assistant: never


def test_connections_api_masks_secrets(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPANY_NO_AUTOAPP", "1")
    monkeypatch.delenv("OWNER_PASSWORD", raising=False)
    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app(tmp_path / "c.db", llm=FakeLLM(lambda a, m: []), can_run=lambda: True, background=False)
    app.state.runtime.mcp_transport = mcp_transport([])
    with TestClient(app) as c:
        r = c.post("/api/connections", json={"name": "Composio", "url": "https://hub.test/mcp",
                                             "header_name": "x-api-key", "api_key": "secret-key-9999"}).json()
        assert r["ok"] and r["connection"]["counts"] == {"allowed": 2, "approval": 3, "blocked": 1}
        dump = _json.dumps(c.get("/api/connections").json(), ensure_ascii=False) + _json.dumps(c.get("/api/events").json())
        assert "secret-key-9999" not in dump and "••••9999" in dump
        cid = r["connection"]["id"]
        assert c.put(f"/api/connections/{cid}/tools/LINKEDIN_CREATE_POST", json={"rule": "blocked"}).json()["counts"]["blocked"] == 2
        bad = c.post("/api/connections", json={"url": "https://hub.test/mcp", "api_key": "wrong"}).json()
        assert bad["ok"] is False and "refused the key" in bad["message"]
        assert c.delete(f"/api/connections/{cid}").json() == {"ok": True}


def test_mismatched_provider_model_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPANY_NO_AUTOAPP", "1")
    monkeypatch.delenv("OWNER_PASSWORD", raising=False)
    from fastapi.testclient import TestClient
    from app.llm import Router
    from app.main import create_app
    app = create_app(tmp_path / "m.db", background=False)
    app.state.runtime.llm = Router(app.state.db, transport=openai_transport([], []))
    app.state.db.save_api_key("groq", "good-key")
    with TestClient(app) as c:
        r = c.put("/api/settings", json={"cost_mode": "single", "default_model": "groq:qwen3:4b-instruct"})
        assert r.status_code == 400 and "no model called 'qwen3:4b-instruct'" in r.json()["detail"]
        assert c.put("/api/settings", json={"cost_mode": "single", "default_model": "groq:model-a"}).status_code == 200
        assert c.patch("/api/agents/5", json={"model_override": "groq:nope"}).status_code == 400
        assert c.patch("/api/agents/5", json={"model_override": "groq:model-b"}).status_code == 200


def test_gemini_thought_signature_round_trip():
    from app.llm import from_openai_message, strip_private, to_openai_messages
    msg = {"role": "assistant", "content": None, "tool_calls": [{"id": "c1", "type": "function",
           "function": {"name": "x", "arguments": "{}"}, "extra_content": {"google": {"thought_signature": "SIG"}}}]}
    blocks = from_openai_message(msg)
    back = to_openai_messages("s", [{"role": "user", "content": "hi"}, {"role": "assistant", "content": blocks}])
    assert back[2]["tool_calls"][0]["extra_content"] == {"google": {"thought_signature": "SIG"}}
    assert "_extra" not in strip_private([{"role": "assistant", "content": blocks}])[0]["content"][0]


# ---------------------------------------------------------------- files & finance
STATEMENT_CSV = ("Date,Description,Amount\n2026-10-01,Adobe Creative Cloud,-54.99\n2026-10-03,Client payment ACME Ltd,2400.00\n"
                 "2026-10-05,Uber,-18.40\n2026-10-09,HMRC VAT,\"-1,120.00\"\n2026-10-12,Pret A Manger,(9.85)\n")


def tiny_pdf(text: str) -> bytes:
    """A minimal one-page PDF with real text (no extra libraries)."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


def test_readers_and_writers(tmp_path):
    from app.files import FileStore, make_docx, make_xlsx, parse_amount, read_for_agent, summarize, table_rows
    db = DB(tmp_path / "t.db")
    store = FileStore(db, tmp_path / "files")
    pdf = store.save("statement.pdf", tiny_pdf("Opening balance 1000.00"), source="owner")
    assert "Opening balance 1000.00" in read_for_agent(store, pdf)
    csvf = store.save("statement.csv", STATEMENT_CSV.encode(), source="owner")
    assert "Adobe Creative Cloud" in read_for_agent(store, csvf)
    rows = table_rows(csvf, store.data(csvf))
    out = summarize(rows, "", ["Amount"])
    assert "TOTAL | 5 | 1,196.76" in out                      # 2400 - 54.99 - 18.40 - 1120 - 9.85, exact
    assert parse_amount("(9.85)") == -__import__("decimal").Decimal("9.85")
    assert parse_amount("1.234,56") == __import__("decimal").Decimal("1234.56")
    x = store.save("pl.xlsx", make_xlsx('{"sheets":[{"name":"P&L","rows":[["Item","Amount"],["Sales","2400"],'
                                        '["Costs",-1203.24],["Profit","=B2+B3"]]}]}'), source="agent")
    from openpyxl import load_workbook
    ws = load_workbook(tmp_path / "files" / x["stored_name"]).active
    assert ws.title == "P&L" and ws["B2"].value == 2400 and ws["B4"].value == "=B2+B3"
    assert "Sales" in read_for_agent(store, x)
    d = store.save("letter.docx", make_docx("# Report\n\nHello **client**\n- point one\n| A | B |\n|---|---|\n| 1 | 2 |"),
                   source="agent")
    text = read_for_agent(store, d)
    assert "Report" in text and "Hello client" in text and "point one" in text
    img = store.save("receipt.png", b"\x89PNG\r\n\x1a\nfake", source="owner")
    assert "needs a Claude model" in read_for_agent(store, img, images_ok=False)
    assert read_for_agent(store, img, images_ok=True)[1]["type"] == "image"
    import pytest as _p
    with _p.raises(ValueError):
        store.save("virus.exe", b"MZ", source="owner")


def test_bookkeeper_turns_statement_into_excel(tmp_path):
    seen = {}

    def script(agent, messages):
        n = len(messages)
        if n == 1:
            seen["prompt"] = messages[0]["content"]
            return [tu("read_file", file_id=1, offset=0, sheet="")]
        if n == 3:
            seen["read"] = last_text(messages)
            cat = ("Date,Description,Amount,Category\n2026-10-01,Adobe,-54.99,Software\n2026-10-03,ACME,2400,Sales\n"
                   "2026-10-05,Uber,-18.40,Travel\n2026-10-09,HMRC VAT,-1120,VAT\n2026-10-12,Pret,-9.85,Meals\n")
            return [tu("write_file", 1, file_name="ACME categorised", format="csv", content=cat)]
        if n == 5:
            return [tu("table_totals", 2, file_id=2, group_by="Category", sum_columns=["Amount"],
                       filter_column="", filter_contains="")]
        if n == 7:
            seen["totals"] = last_text(messages)
            return [tu("write_file", 3, file_name="ACME P&L", format="xlsx",
                       content='{"sheets":[{"name":"P&L","rows":[["Line","Amount"],["Sales",2400],["Total","=SUM(B2:B2)"]]}]}')]
        return [tu("complete_task", 4, summary="done", deliverable="See ACME P&L.xlsx")]

    db = DB(tmp_path / "t.db")
    seed(db)
    from app.files import FileStore
    rt = Runtime(db, FakeLLM(script), files_dir=tmp_path / "files")
    cid = db.insert("INSERT INTO clients(name, country, industry, services, notes, created_at) "
                    "VALUES ('ACME Ltd','UK','Consulting','Bookkeeping','Year end 31 March','x')")
    rt.files.save("statement.csv", STATEMENT_CSV.encode(), source="owner", client_id=cid)
    tid = db.create_task(52, "Categorise October", "Do it", client_id=cid)
    import app.runtime as R
    orig = R.FileStore
    R.FileStore = lambda db_, folder=None: orig(db_, tmp_path / "files")   # task message uses the test folder
    try:
        asyncio.run(Worker(db, rt).drain())
    finally:
        R.FileStore = orig
    assert db.task(tid)["status"] == "done"
    assert "Client: ACME Ltd" in seen["prompt"] and "#1 statement.csv" in seen["prompt"]
    assert "Adobe Creative Cloud" in seen["read"]
    assert "Sales | 1 | 2,400.00" in seen["totals"] and "TOTAL | 5 | 1,196.76" in seen["totals"]
    outs = db.q("SELECT name, source, client_id, task_id FROM files WHERE source='agent' ORDER BY id")
    assert [o["name"] for o in outs] == ["ACME categorised.csv", "ACME P&L.xlsx"]
    assert all(o["client_id"] == cid and o["task_id"] == tid for o in outs)


def test_delegated_task_sees_manager_files(tmp_path):
    from app.files import FileStore
    db = DB(tmp_path / "t.db")
    seed(db)
    store = FileStore(db, tmp_path / "f")
    parent = db.create_task(47, "p", "i")
    store.save("bank.csv", b"a,b\n1,2", source="owner", task_id=parent)
    child = db.create_task(52, "c", "i", source="delegation", parent_id=parent)
    assert [f["name"] for f in store.for_task(child)] == ["bank.csv"]
    other = db.create_task(52, "x", "i")
    assert store.for_task(other) == []                     # no access to unrelated files


def test_upload_download_and_clients_api(tmp_path, monkeypatch):
    monkeypatch.setenv("COMPANY_NO_AUTOAPP", "1")
    monkeypatch.delenv("OWNER_PASSWORD", raising=False)
    from fastapi.testclient import TestClient
    from app.main import create_app
    app = create_app(tmp_path / "f.db", llm=FakeLLM(lambda a, m: []), can_run=lambda: True, background=False)
    from app.files import FileStore
    app.state.runtime.files = FileStore(app.state.db, tmp_path / "files")
    with TestClient(app) as c:
        cl = c.post("/api/clients", json={"name": "ACME Ltd", "country": "UK"}).json()
        up = c.post("/api/files", files={"file": ("Oct statement.csv", STATEMENT_CSV.encode(), "text/csv")},
                    data={"client_id": str(cl["id"])}).json()
        assert up["name"] == "Oct statement.csv" and up["client_id"] == cl["id"]
        assert c.get(up["url"]).content == STATEMENT_CSV.encode()
        assert c.post("/api/files", files={"file": ("x.exe", b"MZ", "application/octet-stream")}).status_code == 400
        t = c.post("/api/tasks", json={"agent_id": 52, "title": "Cat", "instructions": "go", "client_id": cl["id"],
                                       "file_ids": [up["id"]]}).json()
        detail = c.get(f"/api/tasks/{t['id']}").json()
        assert detail["client"]["name"] == "ACME Ltd" and [f["name"] for f in detail["files"]] == ["Oct statement.csv"]
        assert c.get("/api/clients").json()[0]["files"] == 1
        assert c.get(f"/api/clients/{cl['id']}").json()["tasks"][0]["id"] == t["id"]
        assert c.delete(f"/api/files/{up['id']}").json() == {"ok": True}


def test_busy_provider_retries_later_not_immediately(tmp_path):
    from app.llm import ProviderError

    class Busy(FakeLLM):
        async def respond(self, **kw):
            self.calls.append(1)
            raise ProviderError("HTTP 503: high demand", 503)

    db = DB(tmp_path / "t.db")
    seed(db)
    llm = Busy(lambda a, m: [])
    w = Worker(db, Runtime(db, llm))
    tid = db.create_task(52, "t", "i")
    asyncio.run(w.drain())
    t = db.task(tid)
    assert t["status"] == "queued" and t["attempts"] == 1 and t["not_before"] and len(llm.calls) == 1   # waits
    db.x("UPDATE tasks SET not_before=NULL WHERE id=?", (tid,))
    asyncio.run(w.drain())
    assert db.task(tid)["attempts"] == 2


# ---------------------------------------------------------------- free online tools
def services_transport(seen):
    import base64 as b64

    def handler(request: httpx.Request):
        u = str(request.url)
        seen.append((request.method, u, dict(request.headers)))
        if "api.tavily.com" in u:
            return httpx.Response(200, json={"answer": "Threshold is £90,000.", "results": [
                {"title": "VAT registration", "url": "https://www.gov.uk/vat-registration", "content": "You must register..."}]})
        if u.startswith("https://r.jina.ai/"):
            return httpx.Response(200, text="Example Domain\nThis domain is for examples.")
        if "company-information.service.gov.uk/search" in u:
            return httpx.Response(200, json={"items": [{"title": "TESCO PLC", "company_number": "00445790",
                                                        "company_status": "active", "address_snippet": "Welwyn",
                                                        "date_of_creation": "1947-11-27"}]})
        if "company-information.service.gov.uk/company/00445790/officers" in u:
            return httpx.Response(200, json={"items": [{"name": "SMITH, Jane", "officer_role": "director",
                                                        "appointed_on": "2020-01-01"}]})
        if "company_tickers.json" in u:
            return httpx.Response(200, json={"0": {"cik_str": 320193, "ticker": "AAPL", "title": "Apple Inc."}})
        if "companyfacts/CIK0000320193" in u:
            return httpx.Response(200, json={"entityName": "Apple Inc.", "facts": {"us-gaap": {"NetIncomeLoss": {"units": {"USD": [
                {"val": 1000, "form": "10-K", "fp": "FY", "end": "2025-09-27", "filed": "2025-11-01"}]}}}}})
        if "ai/run/@cf/black-forest-labs/flux-1-schnell" in u:
            return httpx.Response(200, json={"result": {"image": b64.b64encode(b"\x89PNG fake").decode()}, "success": True})
        return httpx.Response(404, text="not mocked")
    return httpx.MockTransport(handler)


def test_free_online_tools(tmp_path):
    from app.services import Services
    db = DB(tmp_path / "t.db")
    seen = []
    sv = Services(db, services_transport(seen))
    assert [t["name"] for t in sv.tools_for_department("Marketing")] == ["read_webpage"]   # Jina needs no key
    sv.save("tavily", "tvly-key")
    sv.save("companies_house", "ch-key")
    sv.save("sec_edgar", contact="ops@example.com")
    sv.save("cloudflare", "cf-token", account="acc123")
    names = {t["name"] for t in sv.tools_for_department("Marketing")}
    assert names == {"search_web", "read_webpage", "uk_company_lookup", "us_company_filings", "generate_image"}
    assert "generate_image" not in {t["name"] for t in sv.tools_for_department("Tax Services")}
    run = lambda tool, inp, **kw: asyncio.run(sv.call(tool, inp, **kw))
    assert "£90,000" in run("search_web", {"query": "vat", "max_results": 3})
    assert seen[-1][2]["authorization"] == "Bearer tvly-key"
    assert "Example Domain" in run("read_webpage", {"url": "https://example.com"})
    assert "TESCO PLC | No. 00445790" in run("uk_company_lookup", {"action": "search", "query": "Tesco"})
    assert seen[-1][2]["authorization"].startswith("Basic ")
    assert "SMITH, Jane | director" in run("uk_company_lookup", {"action": "officers", "query": "00445790"})
    assert "Apple Inc. | ticker AAPL | CIK 320193" in run("us_company_filings", {"action": "find", "query": "aapl"})
    assert "ops@example.com" in seen[-1][2]["user-agent"]
    assert "NetIncomeLoss: 1,000" in run("us_company_filings", {"action": "facts", "query": "320193"})
    saved = {}
    out = run("generate_image", {"prompt": "office", "file_name": "post"}, save_file=lambda n, d: saved.update({n: d}) or "ok")
    assert out == "ok" and saved == {"post.png": b"\x89PNG fake"}
    sv.remove("tavily")
    assert "search_web" not in {t["name"] for t in sv.tools_for_department("Marketing")}


def test_agent_uses_search_and_makes_image(tmp_path):
    from app.services import Services

    def script(agent, messages):
        n = len(messages)
        if n == 1:
            return [tu("search_web", query="UK VAT threshold 2026", max_results=2)]
        if n == 3:
            assert "£90,000" in last_text(messages)
            return [tu("generate_image", 1, prompt="VAT reminder graphic", file_name="VAT post")]
        return [tu("complete_task", 2, summary="s", deliverable="see VAT post.png")]

    db = DB(tmp_path / "t.db")
    seed(db)
    seen = []
    rt = Runtime(db, FakeLLM(script), mcp_transport=services_transport(seen), files_dir=tmp_path / "files")
    rt.services.save("tavily", "k")
    rt.services.save("cloudflare", "t", account="a")
    tid = db.create_task(15, "VAT post", "make it")          # Social media manager (Marketing)
    asyncio.run(Worker(db, rt).drain())
    assert db.task(tid)["status"] == "done"
    assert [f["name"] for f in rt.files.for_task(tid)] == ["VAT post.png"]


def test_media_tools_make_real_video(tmp_path):
    from app.media import Media, find_ffmpeg, piper_ready
    if not find_ffmpeg():
        pytest.skip("FFmpeg not installed")
    import subprocess
    from app.files import FileStore
    db = DB(tmp_path / "t.db")
    store = FileStore(db, tmp_path / "files")
    m = Media(db, store)
    ff = find_ffmpeg()
    p = tmp_path / "s.png"
    subprocess.run([ff, "-y", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=blue:s=640x480:d=1", "-frames:v", "1", str(p)],
                   check=True)
    img = store.save("s.png", p.read_bytes(), source="agent")
    saved = {}

    def save(n, d):
        saved[n] = store.save(n, d, source="agent")
        return f"Created {n}"
    allowed = lambda: {f["id"]: f for f in db.q("SELECT * FROM files")}
    out = asyncio.run(m.call("make_video", {"image_file_ids": [img["id"]], "audio_file_id": 0, "subtitles_file_id": 0,
                                            "caption": "Hello", "format": "square", "seconds_per_image": 2,
                                            "file_name": "clip"}, allowed=allowed(), save=save))
    assert out == "Created clip.mp4" and saved["clip.mp4"]["size"] > 1000
    assert "No file #999" in asyncio.run(m.call("edit_video", {"file_id": 999, "action": "trim", "start_seconds": 0,
                                                               "end_seconds": 1, "format": "square", "other_file_id": 0,
                                                               "file_name": "x"}, allowed=allowed(), save=save))
    if piper_ready():
        assert asyncio.run(m.call("text_to_speech", {"text": "Hi", "file_name": "v"}, allowed=allowed(),
                                  save=save)) == "Created v.mp3"


def test_transcribe_makes_subtitles(tmp_path):
    from app.media import Media, find_ffmpeg
    if not find_ffmpeg():
        pytest.skip("FFmpeg not installed")
    import subprocess
    from app.files import FileStore
    db = DB(tmp_path / "t.db")
    db.save_api_key("groq", "gk")
    store = FileStore(db, tmp_path / "files")
    seen = []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return httpx.Response(200, json={"text": "Hello there", "segments": [{"start": 0.0, "end": 1.2, "text": " Hello there"}]})
    m = Media(db, store, transport=httpx.MockTransport(handler))
    w = tmp_path / "a.wav"
    subprocess.run([find_ffmpeg(), "-y", "-loglevel", "error", "-f", "lavfi", "-i", "sine=d=1", str(w)], check=True)
    f = store.save("talk.wav", w.read_bytes(), source="owner")
    saved = {}
    out = asyncio.run(m.call("transcribe", {"file_id": f["id"]}, allowed={f["id"]: f},
                             save=lambda n, d: saved.update({n: d}) or f"Created {n}"))
    assert "Hello there" in out and seen == ["Bearer gk"]
    assert saved["talk subtitles.srt"].decode().startswith("1\n00:00:00,000 --> 00:00:01,200\nHello there")


# ---------------------------------------------------------------- the CEO decides first
def test_ceo_reviews_and_approves_instead_of_owner(tmp_path):
    def script(agent, messages):
        txt = last_text(messages)
        if agent == 1:
            assert "Their deliverable" in messages[0]["content"]
            return [tu("decide", decision="approve", message="Good work")]
        return [tu("submit_for_review", summary="posts", deliverable="3 posts", reason="public")]

    db, rt, worker, llm = setup(tmp_path, script, ceo=True)
    tid = db.create_task(15, "Posts", "Write posts")
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "done" and t["handler"] == "ceo"
    d = db.one("SELECT * FROM tasks WHERE decides=?", (tid,))
    assert d["agent_id"] == 1 and d["status"] == "done" and d["source"] == "review"
    assert "decide" in llm.last_tools and "delegate_task" not in llm.last_tools


def test_ceo_answers_question_and_sends_back_then_escalates(tmp_path):
    def script(agent, messages):
        txt = last_text(messages)
        if agent == 1:
            if "Their question" in messages[0]["content"]:
                return [tu("decide", decision="answer", message="UK only")]
            return [tu("decide", decision="send_back", message="Add numbers")]
        if "CEO's answer" in txt:
            return [tu("submit_for_review", 1, summary="v", deliverable="Using " + txt.split("answer: ")[1], reason="r")]
        if "REJECTED" in txt:
            return [tu("submit_for_review", 2, summary="v", deliverable="again", reason="r")]
        return [tu("ask_for_info", question="Which country?")]

    db, rt, worker, _ = setup(tmp_path, script, ceo=True)
    tid = db.create_task(10, "Positioning", "Write positioning")
    asyncio.run(worker.drain())
    t = db.task(tid)
    # answered by the CEO, then sent back twice, then the third send-back goes to the owner instead
    assert t["status"] == "needs_review" and t["handler"] == "owner" and t["review_rounds"] == 2
    assert "Sent back 2 times" in t["ceo_note"]
    rt.approve(tid)
    assert db.task(tid)["status"] == "done"


def test_ceo_escalation_reaches_owner_inbox(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.delenv("OWNER_PASSWORD", raising=False)
    app = main.create_app(tmp_path / "t.db", llm=FakeLLM(lambda a, m: [tu("decide", decision="escalate",
                          message="Needs your bank details. I recommend Barclays.")] if a == 1 else
                          [tu("ask_for_info", question="Bank details?")]), can_run=lambda: True, background=False)
    db, w = app.state.db, app.state.worker
    c = TestClient(app)
    tid = db.create_task(52, "Pay run", "x")
    held = db.create_task(53, "Other", "y")
    asyncio.run(w.drain())
    t = db.task(tid)
    assert t["status"] == "waiting_human" and t["handler"] == "owner" and "Barclays" in t["ceo_note"]
    inbox = c.get("/api/tasks?status=waiting_human&for_owner=1").json()
    assert {x["id"] for x in inbox} == {tid, held}


def test_ceo_never_approves_money_movement(tmp_path):
    def script(agent, messages):
        if agent == 1:
            return [tu("decide", decision="approve", message="ok")]
        return [tu("Composio__QUICKBOOKS_CREATE_PAYMENT", amount=500)]

    db, rt, w, llm, calls, cid = setup_with_hub(tmp_path, script, ceo=True)
    from app.connections import Connections
    Connections(db).store_tools(cid, FAKE_TOOLS + [{"name": "QUICKBOOKS_CREATE_PAYMENT", "description": "Pay",
                                                    "inputSchema": {"type": "object"}}], first_time=True)
    tid = db.create_task(52, "Pay supplier", "x")       # accounting
    asyncio.run(w.drain())
    t = db.task(tid)
    assert t["status"] == "waiting_approval" and t["handler"] == "owner" and calls == []
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE decides=?", (tid,))["n"] == 0


def test_meetings_group_people_who_are_talking(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.delenv("OWNER_PASSWORD", raising=False)
    app = main.create_app(tmp_path / "t.db", llm=FakeLLM(lambda a, m: []), can_run=lambda: True, background=False)
    db = app.state.db
    p = db.create_task(1, "Q1 plan", "x")
    db.update_task(p, status="waiting_delegate")
    k1 = db.create_task(4, "Marketing", "x", source="delegation", parent_id=p)
    db.update_task(k1, status="waiting_delegate")
    db.create_task(15, "Posts", "x", source="delegation", parent_id=k1)
    db.create_task(2, "COO part", "x", source="delegation", parent_id=p)
    db.create_task(60, "Alone", "x")
    m = TestClient(app).get("/api/office").json()["meetings"]
    assert len(m) == 1 and m[0]["agents"] == [1, 2, 4, 15] and m[0]["topic"] == "Q1 plan"


# ---------------------------------------------------------------- mix mode and learning from approved work
def test_mix_mode_keeps_ceo_on_claude_and_team_local(tmp_path):
    from app.roster import resolve_model
    db = DB(tmp_path / "t.db")
    seed(db)
    db.set_setting("cost_mode", "mix")
    assert db.setting("team_model") == "ollama:qwen3:4b-instruct"
    assert resolve_model(db.agent(1), db)[:2] == ("anthropic", "claude-sonnet-5-5")
    assert resolve_model(db.agent(101), db)[:2] == ("anthropic", "claude-sonnet-5-5")
    assert resolve_model(db.agent(52), db)[:2] == ("ollama", "qwen3:4b-instruct")
    db.set_setting("team_model", "groq:llama-3.3-70b-versatile")
    assert resolve_model(db.agent(15), db)[:2] == ("groq", "llama-3.3-70b-versatile")


def test_approved_work_becomes_examples_and_training_data(tmp_path, monkeypatch):
    import json as _json
    from app import examples
    seen = {}

    def script(agent, messages):
        seen.setdefault(agent, []).append(messages[0]["content"])
        return [tu("submit_for_review", summary="s", deliverable="## LinkedIn post\nGreat bookkeeping copy", reason="public")]

    db, rt, worker, _ = setup(tmp_path, script)
    t1 = db.create_task(15, "LinkedIn post about bookkeeping", "Write a LinkedIn post about outsourced bookkeeping")
    asyncio.run(worker.drain())
    rt.approve(t1)
    assert examples.count(db) == 1 and examples.is_example(db, t1)
    t2 = db.create_task(15, "LinkedIn post about payroll", "Write a LinkedIn post about payroll services")
    asyncio.run(worker.drain())
    assert "Approved work to learn from" in seen[15][-1] and "Great bookkeeping copy" in seen[15][-1]
    t3 = db.create_task(60, "VAT return checklist", "Prepare a VAT return checklist")   # other department: no example
    asyncio.run(worker.drain())
    assert "Approved work to learn from" not in seen[60][-1]
    rows = [_json.loads(x) for x in examples.training_jsonl(db).splitlines()]
    assert len(rows) == 1 and rows[0]["messages"][2]["content"].startswith("## LinkedIn post")
    db.update_task(t1, no_example=1)       # owner says "don't learn from this"
    assert examples.count(db) == 0


def test_training_api(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    monkeypatch.delenv("OWNER_PASSWORD", raising=False)
    app = main.create_app(tmp_path / "t.db", llm=FakeLLM(lambda a, m: []), can_run=lambda: True, background=False)
    c = TestClient(app)
    db = app.state.db
    tid = db.create_task(15, "Post", "x")
    db.update_task(tid, status="done", deliverable="text")
    db.event(tid, 15, "approved", "Approved by CEO")
    assert c.get("/api/training").json() == {"examples": 1}
    assert c.get(f"/api/tasks/{tid}").json()["example"] is True
    assert c.post(f"/api/tasks/{tid}/example", json={"use": False}).json() == {"example": False}
    assert c.get("/api/training/export").text == ""
    r = c.put("/api/settings", json={"cost_mode": "mix", "team_model": "ollama:qwen3:4b-instruct"}).json()
    assert r["cost_mode"] == "mix" and r["team_model"] == "ollama:qwen3:4b-instruct"


def _gemini_transport(exhausted: set, seen: list):
    import httpx as _h
    def handler(req):
        body = _json.loads(req.content)
        seen.append(body["model"])
        if body["model"] in exhausted:
            return _h.Response(429, text='[{"error": {"code": 429, "message": "Quota exceeded for metric: '
                               'generate_content_free_tier_requests ... requests per day ... Please retry in 2h5m3.5s."}}]')
        return _h.Response(200, json={"choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
            {"id": "c1", "type": "function", "function": {"name": "complete_task", "arguments": _json.dumps(
                {"summary": "ok", "deliverable": "# Done on " + body["model"]})}}]}, "finish_reason": "tool_calls"}]})
    return _h.MockTransport(handler)


def test_gemini_free_falls_back_to_next_model(tmp_path):
    from app.llm import GEMINI_FREE_CHAIN, Router
    db = DB(tmp_path / "t.db")
    seed(db)
    db.save_api_key("gemini", "k")
    db.x("UPDATE agents SET model_override='gemini:gemini-2.5-flash' WHERE id=52")
    seen = []
    rt = Runtime(db, Router(db, transport=_gemini_transport({"gemini-2.5-flash", GEMINI_FREE_CHAIN[0]}, seen)))
    tid = db.create_task(52, "Hi", "do it")
    asyncio.run(Worker(db, rt).drain())
    t = db.task(tid)
    assert t["status"] == "done" and t["deliverable"] == f"# Done on {GEMINI_FREE_CHAIN[1]}"
    assert seen[:3] == ["gemini-2.5-flash", GEMINI_FREE_CHAIN[0], GEMINI_FREE_CHAIN[1]]   # no waiting on a daily limit


def test_gemini_all_used_up_waits_instead_of_failing(tmp_path):
    from app.llm import GEMINI_FREE_CHAIN, Router
    db = DB(tmp_path / "t.db")
    seed(db)
    db.save_api_key("gemini", "k")
    db.x("UPDATE agents SET model_override='gemini:gemini-2.5-flash' WHERE id=52")
    rt = Runtime(db, Router(db, transport=_gemini_transport(set(GEMINI_FREE_CHAIN) | {"gemini-2.5-flash"}, [])))
    tid = db.create_task(52, "Hi", "do it")
    asyncio.run(rt.run(tid))
    t = db.task(tid)
    assert t["status"] == "queued" and t["attempts"] == 0 and t["not_before"]
    wait = datetime.fromisoformat(t["not_before"]) - datetime.now(timezone.utc)
    assert 7000 < wait.total_seconds() < 7600                     # about 2h05m, from Google's message
    assert "carries on by itself" in db.q("SELECT message FROM events WHERE task_id=? ORDER BY id DESC", (tid,))[0]["message"]


def _acc_transport(seen: list):
    import httpx as _h
    def handler(req):
        seen.append((req.method, str(req.url)))
        u = str(req.url)
        if "tokens/bearer" in u or "identity.xero.com/connect/token" in u:
            return _h.Response(200, json={"access_token": "AT", "refresh_token": "RT", "expires_in": 3600})
        if u.startswith("https://api.xero.com/connections"):
            return _h.Response(200, json=[{"tenantId": "T1", "tenantName": "Demo Org"}])
        if "/query" in u:
            return _h.Response(200, json={"QueryResponse": {"Invoice": [{"Id": "1", "TotalAmt": 100}]}})
        if req.method == "POST" and u.split("?")[0].endswith("/invoice"):
            return _h.Response(200, json={"Invoice": {"Id": "9"}})
        return _h.Response(200, json={"ok": True})
    return _h.MockTransport(handler)


def _qbo_setup(tmp_path, seen):
    import asyncio as _a
    from app.accounting import ACCOUNTING_DEPTS, tools_for as acc_tools
    db = DB(tmp_path / "t.db")
    seed(db)
    db.set_setting("ceo_handles", "false")
    rt = Runtime(db, FakeLLM(lambda a, m: []), mcp_transport=_acc_transport(seen))
    cid = rt.conns.create("QuickBooks Online", "builtin://quickbooks?env=sandbox", {"client_id": "id", "client_secret": "s"})
    rt.conns.store_tools(cid, acc_tools("quickbooks"), first_time=True)
    rt.conns.update(cid, departments=list(ACCOUNTING_DEPTS))
    link = rt.accounting.auth_link(rt.conns.get(cid), "http://localhost:8080/api/oauth/callback")
    state = link.split("state=")[1]
    assert rt.accounting.conn_for_state(state) == cid
    _a.run(rt.accounting.finish_connect(cid, "CODE", "http://localhost:8080/api/oauth/callback", "REALM1"))
    return db, rt, cid


def test_quickbooks_read_runs_and_write_needs_approval(tmp_path):
    seen = []
    db, rt, cid = _qbo_setup(tmp_path, seen)
    assert rt.conns.get(cid)["headers"]["realm_id"] == "REALM1"
    rules = rt.conns.get(cid)["tool_rules"]
    assert rules["QUERY_RECORDS"] == "allowed" and rules["CREATE_RECORD"] == "approval"
    tools = {t["_tool"]: t["name"] for t in rt.external_tools(db.agent(47)).values()}
    script = iter([
        [tu(tools["QUERY_RECORDS"], query="SELECT * FROM Invoice")],
        [tu(tools["CREATE_RECORD"], entity="Invoice", data={"Line": []})],
        [tu("complete_task", summary="done", deliverable="# Invoice drafted")],
    ])
    rt.llm = FakeLLM(lambda a, m: next(script))
    tid = db.create_task(47, "Invoices", "check and create")
    asyncio.run(rt.run(tid))
    t = db.task(tid)
    assert t["status"] == "waiting_approval"
    assert any("/v3/company/REALM1/query" in u for _, u in seen)
    a = db.one("SELECT * FROM actions WHERE task_id=?", (tid,))
    asyncio.run(rt.approve_action(a["id"]))
    assert any(m == "POST" and "/v3/company/REALM1/invoice" in u for m, u in seen)
    asyncio.run(rt.run(tid))
    assert db.task(tid)["status"] == "done"


def test_accounting_money_and_voids_are_owner_only(tmp_path):
    from app.connections import owner_only
    assert owner_only("CREATE_RECORD", {"entity": "BillPayment", "data": {}})
    assert owner_only("DELETE_RECORD", {"entity": "Invoice", "id": "1", "sync_token": "0"})
    assert owner_only("UPDATE_RECORD", {"endpoint": "Invoices", "id": "x", "data": {"Status": "VOIDED"}})
    assert not owner_only("CREATE_RECORD", {"entity": "Invoice", "data": {"Line": []}})


def test_client_data_never_goes_to_free_models(tmp_path):
    db = DB(tmp_path / "t.db")
    seed(db)
    db.set_setting("cost_mode", "mix")
    db.set_setting("team_model", "gemini:gemini-3.1-flash-lite")
    seen = []
    class Spy(FakeLLM):
        async def respond(self, **kw):
            seen.append(kw.get("provider", "anthropic"))
            return await super().respond(**kw)
    rt = Runtime(db, Spy(lambda a, m: [tu("complete_task", summary="s", deliverable="d")]))
    cid = db.insert("INSERT INTO clients(name, created_at) VALUES ('ACME', '2026-12-01')")
    t1 = db.create_task(52, "Marketing idea", "x")
    t2 = db.create_task(52, "Books", "x")
    db.x("UPDATE tasks SET client_id=? WHERE id=?", (cid, t2))
    asyncio.run(rt.run(t1))
    asyncio.run(rt.run(t2))
    assert seen == ["gemini", "anthropic"]


def test_modelscope_image_first_then_cloudflare_backup(tmp_path):
    import httpx as _h
    from app.services import Services
    db = DB(tmp_path / "t.db")
    seed(db)
    calls = []
    def handler(req):
        u = str(req.url)
        calls.append(u)
        if u.endswith("/images/generations"):
            assert req.headers["X-ModelScope-Async-Mode"] == "true"
            return _h.Response(200, json={"task_id": "t1"})
        if "/tasks/t1" in u:
            return _h.Response(200, json={"task_status": "SUCCEED", "output_images": ["https://img.example/x.png"]})
        if u == "https://img.example/x.png":
            return _h.Response(200, content=b"PNGDATA")
        return _h.Response(500, text="no")
    s = Services(db, transport=_h.MockTransport(handler))
    s.poll_seconds = 0
    s.save("modelscope", key="k")
    saved = {}
    out = asyncio.run(s.call("generate_image", {"prompt": "Year-end tips", "file_name": "post"},
                             save_file=lambda n, d: saved.update({n: d}) or "saved"))
    assert out == "saved" and saved == {"post.png": b"PNGDATA"}
    assert [t["name"] for t in s.tools_for_department("Marketing")].count("generate_image") == 1


def test_zero_cost_mode_puts_leaders_on_free_model(tmp_path):
    from app.roster import resolve_model
    db = DB(tmp_path / "t.db")
    seed(db)
    db.set_setting("cost_mode", "mix")
    db.set_setting("team_model", "gemini:gemini-3.1-flash-lite")
    assert resolve_model(db.agent(1), db)[0] == "anthropic"
    db.set_setting("leaders_free", "true")
    assert resolve_model(db.agent(1), db)[:2] == ("gemini", "gemini-3.1-flash-lite")
    assert resolve_model(db.agent(101), db)[0] == "gemini"


def test_scouts_change_settings_only_after_ceo_approval(tmp_path):
    db = DB(tmp_path / "t.db")
    seed(db)
    db.set_setting("ceo_handles", "true")
    db.save_api_key("groq", "k")
    rt = Runtime(db, FakeLLM(lambda a, m: []))
    rt.ensure_company_connection()
    rt.ensure_company_connection()                                   # only once
    assert sum(c["name"] == "Company settings" for c in rt.conns.all()) == 1
    tools = {t["_tool"]: t["name"] for t in rt.external_tools(db.agent(102)).values()}
    assert {"GET_FREE_SETUP", "SET_TEAM_MODEL"} <= set(tools)
    assert not rt.external_tools(db.agent(52))                       # not for other departments
    script = iter([[tu(tools["SET_TEAM_MODEL"], model="groq:qwen/qwen3.8-27b", reason="faster")]])
    rt.llm = FakeLLM(lambda a, m: next(script, [tu("decide", decision="approve", note="ok")]))
    tid = db.create_task(102, "Daily free AI check", "x")
    asyncio.run(rt.run(tid))
    assert db.task(tid)["status"] == "waiting_approval" and db.task(tid)["handler"] == "ceo"
    assert db.setting("team_model") != "groq:qwen/qwen3.8-27b"       # nothing changed yet
    dec = db.one("SELECT id FROM tasks WHERE decides=?", (tid,))["id"]
    asyncio.run(rt.run(dec))
    assert db.setting("team_model") == "groq:qwen/qwen3.8-27b"
    a = asyncio.run(rt.call_external(next(c["id"] for c in rt.conns.all() if c["name"] == "Company settings"),
                                     "SET_TEAM_MODEL", {"model": "openai:gpt-x", "reason": "x"}))
    assert a[1] and "not a free provider" in a[0]                    # paid providers can't be chosen


def test_files_can_live_in_the_database(tmp_path, monkeypatch):
    from app.files import FileStore
    monkeypatch.setenv("FILES_IN_DB", "1")
    db = DB(tmp_path / "t.db")
    store = FileStore(db, tmp_path / "files")
    f = store.save("report.csv", b"a,b\n1,2\n", source="owner")
    assert f["stored_name"].startswith("db:") and not (tmp_path / "files").exists()
    assert store.data(f) == b"a,b\n1,2\n"
    store.delete(f["id"])
    assert not db.q("SELECT * FROM file_blobs")
