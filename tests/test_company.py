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

    async def respond(self, *, model, effort, system, tools, messages):
        agent_id = int(re.search(r"\(agent #(\d+)\)", system).group(1))
        self.calls.append((agent_id, model))
        content = self.script(agent_id, messages)
        stop = "tool_use" if any(b["type"] == "tool_use" for b in content) else "end_turn"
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
