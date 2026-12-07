"""Clear stale supply/guardian running locks after a Mini disconnect or reboot.

A .running lock left behind when the Mini drops, launchd restarts a worker, or
the box reboots must not block the next refill, and a refill after reconnect
must not restage or resend work already in flight.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

STALE_RUNNING_SEC = 15 * 60
RUNNING_LOCKS = (
    "state/claude-feed.running",
    "state/econ-supply.running",
)


def boot_epoch(boot_fn=None) -> float:
    if boot_fn is not None:
        return float(boot_fn())
    try:
        out = subprocess.check_output(
            ["/usr/sbin/sysctl", "-n", "kern.boottime"],
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0
    m = re.search(r"sec\s*=\s*(\d+)", out)
    return float(m.group(1)) if m else 0.0


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False
    except Exception:
        return False


def write_running_lock(path: Path, now: float | None = None, pid: int | None = None) -> None:
    now = time.time() if now is None else float(now)
    pid = os.getpid() if pid is None else int(pid)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"pid={pid}\nstarted={now}\n", encoding="utf-8")


def parse_running_lock(path: Path) -> tuple[int | None, float | None]:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return None, None
    pid = None
    started = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("pid="):
            try:
                pid = int(line.split("=", 1)[1].strip())
            except ValueError:
                pid = None
        elif line.startswith("started="):
            try:
                started = float(line.split("=", 1)[1].strip())
            except ValueError:
                started = None
        else:
            try:
                started = float(line)
            except ValueError:
                pass
    return pid, started


def lock_is_stale(path: Path, now: float | None = None, boot: float | None = None) -> bool:
    """True when the lock must not block a refill (dead PID, pre-boot, or aged out)."""
    path = Path(path)
    now = time.time() if now is None else float(now)
    if boot is None:
        boot = boot_epoch()
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return False
    if boot and mtime < float(boot):
        return True
    if now - mtime >= STALE_RUNNING_SEC:
        return True
    pid, _started = parse_running_lock(path)
    if pid is not None and not pid_alive(pid):
        return True
    return False


def recover(
    queue: Path,
    now: float | None = None,
    boot: float | None = None,
    log=None,
    dry_run: bool = False,
    locks=RUNNING_LOCKS,
) -> dict:
    """Drop stale running locks so supply fallback and the guardian resume once."""
    queue = Path(queue)
    now = time.time() if now is None else float(now)
    if boot is None:
        boot = boot_epoch()
    cleared: list[str] = []
    kept: list[str] = []
    for rel in locks:
        path = queue / rel
        if not path.is_file():
            continue
        if not lock_is_stale(path, now=now, boot=boot):
            kept.append(rel)
            continue
        if not dry_run:
            try:
                path.unlink()
            except OSError:
                pass
        cleared.append(rel)
    if log and cleared:
        log("watchdog", "reconnect-recovery", "cleared stale locks: " + ",".join(cleared))
    return {
        "cleared": cleared,
        "kept": kept,
        "boot": boot,
        "resumed": True,
    }
