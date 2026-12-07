#!/usr/bin/env python3
"""Claude Max usage-limit and weekly pacing helper (T-13604).

Max 5x shares 5-hour and weekly windows with claude.ai. This module:
- records hard 5-hour / weekly limit hits from Claude logs
- enforces a persistent 90% weekly ceiling (state/CLAUDE_PACE_CEILING.txt,
  overridable only by CLAUDE_PACE_CEILING_PCT for a stress window)
- defers weekly pacing to tools/claude_pacer.py (scheduled curve from Friday
  6:00 AM ET through Thursday night; not even-pace, not a mid-session burst
  brake). Each run window stops at 90% of the 5-hour session.
- never enables extra usage credits or overage billing

Used by ~/agent-queue/claude.sh (preflight / log check) and dispatch_pass.py.
"""
from __future__ import annotations

import argparse
import os
import datetime as dt
import json
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
QUEUE_DEFAULT = Path.home() / "agent-queue"
STATE_REL = "state/CLAUDE_QUOTA.txt"
FLAG_5H = "state/CLAUDE_LIMIT_5H"
FLAG_WEEK = "state/CLAUDE_LIMIT_WEEK"
LIMITS_REL = "state/claude-rate-limits.json"
LAUNCH_LOG_REL = "dispatch/claude-launches.tsv"
PACE_SLACK_PCT = 10.0  # kept for compatibility; even-pace is no longer the gate
PACE_CEILING_PCT = 90.0
SESSION_BURST_PCT = 90.0  # alias: session stop line (was a 85% burst brake)
SESSION_STOP_PCT = 90.0
CEILING_FILE_REL = "state/CLAUDE_PACE_CEILING.txt"


def _read_ceiling_file(queue: Path | None) -> float | None:
    if queue is None:
        return None
    path = Path(queue) / CEILING_FILE_REL
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    for line in reversed(text.splitlines()):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            return max(0.0, min(100.0, float(line.split()[0])))
        except (ValueError, IndexError):
            continue
    return None


def write_ceiling_file(queue: Path, pct: float | None = None) -> Path:
    """Persist the weekly ceiling so it is not only an env var or a constant."""
    value = PACE_CEILING_PCT if pct is None else max(0.0, min(100.0, float(pct)))
    path = Path(queue) / CEILING_FILE_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# Claude weekly usage ceiling (percent). Never enables usage credits.\n"
        "# Rodney 2026-11-24 1:42 PM ET: raised from 70 to 90.\n"
        f"{value:.0f}\n",
        encoding="utf-8",
    )
    return path


def _pace_ceiling(queue: Path | None = None) -> float:
    """Default 90%. Env (stress test) wins, then state/CLAUDE_PACE_CEILING.txt, then this constant. Never enables credits."""
    raw = os.environ.get("CLAUDE_PACE_CEILING_PCT", "").strip()
    if raw:
        try:
            return max(0.0, min(100.0, float(raw)))
        except ValueError:
            pass
    file_val = _read_ceiling_file(queue)
    if file_val is not None:
        return file_val
    return PACE_CEILING_PCT
WEEK_MINUTES = 7 * 24 * 60

LIMIT_RE = re.compile(
    r"(usage limit|rate limit|weekly limit|session limit|try again at|resets? at)",
    re.I,
)
WEEK_RE = re.compile(r"\bweekly\b", re.I)
SESSION_RE = re.compile(r"\b(five[- ]hour|5[- ]hour|session limit)\b", re.I)
RESET_RE = re.compile(
    r"(?:resets? at|try again at)\s*([0-9]{4}-[0-9]{2}-[0-9]{2}[ T][0-9]{2}:[0-9]{2}(?::[0-9]{2})?(?:Z|[+-][0-9]{2}:?[0-9]{2})?)",
    re.I,
)


def now_et(now=None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(ET)
    if isinstance(now, (int, float)):
        return dt.datetime.fromtimestamp(now, ET)
    if now.tzinfo is None:
        return now.replace(tzinfo=ET)
    return now.astimezone(ET)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")


def _tail(path: Path, limit=40000) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as fh:
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", errors="replace")
    except OSError:
        return ""


def hits_limit(text: str) -> str | None:
    if not text or not LIMIT_RE.search(text):
        return None
    if WEEK_RE.search(text):
        return "weekly"
    if SESSION_RE.search(text):
        return "5h"
    return "unknown"


def write_blocked(task: Path, reason: str) -> None:
    result = task / "RESULT.md"
    if result.exists() and result.stat().st_size:
        return
    result.write_text(
        "STATUS: BLOCKED\n\n"
        f"{reason}\n\n"
        "## How we verified\n"
        "- claude_quota preflight or log check wrote this RESULT.md\n"
        "- See state/CLAUDE_QUOTA.txt and claude.log\n",
        encoding="utf-8",
    )


def _parse_reset(text: str, now: dt.datetime) -> dt.datetime | None:
    match = RESET_RE.search(text or "")
    if not match:
        # ISO-ish first line fallback: 2026-11-24 17:00 ET
        m2 = re.search(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?)", text or "")
        if not m2:
            return None
        raw = m2.group(1).replace("T", " ")
        try:
            parsed = dt.datetime.fromisoformat(raw)
        except ValueError:
            return None
        return parsed.replace(tzinfo=ET) if parsed.tzinfo is None else parsed.astimezone(ET)
    raw = match.group(1)
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    elif re.search(r"[+-][0-9]{2}[0-9]{2}$", raw):
        raw = raw[:-2] + ":" + raw[-2:]
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ET)
    return parsed.astimezone(ET)


