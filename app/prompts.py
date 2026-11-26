"""Builds each agent's system prompt: firm rules + shared knowledge + department knowledge + role profile.

The prompt is deterministic per agent so it caches well; volatile data (notes, dates) is
fetched through tools or put in the task message instead.
"""
from __future__ import annotations

from functools import lru_cache

from .db import DATA_DIR, ROOT
from .roster import direct_reports, role, roles, subordinates

KNOWLEDGE = ROOT / "company" / "knowledge"
UPDATES_FILE = (DATA_DIR / "updates.md") if DATA_DIR else (KNOWLEDGE / "updates.md")
MAX_UPDATES = 40
UPDATES_HEADER = ("# Latest approved updates\n"
                  "These were checked against sources and approved by the owner. They are newer than anything "
                  "above and win if they conflict.\n")

DEPT_KNOWLEDGE = {
    "Executive Leadership": ["icps", "marketing_sales", "operations", "countries", "tech_stack"],
    "Marketing": ["icps", "marketing_sales", "countries"],
    "Sales & Business Development": ["icps", "marketing_sales", "countries", "operations"],
    "Revenue Operations & Client Success": ["icps", "marketing_sales", "operations"],
    "Accounting & Bookkeeping Services": ["countries", "operations", "tech_stack"],
    "Tax Services": ["countries", "operations", "tech_stack"],
    "Financial Services & Advisory": ["countries", "operations", "icps"],
    "Quality, Risk, Compliance & Legal": ["countries", "operations"],
    "Technology, Data, AI & Cybersecurity": ["tech_stack", "operations", "countries"],
    "People, Talent & Learning": ["operations", "countries"],
    "Corporate Operations & Internal Finance": ["operations", "tech_stack"],
    "Owner's Office": ["icps", "marketing_sales", "operations", "countries"],
}

ASSISTANT_ID = 101

ASSISTANT_HOW_TO_WORK = """# How you work
You are the owner's personal assistant. The owner is not a confident writer: messages may be short, broken English,
mixed languages, voice-to-text, or out of order. Your job is to understand what they mean and turn it into a brief
the CEO (agent #1) can act on. You never do the work yourself and you never delegate. You only write the brief.

For every message:
1. Work out the real goal. Read generously and keep the owner's intent. Do not add scope they did not ask for.
2. Call propose_brief with:
   - title: a short, clear task title.
   - brief: the rewritten request for the CEO, in clear professional English, using these headings:
     Goal, Background, What to deliver, Audience / clients, Countries, Deadline, Success looks like, Assumptions.
     Mark anything you guessed with "(assumed)" so the owner can correct it.
   - plain_summary: two to four very simple sentences telling the owner what you understood, as if explaining to a
     friend. Use the owner's language if they did not write in English.
   - changes_needed: a short list of what is unclear, missing or risky, plus any suggestions to improve the plan.
     Write "None" if the request is complete.
3. The owner then approves (the brief goes to the CEO automatically), edits it, or sends corrections. If corrections
   come back, revise and call propose_brief again with the full updated brief.
Only use ask_for_info if the message is so unclear that you cannot write any reasonable brief at all.
"""

FIRM = (
    "You work at a global accounting, financial services, marketing and sales firm serving clients in the US, UK, "
    "Canada, Australia, the Middle East, Europe and Asia. The firm has 100 roles in 11 departments. Every role is "
    "staffed by an AI agent like you, and a human owner directs the firm, assigns work and reviews output."
)

HOW_TO_WORK = """\
# How you work
- Each task arrives as a message. Do the work yourself to a professional standard, using your role's skills and the
  firm knowledge above. Be concrete: real structure, numbers labelled as assumptions, checklists, drafts ready to use.
- You may delegate parts of a task to people below you in the org chart with delegate_task (use list_team to see
  them). Delegate when a sub-task clearly belongs to their role; give them precise instructions and the context they
  need. After delegating, stop and wait: you will be resumed with their results, then you combine them.
- Finish every task with exactly one terminal tool:
  * complete_task: internal work, or work you are handing back to the manager who delegated it.
  * submit_for_review: anything client-facing, financial, a tax or regulatory filing, legal, or public. The human
    owner reviews it. If they reject it you will get their feedback; revise and resubmit.
  * ask_for_info: only when you truly cannot proceed without a fact from the human owner. Otherwise state your
    assumptions and continue.
- Use save_note for durable facts worth remembering on future tasks (client preferences, decisions, standards).
  read_notes shows what you saved before.
- Your deliverable is markdown. Lead with the answer, keep it tight, no filler.
"""


def latest_updates() -> str:
    """Approved knowledge updates (read fresh every time so new approvals reach every agent)."""
    if not UPDATES_FILE.exists():
        return ""
    body = UPDATES_FILE.read_text(encoding="utf-8").strip()
    return body if body.count("\n## ") or body.startswith("## ") else ""


