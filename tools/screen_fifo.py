#!/usr/bin/env python3
"""Skip a screen FIFO head that is alive but not holding screen.lock.

TASK_RULES (Nov 20 2026 12:51 PM ET) already required this; screen.sh only
reaped dead ticket PIDs, so a live head sitting outside the acquire loop
blocked every waiter (T-1330 held up T-1333 for about 2.5 hours).

After SCREEN_HEAD_GRACE_SEC (default 60) of "head pid != lock pid", the head
ticket is moved to tickets-skipped/ so the next ticket can become head.
The skipped process, if still in its wait loop, re-files a new ticket at the
end (handled in screen.sh). Never rename a ticket in place.
"""
from __future__ import annotations

import argparse
import os
import time
from pathlib import Path


def ticket_names(tickets: Path) -> list[str]:
    if not tickets.is_dir():
        return []
    return sorted(
        p.name for p in tickets.iterdir()
        if p.is_file() and not p.name.startswith(".")
    )


def ticket_pid(name: str) -> str:
    return name.rsplit("-", 1)[-1]


def pid_alive(pid: str) -> bool:
    if not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def lock_pid(queue: Path) -> str:
    path = Path(queue) / "screen.lock" / "pid"
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def head_needs_skip(queue: Path, grace_sec: int = 60, now: float | None = None) -> tuple[str, bool, str]:
    """Return (head_name, should_skip, reason)."""
    tickets = Path(queue) / "tickets"
    names = ticket_names(tickets)
    if not names:
        return "", False, "empty"
    head = names[0]
    hpid = ticket_pid(head)
    lpid = lock_pid(queue)
    if lpid and lpid == hpid:
        return head, False, "head holds lock"
    if not pid_alive(hpid):
        return head, True, "head pid is dead"
    if lpid and lpid != hpid and pid_alive(lpid):
        # COS audit Nov 20 2026: a live head waiting behind a RUNNING lock holder is the
        # normal FIFO state. Skipping it re-filed the ticket at the end without its value
        # prefix, so A-tier work lost its place every 60 s while a long job ran.
        try:
            (Path(queue) / "tickets" / f".skip-head-{head}").unlink()
        except OSError:
            pass
        return head, False, "lock held by a running job"
    # Live head, not the lock holder (lock free or held by someone else).
    mark = Path(queue) / "tickets" / f".skip-head-{head}"
    now_ts = time.time() if now is None else now
    if not mark.exists():
        try:
            mark.write_text(f"{now_ts:.0f}\n", encoding="utf-8")
        except OSError as error:
            return head, False, f"mark-failed {error}"
        return head, False, "grace started"
    try:
        first = float(mark.read_text(encoding="utf-8").splitlines()[0].strip())
    except (OSError, ValueError):
        first = now_ts
    if now_ts - first >= grace_sec:
        return head, True, f"head alive but not holding lock for {int(now_ts - first)}s"
    return head, False, "in grace"


def skip_head(queue: Path, head: str, reason: str) -> Path | None:
    src = Path(queue) / "tickets" / head
    dest_dir = Path(queue) / "tickets-skipped"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / head
    if not src.exists():
        return None
    src.replace(dest)
    mark = Path(queue) / "tickets" / f".skip-head-{head}"
    if mark.exists():
        mark.unlink()
    log = Path(queue) / "screen.log"
    try:
        line = time.strftime("%a %b %d %H:%M:%S %Z %Y", time.localtime())
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"{line} fifo skip-head {head} ({reason})\n")
    except OSError:
        pass
    return dest


def maybe_skip_head(queue: Path, grace_sec: int = 60, now: float | None = None) -> str:
    head, should, reason = head_needs_skip(queue, grace_sec=grace_sec, now=now)
    if should and head:
        skip_head(queue, head, reason)
        return f"SKIPPED {head} {reason}"
    return f"OK {head} {reason}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", required=True)
    ap.add_argument("--grace", type=int, default=60)
    args = ap.parse_args(argv)
    print(maybe_skip_head(Path(args.queue), grace_sec=args.grace))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
