#!/usr/bin/env python3
"""Zero-AI Mini monitor (replaces the paused Grok routine agent-task-monitor: 1 AM, 5 AM, 11:30 AM, 8:30 PM ET).

What the routine did: read the deterministic one-page brief from build_monitor_brief.py, judge it, and report.
This script keeps the deterministic half and drops the narration:
  1. runs build_monitor_brief.py (zero AI, niced) and saves it to reports/monitor-brief-YYYY-MM-DD-HHMM.txt
  2. records one summary line in events.log: load, free disk, minutes since the last dispatch-launched line,
     open ALERT-*.flag names, brief size
  3. if the queue is not paused and nothing has dispatch-launched for DISPATCH_STALE_MIN minutes, raises
     ALERT-MONITOR-NO-DISPATCH through raise_alert.py with --no-imsg (flag + alerts.log + ESCALATIONS.md;
     Mission Control shows ALERT flags). It clears that flag on the next healthy run.
Nothing is sent to anyone. The 5 AM slot is already covered by com.exampleowner.agentqueue.morning-brief
(write_morning_brief.py, same brief), so this job is scheduled at 1:00, 11:30 and 20:30 only.

  agent_task_monitor.py [--dry-run] [--queue Q]
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mini_watch_common import ET, log_event, now_et, queue_root  # noqa: E402

DISPATCH_STALE_MIN = 45
ACTOR = "agent-task-monitor"


def last_dispatch_age_min(queue: Path, now: dt.datetime):
    path = queue / "events.log"
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - 3_000_000))
            data = fh.read().decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in reversed(data.splitlines()):
        if "\tdispatch-launched\t" in line:
            try:
                ts = dt.datetime.strptime(line[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET)
            except ValueError:
                return None
            return max(0.0, (now - ts).total_seconds() / 60.0)
    return None


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(queue_root()))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    q = Path(args.queue)
    now = now_et()
    brief_text = ""
    try:
        proc = subprocess.run(
            ["/usr/bin/python3", str(q / "tools" / "build_monitor_brief.py")],
            capture_output=True, text=True, timeout=600, cwd=str(q), env={**os.environ, "AGENT_QUEUE": str(q)},
        )
        brief_text = proc.stdout
        brief_err = "" if proc.returncode == 0 else f"brief_rc={proc.returncode}"
    except subprocess.TimeoutExpired:
        brief_err = "brief_timeout"
    saved = ""
    if brief_text and not args.dry_run:
        reports = q / "reports"
        reports.mkdir(parents=True, exist_ok=True)
        p = reports / f"monitor-brief-{now.strftime('%Y-%m-%d-%H%M')}.txt"
        p.write_text(brief_text, encoding="utf-8")
        saved = p.name
    load1, load5, _ = os.getloadavg()
    free_gb = shutil.disk_usage(str(q)).free / 1e9
    age = last_dispatch_age_min(q, now_et())
    flags = sorted(f.name[len("ALERT-"):-len(".flag")] for f in q.glob("ALERT-*.flag"))
    paused = (q / "PAUSED").exists() or (q / "MEETING_PAUSE").exists() or not (q / "DISPATCH_ON").exists()
    stalled = (not paused) and (age is None or age > DISPATCH_STALE_MIN)
    raise_py = str(q / "tools" / "raise_alert.py")
    alert = "none"
    if stalled and not args.dry_run:
        subprocess.run(
            ["/usr/bin/python3", raise_py, "--queue", str(q), "--kind", "MONITOR-NO-DISPATCH", "--no-imsg", "--reason",
             f"agent-task-monitor: no dispatch-launched line for {'unknown' if age is None else int(age)} min while the queue is not paused"],
            capture_output=True, text=True, timeout=60,
        )
        alert = "raised"
    elif (not stalled) and (q / "ALERT-MONITOR-NO-DISPATCH.flag").exists() and not args.dry_run:
        subprocess.run(["/usr/bin/python3", raise_py, "--queue", str(q), "--kind", "MONITOR-NO-DISPATCH", "--reason", "recovered", "--clear"],
                       capture_output=True, text=True, timeout=60)
        alert = "cleared"
    elif stalled:
        alert = "would-raise"
    detail = (f"load1={load1:.1f} load5={load5:.1f} disk_free_gb={free_gb:.1f} "
              f"last_dispatch_min={'na' if age is None else int(age)} paused={int(paused)} alerts={','.join(flags) or 'none'} "
              f"brief_chars={len(brief_text)} {brief_err} saved={saved or 'no'} alert={alert}")
    print(detail)
    log_event(q, ACTOR, "check", detail, args.dry_run)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
