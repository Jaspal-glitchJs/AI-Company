"""Storage for agents, tasks, events, settings and spend.

Uses a local SQLite file by default. When DATABASE_URL is set (e.g. a Supabase Postgres connection string),
it uses Postgres instead, so the data survives restarts on hosts without a lasting disk (Render free).
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import ssl
import threading
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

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
CREATE TABLE IF NOT EXISTS api_keys (
    provider TEXT PRIMARY KEY,
    api_key TEXT NOT NULL DEFAULT '',
    base_url TEXT,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS clients (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    country TEXT NOT NULL DEFAULT '',
    industry TEXT NOT NULL DEFAULT '',
    services TEXT NOT NULL DEFAULT '',
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS files (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    client_id INTEGER,
    task_id INTEGER,
    agent_id INTEGER,                  -- set when an agent created it
    name TEXT NOT NULL,
    mime TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    stored_name TEXT NOT NULL,
    source TEXT NOT NULL,              -- owner | agent
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_files_task ON files(task_id);
CREATE INDEX IF NOT EXISTS idx_files_client ON files(client_id);
CREATE TABLE IF NOT EXISTS connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    headers_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    departments_json TEXT NOT NULL DEFAULT '[]',
    tool_rules_json TEXT NOT NULL DEFAULT '{}',
    tools_cache_json TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS actions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER NOT NULL,
    agent_id INTEGER NOT NULL,
    connection_id INTEGER NOT NULL,
    tool TEXT NOT NULL,
    tool_use_id TEXT NOT NULL,
    arguments TEXT NOT NULL,
    status TEXT NOT NULL,              -- pending | done | failed | declined
    result TEXT,
    created_at TEXT NOT NULL,
    decided_at TEXT
);
CREATE TABLE IF NOT EXISTS knowledge_updates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    topic TEXT NOT NULL,
    body TEXT NOT NULL,
    author TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS file_blobs (
    file_id INTEGER PRIMARY KEY,
    data BLOB NOT NULL
);
"""
MIGRATIONS = (("forward_title", "TEXT"), ("forwarded_task_id", "INTEGER"), ("kind", "TEXT"),
              ("searches", "INTEGER NOT NULL DEFAULT 0"), ("client_id", "INTEGER"),
              ("not_before", "TEXT"), ("handler", "TEXT"), ("decides", "INTEGER"), ("ceo_note", "TEXT"),
              ("review_rounds", "INTEGER NOT NULL DEFAULT 0"),
              ("no_example", "INTEGER NOT NULL DEFAULT 0"))
MAX_UPDATES = 40
UPDATES_HEADER = ("# Latest approved updates\n"
                  "These were checked against sources and approved by the owner. They are newer than anything "
                  "above and win if they conflict.")


def pg_schema(sql: str) -> str:
    """Translate the SQLite schema to Postgres."""
    sql = sql.replace("INTEGER PRIMARY KEY AUTOINCREMENT", "BIGSERIAL PRIMARY KEY")
    return sql.replace(" REAL ", " DOUBLE PRECISION ").replace(" BLOB ", " BYTEA ")


def pg_sql(sql: str) -> str:
    """Our queries use SQLite '?' placeholders; Postgres drivers want '%s'."""
    return sql.replace("%", "%%").replace("?", "%s")


def pg_connect_args(url: str) -> dict:
    u = urlparse(url)
    if u.scheme not in ("postgres", "postgresql"):
        raise ValueError("DATABASE_URL must start with postgresql://")
    q = parse_qs(u.query)
    mode = q.get("sslmode", ["require"])[0]
    args = dict(user=unquote(u.username or ""), password=unquote(u.password or ""), host=u.hostname,
                port=u.port or 5432, database=(u.path or "/postgres").lstrip("/") or "postgres", timeout=30)
    if mode != "disable":
        ctx = ssl.create_default_context()
        if mode in ("require", "prefer", "allow"):   # encrypted, like libpq's "require" (no CA pinning)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
        args["ssl_context"] = ctx
    return args


