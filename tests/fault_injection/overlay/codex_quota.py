#!/usr/bin/env python3
"""Codex usage-limit circuit breaker (COS audit, Nov 20 2026).

Incident (LESSONS Nov 20 1:09-1:25 PM ET): at 1:16 PM every `codex exec` job exited in about
4 s with "You've hit your usage limit ... try again at Nov 25th, 2026 12:37 PM". Nothing
stopped dispatch, so the screen FIFO burned 5 approved jobs and the attempt lifecycle requeued
the failures into the same wall. Gemini had a quota flag (GEMINI_QUOTA.txt); Codex, the main
worker, had none.

This module mirrors gemini_quota.py:
  record_from_dir(queue, task_dir)  scan a finished job's codex logs; on a real usage-limit
                                    error write CODEX_QUOTA.txt with RESET_ET.
  is_blocked(queue)                 (blocked, reset_at, reason) while RESET_ET is in the future.
CLI:
  codex_quota.py --queue Q --check-dir DIR   exit 3 if DIR's logs show the limit (records the
                                             flag), else 0. headless.sh uses it to skip the
                                             continuation pass instead of burning a second run.
  codex_quota.py --queue Q --status          print the flag state.
Only a real error line counts: a narrative mention (a lesson quoted in a log) does not.
"""
import argparse
import datetime as dt
import os
import re
import sys
from pathlib import Path

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/Detroit")
except Exception:  # pragma: no cover
    ET = None

FLAG = "CODEX_QUOTA.txt"
# Real Codex CLI error shape: the message starts the line (optionally after "ERROR:" or a
# bracketed timestamp). A quote of the message inside prose does not start a line.
USAGE_RE = re.compile(
    r"(?im)^\s*(?:\[[^\]\n]{0,40}\]\s*|\d{4}-\d{2}-\d{2}[T ][0-9:.]+Z?\s+)?(?:ERROR:?\s*|error:\s*)?"
    r"You(?:'|\u2019)ve hit your usage limit"
)
TRY_AGAIN_RE = re.compile(
    r"try again at\s+([A-Z][a-z]{2,8})\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(\d{4})\s+(\d{1,2}):(\d{2})\s*([AP]M)",
    re.I,
)
RESET_RE = re.compile(r"^RESET_ET=(.+)$", re.M)
LOGS = ("codex.log", "codex-continue.log", "screen-run.log", "RESULT.md")


def now_et(now=None):
    if now is None:
        return dt.datetime.now(tz=ET) if ET else dt.datetime.now()
    if ET and now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now


def hits_limit(text):
    return bool(text and USAGE_RE.search(text))


def parse_reset(text, now=None):
    m = TRY_AGAIN_RE.search(text or "")
    if not m:
        return None
    mon, day, year, hh, mm, ampm = m.groups()
    try:
        month = dt.datetime.strptime(mon[:3].title(), "%b").month
        hour = int(hh) % 12 + (12 if ampm.upper() == "PM" else 0)
        when = dt.datetime(int(year), month, int(day), hour, int(mm))
    except ValueError:
        return None
    return now_et(when)


def flag_path(queue):
    return Path(queue) / FLAG


def write_flag(queue, reset_at, reason, source="", now=None):
    reset_at = now_et(reset_at)
    body = (f"RESET_ET={reset_at.strftime('%Y-%m-%d %H:%M:%S')}\n"
            f"REASON={reason}\nSOURCE={source}\nWRITTEN_ET={now_et(now).strftime('%Y-%m-%d %H:%M:%S')}\n")
    path = flag_path(queue)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)
    return path


def read_reset(queue):
    try:
        text = flag_path(queue).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    m = RESET_RE.search(text)
    if not m:
        return None
    try:
        return now_et(dt.datetime.strptime(m.group(1).strip(), "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


def is_blocked(queue, now=None):
    reset_at = read_reset(queue)
    if reset_at is None:
        return False, None, ""
    if now_et(now) >= reset_at:
        return False, reset_at, ""
    return True, reset_at, f"codex usage limit until {reset_at.strftime('%Y-%m-%d %H:%M ET')}"


def _tail(path, limit=20000):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


MAX_LOG_AGE_SEC = 2 * 3600
# Nov 20 2026 13:17 ET: one Codex limit said "try again Nov 25 12:37 PM" yet launches kept working
# afterwards (per model or per account). A breaker that trusted that date would have stopped every
# Codex lane for 5 days. So a hit pauses for at most MAX_PAUSE_MIN; if the limit is real, the next
# run after the pause trips it again (one task per window instead of dozens).
MAX_PAUSE_MIN = int(os.environ.get("CODEX_QUOTA_MAX_PAUSE_MIN", "30"))


def record_from_dir(queue, task_dir, now=None):
    """Return (hit, pause_until). Writes the flag on a fresh, real usage-limit error."""
    task_dir = Path(task_dir)
    now = now_et(now)
    for name in LOGS:
        path = task_dir / name
        try:
            if now.timestamp() - path.stat().st_mtime > MAX_LOG_AGE_SEC:
                continue  # an old log from an earlier attempt or day is not evidence of a live limit
        except OSError:
            continue
        text = _tail(path)
        if hits_limit(text):
            stated = parse_reset(text, now=now)
            pause_until = now + dt.timedelta(minutes=MAX_PAUSE_MIN)
            if stated is not None and stated < pause_until:
                pause_until = stated
            current = read_reset(queue)
            if current is None or current < pause_until:
                reason = "Codex usage limit reached" + (
                    f"; Codex says try again {stated.strftime('%Y-%m-%d %H:%M ET')}" if stated else "")
                write_flag(queue, pause_until, reason, source=str(path), now=now)
                # One system alert per fresh incident (fault tests Nov 20 2026). The 30-minute
                # pause (COS) stays the hold; this only notifies.
                if current is None or current <= now:
                    try:
                        sys.path.insert(0, str(Path(__file__).resolve().parent))
                        import raise_alert
                        raise_alert.raise_alert(Path(queue), "CODEX-DOWN", reason + ". Codex launches are paused briefly and will probe again.", send_imsg=True)
                    except Exception:
                        pass
            return True, pause_until
    return False, None


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--check-dir")
    ap.add_argument("--status", action="store_true")
    args = ap.parse_args(argv)
    if args.check_dir:
        hit, reset_at = record_from_dir(args.queue, args.check_dir)
        if hit:
            print(f"codex usage limit; reset {reset_at}")
            return 3
        return 0
    blocked, reset_at, why = is_blocked(args.queue)
    print(why or f"not blocked (last reset {reset_at})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