def flag_active(queue: Path, rel: str, now: dt.datetime | None = None) -> tuple[bool, str]:
    now = now_et(now)
    flag = queue / rel
    if not flag.exists():
        return False, ""
    body = flag.read_text(encoding="utf-8", errors="replace")
    reset = _parse_reset(body, now)
    if reset is not None and now >= reset:
        try:
            flag.unlink()
        except OSError:
            pass
        return False, ""
    kind = "weekly" if "WEEK" in rel else "5-hour"
    extra = f" Resets at {reset.strftime('%Y-%m-%d %H:%M ET')}." if reset else ""
    return True, f"Claude {kind} usage limit is in effect.{extra} {body.strip()}".strip()


def load_limits(queue: Path) -> dict:
    path = queue / LIMITS_REL
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, TypeError):
        return {}
    return data if isinstance(data, dict) else {}


def write_limits(queue: Path, data: dict) -> None:
    path = queue / LIMITS_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def _as_float(value, default=0.0) -> float:
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_dt(value, now: dt.datetime) -> dt.datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        return now_et(value)
    text = str(value).strip().replace("Z", "+00:00")
    text = re.sub(r" ET$", "", text)
    try:
        parsed = dt.datetime.fromisoformat(text.replace(" ", "T", 1) if "T" not in text[:13] else text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=ET)
    return parsed.astimezone(now.tzinfo)


