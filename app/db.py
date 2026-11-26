"""SQLite storage for agents, tasks, events, settings and spend."""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

import os

ROOT = Path(__file__).resolve().parent.parent
# On a server, point DATA_DIR at the persistent disk so the database survives restarts and redeploys.
DATA_DIR = Path(os.environ["DATA_DIR"]) if os.environ.get("DATA_DIR") else None
DEFAULT_DB = (DATA_DIR or ROOT) / "company.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS agents (
    id INTEGER PRIMARY KEY,
    slug TEXT NOT NULL,
    title TEXT NOT NULL,
    department TEXT NOT NULL,
    tier TEXT NOT NULL,
    phase INTEGER NOT NULL,
    reports_to INTEGER,
    model_tier TEXT NOT NULL,
    model_override TEXT,
    enabled INTEGER NOT NULL DEFAULT 1,
    notes TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS tasks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    agent_id INTEGER NOT NULL REFERENCES agents(id),
    parent_id INTEGER REFERENCES tasks(id),
    title TEXT NOT NULL,
    instructions TEXT NOT NULL,
    source TEXT NOT NULL,              -- user | delegation | schedule
    status TEXT NOT NULL,              -- queued | running | waiting_delegate | waiting_human | needs_review | done | failed | cancelled
    summary TEXT,
    deliverable TEXT,
    review_reason TEXT,
    question TEXT,
    error TEXT,
    messages TEXT NOT NULL DEFAULT '[]',
    pending TEXT,                      -- JSON: tool results held while waiting on a human
    turns INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    nudges INTEGER NOT NULL DEFAULT 0,
    reported INTEGER NOT NULL DEFAULT 0,
    forward_title TEXT,
    forwarded_task_id INTEGER,
    kind TEXT,                         -- e.g. knowledge_update
    searches INTEGER NOT NULL DEFAULT 0,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cost REAL NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_agent ON tasks(agent_id);
CREATE INDEX IF NOT EXISTS idx_tasks_parent ON tasks(parent_id);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    agent_id INTEGER,
    ts TEXT NOT NULL,
    kind TEXT NOT NULL,
    message TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS spend (day TEXT PRIMARY KEY, cost REAL NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS duty_runs (duty_key TEXT PRIMARY KEY, last_run TEXT NOT NULL);
"""

DEFAULT_SETTINGS = {
    "autopilot": "false",
    "autopilot_since": "",
    "concurrency": "5",
    "daily_budget": "10",
    "paused": "false",
    "max_turns_per_task": "40",
    "cost_mode": "economy",
    "web_search": "true",
}

ACTIVE = ("queued", "running", "waiting_delegate", "waiting_human")
TERMINAL = ("done", "failed", "cancelled")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class DB:
    def __init__(self, path: Path | str = DEFAULT_DB):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            self.conn.executescript(SCHEMA)
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(tasks)")}
            for col, typ in (("forward_title", "TEXT"), ("forwarded_task_id", "INTEGER"), ("kind", "TEXT"),
                             ("searches", "INTEGER NOT NULL DEFAULT 0")):
                if col not in cols:
                    self.conn.execute(f"ALTER TABLE tasks ADD COLUMN {col} {typ}")
            for k, v in DEFAULT_SETTINGS.items():
                self.conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)", (k, v))
            self.conn.commit()

    # ---- generic helpers -------------------------------------------------
    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args: tuple = ()) -> int:
        with self.lock:
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid

    # ---- settings --------------------------------------------------------
    def setting(self, key: str) -> str:
        row = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return row["value"] if row else DEFAULT_SETTINGS.get(key, "")

    def set_setting(self, key: str, value) -> None:
        self.x("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
               (key, str(value)))

    # ---- agents ----------------------------------------------------------
    def agent(self, agent_id: int) -> dict | None:
        return self.one("SELECT * FROM agents WHERE id=?", (agent_id,))

    def agents(self) -> list[dict]:
        return self.q("SELECT * FROM agents ORDER BY id")

    def notes(self, agent_id: int) -> list[str]:
        a = self.agent(agent_id)
        return json.loads(a["notes"]) if a else []

    def add_note(self, agent_id: int, note: str, keep: int = 50) -> None:
        notes = (self.notes(agent_id) + [f"[{today()}] {note}"])[-keep:]
        self.x("UPDATE agents SET notes=? WHERE id=?", (json.dumps(notes), agent_id))

    # ---- tasks -----------------------------------------------------------
    def create_task(self, agent_id: int, title: str, instructions: str, source: str = "user",
                    parent_id: int | None = None) -> int:
        ts = now()
        tid = self.x(
            "INSERT INTO tasks(agent_id, parent_id, title, instructions, source, status, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'queued', ?, ?)",
            (agent_id, parent_id, title, instructions, source, ts, ts))
        self.event(tid, agent_id, "created", f"{source} task: {title}")
        return tid

    def task(self, task_id: int) -> dict | None:
        return self.one("SELECT * FROM tasks WHERE id=?", (task_id,))

    def update_task(self, task_id: int, **fields) -> None:
        if not fields:
            return
        fields["updated_at"] = now()
        if fields.get("status") in TERMINAL or fields.get("status") == "needs_review":
            fields.setdefault("finished_at", now())
        cols = ", ".join(f"{k}=?" for k in fields)
        self.x(f"UPDATE tasks SET {cols} WHERE id=?", (*fields.values(), task_id))

    def children(self, task_id: int) -> list[dict]:
        return self.q("SELECT * FROM tasks WHERE parent_id=? ORDER BY id", (task_id,))

    def event(self, task_id: int | None, agent_id: int | None, kind: str, message: str) -> None:
        self.x("INSERT INTO events(task_id, agent_id, ts, kind, message) VALUES (?, ?, ?, ?, ?)",
               (task_id, agent_id, now(), kind, message[:4000]))

    # ---- spend -----------------------------------------------------------
    def add_spend(self, cost: float) -> None:
        self.x("INSERT INTO spend(day, cost) VALUES (?, ?) ON CONFLICT(day) DO UPDATE SET cost=cost+excluded.cost",
               (today(), cost))

    def spent_today(self) -> float:
        row = self.one("SELECT cost FROM spend WHERE day=?", (today(),))
        return row["cost"] if row else 0.0

    def over_budget(self) -> bool:
        return self.spent_today() >= float(self.setting("daily_budget") or 0)
