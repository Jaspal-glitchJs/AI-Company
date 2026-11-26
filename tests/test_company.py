import base64
import asyncio
import re
from datetime import datetime, timezone

import pytest

from app.db import DB
from app.llm import Reply
from app.roster import chain_of_command, roles, seed, subordinates
from app.runtime import Runtime
from app.worker import Scheduler, Worker, last_due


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


def setup(tmp_path, script, cost=0.01):
    db = DB(tmp_path / "t.db")
    seed(db)
    llm = FakeLLM(script, cost)
    rt = Runtime(db, llm)
    return db, rt, Worker(db, rt), llm


def last_text(messages):
    c = messages[-1]["content"]
    return c if isinstance(c, str) else " ".join(b.get("text", "") + str(b.get("content", "")) for b in c)


def test_roster_has_101_agents_and_valid_tree(tmp_path):
    db = DB(tmp_path / "t.db")
    seed(db)
    assert len(db.agents()) == 101
    roots = [r for r in roles().values() if r["reports_to"] is None]
    assert [r["id"] for r in roots] == [1, 101]      # CEO, and the owner's assistant
    for r in roles().values():  # no cycles; every chain ends at the CEO
        chain = chain_of_command(r["id"])
        assert r["id"] in (1, 101) or chain[-1] == 1
    assert len(subordinates(1)) == 99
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
    db, rt, worker, _ = setup(tmp_path, lambda a, m: [{"type": "text", "text": "Here is my answer"}])
    tid = db.create_task(18, "t", "i")
    asyncio.run(worker.drain())
    t = db.task(tid)
    assert t["status"] == "done" and t["deliverable"] == "Here is my answer" and t["turns"] == 2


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
        assert len(c.get("/api/agents").json()) == 101
        t = c.post("/api/tasks", json={"agent_id": 52, "title": "Hi", "instructions": "Do"}).json()
        assert c.get("/api/agents").json()[51]["status"] == "queued"
        asyncio.run(app.state.worker.drain())
        assert c.get(f"/api/tasks/{t['id']}").json()["status"] == "done"
        s = c.get("/api/summary").json()
        assert s["task_counts"]["done"] == 1 and s["agent_counts"]["idle"] == 101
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
    assert names == {"propose_brief", "ask_for_info", "save_note", "read_notes"}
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
    assert sorted(d["agent_id"] for d in daily) == [7, 11, 52, 60, 78]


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
        assert len(c.get("/api/agents").json()) == 101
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
    assert db.pg and len(db.agents()) == 101
    with TestClient(app) as c:
        t = c.post("/api/tasks", json={"agent_id": 52, "title": "pg smoke", "instructions": "x"}).json()
        asyncio.run(app.state.worker.drain())
        assert c.get(f"/api/tasks/{t['id']}").json()["status"] == "done"
        assert c.get("/api/summary").json()["spent_today"] > 0
        assert c.put("/api/settings", json={"daily_budget": 10}).json()["daily_budget"] == 10
        assert len(c.get("/api/agents").json()) == 101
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
