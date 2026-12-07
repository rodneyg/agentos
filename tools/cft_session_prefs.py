#!/usr/bin/env python3
"""Normalize shared CFT Preferences so a restart does not restore the last session.

Chrome treats SIGTERM / reaper stops as a crash (profile.exit_type=Crashed)
and then "continues where you left off." That refilled the shared
profiles/agent-parallel browser to ~8.7 GB within seconds (leftover Gmail
search tabs, App Store Connect, etc.).

This helper only changes two startup prefs. It does not delete profile data,
cookies, or Sessions files, and it never touches everyday Chrome.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

# Chromium SessionStartupPref (chrome/browser/prefs/session_startup_pref.cc):
#   1 = LAST (continue where you left off)
#   4 = URLS (open a specific set of pages)
#   5 = NEW_TAB
#   6 = LAST_AND_URLS
RESTORE_NEW_TAB = 5


def clear_cft_session_restore_files(prefs_path: Path | str) -> list[str]:
    """Remove Chromium session/tab restore files next to Preferences.

    Cookies, Login Data, and the rest of the profile are left in place.
    Chrome can still restore tabs from Default/Sessions even after
    exit_type is set to Normal, which is how a 'clean' restart refilled
    the shared CFT with leftover Gmail tabs.
    """
    profile_dir = Path(prefs_path).resolve().parent
    removed: list[str] = []
    names = ("Current Session", "Current Tabs", "Last Session", "Last Tabs", "Sessions_Encrypted")
    for name in names:
        path = profile_dir / name
        if path.is_file():
            path.unlink()
            removed.append(str(path))
    sessions_dir = profile_dir / "Sessions"
    if sessions_dir.is_dir():
        for path in sessions_dir.iterdir():
            if path.is_file() and (
                path.name.startswith("Session_") or path.name.startswith("Tabs_")
            ):
                path.unlink()
                removed.append(str(path))
    return removed


def normalize_cft_session_prefs(prefs_path: Path | str) -> dict:
    path = Path(prefs_path)
    data = json.loads(path.read_text())
    profile = data.setdefault("profile", {})
    session = data.setdefault("session", {})
    before = {
        "exit_type": profile.get("exit_type"),
        "restore_on_startup": session.get("restore_on_startup"),
    }
    profile["exit_type"] = "Normal"
    session["restore_on_startup"] = RESTORE_NEW_TAB
    tmp = path.with_name(path.name + ".tmp-sessionrestore")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    os.replace(tmp, path)
    removed = clear_cft_session_restore_files(path)
    return {
        "path": str(path),
        "before": before,
        "after": {"exit_type": "Normal", "restore_on_startup": RESTORE_NEW_TAB},
        "changed": before != {"exit_type": "Normal", "restore_on_startup": RESTORE_NEW_TAB},
        "removed_session_files": removed,
    }


def default_prefs_path(queue: Path | None = None) -> Path:
    root = Path(queue) if queue else Path.home() / "agent-queue"
    return root / "profiles" / "agent-parallel" / "Default" / "Preferences"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Mark shared CFT last exit as Normal and disable session restore")
    parser.add_argument("--prefs", default="")
    parser.add_argument("--queue", default="")
    args = parser.parse_args(argv)
    path = Path(args.prefs) if args.prefs else default_prefs_path(Path(args.queue) if args.queue else None)
    if not path.is_file():
        print(f"cft_session_prefs: no prefs at {path}", file=sys.stderr)
        return 1
    result = normalize_cft_session_prefs(path)
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
