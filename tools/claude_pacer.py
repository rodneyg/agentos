#!/usr/bin/env python3
"""Scheduled Claude pacer (Rodney, 2026-11-24 1:42 PM ET).

Replaces weekly even-pace + 5-hour burst brake with a curve that spreads
Claude work from the current week start (Friday 6:00 AM ET) through Thursday
night, never enabling usage credits, never upgrading the plan.

Target weekly-usage curve (reset Friday 6:00 AM America/Detroit):
  20% by end of Tuesday
  55% by end of Wednesday
  75% Thursday morning (12:00)
  the weekly ceiling by Thursday night (default 90; honors CLAUDE_PACE_CEILING.txt)

Run windows (America/Detroit), aligned to typical 5-hour session slots:
  08:30-11:00, 13:30-16:15, 17:30-20:00
  plus 20:00-06:00 only when behind the curve (was 22:30-01:00 until Nov 24 7:20 PM ET).
Each window stops launching at 90% of the 5-hour session, or when weekly
usage is ahead of the curve (CURVE_SLACK_PCT = 3 points), or at the configured
weekly ceiling. If behind, the pacer keeps the full cap of 3 and may open
the late window or start as soon as a session resets.

launchd label: com.exampleowner.agentqueue.claude-pacer
(StartInterval 900; tick reads /usage at most once per interval).

Headless Claude work does not use the meeting pause. Machine guard stays on.
This week's explicit windows include Tue 13:30-16:15 (batch 1) and
Tue 17:30-20:00 (batch 2). Thanksgiving Thursday is fine for code work;
no person-to-person contact.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import claude_quota as cq

ET = ZoneInfo("America/Detroit")
CURVE_SLACK_PCT = 3.0
SESSION_STOP_PCT = 90.0
WEEK_CEILING_FALLBACK = 90.0
STATE_REL = "state/CLAUDE_PACER.json"
WINDOW_PID_REL = "state/CLAUDE_WINDOW.pid"
WINDOW_META_REL = "state/CLAUDE_WINDOW.json"
USAGE_CACHE_REL = "state/claude-rate-limits.json"

# Checkpoints are calendar weekdays in the same weekly window, not fixed
# offsets from Friday. Anthropic's week may reset on Saturday 6:00 AM ET
# (this week: Sat Nov 28 6:00, from /usage), so "Friday + 4 days" would
# land on the wrong day.
# Tuesday=1, Wednesday=2, Thursday=3. Times are America/Detroit local.
CHECKPOINTS = (
    (1, 23, 59, 20.0, "end of Tuesday"),
    (2, 23, 59, 55.0, "end of Wednesday"),
    (3, 12, 0, 75.0, "Thursday morning"),
    (3, 23, 59, 90.0, "Thursday night"),
)


def _at_weekday(start: dt.datetime, weekday: int, hour: int, minute: int) -> dt.datetime:
    """Next (or same-week) occurrence of weekday at hour:minute, after start."""
    days = (weekday - start.weekday()) % 7
    pt = start.replace(hour=hour, minute=minute, second=0, microsecond=0) + dt.timedelta(days=days)
    if pt <= start:
        pt = pt + dt.timedelta(days=7)
    return pt

# (start_hour, start_min, end_hour, end_min) in America/Detroit local time.
# The afternoon slot ends at 16:15 to match today's batch 1 stop.
DAILY_WINDOWS = (
    (8, 30, 11, 0),
    (13, 30, 16, 15),
    (17, 30, 20, 0),
)
# Nov 24 2026 7:20 PM ET: Claude sat at 6% weekly (90% ceiling, target ~19%) while Codex was throttled and the
# evening window stopped launching at 20:00, leaving 20:00-22:30 and 01:00-08:30 idle. When behind the curve the
# late window now runs 20:00-06:00 (continuous with the evening slot). The curve still closes it as soon as usage
# is on track, so the weekly reserve above the curve and the 90% ceiling are unchanged. Cap 3 and machine guard stay.
LATE_WINDOW = (20, 0, 6, 0)  # behind-curve only; ends 06:00 the next calendar day


def now_et(now=None) -> dt.datetime:
    return cq.now_et(now)


def week_bounds(now=None, reset_at=None) -> tuple[dt.datetime, dt.datetime]:
    """Return [week_start, week_reset) in ET. Reset is Friday 6:00 AM."""
    now = now_et(now)
    if reset_at is not None:
        reset = now_et(reset_at)
        # A stale or missing reset should not invent a 7-day window backwards
        # from a far-future date; require it to be within 8 days of now.
        if reset - now <= dt.timedelta(days=8) and now - reset <= dt.timedelta(days=1):
            start = reset - dt.timedelta(days=7)
            return start, reset
    # Next Friday 6:00 AM (or today if Friday before 6:00).
    # weekday(): Mon=0 ... Fri=4, Sun=6
    days_to_fri = (4 - now.weekday()) % 7
    candidate = (now + dt.timedelta(days=days_to_fri)).replace(
        hour=6, minute=0, second=0, microsecond=0
    )
    if candidate <= now:
        candidate = candidate + dt.timedelta(days=7)
    return candidate - dt.timedelta(days=7), candidate


def week_ceiling(queue=None, ceiling=None) -> float:
    """Persisted weekly ceiling from state/CLAUDE_PACE_CEILING.txt, or 90% fallback.

    Tests that omit queue keep the historical 90% curve so mid-week checkpoints stay
    unchanged. Never treats the ceiling as enabling usage credits.
    """
    if ceiling is not None:
        try:
            return max(0.0, min(100.0, float(ceiling)))
        except (TypeError, ValueError):
            return WEEK_CEILING_FALLBACK
    if queue is not None:
        try:
            return float(cq._pace_ceiling(Path(queue)))
        except Exception:
            return WEEK_CEILING_FALLBACK
    return WEEK_CEILING_FALLBACK


def target_weekly_pct(now=None, reset_at=None, queue=None, ceiling=None) -> tuple[float, str]:
    """Interpolate the weekly usage target at `now`. Returns (pct, label).

    Thursday night and week reset equal the persisted weekly ceiling (default 90).
    Mid-week checkpoints (20/55/75) stay fixed. t1600u: a ceiling of 99 was being
    ignored because these endpoints were hardcoded at 90, so Friday usage at 94%
    was marked ahead of a 90% target and the lane went idle.
    """
    now = now_et(now)
    start, reset = week_bounds(now, reset_at)
    ceil = week_ceiling(queue, ceiling)
    if now <= start:
        return 0.0, "week start"
    if now >= reset:
        return ceil, "week reset"
    points = [(start, 0.0, "week start")]
    for weekday, hour, minute, pct, label in CHECKPOINTS:
        pt = _at_weekday(start, weekday, hour, minute)
        if start < pt < reset:
            if label == "Thursday night":
                pct = ceil
            points.append((pt, pct, label))
    points.append((reset, ceil, "week reset"))
    for i in range(1, len(points)):
        t1, p1, l1 = points[i]
        t0, p0, l0 = points[i - 1]
        if now <= t1:
            span = (t1 - t0).total_seconds() or 1.0
            frac = (now - t0).total_seconds() / span
            frac = max(0.0, min(1.0, frac))
            target = p0 + (p1 - p0) * frac
            return target, f"toward {l1}"
    return ceil, "week reset"


def _window_span(day: dt.datetime, h1, m1, h2, m2) -> tuple[dt.datetime, dt.datetime]:
    start = day.replace(hour=h1, minute=m1, second=0, microsecond=0)
    end = day.replace(hour=h2, minute=m2, second=0, microsecond=0)
    if end <= start:
        end = end + dt.timedelta(days=1)
    return start, end


def planned_windows_on(day: dt.datetime, include_late: bool) -> list[tuple[dt.datetime, dt.datetime, str]]:
    day = now_et(day).replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    for i, (h1, m1, h2, m2) in enumerate(DAILY_WINDOWS):
        start, end = _window_span(day, h1, m1, h2, m2)
        name = {0: "morning", 1: "afternoon", 2: "evening"}[i]
        out.append((start, end, name))
    if include_late:
        start, end = _window_span(day, *LATE_WINDOW)
        out.append((start, end, "late"))
    return out


def curve_position(weekly: float, now=None, reset_at=None, queue=None, ceiling=None) -> tuple[str, float, str]:
    """Return ('ahead'|'behind'|'on_track', target_pct, label)."""
    target, label = target_weekly_pct(now, reset_at, queue=queue, ceiling=ceiling)
    if weekly > target + CURVE_SLACK_PCT:
        return "ahead", target, label
    if weekly < target - CURVE_SLACK_PCT:
        return "behind", target, label
    return "on_track", target, label


def in_run_window(
    now=None,
    reset_at=None,
    weekly: float = 0.0,
    session: float = 0.0,
    active_window: bool = False,
    queue=None,
    ceiling=None,
) -> tuple[bool, str]:
    """Whether a new Claude launch is inside a scheduled window.

    An already-running authorized window stays in-window until it stops
    (active_window=True), so in-flight batches are not cut off mid-slot.
    """
    now = now_et(now)
    if active_window:
        return True, "active window already running"
    if session >= SESSION_STOP_PCT:
        return False, f"session {session:.1f}% at {SESSION_STOP_PCT:.0f}% stop line"
    ceil = week_ceiling(queue, ceiling)
    if weekly >= ceil:
        return False, f"weekly {weekly:.1f}% at {ceil:.0f}% ceiling"
    pos, target, label = curve_position(weekly, now, reset_at, queue=queue, ceiling=ceiling)
    # Nov 29 2026: Rodney's standing rule is "Don't throttle Claude". The weekly
    # pace curve stays informational (ahead/behind/on_track) but must not close
    # the window or set throttle. Only real usage limits stop launches: the
    # 5-hour session stop line and the configured weekly ceiling.
    return True, f"{pos} (pace target ignored); used {weekly:.1f}% vs target {target:.1f}% {label}"


def position_and_window(weekly, session, now=None, reset_at=None, active_window=False, queue=None) -> dict:
    now = now_et(now)
    pos, target, label = curve_position(weekly, now, reset_at, queue=queue)
    inside, why = in_run_window(
        now, reset_at=reset_at, weekly=weekly, session=session, active_window=active_window, queue=queue
    )
    ceiling = WEEK_CEILING_FALLBACK
    if queue is not None:
        ceiling = week_ceiling(queue)
    else:
        try:
            ceiling = cq._pace_ceiling(Path(os.environ.get("AGENT_QUEUE", Path.home() / "agent-queue")))
        except TypeError:
            # Older signature without queue arg, or tests with a patched function.
            try:
                ceiling = cq._pace_ceiling()
            except Exception:
                ceiling = WEEK_CEILING_FALLBACK
        except Exception:
            ceiling = WEEK_CEILING_FALLBACK
    return {
        "now_et": now.strftime("%Y-%m-%d %H:%M:%S ET"),
        "position": pos,
        "target_pct": round(target, 2),
        "target_label": label,
        "weekly_pct": weekly,
        "session_pct": session,
        "in_window": inside,
        "window_reason": why,
        "slack_pct": CURVE_SLACK_PCT,
        "session_stop_pct": SESSION_STOP_PCT,
        "week_ceiling_pct": ceiling,
        "speed_up": pos == "behind" and inside,
        # Pace position must never set throttle (Nov 29 2026, don't throttle Claude).
        "throttle": (not inside) or session >= SESSION_STOP_PCT or weekly >= ceiling,
    }


def window_pid_live(queue: Path) -> bool:
    path = Path(queue) / WINDOW_PID_REL
    if not path.is_file():
        return False
    try:
        pid = int(path.read_text().strip().split()[0])
    except (OSError, ValueError, IndexError):
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def write_status(queue: Path, status: dict) -> Path:
    path = Path(queue) / STATE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(status, indent=2) + "\n", encoding="utf-8")
    return path


def parse_usage_text(text: str) -> dict:
    out = {"session_pct": None, "week_pct": None, "fable_pct": None, "session_reset": "", "week_reset": ""}
    m = re.search(r"Current session:\s*(\d+(?:\.\d+)?)%\s*used(?:.*?resets?\s+(.+?))(?:\n|$)", text, re.I | re.S)
    if not m:
        m = re.search(r"Current session:\s*(\d+(?:\.\d+)?)%\s*used", text, re.I)
        if m:
            out["session_pct"] = float(m.group(1))
    else:
        out["session_pct"] = float(m.group(1))
        out["session_reset"] = m.group(2).strip()
    m = re.search(r"Current week \(all models\):\s*(\d+(?:\.\d+)?)%\s*used(?:.*?resets?\s+(.+?))(?:\n|$)", text, re.I | re.S)
    if not m:
        m = re.search(r"Current week \(all models\):\s*(\d+(?:\.\d+)?)%\s*used", text, re.I)
        if m:
            out["week_pct"] = float(m.group(1))
    else:
        out["week_pct"] = float(m.group(1))
        out["week_reset"] = m.group(2).strip()
    m = re.search(r"Current week \(Fable\):\s*(\d+(?:\.\d+)?)%\s*used", text, re.I)
    if m:
        out["fable_pct"] = float(m.group(1))
    return out


def _parse_reset_phrase(phrase: str, now: dt.datetime) -> dt.datetime | None:
    """Parse 'Nov 28 at 6am (America/Detroit)' style phrases from /usage."""
    if not phrase:
        return None
    phrase = phrase.strip()
    # Keep only the date-time part before a parenthesis.
    phrase = re.sub(r"\s*\(.*$", "", phrase).strip()
    # "Nov 28 at 6am" or "Nov 24 at 5:20pm"
    m = re.search(r"([A-Za-z]{3})\s+(\d{1,2})\s+at\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)", phrase, re.I)
    if not m:
        return None
    mon_s, day_s, hour_s, min_s, ap = m.groups()
    months = {n: i for i, n in enumerate(
        ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], 1)}
    mon = months.get(mon_s[:3].title())
    if not mon:
        return None
    hour = int(hour_s) % 12
    if ap.lower() == "pm":
        hour += 12
    minute = int(min_s or 0)
    year = now.year
    try:
        got = dt.datetime(year, mon, int(day_s), hour, minute, tzinfo=ET)
    except ValueError:
        return None
    # If the date is far behind now (year wrap), bump the year.
    if got < now - dt.timedelta(days=2):
        try:
            got = got.replace(year=year + 1)
        except ValueError:
            pass
    return got


def record_usage(queue: Path, parsed: dict, now=None) -> None:
    now = now_et(now)
    week_reset = _parse_reset_phrase(parsed.get("week_reset") or "", now)
    data = {
        "weekly_used_percent": parsed.get("week_pct") if parsed.get("week_pct") is not None else 0.0,
        "session_used_percent": parsed.get("session_pct") if parsed.get("session_pct") is not None else 0.0,
        "window_minutes": 7 * 24 * 60,
        "updated_et": now.strftime("%Y-%m-%d %H:%M:%S ET"),
        "raw_session_reset": parsed.get("session_reset") or "",
        "raw_week_reset": parsed.get("week_reset") or "",
    }
    if week_reset is not None:
        data["resets_at"] = week_reset.isoformat()
        data["weekly_resets_at"] = week_reset.isoformat()
    cq.write_limits(Path(queue), data)


def poll_usage(queue: Path, claude_bin: str | None = None) -> dict:
    """Call `claude -p /usage` and store the percentages. Never enables credits."""
    queue = Path(queue)
    out_path = queue / "state" / "claude-usage-latest.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    binary = claude_bin or str(Path.home() / ".local/bin/claude")
    env = {
        "HOME": str(Path.home()),
        "USER": os.environ.get("USER", "exampleowner"),
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "TZ": "America/Detroit",
        "BROWSER": "/usr/bin/true",
        "AGENT_QUEUE": str(queue),
        "LANG": "en_US.UTF-8",
    }
    # Do not inherit a Cursor agent environment that breaks the CLI.
    try:
        proc = subprocess.run(
            [binary, "-p", "/usage", "--output-format", "json",
             "--permission-mode", "dontAsk", "--allowedTools", ""],
            env=env,
            capture_output=True,
            text=True,
            timeout=90,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"error": str(exc)}
    raw = proc.stdout or ""
    try:
        data = json.loads(raw) if raw.strip().startswith("{") else {}
    except json.JSONDecodeError:
        data = {}
    text = data.get("result") if isinstance(data, dict) else ""
    if not text:
        text = raw
    parsed = parse_usage_text(text or "")
    parsed["error"] = "" if proc.returncode == 0 else (proc.stderr or f"exit {proc.returncode}")
    if parsed.get("week_pct") is not None or parsed.get("session_pct") is not None:
        record_usage(queue, parsed)
    out_path.write_text(json.dumps({"parsed": parsed, "raw": (text or "")[:4000]}, indent=2) + "\n")
    return parsed


def start_window(queue: Path, end: dt.datetime, reason: str) -> int | None:
    """Launch tools/claude_window_supervisor.py if one is not already running."""
    queue = Path(queue)
    if window_pid_live(queue):
        return None
    supervisor = queue / "tools" / "claude_window_supervisor.py"
    if not supervisor.is_file():
        return None
    stamp = now_et().strftime("%Y%m%d-%H%M")
    batch = queue / "projects" / "claude-onboarding" / f"window-{stamp}"
    batch.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.setdefault("TZ", "America/Detroit")
    env.setdefault("AGENT_QUEUE", str(queue))
    env["BROWSER"] = "/usr/bin/true"
    # Never lift the credit/off switch.
    env.pop("CLAUDE_STRESS", None)
    log = batch / "nohup.out"
    proc = subprocess.Popen(
        [
            "/usr/bin/python3", str(supervisor),
            "--queue", str(queue),
            "--batch", str(batch),
            "--stop-launch", end.strftime("%Y-%m-%d %H:%M"),
            "--reason", reason,
        ],
        stdout=log.open("a"),
        stderr=subprocess.STDOUT,
        start_new_session=True,
        cwd=str(batch),
        env=env,
    )
    (queue / WINDOW_PID_REL).parent.mkdir(parents=True, exist_ok=True)
    (queue / WINDOW_PID_REL).write_text(str(proc.pid) + "\n")
    (queue / WINDOW_META_REL).write_text(json.dumps({
        "pid": proc.pid,
        "batch": str(batch),
        "stop_launch": end.strftime("%Y-%m-%d %H:%M ET"),
        "reason": reason,
        "started_et": now_et().strftime("%Y-%m-%d %H:%M:%S ET"),
    }, indent=2) + "\n")
    return proc.pid


def current_window_end(now=None, include_late=False) -> dt.datetime | None:
    now = now_et(now)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    for start, end, _name in planned_windows_on(day, include_late) + planned_windows_on(
        day - dt.timedelta(days=1), include_late
    ):
        if start <= now < end:
            return end
    return None


def tick(queue: Path, now=None, usage: dict | None = None, poll: bool = False, start: bool = True) -> dict:
    """One pacer step. Tests pass usage= and start=False. Live ticks may poll /usage."""
    queue = Path(queue)
    now = now_et(now)
    parsed = usage or {}
    if poll and not usage:
        parsed = poll_usage(queue)
    snap = cq.usage_snapshot(queue, now)
    weekly = parsed.get("week_pct")
    session = parsed.get("session_pct")
    if weekly is None:
        weekly = snap.get("weekly_used_percent") or 0.0
    if session is None:
        session = snap.get("session_used_percent") or 0.0
    reset_at = snap.get("resets_at")
    active = window_pid_live(queue)
    status = position_and_window(weekly, session, now, reset_at, active_window=active, queue=queue)
    status["active_window"] = active
    status["polled"] = bool(poll and not usage)

    # Stop-launch signal for an in-flight window that should wind down.
    stop_dir = None
    meta_path = queue / WINDOW_META_REL
    if meta_path.is_file():
        try:
            stop_dir = Path(json.loads(meta_path.read_text()).get("batch") or "")
        except (OSError, json.JSONDecodeError, TypeError):
            stop_dir = None
    if status["throttle"] and active and stop_dir and stop_dir.is_dir():
        reason = status["window_reason"]
        if status["session_pct"] >= SESSION_STOP_PCT:
            reason = f"session {status['session_pct']}% >= {SESSION_STOP_PCT}%"
        if weekly >= status["week_ceiling_pct"]:
            reason = f"weekly {weekly}% >= {status['week_ceiling_pct']}% ceiling"
        # Do not write STOP_LAUNCH just because usage is ahead of the pace curve.
        (stop_dir / "STOP_LAUNCH").write_text(
            now.strftime("%Y-%m-%d %H:%M:%S ET") + " " + reason + "\n"
        )
        status["wrote_stop_launch"] = reason

    # Start a new window when we should speed up or we are on track and in slot.
    if start and not active and status["in_window"] and not status["throttle"]:
        include_late = status["position"] == "behind"
        end = current_window_end(now, include_late=include_late) or (now + dt.timedelta(hours=2, minutes=30))
        pid = start_window(queue, end, status["window_reason"] + f" pos={status['position']}")
        status["started_pid"] = pid
    write_status(queue, status)
    return status


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Claude scheduled pacer (curve + session windows)")
    shared = argparse.ArgumentParser(add_help=False)
    shared.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    sub = ap.add_subparsers(dest="cmd")
    tick_p = sub.add_parser("tick", help="one pacer step (launchd)", parents=[shared])
    tick_p.add_argument("--no-poll", action="store_true")
    tick_p.add_argument("--no-start", action="store_true")
    sub.add_parser("status", help="print current curve position", parents=[shared])
    args = ap.parse_args(argv)
    queue = Path(args.queue)
    cmd = args.cmd or "status"
    if cmd == "tick":
        status = tick(queue, poll=not args.no_poll, start=not args.no_start)
        print(json.dumps(status, indent=2))
        return 0
    # status
    snap = cq.usage_snapshot(queue)
    status = position_and_window(
        snap.get("weekly_used_percent") or 0.0,
        snap.get("session_used_percent") or 0.0,
        reset_at=snap.get("resets_at"),
        active_window=window_pid_live(queue),
        queue=queue,
    )
    write_status(queue, status)
    print(json.dumps(status, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
