#!/usr/bin/env python3
"""Check that a pull request title and body are specific and complete.

Usage:
  python3 ~/agent-queue/tools/pr_body_check.py [file]
  python3 ~/agent-queue/tools/pr_body_check.py --title "Clear specific title" [file]
  gh pr view N -R owner/repo --json title,body | python3 ~/agent-queue/tools/pr_body_check.py --json

Exit 0 if the title (when provided) is specific and all required headings
are present with a clear What changed and Before / After. Exit 1 otherwise.
Prints problems, or PASS.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REQUIRED = (
    ("Screenshots", re.compile(r"^##[ \t]*Screenshots[ \t]*$", re.MULTILINE)),
    ("Recordings", re.compile(r"^##[ \t]*Recordings[ \t]*$", re.MULTILINE)),
    ("What changed", re.compile(r"^##[ \t]*What changed[ \t]*$", re.MULTILINE)),
    ("Before / After", re.compile(r"^##[ \t]*Before[ \t]*/[ \t]*After[ \t]*$", re.MULTILINE)),
    ("Alignment", re.compile(r"^##[ \t]*Alignment[ \t]*$", re.MULTILINE)),
)

# A task that opens a PR should mention the format or this checker.
PR_OPEN_RE = re.compile(
    r"(?is)(gh\s+pr\s+create|\bopen(?:s|ing)?\s+(?:a\s+)?(?:pull\s+request|\bPR\b)|"
    r"\bcreate(?:s|ing)?\s+(?:a\s+)?(?:pull\s+request|\bPR\b)|"
    r"\bopened\s+(?:a\s+)?(?:pull\s+request|\bPR\b))"
)
FORMAT_MENTION_RE = re.compile(
    r"(?is)(pr_body_check\.py|ship_pr\.py|PR_STANDARD_RULE|mandatory pull request format|"
    r"##\s*Screenshots.*##\s*Recordings.*##\s*What changed.*##\s*Before\s*/\s*After.*##\s*Alignment)"
)

# T-CFIX-1796098391: claude_window_supervisor appends this standing paragraph to every ticket it moves
# to LANE=claude. Its conditional PR policy ("Open a PR as a draft only when ...") is not a request to
# open one. Only that exact generated line is ignored; text added before, after or on it is still read.
LANE_ADDENDUM_RE = re.compile(
    r"(?m)^## Claude (?:window|batch-1) addendum[ \t]*\n"
    r"This job is running on LANE=claude\.[^\n]*?"
    r"Finish and write RESULT\.md as soon as the completion criteria are met\.[ \t]*$"
)

GENERIC_TITLE_EXACT = {
    "sync",
    "update",
    "updates",
    "fix",
    "fixes",
    "chore",
    "auto-sync",
    "autosync",
    "changes",
    "wip",
    "misc",
    "stuff",
    "pr",
    "patch",
    "refactor",
    "docs",
    "cleanup",
    "clean up",
    "minor",
    "tweak",
    "tweaks",
    "sync live infrastructure changes",
    "update live infrastructure",
    "auto-sync live infrastructure changes",
}

GENERIC_TITLE_VERBS = {
    "sync", "update", "updates", "fix", "fixes", "chore", "autosync",
    "patch", "refactor", "cleanup", "tweak", "tweaks",
}
GENERIC_TITLE_FILLER = {
    "live", "infrastructure", "changes", "change", "files", "file", "code",
    "repo", "repository", "misc", "wip", "stuff", "updates", "update",
    "pr", "pull", "request", "auto", "automatic", "sync", "minor", "small",
    "various", "assorted", "general",
}

WEAK_SECTION_EXACT = {
    "n/a", "na", "none", "see above", "tbd", "todo", "same as title",
    "n/a.", "none.", "see above.",
}

LAG_BOILERPLATE_RE = re.compile(
    r"(?is)before:\s*the repo lagged the live install\.?\s*after:\s*these files match the live install"
)

# t1785u: generators must mention the title rule as well as the body format.
FORMAT_LINE = (
    "\n\n## PR summary format\nUse a clear, specific, plain-English PR title that names the concrete "
    "change. Do not use generic titles such as Sync, Update, Fix, Chore, Auto-sync, "
    "\"Sync live infrastructure changes\", or a bare ticket id, and do not use em or en dashes. "
    "Open the PR with python3 ~/agent-queue/tools/ship_pr.py (rules/PR_STANDARD_RULE.md: title type(scope): summary; "
    "Purpose, Alignment, Problem, Before, Now, Reasoning, then Proof and README lines). "
    "Use the mandatory PR format: what the code did before, what it does now, evidence the "
    "work is needed or fits the product vision, and screenshots when applicable, in simple plain language. After "
    "opening, run python3 ~/agent-queue/tools/pr_body_check.py --title \"<PR title>\" on the PR body and fix it until it passes.\n"
)


def missing_headings(body: str) -> list[str]:
    return [name for name, pat in REQUIRED if not pat.search(body or "")]


def _section(body: str, heading: str) -> str:
    pat = re.compile(
        rf"^##[ \t]*{re.escape(heading)}[ \t]*\n+(.*?)(?=^##|\Z)",
        re.MULTILINE | re.DOTALL | re.IGNORECASE,
    )
    m = pat.search(body or "")
    return (m.group(1).strip() if m else "")


def title_problems(title: str | None) -> list[str]:
    """Return reasons a PR title is generic, vague, or otherwise unusable.

    ``None`` means no title was supplied (body-only check). An empty string is a problem.
    """
    if title is None:
        return []
    t = title.strip()
    if not t:
        return ["empty title"]
    problems: list[str] = []
    if "\u2014" in t or "\u2013" in t:
        problems.append("title contains an em or en dash")
    if len(t) < 16:
        problems.append("title is too short to name the concrete change")
    low = re.sub(r"\s+", " ", t.lower())
    if low in GENERIC_TITLE_EXACT:
        problems.append("generic title")
    if re.fullmatch(r"(t[-_]?\d+[a-z]?|ticket[-_]?\d+)", t, re.I):
        problems.append("title is only a ticket id")
    words = re.findall(r"[a-z0-9]+", low)
    if words and words[0] in GENERIC_TITLE_VERBS and all(
        w in GENERIC_TITLE_FILLER or w.isdigit() for w in words[1:]
    ):
        if "generic title" not in problems:
            problems.append("generic title")
    return problems


def body_clarity_problems(body: str) -> list[str]:
    """Return reasons a PR body does not clearly explain what changed and why."""
    problems = missing_headings(body)
    what = _section(body, "What changed")
    # Allow a slash in the heading already matched by missing_headings.
    before = ""
    for heading in ("Before / After", "Before/After"):
        before = _section(body, heading)
        if before:
            break
    if "What changed" not in problems:
        compact = re.sub(r"\s+", " ", what).strip()
        if not compact or len(compact) < 40 or compact.lower() in WEAK_SECTION_EXACT:
            problems.append("What changed is empty or too generic")
        elif re.match(r"(?i)automatic sync of \d+ live Mini file", compact) and ":" not in compact[32:]:
            # File list after the intro is fine; a bare count with no files or behaviors is not.
            if not re.search(r"(?m)^[-*]\s+\S+", what):
                problems.append("What changed is empty or too generic")
    if "Before / After" not in problems:
        compact = re.sub(r"\s+", " ", before).strip()
        if not compact or len(compact) < 40 or compact.lower() in WEAK_SECTION_EXACT:
            problems.append("Before / After is empty or too generic")
        elif LAG_BOILERPLATE_RE.search(compact) and len(compact) < 180:
            problems.append("Before / After is boilerplate and does not describe the behavior change")
    return problems


def check_pr(title: str | None, body: str) -> list[str]:
    # PR standard v1 (rules/PR_STANDARD_RULE.md, Dec 4 2026): a body with the six standard sections is judged by the new standard.
    if re.search(r"(?m)^##[ \t]*Purpose[ \t]*$", body or "") and re.search(r"(?m)^##[ \t]*Reasoning[ \t]*$", body or ""):
        import pr_standard as _ps
        problems = _ps.check_body(body or "")
        if title is not None:
            problems = _ps.check_title(title) + problems
        return problems
    return title_problems(title) + body_clarity_problems(body)


def check_text(body: str) -> list[str]:
    """Back-compatible heading check (no title, no clarity). Prefer check_pr."""
    return missing_headings(body)


def task_needs_pr_format(task_md: str) -> bool:
    """True when TASK.md appears to open or create a pull request (not merely merge or review)."""
    task_md = LANE_ADDENDUM_RE.sub("", task_md or "")
    if not task_md:
        return False
    if not PR_OPEN_RE.search(task_md):
        return False
    # Merge-only or edit-only tasks should not be flagged just for mentioning an existing PR.
    if re.search(r"(?is)gh\s+pr\s+create", task_md):
        return True
    if re.search(r"(?is)\b(open|create|opened|creates|opening|creating)\b.{0,40}\b(pull request|\bPR\b)", task_md):
        return True
    return False


def task_mentions_format(task_md: str) -> bool:
    return bool(FORMAT_MENTION_RE.search(task_md or ""))


def ensure_format_line(task_md: str) -> str:
    """1125-2118: generators staged 44 PR tickets that stage_lint then refused forever. Add the rule at staging time."""
    if task_needs_pr_format(task_md) and not task_mentions_format(task_md):
        return (task_md or "").rstrip() + FORMAT_LINE
    return task_md


def _notes_from_diff(diff_text: str, limit: int = 8) -> list[str]:
    notes: list[str] = []
    seen: set[str] = set()
    for line in (diff_text or "").splitlines():
        if not line.startswith("+") or line.startswith("+++"):
            continue
        s = line[1:].strip()
        if s.startswith("#") and len(s) > 24 and "shellcheck" not in s and "noqa" not in s:
            note = s.lstrip("#").strip()
        elif s.startswith(("def ", "class ", "async def ")):
            note = s.split("(")[0].strip()
        else:
            continue
        if note and note not in seen:
            seen.add(note)
            notes.append(note)
        if len(notes) >= limit:
            break
    return notes


def specific_pr_title(rel_files: list[str], diff_text: str = "") -> str:
    """Build a specific PR title from changed paths and an optional unified diff.

    Never returns a generic filler title such as "Sync live infrastructure changes".
    """
    files = [f for f in (rel_files or []) if "docs/generated/" not in f]
    if not files:
        files = list(rel_files or [])
    if not files:
        return "Export scrubbed live Mini changes with a named file list"
    notes = _notes_from_diff(diff_text)
    primary = files[0]
    base = Path(primary).name
    if len(files) == 1 and notes:
        note = notes[0]
        if note.startswith(("def ", "class ", "async def ")):
            title = f"Export live Mini changes in {primary} ({note})"
        else:
            title = f"{base}: {note}"
    elif len(files) == 1:
        title = f"Export live Mini changes in {primary}"
    elif notes:
        extra = len(files) - 1
        noun = "other file" if extra == 1 else "other files"
        title = f"{base} and {extra} {noun}: {notes[0]}"
    elif len(files) <= 3:
        title = "Export live Mini changes in " + ", ".join(files)
    else:
        title = (
            "Export live Mini changes in "
            + ", ".join(files[:3])
            + f", and {len(files) - 3} more files"
        )
    title = title.replace("\u2014", "-").replace("\u2013", "-")
    title = re.sub(r"\s+", " ", title).strip()
    if len(title) > 90:
        title = title[:87].rsplit(" ", 1)[0]
    # Last-resort guard so a truncated note cannot collapse into a generic title.
    if title_problems(title):
        fallback = "Export live Mini changes in " + ", ".join(files[:3])
        if len(files) > 3:
            fallback += f", and {len(files) - 3} more files"
        title = fallback[:90]
    return title


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", nargs="?", help="PR body file, or omit to read stdin")
    parser.add_argument("--title", default=None, help="PR title to check for specificity")
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="Parse stdin or the file as gh pr view --json title,body output",
    )
    parser.add_argument(
        "--headings-only",
        action="store_true",
        help="Only require the five mandatory headings (legacy)",
    )
    args = parser.parse_args(list(sys.argv[1:] if argv is None else argv))
    if args.path and args.path not in {"-"}:
        raw = Path(args.path).read_text(encoding="utf-8")
    else:
        raw = sys.stdin.read()
    title = args.title
    body = raw
    if args.as_json:
        data = json.loads(raw)
        title = data.get("title") if title is None else title
        body = data.get("body") or ""
    if args.headings_only:
        problems = missing_headings(body)
        if title is not None:
            problems = title_problems(title) + problems
    else:
        problems = check_pr(title, body)
    if problems:
        print("MISSING: " + ", ".join(problems) if all(p in dict(REQUIRED) for p in problems) else "FAIL: " + "; ".join(problems))
        return 1
    print("PASS")
    return 0


if __name__ == "__main__":
    sys.exit(main())
