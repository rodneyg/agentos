#!/usr/bin/env python3
"""Check AgentOS entry format (rules/ENTRY_FORMAT_RULE.md).

Verifies the Dec 4, 2026 ten entries (and their index) have Purpose, Alignment,
Problem, Before, Now, Reasoning in that order, each at most two sentences, and
a Reasoning as of YYYY-MM-DD HH:MM ET stamp that is not more than 10 minutes
behind the file mtime or latest git commit for that file.

On a stale-reasoning or format failure, writes a routine item to
state/health-sweep/inbox/ (does not edit health_sweep.py).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
QUEUE = Path(os.environ.get("AQ_QUEUE", Path(__file__).resolve().parents[1]))
INDEX = QUEUE / "docs" / "DEC4_ENTRIES.md"
INBOX = QUEUE / "state" / "health-sweep" / "inbox"
STALE_GRACE = timedelta(minutes=10)
HEADINGS = ["Purpose", "Alignment", "Problem", "Before", "Now", "Reasoning"]
HEAD_RE = re.compile(r"^(#{2,3})\s+(Purpose|Alignment|Problem|Before|Now|Reasoning)\s*$", re.M)
STAMP_RE = re.compile(r"Reasoning as of (\d{4}-\d{2}-\d{2} \d{1,2}:\d{2}) ET")
SENT_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9])")
ENTRY_HEAD_RE = re.compile(r"^##\s+\d+\.\s+(.+?)\s*$", re.M)
EM_RE = re.compile("[\u2013\u2014]")

# id, index title prefix, source relative path or None (index only)
EXTRA_SOURCES = [
    "rules/PHYSICAL_MAIL_RULE.md",
    "rules/CAPABILITY_CLOSEOUT_RULE.md",
]

ENTRIES = [
    ("postgrid", "PostGrid mailing setup", "docs/components/POSTGRID_MAILER.md"),
    ("mcp", "MCP server", "docs/components/RODNEY_MCP.md"),
    ("dashboard", "Agent health dashboard", None),
    ("drive-token", "Drive token", "state/security/incident-20261204-drive-token.md"),
    ("reliability", "Reliability upgrades", "docs/components/RELIABILITY_UPGRADES.md"),
    ("efficiency", "Efficiency upgrades", "docs/components/EFFICIENCY_UPGRADES.md"),
    ("advisor", "Advisor loop", "docs/components/ADVISOR_LOOP.md"),
    ("standing", "Standing rules", "docs/components/STANDING_RULES.md"),
    ("sqlite", "SQLite", "docs/components/AGENT_LEDGER.md"),
    ("textable", "Textable security", "docs/research/TEXTABLE_SECURITY_AGENT_20261204.md"),
]


def sentences(text: str) -> list[str]:
    text = " ".join(text.strip().split())
    if not text:
        return []
    return [p.strip() for p in SENT_SPLIT.split(text) if p.strip()]


def extract_sections(block: str) -> tuple[list[str], dict[str, str], list[str]]:
    """Return (heading order, section text, errors)."""
    errs: list[str] = []
    if "\n---" in block:
        block = block.split("\n---", 1)[0]
    matches = list(HEAD_RE.finditer(block))
    order = [m.group(2) for m in matches]
    sections: dict[str, str] = {}
    for i, m in enumerate(matches):
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(block)
        sections[m.group(2)] = block[start:end].strip()
    return order, sections, errs


def check_block(name: str, block: str, path: Path) -> list[str]:
    errs: list[str] = []
    if EM_RE.search(block):
        errs.append("%s: block contains an em or en dash" % name)
    order, sections, _ = extract_sections(block)
    if order != HEADINGS:
        errs.append("%s: headings are %s, expected %s" % (name, order, HEADINGS))
        return errs
    for h in HEADINGS:
        body = sections.get(h, "")
        sents = sentences(body)
        if not sents:
            errs.append("%s: %s is empty" % (name, h))
        elif len(sents) > 2:
            errs.append("%s: %s has %d sentences (max 2): %r" % (name, h, len(sents), sents))
    reasoning = sections.get("Reasoning", "")
    m = STAMP_RE.search(reasoning)
    if not m:
        errs.append("%s: missing 'Reasoning as of YYYY-MM-DD HH:MM ET' stamp" % name)
        return errs
    try:
        stamp = datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").replace(tzinfo=ET)
    except ValueError as exc:
        errs.append("%s: bad stamp %r (%s)" % (name, m.group(1), exc))
        return errs
    newest = file_change_time(path)
    if newest is not None and newest - stamp > STALE_GRACE:
        errs.append(
            "%s: Reasoning stamp %s ET is more than 10 minutes behind file change %s ET in %s"
            % (name, stamp.strftime("%Y-%m-%d %H:%M"), newest.strftime("%Y-%m-%d %H:%M"), path)
        )
    return errs


def file_change_time(path: Path) -> datetime | None:
    times: list[datetime] = []
    try:
        times.append(datetime.fromtimestamp(path.stat().st_mtime, tz=ET))
    except OSError:
        pass
    git_t = git_commit_time(path)
    if git_t is not None:
        times.append(git_t)
    return max(times) if times else None


def git_commit_time(path: Path) -> datetime | None:
    try:
        top = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=str(path.parent),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if top.returncode != 0:
            return None
        root = Path(top.stdout.strip())
        rel = path.resolve().relative_to(root)
        log = subprocess.run(
            ["git", "log", "-1", "--format=%ct", "--", str(rel)],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=10,
        )
        if log.returncode != 0 or not log.stdout.strip():
            return None
        return datetime.fromtimestamp(int(log.stdout.strip()), tz=ET)
    except (OSError, ValueError, subprocess.TimeoutExpired, subprocess.SubprocessError):
        return None


def split_index(text: str) -> dict[str, str]:
    matches = list(ENTRY_HEAD_RE.finditer(text))
    out: dict[str, str] = {}
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        out[m.group(1).strip()] = text[m.start():end]
    return out


def find_index_block(blocks: dict[str, str], prefix: str) -> tuple[str, str] | None:
    for title, body in blocks.items():
        if title.lower().startswith(prefix.lower()):
            return title, body
    return None


def write_inbox(errs: list[str], passed: int, total: int) -> Path | None:
    INBOX.mkdir(parents=True, exist_ok=True)
    dest = INBOX / "entry-format-stale-reasoning.json"
    now = datetime.now(ET).strftime("%Y-%m-%d %H:%M ET")
    stale = [e for e in errs if "more than 10 minutes behind" in e]
    title = (
        "AgentOS entry Reasoning stamps are stale"
        if stale
        else "AgentOS entry format check failed"
    )
    payload = {
        "id": "entry-format:check",
        "source": "check_entry_format",
        "title": "%s (%d of %d passed at %s)" % (title, passed, total, now),
        "detail": " ; ".join(errs)[:2000],
        "category": None,
        "auto": "routine; rewrite the Reasoning section and stamp it Reasoning as of the edit time (rules/ENTRY_FORMAT_RULE.md)",
    }
    dest.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    return dest


def _run_closeout(names: list[str]) -> int:
    """Extend this existing check with the seven closeout items. No new log or inbox write."""
    sys.path.insert(0, str(QUEUE / "tools"))
    import check_capability_closeout as ccc
    results = [ccc.check(n, queue=QUEUE) for n in names]
    print("\n".join(ccc.format_result(r) for r in results))
    return 0 if all(r["status"] == "PASS" for r in results) else 1


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    closeout_names: list[str] | None = None
    if "--closeout" in argv:
        i = argv.index("--closeout")
        closeout_names = argv[i + 1:] or ["PostGrid"]
        argv = argv[:i]
    if closeout_names is not None and not argv:
        return _run_closeout(closeout_names)
    errs: list[str] = []
    results: list[tuple[str, bool, list[str]]] = []
    if not INDEX.is_file():
        print("FAIL: missing index %s" % INDEX)
        write_inbox(["missing index %s" % INDEX], 0, 10)
        return 1
    index_text = INDEX.read_text(encoding="utf-8")
    blocks = split_index(index_text)
    if len(blocks) != 10:
        errs.append("index has %d entries, expected 10: %s" % (len(blocks), list(blocks)))
    for eid, prefix, rel in ENTRIES:
        entry_errs: list[str] = []
        found = find_index_block(blocks, prefix)
        if not found:
            entry_errs.append("index missing entry starting with %r" % prefix)
        else:
            title, body = found
            entry_errs.extend(check_block("index:%s" % eid, body, INDEX))
        if rel:
            src = QUEUE / rel
            if not src.is_file():
                entry_errs.append("missing source %s" % rel)
            else:
                text = src.read_text(encoding="utf-8")
                start = text.find("## Summary (Dec 4, 2026)")
                if start < 0:
                    entry_errs.append("%s missing ## Summary (Dec 4, 2026)" % rel)
                else:
                    rest = text[start:]
                    term = re.search(r"^---\s*$", rest, re.M)
                    nxt = re.search(r"^## (?!Summary )", rest, re.M)
                    end_candidates = [m.start() for m in (term, nxt) if m]
                    # Include the --- line so extract_sections can split on it; stop before a later ##.
                    if term and (not nxt or term.start() <= nxt.start()):
                        block = rest[: term.end()]
                    elif nxt:
                        block = rest[: nxt.start()]
                    else:
                        block = rest
                    entry_errs.extend(check_block("source:%s" % eid, block, src))
        ok = not entry_errs
        results.append((eid, ok, entry_errs))
        errs.extend(entry_errs)

    for rel in EXTRA_SOURCES:
        entry_errs = []
        src = QUEUE / rel
        if not src.is_file():
            entry_errs.append("missing extra source %s" % rel)
        else:
            text = src.read_text(encoding="utf-8")
            start = text.find("## Summary (Dec 4, 2026)")
            if start < 0:
                start = text.find("## Summary")
            if start < 0:
                entry_errs.append("%s missing ## Summary" % rel)
            else:
                rest = text[start:]
                term = re.search(r"^---\s*$", rest, re.M)
                nxt = re.search(r"^## (?!Summary )", rest, re.M)
                if term and (not nxt or term.start() <= nxt.start()):
                    block = rest[: term.end()]
                elif nxt:
                    block = rest[: nxt.start()]
                else:
                    block = rest
                entry_errs.extend(check_block("source:%s" % rel, block, src))
        results.append((rel, not entry_errs, entry_errs))
        errs.extend(entry_errs)

    passed = sum(1 for _, ok, _ in results if ok)
    total = len(results)
    line = "%d of %d" % (passed, total)
    if errs:
        print("FAIL: %s" % line)
        for eid, ok, e in results:
            flag = "PASS" if ok else "FAIL"
            print("  %s %s" % (flag, eid))
            for item in e:
                print("    - %s" % item)
        write_inbox(errs, passed, min(10, total))
        return 1
    print("PASS: %s (all stamps present and fresh, including extra rule sources)" % line)
    if closeout_names:
        return _run_closeout(closeout_names)
    return 0


if __name__ == "__main__":
    sys.exit(main())
