"""Background worker (runs queued tasks with a concurrency limit) and duty scheduler."""
from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone

from .db import DB, ROOT
from .runtime import Runtime

log = logging.getLogger("company.worker")
DUTIES_FILE = ROOT / "company" / "duties.json"
WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


class Worker:
    def __init__(self, db: DB, runtime: Runtime, can_run=lambda: True):
        self.db = db
        self.runtime = runtime
        self.can_run = can_run          # e.g. "is an API key configured?"
        self.running: dict[int, asyncio.Task] = {}   # task_id -> asyncio task
        self._stop = False

    def recover(self) -> None:
        """Tasks left 'running' by a crash or restart go back to the queue."""
        n = self.db.q("SELECT COUNT(*) n FROM tasks WHERE status='running'")[0]["n"]
        if n:
            self.db.x("UPDATE tasks SET status='queued' WHERE status='running'")
            self.db.event(None, None, "system", f"Recovered {n} interrupted task(s) to the queue")

    def blocked_reason(self) -> str | None:
        if not self.can_run():
            return "No AI provider key saved yet (add one on the Models page)"
        if self.db.setting("paused") == "true":
            return "Paused by owner"
        if self.db.over_budget():
            return "Daily budget reached"
        return None

    async def tick(self) -> list[int]:
        """Start as many queued tasks as capacity allows. Returns started task ids."""
        self.running = {k: v for k, v in self.running.items() if not v.done()}
        if self.blocked_reason():
            return []
        capacity = int(self.db.setting("concurrency") or 5) - len(self.running)
        if capacity <= 0:
            return []
        busy_agents = {r["agent_id"] for r in self.db.q("SELECT agent_id FROM tasks WHERE status='running'")}
        started = []
        for t in self.db.q("SELECT t.id, t.agent_id FROM tasks t JOIN agents a ON a.id=t.agent_id "
                           "WHERE t.status='queued' AND a.enabled=1 AND (t.not_before IS NULL OR t.not_before <= ?) "
                           "ORDER BY t.id", (datetime.now(timezone.utc).isoformat(timespec="seconds"),)):
            if capacity <= 0:
                break
            if t["agent_id"] in busy_agents or t["id"] in self.running:
                continue
            busy_agents.add(t["agent_id"])
            self.running[t["id"]] = asyncio.create_task(self._run(t["id"]))
            started.append(t["id"])
            capacity -= 1
        return started

    async def _run(self, task_id: int) -> None:
        try:
            await self.runtime.run(task_id)
        except Exception as e:  # never let one task kill the worker
            log.exception("task %s crashed", task_id)
            self.runtime._fail(task_id, f"Internal error: {type(e).__name__}: {e}")

    async def drain(self) -> None:
        """Run until nothing is queued or running (used by tests and scripts)."""
        while True:
            await self.tick()
            pending = [t for t in self.running.values() if not t.done()]
            if pending:
                await asyncio.gather(*pending)
                continue
            if not await self.tick():
                return

    async def loop(self, interval: float = 1.0) -> None:
        self.recover()
        while not self._stop:
            try:
                await self.tick()
            except Exception:
                log.exception("worker tick failed")
            await asyncio.sleep(interval)

    def stop(self) -> None:
        self._stop = True


# ---------------------------------------------------------------------- scheduler
def load_duties() -> list[dict]:
    return json.loads(DUTIES_FILE.read_text(encoding="utf-8"))


def last_due(cadence: str, hour: int, at: datetime) -> datetime:
    """Most recent scheduled time at or before `at` (UTC)."""
    base = at.replace(hour=hour, minute=0, second=0, microsecond=0)
    if cadence == "daily":
        return base if base <= at else base - timedelta(days=1)
    kind, _, arg = cadence.partition(":")
    if kind == "weekly":
        target = WEEKDAYS.index(arg)
        cand = base - timedelta(days=(base.weekday() - target) % 7)
        return cand if cand <= at else cand - timedelta(days=7)
    if kind == "monthly":
        day = int(arg)
        cand = base.replace(day=day)
        if cand > at:
            prev_month = (cand.replace(day=1) - timedelta(days=1))
            cand = prev_month.replace(day=day, hour=hour)
        return cand
    raise ValueError(f"bad cadence {cadence}")


DAILY_TITLE = "Daily work session"
ASSISTANT_ID = 101
VIDEO_PRODUCER_ID = 21
YOUTUBE_TITLE = "Daily YouTube video"


def local_zone(name: str):
    if name:
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo(name)
        except Exception:
            pass
    return datetime.now().astimezone().tzinfo      # this computer's clock


def last_daily(start: str, tz, at: datetime, every_hours: int = 24) -> datetime:
    """Most recent session slot at or before `at`, returned in UTC. Slots start at HH:MM in timezone `tz` and
    repeat every `every_hours` hours (24 = once a day)."""
    h, _, m = (start or "10:00").partition(":")
    local = at.astimezone(tz)
    base = local.replace(hour=int(h), minute=int(m or 0), second=0, microsecond=0)
    if base > local:
        base -= timedelta(days=1)
    step = timedelta(hours=max(1, min(24, int(every_hours or 24))))
    while base + step <= local:      # base is the latest start time, so this never passes the next one
        base += step
    return base.astimezone(timezone.utc)


