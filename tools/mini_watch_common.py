"""Shared helpers for the zero-Grok Mini watch scripts (Mini Ops, Nov 27 2026).

One queue (~/agent-queue), one scheduler (launchd). These helpers only append one
tab-separated line to events.log in the same format the watchdog uses.
"""
from __future__ import annotations

import datetime as dt
import os
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")


def queue_root() -> Path:
    return Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")


def now_et() -> dt.datetime:
    return dt.datetime.now(tz=ET)


def log_event(queue: Path, actor: str, event: str, detail: str, dry_run: bool = False) -> str:
    stamp = now_et().strftime("%Y-%m-%d %H:%M:%S ET")
    clean = " ".join(str(detail).split())
    line = f"{stamp}\t{actor}\t{event}{'-dry-run' if dry_run else ''}\t{clean}\n"
    with (queue / "events.log").open("a", encoding="utf-8") as fh:
        fh.write(line)
    return line
