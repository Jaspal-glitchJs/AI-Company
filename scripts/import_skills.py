"""Copy the chosen free skill files from .vendor/ into company/skills/ and build the index agents read.

Usage:
  1. Download the repos listed in company/skill_map.json "sources" into .vendor/<owner>_<repo>
     (git clone --depth 1 https://github.com/<owner>/<repo>.git .vendor/<owner>_<repo>)
  2. python scripts/import_skills.py
Only markdown text is copied; nothing from the repos is executed.
"""
import json
import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VENDOR = ROOT / ".vendor"
OUT = ROOT / "company" / "skills"
MAP = ROOT / "company" / "skill_map.json"
MAX_BYTES = 40_000

FRONTMATTER = re.compile(r"\A---\s*\n.*?\n---\s*\n", re.S)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60]


def main() -> int:
    m = json.loads(MAP.read_text(encoding="utf-8"))
    sources = m["sources"]
    if OUT.exists():
        shutil.rmtree(OUT)
    OUT.mkdir(parents=True)
    copied: dict[str, str] = {}
    index = {"roles": {}}
    for role_id, picks in m["roles"].items():
        entries = []
        for p in picks:
            src = VENDOR / p["path"]
            vendor_dir = p["path"].split("/")[0]
            meta = sources[vendor_dir]
            if not src.exists() or src.stat().st_size > MAX_BYTES:
                print(f"skip {p['path']} (missing or too large)", file=sys.stderr)
                continue
            if p["path"] not in copied:
                name = f"{slug(p['name'])}.md"
                dest_dir = OUT / vendor_dir
                dest_dir.mkdir(exist_ok=True)
                dest = dest_dir / name
                n = 2
                while dest.exists():
                    dest, n = dest_dir / f"{slug(p['name'])}-{n}.md", n + 1
                text = FRONTMATTER.sub("", src.read_text(encoding="utf-8", errors="replace")).strip()
                header = (f"<!-- Source: https://github.com/{meta['repo']} ({meta['license']}) "
                          f"file {'/'.join(p['path'].split('/')[1:])} -->\n")
                dest.write_text(header + text + "\n", encoding="utf-8")
                copied[p["path"]] = dest.relative_to(OUT).as_posix()
            entries.append({"file": copied[p["path"]], "name": p["name"], "repo": meta["repo"],
                            "license": meta["license"]})
        index["roles"][role_id] = entries
    # Licences travel with the copied files.
    lic_dir = OUT / "LICENSES"
    lic_dir.mkdir()
    for vendor_dir, meta in sources.items():
        for cand in ("LICENSE", "LICENSE.md", "LICENSE.txt"):
            if (VENDOR / vendor_dir / cand).exists():
                shutil.copy(VENDOR / vendor_dir / cand, lic_dir / f"{vendor_dir}-LICENSE.txt")
                break
    notice = ["# Third-party skill playbooks", "",
              "These markdown files are copied unchanged (frontmatter removed) from free open-source repositories "
              "and are used as prompt text for the AI employees. Licences are in LICENSES/.", "",
              "| Repository | Licence |", "|---|---|"]
    notice += [f"| https://github.com/{v['repo']} | {v['license']} |" for v in sources.values()]
    (OUT / "README.md").write_text("\n".join(notice) + "\n", encoding="utf-8")
    (OUT / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
    roles_with = sum(1 for v in index["roles"].values() if v)
    print(f"copied {len(copied)} skill files; {roles_with} roles have at least one playbook")
    return 0


if __name__ == "__main__":
    sys.exit(main())