DEFAULT_SETTINGS = {
    "autopilot": "false",
    "autopilot_since": "",
    "concurrency": "5",
    "daily_budget": "10",
    "paused": "false",
    "max_turns_per_task": "40",
    "cost_mode": "economy",
    "web_search": "true",
    "default_model": "",      # "provider:model" used for every agent when cost_mode == "single"
    "team_model": "ollama:qwen3:4b-instruct",   # used by everyone except the CEO and assistant in "mix" mode
    "ceo_handles": "true",    # reviews, questions and app approvals go to the CEO first; only escalations reach the owner
    "daily_work": "true",     # with Autopilot on: every agent starts a daily work session at daily_start
    "daily_start": "10:00",   # HH:MM in `timezone`
    "youtube_daily": "false",     # with Autopilot on: the Video Producer makes and uploads one video a day
    "youtube_time": "09:00",      # HH:MM in `timezone`
    "youtube_format": "vertical", # vertical = YouTube Shorts, landscape = normal video
    "youtube_privacy": "private", # private / unlisted / public (Google forces private until its API audit)
    "youtube_topic": "",          # what the channel is about; blank = the company goal
    "timezone": "",           # IANA name, e.g. Asia/Kolkata; blank = this computer's clock
    "company_goal": "",       # what every agent works toward in its daily session
    "client_data_claude": "true",
    "leaders_free": "false",  # mix mode: true = the CEO and assistant also use the free team model ($0)
    "session_hours": "24",    # hours between work sessions for every agent (24 = once a day; 6 = four a day)   # tasks with client data always run on Claude, never a free/overseas model
}

