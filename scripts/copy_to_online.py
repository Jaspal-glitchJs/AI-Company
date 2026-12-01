"""Copy everything from this PC's company.db (and files/) into the online Postgres database (Supabase).

    .venv\\Scripts\\python scripts\\copy_to_online.py

It reads DATABASE_URL from the environment or from .env. Run it once, right after the online app has started
for the first time and before agents do any work online. Rows that already exist online (settings, keys,
agents) are updated; work history is only copied into empty tables, so running it twice can't duplicate it.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

from app.db import DEFAULT_DB, DB  # noqa: E402
from app.files import FILES_DIR  # noqa: E402

UPSERT = ["agents", "settings", "api_keys", "spend", "duty_runs"]          # keyed by a natural key
HISTORY = ["clients", "connections", "tasks", "events", "actions", "knowledge_updates", "files"]


def columns(src: DB, table: str) -> tuple[list[str], list[str]]:
    info = src.conn.execute(f"PRAGMA table_info({table})").fetchall()
    return [r[1] for r in info], [r[1] for r in info if r[5]]


def main() -> None:
    load_dotenv(ROOT / ".env")
    url = os.environ.get("DATABASE_URL")
    if not url:
        sys.exit("Set DATABASE_URL (the Supabase 'Session pooler' connection string) in .env first.")
    src, dst = DB(DEFAULT_DB), DB(url=url)
    for table in UPSERT:
        cols, pk = columns(src, table)
        rows = src.q(f"SELECT * FROM {table}")
        if not rows or not pk:
            continue
        updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c not in pk) or f"{pk[0]}=excluded.{pk[0]}"
        sql = (f"INSERT INTO {table}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
               f"ON CONFLICT({', '.join(pk)}) DO UPDATE SET {updates}")
        dst.many(sql, [tuple(r[c] for c in cols) for r in rows])
        print(f"{table}: {len(rows)} rows")
    for table in HISTORY:
        cols, _ = columns(src, table)
        rows = src.q(f"SELECT * FROM {table} ORDER BY id")
        if not rows:
            continue
        if dst.q(f"SELECT COUNT(*) n FROM {table}")[0]["n"]:
            print(f"{table}: already has rows online, skipped")
            continue
        if table == "files":
            for r in rows:
                stored = r["stored_name"] or ""
                if stored.startswith("db:"):
                    blob = src.one("SELECT data FROM file_blobs WHERE file_id=?", (r["id"],))
                    data = bytes(blob["data"]) if blob else None
                else:
                    p = FILES_DIR / stored
                    data = p.read_bytes() if stored and p.exists() else None
                    r["stored_name"] = "db:" + stored
                if data is not None and len(data) <= 30 * 1024 * 1024:
                    dst.x("INSERT INTO file_blobs(file_id, data) VALUES (?, ?) ON CONFLICT(file_id) DO NOTHING",
                          (r["id"], data))
        dst.many(f"INSERT INTO {table}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                 [tuple(r[c] for c in cols) for r in rows])
        dst.x(f"SELECT setval(pg_get_serial_sequence('{table}', 'id'), (SELECT MAX(id) FROM {table}))")
        print(f"{table}: {len(rows)} rows")
    print("Done. Restart the online app (Render: Manual Deploy > Restart) so it reloads the copied settings.")


if __name__ == "__main__":
    main()
