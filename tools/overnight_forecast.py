#!/usr/bin/env python3
"""Tonight's economic / investigation / maintenance forecast vs actual (t1237u).

Write state/overnight-forecast.json once at the start of the overnight window.
The 5/6 AM monitor brief prints the comparison, idle periods, and recurring
mistakes the new guards were built to prevent. Zero model calls.
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
REL = "state/overnight-forecast.json"
PREVENTED = [
    "Disk under 10 GiB deferring every launch: proactive cleanup now starts at 15 GiB and prunes finished-task <product>.<id> checkouts.",
    "Supply collapse rerunning exhausted Ashby/Lever searches: rotation prefers never-tried strategies and a 30-min launch-stall trigger.",
    "Overnight tickets missing from the Task Board: pending-board-rows now flush every 30 min, deduped by T-ID, with a read-back.",
    "Claude picking Backlog Phantom work ahead of ready economic tickets: discover() skips Backlog and ranks economic first.",
    "Claude sitting idle after an 8 PM clock stop while under its weekly curve: launches follow budget (curve, 90% session, 90% week), not the clock.",
]


def now_et():
    return dt.datetime.now(ET)


def path(queue: Path) -> Path:
    return Path(queue) / REL


def save(queue: Path, forecast: dict) -> Path:
    p = path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    forecast.setdefault("written_et", now_et().strftime("%Y-%m-%d %H:%M ET"))
    p.write_text(json.dumps(forecast, indent=1) + "\n")
    return p


def load(queue: Path) -> dict | None:
    try:
        return json.loads(path(queue).read_text())
    except (OSError, ValueError):
        return None


def format_comparison(queue: Path, actual: dict | None = None) -> str:
    fc = load(queue)
    if not fc:
        return "Overnight forecast: none written for tonight."
    actual = actual or {}
    lines = ["Overnight forecast vs actual:"]
    for key, label in (
        ("economic_actions", "Economic actions"),
        ("investigations", "Investigations"),
        ("maintenance", "Maintenance"),
    ):
        plan = fc.get(key, {})
        got = actual.get(key, {})
        plan_n = plan.get("count", plan) if isinstance(plan, dict) else plan
        got_n = got.get("count", got) if isinstance(got, dict) else got
        note = plan.get("note", "") if isinstance(plan, dict) else ""
        extra = f"  ({note})" if note else ""
        if got_n in (None, "", {}):
            lines.append(f"  {label}: forecast {plan_n}{extra}")
        else:
            lines.append(f"  {label}: forecast {plan_n}, actual {got_n}{extra}")
    if fc.get("runtimes_note"):
        lines.append("  Runtimes: " + str(fc["runtimes_note"]))
    if fc.get("depends_on_discovery"):
        lines.append("  Production depends on discovery: " + str(fc["depends_on_discovery"]))
    idle = actual.get("idle_explanation") or fc.get("idle_explanation") or ""
    if idle:
        lines.append("  Idle periods: " + idle)
    lines.append("  Recurring mistakes these guards prevent:")
    for item in fc.get("prevented") or PREVENTED:
        lines.append("    - " + item)
    return "\n".join(lines)


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    q = Path(args.queue)
    if args.write:
        print("write a forecast dict from the caller; this module is a library")
    else:
        print(format_comparison(q))
