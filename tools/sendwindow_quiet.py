#!/usr/bin/env python3
"""Mon Nov 30 2026 send-window quiet period (5:45-7:30 AM ET).

18 approved emails go out 6:07-7:27 AM ET through the shared Chrome for
Testing profile (CDP 9460, profiles/agent-parallel). During the window:

  * automatic CFT restarts for soft thresholds (RSS over 3072 MB) skip
  * a restart is allowed only if CDP is truly dead for a sustained period
  * Spotlight-related jobs skip (never mdutil -i off or -E)
  * heavy non-send browser lanes, including board-steps append, hold
    and resume by themselves after 7:30

BOARD_WRITES_HOLD stays on. Caps and SWAP_FREE_HOLD_MB=1024 stay as they
are. This module is a helper, not a new orchestration system.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import urlopen
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
WINDOW_START = dt.datetime(2026, 11, 30, 5, 45, tzinfo=ET)
WINDOW_END = dt.datetime(2026, 11, 30, 7, 30, tzinfo=ET)
# Preflight launchd is 5:35 AM; it may restart once before the window opens.
PREFLIGHT_START = dt.datetime(2026, 11, 30, 5, 30, tzinfo=ET)
PREFLIGHT_END = WINDOW_START
# Same line as chrome_reaper.SHARED_CFT_RSS_RESTART_MB. After tonight's
# 20:00 ET restart, family RSS fell to ~3.2 GB then returned to 7-10 GB
# within minutes and dropped the headless cap to 0 (swap free 925 MB).
# Preflight treats that line as bloated, restarts once, then the quiet
# window blocks further soft restarts even if RSS climbs again.
BLOAT_RSS_MB = 3072
CDP_DEAD_SEC = 45
DEFAULT_PORT = 9460
LANE_HOLD_REL = "state/sendwindow-lane-hold-20261130.json"
CDP_DEAD_REL = "state/sendwindow-cdp-dead.json"
BOARD_PID_REL = "state/board-steps-20261128.pid"
BOARD_STATE_REL = "state/board-steps-20261128.state.json"


def queue_path(arg=None) -> Path:
    if arg:
        return Path(arg)
    return Path(os.environ.get("AQ_ROOT") or os.environ.get("AGENT_QUEUE") or (Path.home() / "agent-queue"))


def as_datetime(now=None) -> dt.datetime:
    if now is None:
        return dt.datetime.now(ET)
    if isinstance(now, dt.datetime):
        if now.tzinfo is None:
            return now.replace(tzinfo=ET)
        return now.astimezone(ET)
    if isinstance(now, (int, float)):
        return dt.datetime.fromtimestamp(float(now), tz=ET)
    if isinstance(now, str):
        text = now.strip().replace("Z", "+00:00")
        parsed = dt.datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            return parsed.replace(tzinfo=ET)
        return parsed.astimezone(ET)
    raise TypeError(f"unsupported now: {type(now)}")


def as_epoch(now=None) -> float:
    return as_datetime(now).timestamp()


def in_quiet_window(now=None) -> bool:
    """True from 5:45 AM ET inclusive to 7:30 AM ET exclusive on Mon Nov 30."""
    current = as_datetime(now)
    return WINDOW_START <= current < WINDOW_END


def in_preflight_slot(now=None) -> bool:
    """True from 5:30 AM ET inclusive to 5:45 AM ET exclusive on Mon Nov 30."""
    current = as_datetime(now)
    return PREFLIGHT_START <= current < PREFLIGHT_END


def should_skip_cft_soft_restart(now=None) -> bool:
    return in_quiet_window(now)


def should_skip_spotlight(now=None) -> bool:
    return in_quiet_window(now)


def should_hold_heavy_browser_lanes(now=None) -> bool:
    return in_quiet_window(now)


def cdp_port(queue: Path | None = None) -> int:
    path = queue_path(queue) / "profiles" / "agent-parallel.port"
    try:
        return int(path.read_text().strip() or DEFAULT_PORT)
    except (OSError, ValueError):
        return DEFAULT_PORT


def cdp_answers(port: int | None = None, timeout: float = 2.0, queue: Path | None = None) -> bool:
    port = DEFAULT_PORT if port is None else int(port)
    if port <= 0:
        port = cdp_port(queue)
    try:
        with urlopen(f"http://127.0.0.1:{port}/json/version", timeout=timeout) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def cdp_dead_sustained(
    queue: Path | None = None,
    now=None,
    port: int | None = None,
    probe=None,
    hold_sec: int = CDP_DEAD_SEC,
) -> bool:
    """True only after CDP has failed for hold_sec continuously.

    A live answer clears the clock. Used so the watchdog may restart
    during the send window only when the browser is truly dead, not
    on a one-shot timeout under load.
    """
    q = queue_path(queue)
    path = q / CDP_DEAD_REL
    ok = bool(probe()) if probe is not None else cdp_answers(port=port, queue=q)
    now_ts = as_epoch(now)
    path.parent.mkdir(parents=True, exist_ok=True)
    if ok:
        path.write_text(json.dumps({"status": "ok", "ts": now_ts}, indent=2) + "\n")
        return False
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text() or "{}") or {}
        except (OSError, ValueError, json.JSONDecodeError):
            data = {}
    first = data.get("first_dead_ts")
    try:
        first_ts = float(first) if first is not None else None
    except (TypeError, ValueError):
        first_ts = None
    if first_ts is None or data.get("status") != "dead":
        path.write_text(json.dumps({"status": "dead", "first_dead_ts": now_ts, "ts": now_ts}, indent=2) + "\n")
        return False
    path.write_text(json.dumps({"status": "dead", "first_dead_ts": first_ts, "ts": now_ts}, indent=2) + "\n")
    return (now_ts - first_ts) >= float(hold_sec)


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False


def _is_board_steps_proc(pid: int) -> bool:
    try:
        text = subprocess.check_output(["ps", "-p", str(int(pid)), "-o", "command="], text=True, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError):
        return False
    return "board_steps_20261128" in (text or "")


def _board_phase(queue: Path) -> str:
    path = queue / BOARD_STATE_REL
    try:
        data = json.loads(path.read_text() or "{}") or {}
        return str(data.get("phase") or "")
    except (OSError, ValueError, json.JSONDecodeError):
        return ""


def hold_heavy_lanes(queue: Path | None = None, now=None, dry_run: bool = False) -> dict:
    """SIGSTOP the board-steps runner only when it is waiting, not mid-write.

    The already-running runner may predate the wait_gate quiet check, so
    preflight freezes it for the window. Result collector resumes it after
    7:30. BOARD_WRITES_HOLD is not touched.
    """
    q = queue_path(queue)
    path = q / LANE_HOLD_REL
    pid_file = q / BOARD_PID_REL
    result = {"action": "none", "pids": [], "dry_run": dry_run, "reason": "", "phase": _board_phase(q)}
    pid = None
    if pid_file.is_file():
        try:
            pid = int((pid_file.read_text() or "0").strip().split()[0])
        except ValueError:
            pid = None
    if not pid or not _pid_alive(pid) or not _is_board_steps_proc(pid):
        result["reason"] = "no live board-steps runner"
        return result
    phase = result["phase"]
    if phase and phase not in {"waiting", "append-resume"}:
        # append-resume is the start of a cycle; only freeze when waiting
        if phase not in {"waiting"}:
            result["reason"] = f"board-steps phase={phase}; not frozen mid-write"
            return result
    if phase != "waiting":
        result["reason"] = f"board-steps phase={phase}; not frozen mid-write"
        return result
    result["pids"] = [pid]
    result["action"] = "would-hold" if dry_run else "held"
    result["reason"] = f"SIGSTOP board-steps pid={pid} phase=waiting for sendwindow quiet"
    payload = {
        "action": result["action"],
        "pids": [pid],
        "phase": phase,
        "at": as_datetime(now).strftime("%Y-%m-%d %H:%M:%S ET"),
        "resume_after": WINDOW_END.strftime("%Y-%m-%d %H:%M:%S ET"),
        "board_writes_hold_untouched": True,
    }
    if not dry_run:
        os.kill(pid, signal.SIGSTOP)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, indent=2) + "\n")
    else:
        result["payload"] = payload
    return result


def release_heavy_lanes(queue: Path | None = None, now=None, dry_run: bool = False) -> dict:
    """SIGCONT pids frozen by hold_heavy_lanes. Safe if already running."""
    q = queue_path(queue)
    path = q / LANE_HOLD_REL
    result = {"action": "none", "pids": [], "dry_run": dry_run, "reason": "no hold file"}
    data = {}
    if path.is_file():
        try:
            data = json.loads(path.read_text() or "{}") or {}
        except (OSError, ValueError, json.JSONDecodeError):
            data = {}
    pids = [int(p) for p in (data.get("pids") or []) if p]
    # Also resume a still-stopped board-steps pid if the hold file is missing.
    pid_file = q / BOARD_PID_REL
    if not pids and pid_file.is_file():
        try:
            pid = int((pid_file.read_text() or "0").strip().split()[0])
            if pid and _pid_alive(pid) and _is_board_steps_proc(pid):
                # T = stopped, otherwise leave it.
                import subprocess
                st = subprocess.check_output(["ps", "-p", str(pid), "-o", "state="], text=True, stderr=subprocess.DEVNULL).strip()
                if "T" in st:
                    pids = [pid]
        except (ValueError, OSError, subprocess.CalledProcessError):
            pass
    if not pids:
        return result
    released, missing = [], []
    for pid in pids:
        if not _pid_alive(pid):
            missing.append(pid)
            continue
        if not dry_run:
            os.kill(pid, signal.SIGCONT)
        released.append(pid)
    result["pids"] = released
    result["missing"] = missing
    result["action"] = "would-release" if dry_run else "released"
    result["reason"] = f"SIGCONT board-steps pids={released}"
    if not dry_run and path.is_file():
        stamp = as_datetime(now).strftime("%Y-%m-%d %H:%M:%S ET")
        data = dict(data)
        data["released_at"] = stamp
        data["action"] = "released"
        path.write_text(json.dumps(data, indent=2) + "\n")
    return result


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Mon Nov 30 send-window quiet helper")
    parser.add_argument("--queue", default="")
    parser.add_argument("--as-of", default="", help="ISO datetime in America/Detroit, for tests and dry-runs")
    parser.add_argument("--in-window", action="store_true", help="exit 0 if inside 5:45-7:30, else 1; print yes/no")
    parser.add_argument("--hold-lanes", action="store_true")
    parser.add_argument("--release-lanes", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    q = queue_path(args.queue or None)
    now = args.as_of or None
    if args.in_window:
        inside = in_quiet_window(now)
        print("yes" if inside else "no")
        return 0 if inside else 1
    if args.hold_lanes:
        print(json.dumps(hold_heavy_lanes(q, now=now, dry_run=args.dry_run), indent=2))
        return 0
    if args.release_lanes:
        print(json.dumps(release_heavy_lanes(q, now=now, dry_run=args.dry_run), indent=2))
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
