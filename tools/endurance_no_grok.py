#!/usr/bin/env python3
"""One-shot endurance window: block Grok orchestration calls on the Mini.

Creates state/ENDURANCE_NO_GROK at the window start (default 10:30 PM ET) and
removes it at the window end (default 5:00 AM ET the next morning). launchd
calls `tick` at those two clock times. The 10 PM nightly batch runs at 10:00 PM,
before this window.

  python3 tools/endurance_no_grok.py tick
  python3 tools/endurance_no_grok.py start
  python3 tools/endurance_no_grok.py stop
  python3 tools/endurance_no_grok.py status
  python3 tools/endurance_no_grok.py schedule --start "2026-11-21 22:30" --end "2026-11-22 05:00"

Easy to rerun: `schedule` writes state/endurance_window.json and `tick` honors it.
Does not pause the Mini, send, or call Grok. Agent auto-answer stays on via watchdog/guardian so standing-rule Instinct questions are replied to within minutes during the window.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path

ET = dt.timezone(dt.timedelta(hours=-5))
QUEUE_DEFAULT = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
MARKER_REL = "state/ENDURANCE_NO_GROK"
WINDOW_REL = "state/endurance_window.json"


def now_et(when=None) -> dt.datetime:
    if when is None:
        return dt.datetime.now().astimezone()
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone()


def stamp(when=None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M:%S ET")


def parse_when(value: str) -> dt.datetime:
    raw = value.replace(" ET", "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            when = dt.datetime.strptime(raw[:19] if "T" in raw else raw, fmt)
            return when.replace(tzinfo=ET)
        except ValueError:
            continue
    when = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if when.tzinfo is None:
        when = when.replace(tzinfo=ET)
    return when.astimezone(ET)


def default_window(when=None) -> dict:
    """Tonight 10:30 PM ET to 5:00 AM ET the next morning (America/Detroit)."""
    when = now_et(when)
    local = when.astimezone(ET)
    start_date = local.date()
    if local.time() >= dt.time(5, 0) and local.time() < dt.time(22, 30):
        # Daytime: the upcoming night.
        start = dt.datetime.combine(start_date, dt.time(22, 30), tzinfo=ET)
        end = dt.datetime.combine(start_date + dt.timedelta(days=1), dt.time(5, 0), tzinfo=ET)
    elif local.time() >= dt.time(22, 30):
        start = dt.datetime.combine(start_date, dt.time(22, 30), tzinfo=ET)
        end = dt.datetime.combine(start_date + dt.timedelta(days=1), dt.time(5, 0), tzinfo=ET)
    else:
        # After midnight, still in last night's window.
        start = dt.datetime.combine(start_date - dt.timedelta(days=1), dt.time(22, 30), tzinfo=ET)
        end = dt.datetime.combine(start_date, dt.time(5, 0), tzinfo=ET)
    return {
        "start": start.isoformat(),
        "end": end.isoformat(),
        "start_stamp": start.strftime("%Y-%m-%d %H:%M ET"),
        "end_stamp": end.strftime("%Y-%m-%d %H:%M ET"),
    }


def window_path(queue: Path) -> Path:
    return Path(queue) / WINDOW_REL


def marker_path(queue: Path) -> Path:
    return Path(queue) / MARKER_REL


def load_window(queue: Path, when=None) -> dict:
    path = window_path(queue)
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if data.get("start") and data.get("end"):
                return data
        except (OSError, json.JSONDecodeError):
            pass
    return default_window(when)


def save_window(queue: Path, data: dict) -> None:
    path = window_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def in_window(queue: Path, when=None) -> tuple[bool, dict]:
    win = load_window(queue, when)
    when = now_et(when)
    start = parse_when(win["start"]) if "T" in str(win["start"]) or "-" in str(win["start"]) else parse_when(win["start_stamp"])
    end = parse_when(win["end"]) if "T" in str(win["end"]) or "-" in str(win["end"]) else parse_when(win["end_stamp"])
    try:
        start = parse_when(win["start"])
        end = parse_when(win["end"])
    except Exception:
        start = parse_when(win.get("start_stamp") or "")
        end = parse_when(win.get("end_stamp") or "")
    return start <= when < end, {**win, "_start": start, "_end": end}


def start_marker(queue: Path, when=None, reason: str = "endurance window") -> dict:
    path = marker_path(queue)
    path.parent.mkdir(parents=True, exist_ok=True)
    body = (
        f"created={stamp(when)}\n"
        f"reason={reason}\n"
        "Grok orchestration calls must stay at zero until this file is removed.\n"
        "launchd discovery, dispatch, VERIFY, Google sync, and LinkedIn/Instinct reply staging keep running.\n"
    )
    path.write_text(body, encoding="utf-8")
    return {"action": "start", "marker": str(path), "created": stamp(when)}


def stop_marker(queue: Path, when=None) -> dict:
    path = marker_path(queue)
    existed = path.is_file()
    if existed:
        path.unlink()
    return {"action": "stop", "removed": existed, "at": stamp(when)}


def tick(queue: Path, when=None) -> dict:
    inside, win = in_window(queue, when)
    path = marker_path(queue)
    if inside and not path.is_file():
        out = start_marker(queue, when, reason=f"endurance {win.get('start_stamp')} to {win.get('end_stamp')}")
        out["in_window"] = True
        return out
    if not inside and path.is_file():
        out = stop_marker(queue, when)
        out["in_window"] = False
        return out
    return {
        "action": "hold",
        "in_window": inside,
        "marker_present": path.is_file(),
        "window": {k: win[k] for k in win if not str(k).startswith("_")},
        "now": stamp(when),
    }


def status(queue: Path, when=None) -> dict:
    inside, win = in_window(queue, when)
    return {
        "in_window": inside,
        "marker_present": marker_path(queue).is_file(),
        "window_start": win.get("start_stamp") or win.get("start"),
        "window_end": win.get("end_stamp") or win.get("end"),
        "now": stamp(when),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cmd", choices=["tick", "start", "stop", "status", "schedule"])
    parser.add_argument("--queue", default=str(QUEUE_DEFAULT))
    parser.add_argument("--start", help="window start, e.g. 2026-11-21 22:30")
    parser.add_argument("--end", help="window end, e.g. 2026-11-22 05:00")
    args = parser.parse_args(argv)
    queue = Path(args.queue)
    if args.cmd == "schedule":
        if args.start and args.end:
            start = parse_when(args.start)
            end = parse_when(args.end)
            data = {
                "start": start.isoformat(),
                "end": end.isoformat(),
                "start_stamp": start.strftime("%Y-%m-%d %H:%M ET"),
                "end_stamp": end.strftime("%Y-%m-%d %H:%M ET"),
            }
        else:
            data = default_window()
        save_window(queue, data)
        print(json.dumps({"action": "schedule", **data}, indent=2))
        return 0
    if args.cmd == "start":
        print(json.dumps(start_marker(queue), indent=2))
        return 0
    if args.cmd == "stop":
        print(json.dumps(stop_marker(queue), indent=2))
        return 0
    if args.cmd == "status":
        print(json.dumps(status(queue), indent=2))
        return 0
    print(json.dumps(tick(queue), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
