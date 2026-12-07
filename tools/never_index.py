#!/usr/bin/env python3
"""Keep Spotlight out of agent work roots via .metadata_never_index.

Nov 20 2026 evening: marking only ~/T-* was not enough. Spotlight kept
indexing ~/code-* clones (~54 GiB), ~/agent-queue, hatchet-eval, and
dots-* job dirs, which kept mds_stores and mdworker busy. This helper
drops the marker on those roots and is called from clone/worktree
helpers and from disk_cleanup / watchdog so new dirs get marked too.
"""
from __future__ import annotations

import argparse
import re
import os
from pathlib import Path

MARKER = ".metadata_never_index"

HOME_ENV = "NEVER_INDEX_HOME"


def home() -> Path:
    return Path(os.environ.get(HOME_ENV, str(Path.home())))


def mark_path(path: Path | str) -> bool:
    """Create .metadata_never_index in path. Returns True if it was missing."""
    root = Path(path)
    if not root.is_dir():
        return False
    marker = root / MARKER
    if marker.exists():
        return False
    try:
        marker.touch()
        return True
    except OSError:
        return False


AGENT_PREFIXES = (
    "T-", "code-", "dots-", "imsg-", "cloud-", "work-", "agent-", "codex-",
    "apply-", "approval-", "dispatch-", "demo-", "bto-", "aicamp-", "hatchet-",
    "COS-", "LI-", "dwyw", "gemini-", "safedose-", "safe-", "vouch-",
    "screenhawk-", "phantom-", "offer-", "connector-", "capacity-",
)
AGENT_EXACT = {
    "agent-queue",
    "hatchet-eval-1120",
    "dots-jobs",
    "dots-jobs2",
    "dots-jobs4",
    "dots-task3",
    "agent-browser",
    "cxshots",
    "codex-hq",
    "agent-os",
    "agent-os-build",
    "agent-os-readme",
}
# User folders that must stay Spotlight-visible.
NEVER_MARK_NAMES = {
    "Applications", "Desktop", "Developer", "Documents", "Downloads",
    "Library", "Movies", "Music", "Pictures", "Public", "Work",
}
# Dated one-off work folders: beehiiv-stats-1116, battery-guide-1116b, etc.
_DATED_WORK_RE = re.compile(r"-(?:11|12)\d{2}[a-z]?$")
_TURN_RE = re.compile(r"-t\d+u$", re.I)
# Ticket trees requested 2026-11-29, plus existing high-churn dirs.
# running/done/attempts may not exist yet; listed so a later apply marks them.
QUEUE_TICKET_TREES = (
    "ready", "next-queue", "running", "done", "parked", "attempts", "tmp",
    "failed", "canceled", "cancelled", "completed", "held", "work", "headless",
    "tickets", "old-tickets", "candidate",
)
QUEUE_HIGH_CHURN = (
    "tmp", "profiles", "state", "projects", "scratch", "logs", "dispatch", "archive",
    "completed", "parked", "ready", "superseded", "lab", "media",
)
# Top-level queue folders that hold ticket work but are not in the named lists.
QUEUE_CHILD_PREFIXES = ("T-", "tickets-", "staging", "tmp")
HOME_HIGH_CHURN = (".codex", ".npm", ".cache", ".local")


def is_agent_root(path: Path) -> bool:
    name = path.name
    if name in NEVER_MARK_NAMES:
        return False
    if name.startswith(AGENT_PREFIXES):
        return True
    if name in AGENT_EXACT:
        return True
    if _DATED_WORK_RE.search(name) or _TURN_RE.search(name):
        return True
    return False


def iter_agent_roots(base: Path | None = None) -> list[Path]:
    base = Path(base) if base is not None else home()
    roots: list[Path] = []
    try:
        entries = list(base.iterdir())
    except OSError:
        return roots
    for path in entries:
        if path.is_dir() and not path.is_symlink() and is_agent_root(path):
            roots.append(path)
    queue = base / "agent-queue"
    if queue.is_dir():
        seen: set[Path] = set()
        named: list[str] = []
        for sub in (*QUEUE_TICKET_TREES, *QUEUE_HIGH_CHURN):
            if sub not in named:
                named.append(sub)
        for sub in named:
            folder = queue / sub
            if folder in seen:
                continue
            if folder.is_dir() and not folder.is_symlink():
                roots.append(folder)
                seen.add(folder)
                try:
                    for child in folder.iterdir():
                        if child.is_dir() and not child.is_symlink() and child not in seen:
                            roots.append(child)
                            seen.add(child)
                except OSError:
                    pass
        try:
            for child in queue.iterdir():
                if not child.is_dir() or child.is_symlink() or child in seen:
                    continue
                if child.name.startswith(QUEUE_CHILD_PREFIXES):
                    roots.append(child)
                    seen.add(child)
        except OSError:
            pass
    for rel in HOME_HIGH_CHURN:
        folder = base / rel
        if folder.is_dir() and not folder.is_symlink():
            roots.append(folder)
    return roots


def apply_markers(base: Path | None = None) -> dict:
    created = []
    skipped = []
    for path in iter_agent_roots(base):
        if mark_path(path):
            created.append(str(path))
        else:
            if (Path(path) / MARKER).exists():
                skipped.append(str(path))
    return {"created": created, "already": skipped, "total": len(created) + len(skipped)}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Mark agent work roots so Spotlight skips them")
    parser.add_argument("--apply", action="store_true", help="Touch markers on known agent roots")
    parser.add_argument("--home", default="", help="Override home (tests)")
    args = parser.parse_args(argv)
    if args.home:
        os.environ[HOME_ENV] = args.home
    if args.apply:
        try:
            import sendwindow_quiet as _sw
            if _sw.in_quiet_window():
                print("never_index skipped: sendwindow quiet 5:45-7:30 ET")
                return 0
        except Exception:
            pass
        result = apply_markers()
        print(
            f"never_index created={len(result['created'])} "
            f"already={len(result['already'])} total={result['total']}"
        )
        for path in result["created"]:
            print(f"  marked {path}")
        return 0
    parser.print_help()
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
