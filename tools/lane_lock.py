#!/usr/bin/env python3
"""Exclusive per-ticket lane lock (Rodney, Nov 25 2026, T-16819).

One ticket may run on only one lane at a time. Dispatch and the Claude
window supervisor both acquire this lock before starting a runner.
A leftover lock from a dead process is treated as stale and replaced.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

LOCK_REL = Path("dispatch") / "lane-locks"


def base_id(ticket: str) -> str:
    name = Path(ticket).name
    parts = name.split("-")
    if len(parts) >= 2 and parts[0] == "T" and parts[1].isdigit():
        return f"T-{parts[1]}"
    return name


def lock_path(queue: Path, ticket: str) -> Path:
    return Path(queue) / LOCK_REL / f"{base_id(ticket)}.lock"


def _pid_live(pid: int) -> bool:
    if not pid or pid <= 1:
        return False
    try:
        os.kill(int(pid), 0)
        return True
    except OSError:
        return False
    except (TypeError, ValueError):
        return False


def _read(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return {}


def _stale(rec: dict) -> bool:
    pid = rec.get("pid")
    try:
        pid = int(pid) if pid is not None else 0
    except (TypeError, ValueError):
        pid = 0
    return not _pid_live(pid)


def holder(queue: Path, ticket: str) -> dict | None:
    path = lock_path(queue, ticket)
    if not path.is_file():
        return None
    rec = _read(path)
    if not rec:
        return None
    if _stale(rec):
        return None
    return rec


def acquire(queue: Path, ticket: str, lane: str, folder: str | Path | None = None, pid: int | None = None) -> bool:
    """Create an exclusive lock for this ticket. Return False if another live lane holds it."""
    queue = Path(queue)
    path = lock_path(queue, ticket)
    path.parent.mkdir(parents=True, exist_ok=True)
    rec = {
        "id": base_id(ticket),
        "lane": (lane or "").strip().lower(),
        "folder": str(folder or ""),
        "pid": int(pid if pid is not None else os.getpid()),
        "at": time.time(),
    }
    payload = (json.dumps(rec) + "\n").encode()
    for _ in range(2):
        try:
            fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            try:
                os.write(fd, payload)
            finally:
                os.close(fd)
            return True
        except FileExistsError:
            existing = _read(path)
            if existing and not _stale(existing):
                if existing.get("lane") == rec["lane"] and existing.get("pid") == rec["pid"]:
                    return True
                return False
            try:
                path.unlink()
            except OSError:
                return False
    return False


def release(queue: Path, ticket: str, lane: str | None = None, pid: int | None = None) -> None:
    path = lock_path(queue, ticket)
    if not path.is_file():
        return
    rec = _read(path)
    if lane and rec.get("lane") and rec.get("lane") != lane:
        return
    if pid is not None and rec.get("pid") and rec.get("pid") != pid:
        return
    try:
        path.unlink()
    except OSError:
        pass
