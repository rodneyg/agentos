#!/usr/bin/env python3
"""One-shot wait-then-restart for the shared CFT (CDP 9460).

Waits until no sheets_code_writer (or other non-CFT client) is on port 9460,
the browser-parallel/screen lane is idle, and chrome_reaper's restart cooldown
has passed, then calls maybe_restart_shared_cft. Never signals Google Chrome.app.
Logs to events.log and exits. Not a standing job.
"""
from __future__ import annotations

import datetime
import subprocess
import sys
import time
from pathlib import Path

QUEUE = Path.home() / "agent-queue"
sys.path.insert(0, str(QUEUE / "tools"))
import chrome_reaper as cr  # noqa: E402

TIMEOUT_SEC = 3 * 60 * 60
POLL_SEC = 20
BOARD_WRITER = 49514


def ts() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S ET")


def log(task: str, event: str, detail: str) -> None:
    line = f"{ts()}\t{task}\t{event}\t{detail}\n"
    with (QUEUE / "events.log").open("a", encoding="utf-8") as fh:
        fh.write(line)
    print(line, end="", flush=True)


def cdp_clients() -> list[tuple[str, str]]:
    try:
        raw = subprocess.check_output(
            ["lsof", "-nP", "-iTCP:9460"], text=True, stderr=subprocess.DEVNULL
        )
    except (OSError, subprocess.CalledProcessError):
        return []
    out = []
    for line in raw.splitlines()[1:]:
        if "LISTEN" in line:
            continue
        if "->127.0.0.1:9460" in line or "->localhost:9460" in line:
            parts = line.split()
            if len(parts) >= 2:
                out.append((parts[0], parts[1]))
    return out


def main() -> int:
    deadline = time.time() + TIMEOUT_SEC
    log("watchdog", "cft-idle-wait-start",
        f"one-shot wait up to {TIMEOUT_SEC}s for board writer off CDP 9460, then maybe_restart_shared_cft")
    while time.time() < deadline:
        clients = cdp_clients()
        jobs = cr.live_jobs(QUEUE)
        inv = cr.inventory()
        dry = cr.maybe_restart_shared_cft(QUEUE, inv, jobs, dry_run=True)
        if clients:
            time.sleep(POLL_SEC)
            continue
        if dry.get("action") not in {"would-restart", "restart"}:
            # lane busy, cooldown, or under RSS line: keep waiting if cooldown or not idle
            reason = str(dry.get("reason") or "")
            if "below" in reason and "restart line" in reason:
                log("watchdog", "cft-idle-wait-skip", f"idle but {reason}; exiting without restart")
                return 0
            time.sleep(POLL_SEC)
            continue
        live = cr.maybe_restart_shared_cft(QUEUE, inv, jobs, dry_run=False)
        log("watchdog", "cft-idle-wait-done",
            f"action={live.get('action')} reason={live.get('reason')} rss_mb={live.get('rss_mb')} pids={live.get('pids')}")
        return 0 if live.get("action") in {"restart", "none"} else 1
    log("watchdog", "cft-idle-wait-timeout", "board writer or cooldown did not clear in time; no restart")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
