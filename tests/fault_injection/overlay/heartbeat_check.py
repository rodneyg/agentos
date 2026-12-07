#!/usr/bin/env python3
"""Peer heartbeat for the three launchd jobs (fault-injection fix, Nov 20 2026).

Problem (tests/fault_injection launchd): when the dispatcher crashed on every start
(launchd restarted it every 30 s, each run exited 1 before its pass), nothing on the Mini
noticed. Only a person reading events.log would. launchd keeps restarting a crashing job
but cannot tell anyone.

Each healthy launchd job (watchdog full pass and guardian) runs this after its own pass.
It reads the newest events.log lines and checks the other jobs' last "launchd-pass" (or
watchdog "pass") stamp. A job silent for STALE_SEC raises ONE ALERT (<LABEL>-DOWN) per
outage, through raise_alert.py; the alert clears when the job's passes resume.
No model calls, no network, never restarts or edits anything.
"""
from __future__ import annotations

import argparse
import os
import datetime as dt
import fcntl
import sys
import time
from pathlib import Path

STALE_SEC = int(os.environ.get("AQ_HEARTBEAT_STALE_SEC", str(5 * 60)))  # all three run every 60 s
TAIL_BYTES = 2_000_000
JOBS = {"dispatcher": "launchd-pass", "guardian": "launchd-pass", "watchdog": "pass"}


def last_pass(queue: Path) -> dict:
    out = {}
    p = Path(queue) / "events.log"
    try:
        with p.open("rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - TAIL_BYTES))
            lines = fh.read().decode(errors="replace").splitlines()
    except OSError:
        return out
    for line in reversed(lines):
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        label, event = parts[1], parts[2]
        if label in JOBS and label not in out and event == JOBS[label]:
            try:
                out[label] = time.mktime(time.strptime(parts[0].replace(" ET", ""), "%Y-%m-%d %H:%M:%S"))
            except ValueError:
                continue
        if len(out) == len(JOBS):
            break
    return out


def check(queue: Path, me: str, now: float | None = None, log=print, dry_run: bool = False) -> list[str]:
    queue = Path(queue)
    now = now or time.time()
    if not (queue / "dispatch" / "LAUNCHD_SPLIT").exists():
        return []  # single-chain mode: the watchdog itself runs dispatch and guardian
    seen = last_pass(queue)
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import raise_alert
    actions = []
    lock = (queue / "dispatch" / ".heartbeat.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        for label in JOBS:
            if label == me:
                continue
            if label == "dispatcher" and not (queue / "DISPATCH_ON").exists():
                continue
            kind = f"{label.upper()}-DOWN"
            flag = queue / f"ALERT-{kind}.flag"
            last = seen.get(label)
            stale = last is None or now - last > STALE_SEC
            if last is None and not flag.exists():
                # never seen in the tail (fresh install): only alert once the checker itself has history
                if not seen.get(me):
                    continue
            if stale and not flag.exists():
                age = "never" if last is None else f"{int((now - last) // 60)} min ago"
                reason = (f"launchd job {label} is not completing passes (last pass: {age}; expected every 60 s). "
                          f"launchd may be restart-looping it. Check {label}.stderr.log and "
                          f"`launchctl print gui/$(id -u)/com.exampleowner.agentqueue.{label}`.")
                actions.append(f"{label}\theartbeat-alert\t{reason}")
                if not dry_run:
                    raise_alert.raise_alert(queue, kind, reason, send_imsg=True)
            elif not stale and flag.exists():
                actions.append(f"{label}\theartbeat-clear\tpasses resumed")
                if not dry_run:
                    raise_alert.clear_alert(queue, kind)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()
    for a in actions:
        log(a)
    return actions


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--self", dest="me", required=True, choices=sorted(JOBS))
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args(argv)
    check(Path(a.queue), a.me, dry_run=a.dry_run, log=lambda s: print(s, flush=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
