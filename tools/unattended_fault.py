#!/usr/bin/env python3
"""Scheduled fault injection for the unattended no-Grok test (t1140u part 7). Run by launchd, never by Grok.

  python3 tools/unattended_fault.py worker     [--test unattended-test-1122] [--only-date 2026-11-22]
  python3 tools/unattended_fault.py dispatcher [--test unattended-test-1122] [--only-date 2026-11-22]

worker:     SIGKILL one live headless runner (process group) that is not an application, Instinct, outreach,
            reply or send task, so no external submission or message is cut in half.
dispatcher: wait (up to 5 min) for a WatchdogRunner --dispatch-only run, SIGKILL it and its watchdog.sh
            children mid-run, then watch up to 5 min for launchd to start a new one.
Each run appends a row to reports/<test>/faults.tsv and an `unattended-fault` event. It never repairs anything;
recovery is left to the Mini and scored by tools/unattended_test_eval.py.
"""
from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import signal
import subprocess
import time
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
FIELDS = ["at", "kind", "action", "pid", "task", "new_pid", "detail"]
UNSAFE = re.compile(r"apply|application|instinct|linkedin|outreach|send|reply|gmail|email|submit|offer|stripe", re.I)
LAUNCH_RE = re.compile(r"^(\S+ \S+) ET\t(T-\d+)\tdispatch-launched\t(\S+) pid=(\d+)")


def now():
    return dt.datetime.now(ET)


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def cmdline(pid: int) -> str:
    try:
        return subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=10).stdout.strip()
    except Exception:  # noqa: BLE001
        return ""


def record(q: Path, test: str, row: dict) -> None:
    d = q / "reports" / test
    d.mkdir(parents=True, exist_ok=True)
    p = d / "faults.tsv"
    new = not p.exists()
    with open(p, "a", encoding="utf-8") as fh:
        if new:
            fh.write("\t".join(FIELDS) + "\n")
        fh.write("\t".join(str(row.get(k, "")).replace("\t", " ") for k in FIELDS) + "\n")
    with open(q / "events.log", "a", encoding="utf-8") as fh:
        fh.write(f"{now():%Y-%m-%d %H:%M:%S} ET\twatchdog\tunattended-fault\t"
                 + " ".join(f"{k}={row.get(k, '')}" for k in FIELDS[1:]) + "\n")


def live_runners(q: Path, lines=None) -> list[tuple[int, str]]:
    if lines is None:
        try:
            lines = (q / "events.log").read_text(errors="replace").splitlines()[-20000:]
        except OSError:
            lines = []
    seen, out = set(), []
    for line in reversed(lines):
        m = LAUNCH_RE.match(line)
        if not m:
            continue
        pid, name = int(m.group(4)), m.group(3)
        if pid in seen:
            continue
        seen.add(pid)
        if UNSAFE.search(name):
            continue
        if finished_task(q, name):
            continue
        if alive(pid) and "headless.sh" in cmdline(pid) and name in cmdline(pid):
            out.append((pid, name))
    return out


def finished_task(q: Path, name: str, home: Path | None = None) -> bool:
    """Nov 22 11:10 ET: the 10:15 fault killed T-11812 after it had already finished (verdict at 10:14),
    so it proved stale-pid cleanup, not mid-task recovery. Only kill a runner whose task has no RESULT.md
    and no task_states row yet."""
    tid = "-".join(name.split("-")[:2])
    for folder in ((home or Path.home()) / name, q / "running" / name):
        if (folder / "RESULT.md").exists():
            return True
    try:
        for line in (q / "dispatch" / "task_states.tsv").read_text(errors="replace").splitlines():
            if line.split("\t", 2)[1:2] == [tid]:
                return True
    except OSError:
        pass
    return False


def descendants(pid: int, ps_text: str | None = None) -> list[int]:
    """All descendant pids (codex runs in its own session, so killing the runner's process group alone left
    it running: the 11:13 fault on T-11875 killed headless.sh but codex finished the task anyway)."""
    if ps_text is None:
        ps_text = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True).stdout
    kids = {}
    for line in ps_text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            kids.setdefault(int(parts[1]), []).append(int(parts[0]))
    out, stack = [], [pid]
    while stack:
        for c in kids.get(stack.pop(), []):
            out.append(c)
            stack.append(c)
    return out


def kill_tree(pid: int) -> None:
    for d in reversed(descendants(pid)):
        try:
            os.kill(d, signal.SIGKILL)
        except OSError:
            pass
    try:
        if os.getpgid(pid) == pid:
            os.killpg(pid, signal.SIGKILL)
            return
    except OSError:
        pass
    try:
        os.kill(pid, signal.SIGKILL)
    except OSError:
        pass


def fault_worker(q: Path, test: str, wait_s: int = 0) -> dict:
    cands, deadline = live_runners(q), time.time() + wait_s
    while not cands and time.time() < deadline:
        time.sleep(15)
        cands = live_runners(q)
    if not cands:
        return {"at": now().isoformat(timespec="seconds"), "kind": "worker", "action": "skipped", "detail": "no safe live runner"}
    pid, name = cands[0]
    ndesc = len(descendants(pid))
    kill_tree(pid)
    return {"at": now().isoformat(timespec="seconds"), "kind": "worker", "action": "killed", "pid": pid, "task": name,
            "detail": f"SIGKILL pgid {pid} + {ndesc} descendants; {len(cands)} safe candidates"}


def dispatcher_pids() -> list[int]:
    r = subprocess.run(["pgrep", "-f", "WatchdogRunner --dispatch-only"], capture_output=True, text=True)
    return [int(x) for x in r.stdout.split()]


def fault_dispatcher(q: Path, test: str, wait_s: int = 300, watch_s: int = 300) -> dict:
    deadline = time.time() + wait_s
    pids = dispatcher_pids()
    while not pids and time.time() < deadline:
        time.sleep(2)
        pids = dispatcher_pids()
    if not pids:
        return {"at": now().isoformat(timespec="seconds"), "kind": "dispatcher", "action": "skipped", "detail": "no dispatcher run seen in 5 min"}
    pid = pids[0]
    kids = subprocess.run(["pgrep", "-f", "watchdog.sh --dispatch-only"], capture_output=True, text=True).stdout.split()
    at = now().isoformat(timespec="seconds")
    for k in [pid] + [int(x) for x in kids]:
        try:
            os.kill(k, signal.SIGKILL)
        except OSError:
            pass
    new_pid, t_end = "", time.time() + watch_s
    while time.time() < t_end:
        time.sleep(5)
        cur = [p for p in dispatcher_pids() if p != pid]
        if cur:
            new_pid = cur[0]
            break
    return {"at": at, "kind": "dispatcher", "action": "killed", "pid": pid, "new_pid": new_pid,
            "detail": f"SIGKILL runner + {len(kids)} watchdog.sh children; new run {'seen' if new_pid else 'NOT seen'} within {watch_s}s"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=["worker", "dispatcher"])
    ap.add_argument("--test", default="unattended-test-1122")
    ap.add_argument("--only-date", default="")
    ap.add_argument("--wait-s", type=int, default=0, help="worker: wait up to this long for a safe mid-task runner")
    a = ap.parse_args(argv)
    if a.only_date and now().strftime("%Y-%m-%d") != a.only_date:
        return 0
    row = fault_worker(QUEUE, a.test, a.wait_s) if a.kind == "worker" else fault_dispatcher(QUEUE, a.test)
    record(QUEUE, a.test, row)
    print(row)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
