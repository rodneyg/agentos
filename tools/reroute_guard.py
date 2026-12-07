#!/usr/bin/env python3
"""Flag stalled screen or browser tickets so they reroute (rules/STALLED_ROUTE_REROUTE_RULE.md).

A ticket is stalled if it yields twice, hits one host-unavailable or browser
error, or waits more than 30 minutes for idle. The guard writes REROUTE.md in
the ticket dir and appends one row to state/reroute_queue.tsv. Idempotent.
Web-only work suggests the box browser via Chief of Staff. One-time codes are
never a blocker (read them from Messages or Gmail).

Usage:
  reroute_guard.py [--queue DIR] [--dir TICKET] [--dry-run] [--json]
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
YIELD_THRESHOLD = 2
IDLE_WAIT_SEC = 30 * 60
QUEUE_COLUMNS = ("ticket", "reason", "first_seen", "suggested_route", "status")
SUGGESTED_ROUTE = "box_browser"
HOST_RE = re.compile(
    r"host unavailable|browser host|no browsers listed|browser access host",
    re.I,
)
YIELD_AT_RE = re.compile(r"yielded at (\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
SUCCESS_RE = re.compile(r"^(?:STATUS:\s*)?SUCCESS\b", re.I | re.M)
SCAN_NAMES = (
    "CHECKPOINT.md",
    "ATTEMPTS.md",
    "HANDOFF.md",
    "YIELD.md",
)


def queue_path(arg=None) -> Path:
    if arg:
        return Path(arg).expanduser().resolve()
    env = os.environ.get("AQ_QUEUE") or os.environ.get("AGENT_QUEUE")
    if env:
        return Path(env).expanduser().resolve()
    return Path(__file__).resolve().parents[1]


def now_et(now=None) -> datetime:
    if now is None:
        return datetime.now(ET)
    if now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def fmt_ts(dt: datetime) -> str:
    return now_et(dt).strftime("%Y-%m-%d %H:%M:%S")


def read_text(path: Path, limit=200_000) -> str:
    try:
        data = path.read_bytes()[:limit]
        return data.decode("utf-8", errors="replace")
    except OSError:
        return ""


def result_succeeded(directory: Path) -> bool:
    path = directory / "RESULT.md"
    if not path.is_file():
        return False
    return bool(SUCCESS_RE.search(read_text(path, limit=4000)))


def yield_count(directory: Path) -> int:
    n = 0
    path = directory / "YIELD_COUNT"
    if path.is_file():
        try:
            n = int(read_text(path).strip().split()[0])
        except (ValueError, IndexError):
            n = 0
    prev = list(directory.glob("YIELD.prev.md*"))
    has_current = 1 if (directory / "YIELD.md").is_file() else 0
    return max(n, len(prev) + has_current)


def parse_yield_times(directory: Path) -> list[datetime]:
    times: list[datetime] = []
    names = ["YIELD.md"] + [p.name for p in sorted(directory.glob("YIELD.prev.md*"))]
    for name in names:
        path = directory / name
        if not path.is_file():
            continue
        text = read_text(path, limit=4000)
        for m in YIELD_AT_RE.finditer(text):
            try:
                times.append(datetime.strptime(m.group(1), "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET))
            except ValueError:
                continue
        if "resume=next_idle_window" in text or "do_not_fail=1" in text:
            try:
                times.append(datetime.fromtimestamp(path.stat().st_mtime, tz=ET))
            except OSError:
                pass
    return times


def idle_wait_start(directory: Path) -> datetime | None:
    times = parse_yield_times(directory)
    stamp = directory / ".idle_wait_since"
    if stamp.is_file():
        raw = read_text(stamp).strip().split()[0] if read_text(stamp).strip() else ""
        if raw.isdigit():
            try:
                times.append(datetime.fromtimestamp(int(raw), tz=ET))
            except (ValueError, OSError, OverflowError):
                pass
        else:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
                try:
                    times.append(datetime.strptime(raw, fmt).replace(tzinfo=ET))
                    break
                except ValueError:
                    continue
    return min(times) if times else None


def waiting_for_idle(directory: Path) -> bool:
    ypath = directory / "YIELD.md"
    if ypath.is_file():
        text = read_text(ypath, limit=4000)
        if "resume=next_idle_window" in text or "do_not_fail=1" in text:
            return True
    if yield_count(directory) >= 1 and not (directory / "RESULT.md").is_file():
        return True
    if (directory / ".idle_wait_since").is_file() and not (directory / "RESULT.md").is_file():
        return True
    return False


def host_or_browser_error(directory: Path) -> bool:
    for name in SCAN_NAMES:
        path = directory / name
        if path.is_file() and HOST_RE.search(read_text(path)):
            return True
    try:
        for path in directory.glob("RESULT*.md"):
            if path.name == "RESULT.md" and result_succeeded(directory):
                continue
            if HOST_RE.search(read_text(path)):
                return True
    except OSError:
        pass
    return False


def stall_reasons(directory: Path, now=None) -> list[str]:
    if not directory.is_dir() or result_succeeded(directory):
        return []
    reasons: list[str] = []
    if yield_count(directory) >= YIELD_THRESHOLD:
        reasons.append("yields")
    if host_or_browser_error(directory):
        reasons.append("host_unavailable")
    if waiting_for_idle(directory):
        start = idle_wait_start(directory)
        current = now_et(now)
        if start is not None and (current - start).total_seconds() >= IDLE_WAIT_SEC:
            reasons.append("idle_wait")
    return reasons


def first_seen_ts(directory: Path, now=None) -> str:
    start = idle_wait_start(directory)
    if start is not None:
        return fmt_ts(start)
    return fmt_ts(now_et(now))


def queue_file(queue: Path) -> Path:
    return queue / "state" / "reroute_queue.tsv"


def existing_row(queue: Path, ticket: str) -> dict | None:
    path = queue_file(queue)
    if not path.is_file():
        return None
    for line in read_text(path).splitlines():
        if not line.strip() or line.startswith("ticket\t"):
            continue
        parts = line.split("\t")
        if len(parts) >= 5 and parts[0] == ticket:
            return {
                "ticket": parts[0],
                "reason": parts[1],
                "first_seen": parts[2],
                "suggested_route": parts[3],
                "status": parts[4],
            }
    return None


def write_reroute_md(directory: Path, rec: dict) -> None:
    body = (
        "ticket=%(ticket)s\n"
        "reason=%(reason)s\n"
        "first_seen=%(first_seen)s\n"
        "suggested_route=%(suggested_route)s\n"
        "status=%(status)s\n"
        "rule=rules/STALLED_ROUTE_REROUTE_RULE.md\n"
        "otp_note=read one-time codes from Messages or Gmail; they are never a blocker\n"
    ) % rec
    path = directory / "REROUTE.md"
    tmp = path.with_name("REROUTE.md.tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)


def append_queue_row(queue: Path, rec: dict) -> None:
    path = queue_file(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    lock = lock_path.open("a+")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not path.is_file() or path.stat().st_size == 0:
            path.write_text("\t".join(QUEUE_COLUMNS) + "\n", encoding="utf-8")
        # Re-check under the lock so two callers cannot double-append.
        if existing_row(queue, rec["ticket"]):
            return
        with path.open("a", encoding="utf-8") as fh:
            fh.write(
                "%(ticket)s\t%(reason)s\t%(first_seen)s\t%(suggested_route)s\t%(status)s\n" % rec
            )
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def consider_ticket(directory, queue=None, now=None, dry_run=False) -> dict | None:
    directory = Path(directory).expanduser().resolve()
    queue = queue_path(queue)
    reasons = stall_reasons(directory, now=now)
    if not reasons:
        return None
    ticket = str(directory)
    prior = existing_row(queue, ticket)
    rec = {
        "ticket": ticket,
        "reason": ",".join(reasons),
        "first_seen": prior["first_seen"] if prior else first_seen_ts(directory, now=now),
        "suggested_route": SUGGESTED_ROUTE,
        "status": prior["status"] if prior else "pending",
    }
    if dry_run:
        return rec
    marker = directory / "REROUTE.md"
    if not marker.is_file() or not prior:
        write_reroute_md(directory, rec)
    if not prior:
        append_queue_row(queue, rec)
    elif not marker.is_file():
        write_reroute_md(directory, rec)
    return rec


def iter_active_tickets(queue: Path) -> list[Path]:
    seen: set[Path] = set()
    out: list[Path] = []

    def add(raw):
        try:
            path = Path(raw).expanduser().resolve()
        except OSError:
            return
        if path.is_dir() and path not in seen:
            seen.add(path)
            out.append(path)

    ready = queue / "ready"
    if ready.is_dir():
        try:
            for child in ready.iterdir():
                if child.is_dir() and not child.name.startswith("."):
                    add(child)
        except OSError:
            pass
    watched = queue / "state" / "self_recovery" / "watched.json"
    if watched.is_file():
        try:
            data = json.loads(read_text(watched, limit=200_000))
            if isinstance(data, list):
                for row in data:
                    if isinstance(row, dict) and row.get("dir"):
                        add(row["dir"])
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    # Live queue only: also scan ~/COS-* so external watched jobs are included.
    # Tests use a throwaway --queue and must not touch real home tickets.
    live_queue = queue.resolve() == (Path.home() / "agent-queue").resolve()
    if live_queue:
        try:
            for child in Path.home().iterdir():
                if child.is_dir() and child.name.startswith("COS-"):
                    add(child)
        except OSError:
            pass
    return out


def scan(queue=None, now=None, dry_run=False, only=None) -> list[dict]:
    queue = queue_path(queue)
    dirs = [Path(only).expanduser().resolve()] if only else iter_active_tickets(queue)
    flagged: list[dict] = []
    for directory in dirs:
        rec = consider_ticket(directory, queue=queue, now=now, dry_run=dry_run)
        if rec:
            flagged.append(rec)
    return flagged


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default="")
    ap.add_argument("--dir", default="")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args(argv)
    if args.queue:
        os.environ["AQ_QUEUE"] = args.queue
        os.environ["AGENT_QUEUE"] = args.queue
    flagged = scan(queue=args.queue or None, dry_run=args.dry_run, only=args.dir or None)
    if args.json:
        print(json.dumps(flagged, indent=2))
    else:
        print("reroute_guard flagged=%d" % len(flagged))
        for rec in flagged:
            print("%s\t%s\t%s\t%s" % (rec["ticket"], rec["reason"], rec["first_seen"], rec["suggested_route"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
