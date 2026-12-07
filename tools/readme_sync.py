#!/usr/bin/env python3
"""Regenerate the README Status block from merged PRs. Idempotent: prints CHANGED or UNCHANGED, writes only on change.

Used by .github/workflows/readme-sync.yml (push to main, nightly, manual). Canonical copy lives in
agent-queue/tools/readme_sync.py. Only the text between the STATUS markers is touched.
Usage: python3 readme_sync.py [--repo owner/name] [--readme README.md] [--check]
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pr_standard as ps  # noqa: E402

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:  # pragma: no cover
    ET = timezone.utc


def et(ts: str) -> datetime:
    return datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).astimezone(ET)


def render(repo: str, branch: str, total: int, recent: list[dict]) -> str:
    rows = ["| | |", "|---|---|", "| Default branch | `%s` |" % branch, "| Merged PRs | %d |" % total]
    if recent:
        top = recent[0]
        rows.append("| Last merge | %s ET, #%d %s |" % (et(top["merged_at"]).strftime("%Y-%m-%d %H:%M"), top["number"], top["title"]))
    rows.append("| Standard | PR standard v1: `type(scope): summary`, six sections, Proof, README entry |")
    lines = rows + ["", "Recent merges, newest first:", ""]
    for p in recent:
        lines.append("- %s #%d %s" % (et(p["merged_at"]).strftime("%Y-%m-%d"), p["number"], p["title"]))
    if not recent:
        lines.append("- none yet")
    lines += ["", "<sub>Generated from merged PRs by `.github/scripts/readme_sync.py`. Do not edit by hand.</sub>"]
    return "\n".join(lines)


def fetch(repo: str, branch: str):
    prs = ps.api("/repos/%s/pulls?state=closed&base=%s&sort=updated&direction=desc&per_page=50" % (repo, branch))
    merged = sorted((p for p in prs if p.get("merged_at")), key=lambda p: p["merged_at"], reverse=True)
    total = ps.api("/search/issues?q=repo:%s+is:pr+is:merged&per_page=1" % repo)["total_count"]
    return total, merged[:5]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    ap.add_argument("--readme", default="README.md")
    ap.add_argument("--check", action="store_true", help="exit 1 if the block is stale, write nothing")
    a = ap.parse_args(argv)
    meta = ps.api("/repos/%s" % a.repo)
    branch = meta["default_branch"]
    total, recent = fetch(a.repo, branch)
    text = open(a.readme).read()
    text = ps.ensure_readme_blocks(text)
    new = ps.replace_block(text, ps.ST_START, ps.ST_END, render(a.repo, branch, total, recent))
    old = open(a.readme).read()
    if new == old:
        print("UNCHANGED")
        return 0
    print("CHANGED")
    if a.check:
        return 1
    tmp = a.readme + ".tmp"
    open(tmp, "w").write(new)
    os.replace(tmp, a.readme)
    return 0


if __name__ == "__main__":
    sys.exit(main())