def week_elapsed_pct(now: dt.datetime, reset_at: dt.datetime | None = None,
                     window_minutes: int = WEEK_MINUTES) -> float:
    now = now_et(now)
    window_minutes = max(1, int(window_minutes or WEEK_MINUTES))
    if reset_at is not None:
        start = reset_at - dt.timedelta(minutes=window_minutes)
        total = (reset_at - start).total_seconds() or 1.0
        elapsed = (now - start).total_seconds()
        return max(0.0, min(100.0, 100.0 * elapsed / total))
    start = (now - dt.timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    total = 7 * 24 * 3600
    elapsed = (now - start).total_seconds()
    return max(0.0, min(100.0, 100.0 * elapsed / total))


def usage_snapshot(queue: Path, now=None) -> dict:
    now = now_et(now)
    data = load_limits(queue)
    weekly = _as_float(data.get("weekly_used_percent"), 0.0)
    session = _as_float(data.get("session_used_percent"), 0.0)
    window = int(_as_float(data.get("window_minutes"), WEEK_MINUTES) or WEEK_MINUTES)
    reset_at = _as_dt(data.get("resets_at") or data.get("weekly_resets_at"), now)
    return {
        "weekly_used_percent": weekly,
        "session_used_percent": session,
        "window_minutes": window,
        "resets_at": reset_at,
        "elapsed_pct": week_elapsed_pct(now, reset_at, window),
        "has_limits": bool(data),
    }


def is_urgent(task: Path | None) -> bool:
    if task is None:
        return False
    return (Path(task) / "URGENT").exists()


def budget_allows(queue: Path, task: Path | None = None, now=None) -> tuple[bool, str]:
    """Return (ok, reason). False means a new Claude launch should wait."""
    now = now_et(now)
    for rel in (FLAG_WEEK, FLAG_5H):
        active, reason = flag_active(queue, rel, now)
        if active:
            return False, reason
    snap = usage_snapshot(queue, now)
    weekly = snap["weekly_used_percent"]
    session = snap["session_used_percent"]
    # CLAUDE_STRESS=1 (or a 100% temporary ceiling) lifts self-imposed pace
    # gates so we can measure the real Max limit. Hard flag files still block.
    # This never enables usage credits.
    stress = os.environ.get("CLAUDE_STRESS", "").strip() in {"1", "true", "yes"} or _pace_ceiling(queue) >= 100.0
    if stress:
        return True, "ok (self-imposed pace lifted for stress window; credits still off)"
    ceiling = _pace_ceiling(queue)
    if snap["has_limits"] or weekly or session:
        if weekly >= ceiling:
            return False, (
                f"Claude weekly usage {weekly:.1f}% is at or above the "
                f"{ceiling:.0f}% ceiling"
            )
        if session >= SESSION_STOP_PCT:
            return False, (
                f"Claude 5-hour session usage {session:.1f}% is at or above the "
                f"{SESSION_STOP_PCT:.0f}% stop line; leave headroom"
            )
        # Scheduled curve (replaces even-pace and the old 85% burst brake).
        try:
            import claude_pacer as _pacer
        except Exception as exc:  # pragma: no cover - helper always ships with this file
            return True, f"ok (pacer unavailable: {exc})"
        active = False
        try:
            active = _pacer.window_pid_live(queue)
        except Exception:
            active = False
        # Nov 29 2026: do not block launches for being ahead of the pace curve.
        # in_run_window only closes on the session stop line or weekly ceiling.
        inside, why = _pacer.in_run_window(
            now,
            reset_at=snap.get("resets_at"),
            weekly=weekly,
            session=session,
            active_window=active,
            queue=queue,
        )
        if (not inside) and (not is_urgent(task)):
            return False, f"Claude launch {why}"
    return True, "ok"


def is_blocked(queue: Path, task: Path | None = None, now=None) -> tuple[bool, dt.datetime | None, str]:
    ok, reason = budget_allows(queue, task, now=now)
    if ok:
        return False, None, ""
    return True, None, reason


def preflight(queue: Path, task: Path | None = None, now=None) -> int:
    """Return 0 if clear to start, 3 if a known limit or pace gate is in effect."""
    ok, reason = budget_allows(queue, task, now=now)
    if ok:
        return 0
    if task:
        write_blocked(task, reason)
    print(reason, file=sys.stderr)
    return 3


def check_logs(queue: Path, paths: list[Path], task: Path | None = None) -> int:
    """Return 0 if a new limit was recorded (caller should stop), 1 otherwise."""
    found = None
    snippet = ""
    for path in paths:
        text = _tail(path)
        kind = hits_limit(text)
        if kind:
            found = kind
            snippet = text[-800:]
            break
    if not found:
        return 1
    stamp = now_et().strftime("%Y-%m-%d %H:%M ET")
    rel = FLAG_WEEK if found == "weekly" else FLAG_5H if found == "5h" else FLAG_WEEK
    body = f"{stamp} {found} limit hit\n{snippet}\n"
    _write(queue / rel, body)
    _write(queue / STATE_REL, body)
    if task:
        write_blocked(task, f"Claude {found} usage limit reached. See state/CLAUDE_QUOTA.txt.")
    print(f"claude {found} usage limit recorded", file=sys.stderr)
    return 0


def record_launch(queue: Path, task_id: str, cost: float | None = None, model: str = "") -> None:
    path = queue / LAUNCH_LOG_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    cost_s = "" if cost is None else f"{cost:.6f}"
    with path.open("a", encoding="utf-8") as fh:
        fh.write(f"{now_et().strftime('%Y-%m-%d %H:%M:%S ET')}\t{task_id}\t{cost_s}\t{model}\n")


def record_usage_from_log(queue: Path, log_path: Path, task_id: str) -> float | None:
    """Append list-cost from a Claude JSON log if present. Never treats it as a card charge."""
    text = Path(log_path).read_text(encoding="utf-8", errors="replace") if Path(log_path).is_file() else ""
    cost = None
    model = ""
    try:
        data = json.loads(text) if text.strip().startswith("{") else None
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict):
        if data.get("total_cost_usd") is not None:
            cost = _as_float(data.get("total_cost_usd"))
        mu = data.get("modelUsage") or {}
        if isinstance(mu, dict) and mu:
            model = next(iter(mu))
    record_launch(queue, task_id, cost=cost, model=model)
    return cost


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Claude Max quota and weekly pacing helper")
    ap.add_argument("--queue", default=str(QUEUE_DEFAULT))
    ap.add_argument("--task", default="")
    ap.add_argument("--preflight", action="store_true")
    ap.add_argument("--check-logs", nargs="*", default=None)
    ap.add_argument("--record-launch", default="")
    args = ap.parse_args(argv)
    queue = Path(args.queue)
    task = Path(args.task) if args.task else None
    if args.preflight:
        return preflight(queue, task)
    if args.check_logs is not None:
        paths = [Path(p) for p in args.check_logs]
        if task and not paths:
            paths = [task / "claude.log", task / "claude-continue.log"]
        return check_logs(queue, paths, task)
    if args.record_launch:
        record_launch(queue, args.record_launch)
        return 0
    ap.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
