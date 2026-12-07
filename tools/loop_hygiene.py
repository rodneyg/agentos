#!/usr/bin/env python3
"""t1592u: keep the Mini loop routing, parking, and slot refill honest.

- A ticket that needs the real screen or a signed-in browser is rerouted off
  headless/cloud/gemini/claude onto LANE=screen or LANE=browser-parallel.
- Tickets that cannot launch (permanent lint/contract errors) are parked with
  a reason instead of sitting in ready/ and spamming dispatch-lint-failed.
- After jobs finish, free slots may be refilled up to the existing cap, never
  above it, and never by starting a screen job (that lane may already be in
  use for a GUI test).
"""
from __future__ import annotations

import datetime as dt
import shutil
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in __import__("sys").path:
    __import__("sys").path.insert(0, str(HERE))

import stage_lint

NO_GUI_LANES = {"headless", "cloud", "gemini", "claude"}
SCREEN_LANE = "screen"
BROWSER_LANE = "browser-parallel"


def current_lane(folder) -> str:
    p = Path(folder) / "LANE"
    try:
        return p.read_text(errors="replace").strip()
    except OSError:
        return ""


def required_capability_lane(folder) -> str | None:
    """Return the lane a ticket must use, or None if no screen/browser requirement."""
    folder = Path(folder)
    task = ""
    try:
        task = (folder / "TASK.md").read_text(errors="replace")
    except OSError:
        pass
    if stage_lint.requires_screen(folder, task):
        return SCREEN_LANE
    if stage_lint.requires_browser(folder, task):
        return BROWSER_LANE
    return None


def reroute_misrouted(folder) -> tuple[str, str] | None:
    """If LANE cannot run the required capability, rewrite it. Keep LANE.original.

    Returns (old, new) when a change was written, else None.
    """
    folder = Path(folder)
    need = required_capability_lane(folder)
    if not need:
        return None
    old = current_lane(folder)
    if old == need:
        return None
    if old not in NO_GUI_LANES:
        # Already on screen or browser-parallel (or unknown). Do not fight a valid GUI lane.
        return None
    orig = folder / "LANE.original"
    try:
        if not orig.exists():
            orig.write_text(old + "\n", encoding="utf-8")
        (folder / "LANE").write_text(need + "\n", encoding="utf-8")
        note = folder / "REROUTE.md"
        stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ET")
        line = f"{stamp}: loop_hygiene rerouted LANE {old} -> {need} so the ticket can use the required capability.\n"
        prev = note.read_text(errors="replace") if note.exists() else ""
        note.write_text(prev + line, encoding="utf-8")
    except OSError:
        return None
    return (old, need)


def is_blocked_unlaunchable(issues) -> bool:
    """True when remaining lint issues mean the ticket cannot launch and should be parked."""
    if not issues:
        return False
    text = " | ".join(str(x) for x in issues)
    markers = (
        "VERIFY.sh missing",
        "LANE invalid",
        "folder has no T-ID",
        "APPROVED must have exactly three lines",
        "APPROVED timestamp invalid",
        "APPROVED Board row does not match",
        "TASK.md Board row missing",
        "APPROVED Approved at missing",
        "APPROVED missing",
    )
    return any(m.lower() in text.lower() for m in markers)


def park_blocked(queue, folder, issues) -> Path | None:
    """Move an unlaunchable ready ticket into parked/ with PARKED.md. None if not moved."""
    queue = Path(queue)
    folder = Path(folder)
    if not folder.is_dir():
        return None
    if not is_blocked_unlaunchable(issues):
        return None
    dest_dir = queue / "parked"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / folder.name
    if dest.exists():
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = dest_dir / f"{folder.name}.parked-{stamp}"
    reason = folder / "PARKED.md"
    stamp = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S ET")
    body = (
        f"Parked {stamp} by loop_hygiene: the ticket could not be launched.\n"
        "Issues:\n- " + "\n- ".join(str(x) for x in issues) + "\n"
        "Unpark by fixing the contract (TASK.md, APPROVED, VERIFY.sh, LANE) and moving this folder back to ready/.\n"
    )
    try:
        reason.write_text(body, encoding="utf-8")
        shutil.move(str(folder), str(dest))
    except OSError:
        return None
    return dest


def freed_slot_count(live, cap) -> int:
    """How many new jobs may start without raising the configured cap."""
    try:
        live_n = max(0, int(live))
        cap_n = max(0, int(cap))
    except (TypeError, ValueError):
        return 0
    return max(0, cap_n - live_n)


def may_refill_lane(lane: str) -> bool:
    """Refill never starts a screen job (protects an in-progress GUI / DWYW test)."""
    return (lane or "").strip() not in {SCREEN_LANE, ""}