ACTIVE = ("queued", "running", "waiting_delegate", "waiting_human", "waiting_approval")
TERMINAL = ("done", "failed", "cancelled")


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class DB:
    def __init__(self, path: Path | str = DEFAULT_DB, url: str | None = None):
        self.lock = threading.RLock()
        self.url = url
        self.pg = bool(url)
        if self.pg:
            self._pg_open()
            with self.lock:
                for stmt in pg_schema(SCHEMA).split(";"):
                    if stmt.strip():
                        self._run(stmt)
                for col, typ in MIGRATIONS:
                    self._run(f"ALTER TABLE tasks ADD COLUMN IF NOT EXISTS {col} {typ.replace('INTEGER', 'BIGINT')}")
        else:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            self.path = str(path)
            self.conn = sqlite3.connect(self.path, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            with self.lock:
                self.conn.executescript(SCHEMA)
                cols = {r[1] for r in self.conn.execute("PRAGMA table_info(tasks)")}
                for col, typ in MIGRATIONS:
                    if col not in cols:
                        self.conn.execute(f"ALTER TABLE tasks ADD COLUMN {col} {typ}")
                self.conn.commit()
        for k, v in DEFAULT_SETTINGS.items():
            self.x("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO NOTHING", (k, v))

    @classmethod
    def from_env(cls, path: Path | str = DEFAULT_DB) -> "DB":
        return cls(path, url=os.environ.get("DATABASE_URL") or None)

    # ---- Postgres plumbing ------------------------------------------------
    def _pg_open(self) -> None:
        import pg8000.dbapi
        self.conn = pg8000.dbapi.connect(**pg_connect_args(self.url))
        self.conn.autocommit = True

    def _run(self, sql: str, args: tuple = (), fetch: bool = False):
        """Execute on Postgres, reconnecting once if the pooler dropped the connection."""
        import pg8000.dbapi
        for attempt in (1, 2):
            try:
                cur = self.conn.cursor()
                # pg8000 needs a tuple; with no parameters it sends the SQL as-is (no placeholder translation).
                cur.execute(pg_sql(sql) if args else sql, tuple(args))
                if not fetch:
                    return cur
                cols = [d[0] for d in cur.description] if cur.description else []
                return [dict(zip(cols, row)) for row in cur.fetchall()]
            except (pg8000.dbapi.InterfaceError, ConnectionError, OSError):
                if attempt == 2:
                    raise
                self._pg_open()

    # ---- generic helpers -------------------------------------------------
    def q(self, sql: str, args: tuple = ()) -> list[dict]:
        with self.lock:
            if self.pg:
                return self._run(sql, args, fetch=True)
            return [dict(r) for r in self.conn.execute(sql, args).fetchall()]

    def one(self, sql: str, args: tuple = ()) -> dict | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def x(self, sql: str, args: tuple = ()) -> None:
        with self.lock:
            if self.pg:
                self._run(sql, args)
                return
            self.conn.execute(sql, args)
            self.conn.commit()

    def insert(self, sql: str, args: tuple = ()) -> int:
        """INSERT and return the new row id on either database."""
        with self.lock:
            if self.pg:
                return self._run(sql + " RETURNING id", args, fetch=True)[0]["id"]
            cur = self.conn.execute(sql, args)
            self.conn.commit()
            return cur.lastrowid

    def many(self, sql: str, rows: list[tuple]) -> None:
        with self.lock:
            if self.pg:
                for attempt in (1, 2):
                    try:
                        self.conn.cursor().executemany(pg_sql(sql), rows)
                        return
                    except (ConnectionError, OSError):
                        if attempt == 2:
                            raise
                        self._pg_open()
            self.conn.executemany(sql, rows)
            self.conn.commit()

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
                    parent_id: int | None = None, client_id: int | None = None) -> int:
        ts = now()
        if client_id is None and parent_id:           # delegated work stays with the same client
            parent = self.task(parent_id)
            client_id = parent.get("client_id") if parent else None
        tid = self.insert(
            "INSERT INTO tasks(agent_id, parent_id, title, instructions, source, status, created_at, updated_at,"
            " client_id) VALUES (?, ?, ?, ?, ?, 'queued', ?, ?, ?)",
            (agent_id, parent_id, title, instructions, source, ts, ts, client_id))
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
        self.x("INSERT INTO spend(day, cost) VALUES (?, ?) ON CONFLICT(day) DO UPDATE SET cost=spend.cost+excluded.cost",
               (today(), cost))

    def spent_today(self) -> float:
        row = self.one("SELECT cost FROM spend WHERE day=?", (today(),))
        return row["cost"] if row else 0.0

    def over_budget(self) -> bool:
        return self.spent_today() >= float(self.setting("daily_budget") or 0)

    # ---- knowledge updates (approved by the owner, read by every agent) ---
    def add_knowledge_update(self, topic: str, body: str, author: str, created_at: str | None = None) -> None:
        self.x("INSERT INTO knowledge_updates(created_at, topic, body, author) VALUES (?, ?, ?, ?)",
               (created_at or now(), topic, body, author))

    def latest_updates_text(self) -> str:
        rows = self.q("SELECT * FROM knowledge_updates ORDER BY id DESC LIMIT ?", (MAX_UPDATES,))
        if not rows:
            return ""
        entries = [f"## {r['created_at'][:10]} · {r['topic']}\n_Proposed by {r['author']}_\n\n{r['body'].strip()}"
                   for r in rows]
        return UPDATES_HEADER + "\n\n" + "\n\n".join(entries)

    def import_updates_file(self, path: Path) -> int:
        """One-time import of a pre-database updates.md, if the table is still empty."""
        if not path.exists() or self.one("SELECT id FROM knowledge_updates LIMIT 1"):
            return 0
        raw = path.read_text(encoding="utf-8")
        n = 0
        for chunk in reversed(raw.split("\n## ")[1:]):
            head, _, rest = chunk.partition("\n")
            m = re.match(r"(\S+) · (.*)", head.strip())
            topic = m.group(2) if m else head.strip()
            author = re.search(r"_Proposed by (.*?)_", rest)
            body = re.sub(r"^_Proposed by .*?_\s*", "", rest.strip())
            self.add_knowledge_update(topic, body, author.group(1) if author else "unknown",
                                      created_at=m.group(1) if m else None)
            n += 1
        return n

    # ---- API keys (saved from the dashboard; .env values are the fallback) ---
    def save_api_key(self, provider: str, api_key: str | None, base_url: str | None = None) -> None:
        cur = self.one("SELECT * FROM api_keys WHERE provider=?", (provider,))
        key = api_key if api_key is not None else (cur["api_key"] if cur else "")
        url = base_url if base_url is not None else (cur["base_url"] if cur else None)
        self.x("INSERT INTO api_keys(provider, api_key, base_url, updated_at) VALUES (?, ?, ?, ?) "
               "ON CONFLICT(provider) DO UPDATE SET api_key=excluded.api_key, base_url=excluded.base_url, "
               "updated_at=excluded.updated_at", (provider, key or "", url, now()))

    def delete_api_key(self, provider: str) -> None:
        self.x("DELETE FROM api_keys WHERE provider=?", (provider,))

    def api_key(self, provider: str) -> tuple[str, str]:
        """(key, source) where source is 'saved', 'env' or ''."""
        from .providers import BY_ID
        row = self.one("SELECT api_key FROM api_keys WHERE provider=?", (provider,))
        if row and row["api_key"]:
            return row["api_key"], "saved"
        env = BY_ID.get(provider, {}).get("env")
        if env and os.environ.get(env):
            return os.environ[env], "env"
        return "", ""

    def base_url(self, provider: str) -> str:
        from .providers import BY_ID
        row = self.one("SELECT base_url FROM api_keys WHERE provider=?", (provider,))
        return (row and row["base_url"]) or BY_ID.get(provider, {}).get("base_url") or ""
