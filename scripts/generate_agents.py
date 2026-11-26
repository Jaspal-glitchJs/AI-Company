"""Regenerate agents/NNN-slug.md: one readable profile + full system prompt per AI employee."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.prompts import role_profile, system_prompt  # noqa: E402
from app.roster import MODELS, EFFORT, roles  # noqa: E402

out = Path(__file__).resolve().parent.parent / "agents"
out.mkdir(exist_ok=True)
for old in out.glob("*.md"):
    old.unlink()
index = ["# AI employees\n", "| # | Agent | Department | Tier | Model |", "|---|---|---|---|---|"]
for r in roles().values():
    name = f"{r['id']:03d}-{r['slug']}.md"
    model = MODELS[r["model_tier"]]
    body = (f"---\nid: {r['id']}\ntitle: {r['title']}\ndepartment: {r['department']}\ntier: {r['tier']}\n"
            f"reports_to: {r['reports_to']}\nmodel: {model}\neffort: {EFFORT[r['model_tier']]}\n---\n\n"
            f"{role_profile(r['id'])}\n\n## Hiring assessment (used as a capability benchmark)\n{r['hiring_assessment']}\n\n"
            f"<details><summary>Full system prompt</summary>\n\n```text\n{system_prompt(r['id'])}\n```\n</details>\n")
    (out / name).write_text(body, encoding="utf-8")
    index.append(f"| {r['id']} | [{r['title']}]({name}) | {r['department']} | {r['tier']} | {model} |")
(out / "README.md").write_text("\n".join(index) + "\n", encoding="utf-8")
print(f"wrote {len(roles())} agent files to {out}")
