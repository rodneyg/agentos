#!/usr/bin/env python3
"""Per-lane eligible work, measured (Nov 22 2026, t1140u).

Read-only. Counts work that a runner could pick up now, per work lane, instead of one
combined backlog number:
  apply     headless/cloud apply batches (not screen-apply)
  screen    screen and browser-parallel tickets
  code      product fixes, PRs, tests, CI and live checks
  outreach  drafts, follow-ups, distribution submissions, buyer replies (never sent here)
  research  hunts, sourcing, screening of new roles, analysis

eligible = ready/ folder, no RESULT.md, not claimed, APPROVED and VERIFY.sh present,
no HOLD, NOT_BEFORE passed. staged = the same rules in next-queue/ (not yet promoted).
Writes dispatch/lane-supply.json and appends funnels/lane-supply.tsv.
Usage: python3 tools/lane_supply.py [--queue Q] [--no-write]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
LANES = ("apply", "screen", "code", "outreach", "research")
ID_RE = re.compile(r"^((?:T|OS)-[0-9A-Za-z]+)")
CODE_RE = re.compile(r"(open-pr|pull-request|\bpr\b|bugfix|fix-|-fix|automated-test|unit-test|regression|ci-|-ci\b|"
                     r"live-verify|prod-smoke|changelog|docs-drift|dependency|lockfile|e2e|verify-sh|product-health|own-issue)", re.I)
OUTREACH_RE = re.compile(r"(draft|reply|follow-?up|outreach|distribution|submission|submit-to|directory|launch-|"
                         r"buying|newsletter|community|linkedin|recruiter)", re.I)
APPLY_RE = re.compile(r"(^|-)(apply|instinct|dots|handoff)(-|$)|apply-batch|roles-batch", re.I)


def _first(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return ""


def lane_of(folder: Path) -> str:
    name = folder.name.lower()
    runner_lane = (_first(folder / "LANE") or "headless").lower()
    if runner_lane in ("screen", "browser-parallel", "browser") or name.split("-", 2)[-1].startswith("screen-apply"):
        return "screen"
    if APPLY_RE.search(name) and "screen-apply" not in name and "source-roles" not in name:
        return "apply"
    if CODE_RE.search(name):
        return "code"
    if OUTREACH_RE.search(name):
        return "outreach"
    return "research"


def _eligible(folder: Path, claimed: Path, now: dt.datetime) -> bool:
    if not folder.is_dir() or not ID_RE.match(folder.name):
        return False
    if (folder / "RESULT.md").is_file() or (folder / "HOLD").exists():
        return False
    m = ID_RE.match(folder.name)
    if m and (claimed / m.group(1)).exists():
        return False
    if not (folder / "APPROVED").is_file() or not (folder / "VERIFY.sh").is_file():
        return False
    nb = _first(folder / "NOT_BEFORE")
    if nb:
        try:
            if dt.datetime.strptime(nb, "%Y-%m-%d %H:%M").replace(tzinfo=ET) > now:
                return False
        except ValueError:
            return False
    return True


def _est(folder: Path) -> int:
    raw = "".join(ch for ch in _first(folder / "ESTIMATE_MIN") if ch.isdigit())
    return int(raw) if raw else 30


def measure(queue: Path, now: dt.datetime | None = None) -> dict:
    queue = Path(queue)
    now = now or dt.datetime.now(ET)
    claimed = queue / "dispatch" / "claimed"
    out = {lane: {"eligible": 0, "eligible_min": 0, "staged": 0, "staged_min": 0, "examples": []} for lane in LANES}
    for root, key in ((queue / "ready", "eligible"), (queue / "next-queue", "staged")):
        if not root.is_dir():
            continue
        for folder in sorted(root.iterdir()):
            if not _eligible(folder, claimed, now):
                continue
            lane = lane_of(folder)
            out[lane][key] += 1
            out[lane][key + "_min"] += _est(folder)
            if key == "eligible" and len(out[lane]["examples"]) < 3:
                out[lane]["examples"].append(folder.name)
    return {"when": now.strftime("%Y-%m-%d %H:%M ET"), "lanes": out}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--no-write", action="store_true")
    args = ap.parse_args(argv)
    q = Path(args.queue).expanduser()
    res = measure(q)
    for lane in LANES:
        d = res["lanes"][lane]
        print(f"{lane}\teligible={d['eligible']} ({d['eligible_min']} min)\tstaged={d['staged']} ({d['staged_min']} min)")
    if not args.no_write:
        (q / "dispatch").mkdir(parents=True, exist_ok=True)
        (q / "dispatch" / "lane-supply.json").write_text(json.dumps(res, indent=1) + "\n", encoding="utf-8")
        tsv = q / "funnels" / "lane-supply.tsv"
        new = not tsv.exists()
        tsv.parent.mkdir(parents=True, exist_ok=True)
        with tsv.open("a", encoding="utf-8") as fh:
            if new:
                fh.write("when_et\t" + "\t".join(f"{l}_eligible\t{l}_staged" for l in LANES) + "\n")
            fh.write(res["when"] + "\t" + "\t".join(f"{res['lanes'][l]['eligible']}\t{res['lanes'][l]['staged']}"
                                                    for l in LANES) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
