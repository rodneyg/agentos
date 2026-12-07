#!/usr/bin/env python3
"""Audit learning-loop upkeep, generated agent-file sync, and unaddressed recent failures."""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
SKIP_INFO_ALERTS = {"GEMINI-QUOTA", "TIKTOK-LOGIN", "ACTIVE-OPPORTUNITY", "AGENT-QUESTION", "MORNING-PROOF", "CAPACITY", "OVERNIGHT"}


def check_generated_agent_files(queue: Path, home: Path | None = None) -> list[str]:
    """Return list of out-of-date generated agent markdown files relative to TASK_RULES.md."""
    import gen_agents_md
    home = home or Path.home()
    rules = queue / "TASK_RULES.md"
    if not rules.is_file():
        return ["TASK_RULES.md missing"]
    expected = gen_agents_md.build(rules.read_text(encoding="utf-8"))
    targets = [
        home / ".codex" / "AGENTS.md",
        queue / "AGENTS.md",
        queue / "CLAUDE.md",
        queue / "GEMINI.md",
        home / ".claude" / "CLAUDE.md",
    ]
    drifted = []
    for p in targets:
        cur = p.read_text(encoding="utf-8", errors="replace") if p.is_file() else ""
        if cur != expected:
            drifted.append(str(p))
    return drifted


def find_unaddressed_failures(queue: Path, now: dt.datetime | None = None, hours: int = 48) -> dict:
    """Flag recent failure classes, active system-failure flags, NO_CHANGE/REPEAT lessons."""
    now = now or dt.datetime.now(ET)
    if now.tzinfo is None:
        now = now.replace(tzinfo=ET)
    cutoff_str = (now - dt.timedelta(hours=hours)).strftime("%Y-%m-%d %H:%M")

    lessons_text = (queue / "LESSONS.md").read_text(encoding="utf-8", errors="replace") if (queue / "LESSONS.md").is_file() else ""
    changes_text = (queue / "known-good" / "CHANGES.tsv").read_text(encoding="utf-8", errors="replace") if (queue / "known-good" / "CHANGES.tsv").is_file() else ""
    recent_changes = [
        line for line in changes_text.splitlines()
        if line[:16] >= cutoff_str and "\tpass\t" in line
    ]

    unaddressed_tasks = []
    attempts_path = queue / "dispatch" / "attempts.tsv"
    if attempts_path.is_file():
        with attempts_path.open(encoding="utf-8", errors="replace", newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                st = (r.get("started") or "").strip()
                if st < cutoff_str:
                    continue
                stage = (r.get("stage") or "").strip()
                if stage not in ("RUN_FAILED", "VERIFY_FAILED"):
                    continue
                tid = (r.get("task_id") or "").strip()
                lane = (r.get("lane") or "").strip()
                cause = (r.get("cause") or "").strip()
                covered = bool(tid and (tid in lessons_text or any(tid in c for c in recent_changes)))
                if not covered:
                    unaddressed_tasks.append({"task_id": tid, "lane": lane, "stage": stage, "cause": cause[:100]})

    repeats = []
    recent_no_change = []
    status_path = queue / "docs" / "LESSONS_STATUS.tsv"
    if status_path.is_file():
        with status_path.open(encoding="utf-8", errors="replace", newline="") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                flags = (r.get("flags") or "").split()
                if "REPEAT" in flags:
                    repeats.append(r.get("id", ""))
                if "NO_CHANGE" in flags and (r.get("date") or "") >= cutoff_str[:10]:
                    recent_no_change.append(r.get("id", ""))

    active_sys_alerts = []
    for flag in sorted(queue.glob("ALERT-*.flag")):
        kind = flag.stem.replace("ALERT-", "")
        if kind not in SKIP_INFO_ALERTS:
            active_sys_alerts.append(kind)

    return {
        "unaddressed_failures": unaddressed_tasks,
        "repeat_lessons": repeats,
        "recent_no_change_lessons": recent_no_change,
        "active_system_alerts": active_sys_alerts,
    }


def check_all(queue: Path, home: Path | None = None, now: dt.datetime | None = None) -> dict:
    home = home or Path.home()
    drifted = check_generated_agent_files(queue, home=home)
    failures = find_unaddressed_failures(queue, now=now)
    issues = []
    if drifted:
        issues.append(f"drifted_agent_files={len(drifted)}")
    if failures["unaddressed_failures"]:
        issues.append(f"unaddressed_failures={len(failures['unaddressed_failures'])}")
    if failures["repeat_lessons"]:
        issues.append(f"repeat_lessons={len(failures['repeat_lessons'])}")
    if failures["recent_no_change_lessons"]:
        issues.append(f"recent_no_change={len(failures['recent_no_change_lessons'])}")
    if failures["active_system_alerts"]:
        issues.append(f"active_system_alerts={','.join(failures['active_system_alerts'])}")
    return {
        "ok": not issues,
        "issues": issues,
        "drifted_agent_files": drifted,
        **failures,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    res = check_all(Path(args.queue))
    if args.json:
        print(json.dumps(res, indent=2))
    else:
        print("learning_upkeep: " + ("PASS" if res["ok"] else "FAIL (" + "; ".join(res["issues"]) + ")"))
        if res["drifted_agent_files"]:
            print("  drifted:", ", ".join(res["drifted_agent_files"]))
        if res["active_system_alerts"]:
            print("  system_alerts:", ", ".join(res["active_system_alerts"]))
        if res["repeat_lessons"]:
            print("  repeats:", ", ".join(res["repeat_lessons"][:10]))
        if res["recent_no_change_lessons"]:
            print("  recent_no_change:", ", ".join(res["recent_no_change_lessons"][:10]))
        if res["unaddressed_failures"]:
            print(f"  unaddressed_failures ({len(res['unaddressed_failures'])}):",
                  ", ".join(f"{x['task_id']}({x['lane']}:{x['stage']})" for x in res["unaddressed_failures"][:10]))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