def daily_instructions(goal: str, day: str) -> str:
    goal = goal.strip() or "Grow the firm: win and serve more clients profitably."
    return (f"Your work session for {day}.\n\nCompany goal: {goal}\n\n"
            "1. Check your notes (read_notes) for what you did and planned before.\n"
            "2. Do one concrete, useful piece of work from your own role that moves the company goal forward: "
            "a draft, a target list, a checklist, an analysis, a template or a process. Build on earlier work instead "
            "of repeating it.\n"
            "3. Save what you produced, what you learned and your plan for tomorrow with save_note.\n\n"
            "Keep it to about one page. Do not delegate: everyone on your team has their own daily session. "
            "Nothing is sent or posted to anyone outside the firm. Finish with complete_task, or submit_for_review "
            "if it is client-facing or public.")


def youtube_signed_in(db: DB) -> bool:
    for r in db.q("SELECT headers_json, enabled FROM connections WHERE url LIKE 'builtin://youtube%'"):
        if r["enabled"] and json.loads(r["headers_json"] or "{}").get("refresh_token"):
            return True
    return False


def youtube_instructions(topic: str, fmt: str, privacy: str, day: str) -> str:
    shorts = fmt != "landscape"
    kind = ("a YouTube Short: vertical, 30-55 seconds, 5-7 images, put #Shorts in the title"
            if shorts else "a normal YouTube video: landscape, 60-120 seconds, 8-12 images")
    return (f"Your daily YouTube video for {day}.\n\nChannel topic: {topic}\nMake {kind}.\n\n"
            "1. read_notes for topics already covered, and the YouTube LIST_MY_VIDEOS tool to see recent uploads. "
            "Pick a fresh, useful topic for the channel's viewers (no repeats).\n"
            "2. Write a short script with a strong hook in the first 3 seconds and a clear ending call to action.\n"
            "3. generate_image for each scene (same style every scene, no real people's faces, no logos or "
            "brands you don't own). Then text_to_speech for the voiceover.\n"
            "4. If transcribe is available, transcribe the voiceover for subtitles; otherwise use a short caption.\n"
            f"5. make_video with format '{'vertical' if shorts else 'landscape'}', motion 'auto', transitions true, "
            "the images, voiceover and subtitles.\n"
            f"6. UPLOAD_VIDEO the MP4 with privacy '{privacy}', ai_generated true, made_for_kids false, a clear title "
            "(under 70 characters), a description with 3-5 hashtags, and 5-10 tags. Accurate claims only: nothing "
            "misleading, no medical/financial promises, no copyrighted music or clips.\n"
            "7. save_note with the topic, title and video link, then complete_task with the link. If the upload "
            "waits for approval, wait for the result before finishing.")


class Scheduler:
    def __init__(self, db: DB):
        self.db = db
        self._stop = False

    def tick(self, at: datetime | None = None) -> list[int]:
        """Enqueue every duty that came due since autopilot was switched on and since its last run."""
        if self.db.setting("autopilot") != "true":
            return []
        at = at or datetime.now(timezone.utc)
        since = self.db.setting("autopilot_since")
        since_dt = datetime.fromisoformat(since) if since else at
        runs = {r["duty_key"]: datetime.fromisoformat(r["last_run"]) for r in self.db.q("SELECT * FROM duty_runs")}
        duties = [{**d, "due": last_due(d["cadence"], d["hour_utc"], at)} for d in load_duties()]
        if self.db.setting("daily_work") != "false":
            tz = local_zone(self.db.setting("timezone") or "")
            due = last_daily(self.db.setting("daily_start") or "10:00", tz, at,
                             int(self.db.setting("session_hours") or 24))
            text = daily_instructions(self.db.setting("company_goal") or "",
                                      due.astimezone(tz).strftime("%A %d %B %Y, %H:%M"))
            for a in self.db.q("SELECT id FROM agents WHERE id<>? ORDER BY id", (ASSISTANT_ID,)):
                duties.append({"key": f"daily-work-{a['id']}", "agent_id": a["id"], "title": DAILY_TITLE,
                               "instructions": text, "due": due})
        if self.db.setting("youtube_daily") == "true" and youtube_signed_in(self.db):
            tz = local_zone(self.db.setting("timezone") or "")
            due = last_daily(self.db.setting("youtube_time") or "09:00", tz, at)
            topic = (self.db.setting("youtube_topic") or self.db.setting("company_goal") or "").strip() or \
                "Helpful, practical tips for the people the company serves."
            duties.append({"key": "youtube-daily", "agent_id": VIDEO_PRODUCER_ID, "title": YOUTUBE_TITLE,
                           "instructions": youtube_instructions(topic, self.db.setting("youtube_format") or "vertical",
                                                                self.db.setting("youtube_privacy") or "private",
                                                                due.astimezone(tz).strftime("%A %d %B %Y")),
                           "due": due})
        created = []
        for d in duties:
            due = d["due"]
            if due < since_dt or (d["key"] in runs and runs[d["key"]] >= due):
                continue
            agent = self.db.agent(d["agent_id"])
            if not agent or not agent["enabled"]:
                continue
            open_same = self.db.one("SELECT id FROM tasks WHERE agent_id=? AND title=? AND status IN "
                                    "('queued','running','waiting_delegate','waiting_human','waiting_approval')",
                                    (d["agent_id"], d["title"]))
            if open_same is None:
                created.append(self.db.create_task(d["agent_id"], d["title"], d["instructions"], source="schedule"))
            self.db.x("INSERT INTO duty_runs(duty_key, last_run) VALUES (?, ?) ON CONFLICT(duty_key) "
                      "DO UPDATE SET last_run=excluded.last_run", (d["key"], at.isoformat()))
        return created

    async def loop(self, interval: float = 60.0) -> None:
        while not self._stop:
            try:
                self.tick()
            except Exception:
                log.exception("scheduler tick failed")
            await asyncio.sleep(interval)
