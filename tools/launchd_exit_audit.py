#!/usr/bin/env python3
"""t1819u (Rodney, Dec 1 2026): local, zero-AI check for agent-queue LaunchAgents whose LAST run exited non-zero.

Gap it closes: heartbeat_check.py only watches the KeepAlive jobs (dispatcher/guardian/watchdog). Calendar and
interval jobs (capabilities-refresh crashed 7 days in a row, Nov 25-Dec 1) failed silently. This reads
`launchctl list` (about 80 ms), classifies each failure, and writes state/launchd-exits.json. Read-only: it never
kickstarts, unloads, or messages anyone. Callers (completeness audit tick, morning brief) decide what to do.

Usage: launchd_exit_audit.py [--queue Q] [--json]
Exit 0 always (it is an observer), unless launchctl itself cannot be read (exit 2).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
PREFIX = "com.exampleowner."
AGENTS_DIR = Path.home() / "Library" / "LaunchAgents"
# Jobs whose non-zero exit is a designed alert signal (stale docs found), not a crash. Still reported, kind=alert_exit.
ALERT_EXIT_JOBS = {"agentqueue.docs-freshness": "exit 1 = stale living docs or Google write backlog found"}


def parse_list(text: str) -> list[dict]:
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split("\t") if "\t" in line else line.split()
        if len(parts) < 3:
            continue
        pid, status, label = parts[0], parts[1], parts[2]
        if not label.startswith(PREFIX):
            continue
        try:
            code = int(status)
        except ValueError:
            continue
        rows.append({"label": label, "pid": None if pid == "-" else pid, "last_exit": code})
    return rows


def _expired_one_shot(plist: dict, now: dt.datetime) -> bool:
    sci = plist.get("StartCalendarInterval")
    items = sci if isinstance(sci, list) else [sci] if isinstance(sci, dict) else []
    if not items or plist.get("StartInterval") or plist.get("KeepAlive"):
        return False
    for it in items:
        if "Month" not in it or "Day" not in it:
            return False
        try:
            when = dt.datetime(now.year, int(it["Month"]), int(it["Day"]), int(it.get("Hour", 0)), int(it.get("Minute", 0)), tzinfo=ET)
        except ValueError:
            return False
        if when > now:
            return False
    return True


def classify(row: dict, plist: dict | None, now: dt.datetime) -> dict:
    short = row["label"][len(PREFIX):]
    out = dict(row, job=short)
    if row["last_exit"] == 0:
        out["kind"] = "ok"
    elif short in ALERT_EXIT_JOBS:
        out["kind"] = "alert_exit"; out["note"] = ALERT_EXIT_JOBS[short]
    elif row["last_exit"] < 0:
        out["kind"] = "signal"; out["note"] = f"killed by signal {-row['last_exit']}"
    elif plist is not None and _expired_one_shot(plist, now):
        out["kind"] = "expired_one_shot_failed"
    else:
        out["kind"] = "failed"
    if plist:
        out["log"] = plist.get("StandardErrorPath") or plist.get("StandardOutPath") or ""
    return out


def audit(queue: Path, list_text: str | None = None, now: dt.datetime | None = None) -> dict:
    now = now or dt.datetime.now(ET)
    if list_text is None:
        p = subprocess.run(["/bin/launchctl", "list"], capture_output=True, text=True, timeout=30)
        if p.returncode != 0:
            raise RuntimeError(p.stderr.strip() or "launchctl list failed")
        list_text = p.stdout
    rows = []
    for r in parse_list(list_text):
        plist = None
        f = AGENTS_DIR / f"{r['label']}.plist"
        try:
            plist = plistlib.loads(f.read_bytes())
        except (OSError, plistlib.InvalidFileException, ValueError):
            pass
        rows.append(classify(r, plist, now))
    bad = [r for r in rows if r["kind"] != "ok"]
    res = {"at": now.isoformat(timespec="seconds"), "loaded": len(rows), "nonzero": len(bad),
           "failed": [r for r in bad if r["kind"] == "failed"],
           "alert_exit": [r for r in bad if r["kind"] == "alert_exit"],
           "expired_one_shot_failed": [r for r in bad if r["kind"] == "expired_one_shot_failed"],
           "signal": [r for r in bad if r["kind"] == "signal"]}
    out = Path(queue) / "state" / "launchd-exits.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(res, indent=1) + "\n")
    tmp.replace(out)
    return res


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=os.environ.get("AGENT_QUEUE", str(Path.home() / "agent-queue")))
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = audit(Path(a.queue))
    except Exception as exc:  # noqa: BLE001
        print(f"launchd_exit_audit: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    if a.json:
        print(json.dumps(res, indent=1))
    else:
        print(f"{res['at']} loaded={res['loaded']} nonzero={res['nonzero']}")
        for k in ("failed", "signal", "alert_exit", "expired_one_shot_failed"):
            for r in res[k]:
                print(f"{k}\t{r['job']}\texit={r['last_exit']}\t{r.get('note', '')}\t{r.get('log', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
