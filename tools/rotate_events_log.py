#!/usr/bin/env python3
"""Safely rotate agent-queue/events.log without losing lines.

Rename the live log to a dated file under state/events-archive/, write a
recent tail back to a new events.log, then gzip the archive. Writers that
open-append-close each line (the common case here) follow the new live
file; the archive keeps the full pre-rotation history plus any late
writes to the old inode. Readers that tail events.log still see recent
history. Windowed readers should also look at the newest archives when
the live file starts after their window (see archived_logs / read_window).
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import gzip
import os
import shutil
import tempfile
import time
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
DEFAULT_MIN_BYTES = 32 * 1024 * 1024
DEFAULT_KEEP_BYTES = 20 * 1024 * 1024
STAMP_NAME = "events-log-rotate.stamp"
LOCK_NAME = "events-log-rotate.lock"
ARCHIVE_REL = Path("state") / "events-archive"
COOLDOWN_SEC = 6 * 3600


def now_et(when: dt.datetime | None = None) -> dt.datetime:
    when = when or dt.datetime.now(ET)
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone(ET)


def live_path(queue: Path) -> Path:
    return Path(queue) / "events.log"


def archive_dir(queue: Path) -> Path:
    return Path(queue) / ARCHIVE_REL


def archived_logs(queue: Path) -> list[Path]:
    """Oldest-first compressed or leftover uncompressed archives."""
    folder = archive_dir(queue)
    if not folder.is_dir():
        return []
    paths = [
        p for p in folder.iterdir()
        if p.is_file() and p.name.startswith("events.log.") and not p.name.endswith(".copying")
    ]
    return sorted(paths, key=lambda p: p.name)


def _tail_bytes(data: bytes, keep_bytes: int) -> bytes:
    if keep_bytes <= 0 or len(data) <= keep_bytes:
        return data
    chunk = data[-keep_bytes:]
    nl = chunk.find(b"\n")
    if nl >= 0:
        return chunk[nl + 1 :]
    return chunk


def _read_tail_from_path(path: Path, keep_bytes: int) -> bytes:
    size = path.stat().st_size
    with path.open("rb") as fh:
        if size > keep_bytes + 4096:
            fh.seek(max(0, size - keep_bytes - 4096))
        return _tail_bytes(fh.read(), keep_bytes)


def maybe_rotate(
    queue: Path,
    now: dt.datetime | None = None,
    min_bytes: int = DEFAULT_MIN_BYTES,
    keep_bytes: int = DEFAULT_KEEP_BYTES,
    cooldown_sec: int = COOLDOWN_SEC,
    force: bool = False,
) -> dict:
    """Rotate events.log if it is over min_bytes (or force=True).

    Returns a result dict with action=skipped|rotated|error and details.
    """
    queue = Path(queue)
    live = live_path(queue)
    state = queue / "state"
    try:
        state.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        return {"action": "error", "reason": f"state dir: {error}"}
    if not live.is_file():
        return {"action": "skipped", "reason": "missing"}
    try:
        size = live.stat().st_size
    except OSError as error:
        return {"action": "error", "reason": str(error)}
    if not force and size < min_bytes:
        return {"action": "skipped", "reason": "small", "size": size, "min_bytes": min_bytes}
    stamp_path = state / STAMP_NAME
    when = now_et(now)
    if not force and cooldown_sec > 0 and stamp_path.is_file():
        try:
            age = when.timestamp() - stamp_path.stat().st_mtime
            if age < cooldown_sec:
                return {"action": "skipped", "reason": "cooldown", "age_sec": int(age), "size": size}
        except OSError:
            pass
    dest_dir = archive_dir(queue)
    dest_dir.mkdir(parents=True, exist_ok=True)
    lock_path = state / LOCK_NAME
    lock_fh = lock_path.open("a+")
    try:
        fcntl.flock(lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_fh.close()
        return {"action": "skipped", "reason": "locked", "size": size}
    try:
        # Recheck under the lock.
        size = live.stat().st_size
        if not force and size < min_bytes:
            return {"action": "skipped", "reason": "small", "size": size, "min_bytes": min_bytes}
        stamp = when.strftime("%Y%m%d-%H%M%S")
        raw = dest_dir / f"events.log.{stamp}"
        # If a writer creates a new events.log in the rename gap, keep those lines.
        live.rename(raw)
        gap_lines = b""
        if live.exists():
            try:
                gap_lines = live.read_bytes()
            except OSError:
                gap_lines = b""
        tail = _read_tail_from_path(raw, keep_bytes)
        payload = tail + gap_lines
        tmp = live.with_name(live.name + ".rotate-tmp")
        with tmp.open("wb") as fh:
            fh.write(payload)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, live)
        gz = Path(str(raw) + ".gz")
        with raw.open("rb") as src, gzip.open(gz, "wb") as dest:
            shutil.copyfileobj(src, dest, length=1024 * 1024)
        raw.unlink()
        try:
            stamp_path.write_text(when.strftime("%Y-%m-%d %H:%M:%S ET") + "\n", encoding="utf-8")
        except OSError:
            pass
        return {
            "action": "rotated",
            "archive": str(gz),
            "old_size": size,
            "tail_size": len(payload),
            "archive_size": gz.stat().st_size,
        }
    except Exception as error:  # noqa: BLE001
        return {"action": "error", "reason": f"{type(error).__name__}: {error}"}
    finally:
        try:
            fcntl.flock(lock_fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        lock_fh.close()


def read_window_lines(queue: Path, start: dt.datetime, end: dt.datetime) -> list[str]:
    """Lines in [start, end] from the live log and newer-first archives."""
    import re

    start_n = start.replace(tzinfo=None)
    end_n = end.replace(tzinfo=None)
    ts_re = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")
    paths = archived_logs(queue) + [live_path(queue)]
    out: list[str] = []
    for path in paths:
        if not path.is_file():
            continue
        try:
            if path.suffix == ".gz":
                with gzip.open(path, "rt", encoding="utf-8", errors="replace") as fh:
                    lines = fh.readlines()
            else:
                lines = path.read_text(encoding="utf-8", errors="replace").splitlines(keepends=True)
        except OSError:
            continue
        for line in lines:
            raw = line if isinstance(line, str) else line.decode("utf-8", "replace")
            match = ts_re.match(raw)
            if not match:
                continue
            try:
                ts = dt.datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
            except ValueError:
                continue
            if start_n <= ts <= end_n:
                out.append(raw.rstrip("\n"))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Rotate events.log when it grows too large")
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--min-bytes", type=int, default=DEFAULT_MIN_BYTES)
    ap.add_argument("--keep-bytes", type=int, default=DEFAULT_KEEP_BYTES)
    args = ap.parse_args(argv)
    result = maybe_rotate(
        Path(args.queue),
        min_bytes=args.min_bytes,
        keep_bytes=args.keep_bytes,
        force=args.force,
    )
    print(
        f"events-log-rotate action={result.get('action')} "
        + " ".join(f"{k}={v}" for k, v in result.items() if k != "action")
    )
    return 0 if result.get("action") in {"rotated", "skipped"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
