"""Learning from approved work.

Every task the CEO or the owner approved becomes an example. When an agent starts a new task, it gets the
closest one or two approved examples (same role first, then same department), so it copies the firm's
style and standard. This works with any model, including a free local one. The same examples can be
exported as training data to fine-tune an open model later.
"""
from __future__ import annotations

import json
import re

from .db import DB
from .roster import role

EXAMPLE_CHARS = 1800        # per example in the prompt (local models have small context windows)
_WORD = re.compile(r"[a-z0-9£$%]{3,}")
_STOP = set("the and for with from this that your you are our will into about have has was were what when which "
            "who why how all any can not but use using make made each per via its it's they them their test "
            "task please short keep".split())


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall((text or "").lower()) if w not in _STOP}


def _approved_sql(extra: str = "") -> str:
    return ("SELECT * FROM tasks t WHERE t.status='done' AND COALESCE(t.deliverable,'')<>'' "
            "AND COALESCE(t.no_example,0)=0 AND COALESCE(t.source,'')<>'review' "
            "AND COALESCE(t.kind,'')<>'knowledge_update' "
            "AND EXISTS (SELECT 1 FROM events e WHERE e.task_id=t.id AND e.kind='approved')" + extra)


def is_example(db: DB, task_id: int) -> bool:
    return bool(db.one(_approved_sql(" AND t.id=?"), (task_id,)))


def count(db: DB) -> int:
    return len(db.q(_approved_sql()))


def approved_examples(db: DB, task: dict, k: int = 2) -> list[dict]:
    """The k approved tasks most like this one, from the same agent or department."""
    me = role(task["agent_id"])
    want = _words(f"{task['title']} {(task['instructions'] or '')[:600]}")
    scored = []
    for t in db.q(_approved_sql(" AND t.id<>? ORDER BY t.id DESC LIMIT 400"), (task["id"],)):
        same_agent = t["agent_id"] == task["agent_id"]
        if not same_agent and role(t["agent_id"])["department"] != me["department"]:
            continue
        have = _words(f"{t['title']} {(t['instructions'] or '')[:600]}")
        overlap = len(want & have) / (len(want | have) or 1)
        if not same_agent and overlap < 0.08:
            continue
        scored.append((overlap + (0.3 if same_agent else 0), t))
    scored.sort(key=lambda x: -x[0])
    return [t for _, t in scored[:k]]


def examples_text(db: DB, task: dict) -> str:
    ex = approved_examples(db, task)
    if not ex:
        return ""
    parts = ["\n\n## Approved work to learn from",
             "These earlier deliverables were approved by the CEO or the owner. Match their quality, structure and "
             "tone, but write fresh content for this task and never copy facts that do not apply."]
    for t in ex:
        body = t["deliverable"]
        if len(body) > EXAMPLE_CHARS:
            body = body[:EXAMPLE_CHARS] + "\n…(shortened)"
        parts.append(f"\n### Example: {t['title']} ({role(t['agent_id'])['title']})\n{body}")
    return "\n".join(parts)


def training_jsonl(db: DB) -> str:
    """Approved work as chat-format JSONL (one example per line) for fine-tuning an open model."""
    lines = []
    for t in db.q(_approved_sql(" ORDER BY t.id")):
        r = role(t["agent_id"])
        lines.append(json.dumps({"messages": [
            {"role": "system", "content": f"You are the {r['title']} ({r['department']}) at an accounting and "
                                          "advisory firm. Produce the deliverable the task asks for."},
            {"role": "user", "content": f"{t['title']}\n\n{t['instructions']}"},
            {"role": "assistant", "content": t["deliverable"]},
        ]}, ensure_ascii=False))
    return "\n".join(lines) + ("\n" if lines else "")