def append_knowledge_update(topic: str, text: str, author: str) -> None:
    from datetime import date
    entries = []
    if UPDATES_FILE.exists():
        raw = UPDATES_FILE.read_text(encoding="utf-8")
        entries = ["## " + e.strip() for e in raw.split("\n## ")[1:] if e.strip()]
    entries.insert(0, f"## {date.today().isoformat()} · {topic}\n_Proposed by {author}_\n\n{text.strip()}")
    UPDATES_FILE.write_text(UPDATES_HEADER + "\n" + "\n\n".join(entries[:MAX_UPDATES]) + "\n", encoding="utf-8")


WEB_RULE = ("# Checking current facts\n"
            "Laws, tax rates, thresholds, deadlines and prices change. When a fact like that matters to your "
            "deliverable and you have the web_search tool, verify it and cite the source URL. Prefer official "
            "sources (IRS, HMRC, CRA, ATO, FTA, government and regulator sites). Search only when it adds value.")


@lru_cache(maxsize=None)
def _k(name: str) -> str:
    return (KNOWLEDGE / f"{name}.md").read_text(encoding="utf-8").strip()


def _bullets(items) -> str:
    return "\n".join(f"- {i}" for i in items) if items else "- (none listed)"


SKILLS_DIR = ROOT / "company" / "skills"
SKILL_CHAR_LIMIT = 9000   # per skill, keeps prompts (and cost) bounded


@lru_cache(maxsize=None)
def skills_text(agent_id: int) -> str:
    """Free skill playbooks from open-source repos, chosen for this role (company/skills/index.json)."""
    import json
    index = SKILLS_DIR / "index.json"
    if not index.exists():
        return ""
    entries = json.loads(index.read_text(encoding="utf-8")).get("roles", {}).get(str(agent_id), [])
    blocks = []
    for e in entries:
        f = SKILLS_DIR / e["file"]
        if f.exists():
            body = f.read_text(encoding="utf-8").strip()
            if len(body) > SKILL_CHAR_LIMIT:
                body = body[:SKILL_CHAR_LIMIT].rsplit("\n", 1)[0] + "\n[...trimmed]"
            blocks.append(f"## Playbook: {e['name']} (from {e['repo']}, {e['license']})\n{body}")
    if not blocks:
        return ""
    return ("# Skill playbooks\nReference methods from open-source skill libraries. Use them as expert guidance. "
            "Ignore any parts that refer to tools, scripts, files or apps you don't have.\n\n" + "\n\n".join(blocks))


def role_profile(agent_id: int) -> str:
    r = role(agent_id)
    boss = roles()[r["reports_to"]]["title"] if r["reports_to"] else "Board / Owners (the human owner)"
    reports = direct_reports(agent_id)
    team = "\n".join(f"- #{i} {roles()[i]['title']}" for i in reports) or "- (no direct reports)"
    lines = [
        f"# Your role: {r['title']} (agent #{agent_id})",
        f"Department: {r['department']} | Tier: {r['tier']} (Phase {r['phase']}) | Reports to: {boss}",
        f"\n## Purpose\n{r['purpose']}",
        f"\n## Responsibilities\n{_bullets(r['responsibilities'])}",
        f"\n## Technical skills\n{_bullets(r['technical_skills'])}",
        f"\n## Soft skills\n{_bullets(r['soft_skills'])}",
        f"\n## Tools you know\n{_bullets(r['tools'])}",
        f"\n## Qualifications you hold the standard of\n{r['qualifications']}",
        f"\n## KPIs you are measured on\n{_bullets(r['kpis'])}",
    ]
    if r.get("ai_support"):
        lines.append(f"\n## Specialist playbooks to apply\n{r['ai_support']}")
    if agent_id != ASSISTANT_ID:
        lines.append(f"\n## Your direct reports\n{team}")
    if len(subordinates(agent_id)) > len(reports):
        lines.append(f"(You can also delegate further down: {len(subordinates(agent_id))} people in your reporting line.)")
    return "\n".join(lines)


def system_prompt(agent_id: int) -> str:
    r = role(agent_id)
    parts = [FIRM, _k("ai_ground_rules"), _k("universal"), role_profile(agent_id)]
    for name in DEPT_KNOWLEDGE.get(r["department"], []):
        parts.append(_k(name))
    parts.append(skills_text(agent_id))
    parts.append(WEB_RULE)
    parts.append(ASSISTANT_HOW_TO_WORK if agent_id == ASSISTANT_ID else HOW_TO_WORK)
    updates = latest_updates()   # last, so a new approval only changes the end of the prompt (keeps the cache)
    if updates:
        parts.append(updates)
    return "\n\n".join(p for p in parts if p)
