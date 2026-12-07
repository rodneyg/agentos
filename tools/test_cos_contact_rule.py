#!/usr/bin/env python3
"""Gate test: Contact Chief of Staff when necessary is present in standing instructions."""
from pathlib import Path
import sys

QUEUE = Path(__file__).resolve().parents[1]


def has(text: str, needle: str) -> bool:
    return needle.lower() in text.lower()


def main() -> int:
    rules = (QUEUE / "TASK_RULES.md").read_text(encoding="utf-8")
    start = rules.lower().find("## contact chief of staff when necessary")
    if start < 0:
        print("FAIL: TASK_RULES.md missing section")
        return 1
    section = rules[start:]
    for needle in (
        "Sign in to Grok Bot via Google",
        "No check-ins or chatter",
        "Never include local file paths, credentials, or personal details",
        "fall back to Rodney's regular Chrome already running",
    ):
        if not has(section, needle):
            print(f"FAIL: TASK_RULES.md section missing: {needle}")
            return 1
    if "\u2013" in section or "\u2014" in section:
        print("FAIL: section contains an em or en dash")
        return 1

    gen_src = (QUEUE / "tools" / "gen_agents_md.py").read_text(encoding="utf-8")
    if '("Contact Chief of Staff when necessary"' not in gen_src:
        print("FAIL: gen_agents_md.py missing pointer")
        return 1

    sys.path.insert(0, str(QUEUE / "tools"))
    import gen_agents_md
    body = gen_agents_md.build(rules)
    if "Contact Chief of Staff when necessary" not in body or not has(body, "sign in to Grok Bot via Google"):
        print("FAIL: generated AGENTS.md body missing the pointer")
        return 1

    for rel in (
        "templates/standing-agent-rules.md",
        "templates/apply-task-rules.md",
        "AGENTS.md",
        "CLAUDE.md",
        "GEMINI.md",
    ):
        text = (QUEUE / rel).read_text(encoding="utf-8")
        if not has(text, "Contact Chief of Staff when necessary") or not has(text, "sign in to Grok Bot via Google"):
            print(f"FAIL: {rel} missing rule text")
            return 1

    print("PASS: CoS contact rule is present in TASK_RULES.md, generator, templates, and instruction files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
