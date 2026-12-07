#!/usr/bin/env python3
"""Remove dead headless PID files without signaling any process.

The cleanup lock makes concurrent cleanup runs safe. Invalid PID files and
symlinks are left in place for manual inspection.
"""
from __future__ import annotations

import argparse
import fcntl
import os
from pathlib import Path

DEFAULT_PID_DIR = Path.home() / "agent-queue" / "headless"


def pid_is_running(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return True
    return True


def clean(pid_dir: Path, apply: bool) -> tuple[int, int, int]:
    stale_removed = 0
    stale_found = 0
    live_kept = 0
    pid_dir = pid_dir.expanduser()
    lock_path = pid_dir / ".clean_stale_pids.lock"
    with lock_path.open("a") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        for path in sorted(pid_dir.glob("*.pid")):
            if path.is_symlink() or not path.is_file():
                continue
            try:
                raw = path.read_text(encoding="ascii").strip()
                if not raw.isdecimal() or int(raw) <= 0:
                    continue
                pid = int(raw)
            except (OSError, UnicodeError, ValueError):
                continue
            if pid_is_running(pid):
                live_kept += 1
                continue
            stale_found += 1
            if apply:
                # Re-read immediately before unlinking to avoid deleting a file
                # that another wrapper replaced while the scan was running.
                try:
                    if path.is_symlink() or path.read_text(encoding="ascii").strip() != raw:
                        continue
                    path.unlink()
                except (OSError, UnicodeError):
                    continue
                stale_removed += 1
    return stale_removed, live_kept, stale_found


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--apply", action="store_true", help="remove confirmed stale PID files")
    mode.add_argument("--dry-run", action="store_true", help="report stale PID files without removing them")
    parser.add_argument("--pid-dir", type=Path, default=DEFAULT_PID_DIR,
                        help=argparse.SUPPRESS)
    args = parser.parse_args()
    removed, live, stale = clean(args.pid_dir, args.apply)
    mode = "apply" if args.apply else "dry_run"
    print(f"stale_removed={removed}\tlive_kept={live}\tstale_found={stale}\tmode={mode}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
