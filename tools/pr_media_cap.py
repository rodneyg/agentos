#!/usr/bin/env python3
"""Size cap for PR media capture work directories.

Keep raw intermediates (browser profiles, frame dumps, npm caches, clones)
at or under MAX_RAW_GIB. Final clips and screenshots in evidence/ are kept.
Call this from a capture job after each PR, or at the end of a run:

  python3 ~/agent-queue/tools/pr_media_cap.py --dir "$WORKDIR" --max-gib 2
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

MAX_RAW_GIB = 2.0
KEEP_DIRS = {"evidence", "screenshots"}
TRIM_EXACT = {
    "npm-cache",
    "pnpm-cache",
    "yarn-cache",
    "node_modules",
    ".next",
    "pip-cache",
    "phantom-venv",
    ".venv",
    "tmp",
}
TRIM_PREFIXES = ("frames-", "capture.", "playwright", "pw-", "tmp.")
TRIM_SUFFIXES = ("-frames",)


def dir_size_bytes(path: Path) -> int:
    try:
        out = subprocess.check_output(["du", "-sk", str(path)], stderr=subprocess.DEVNULL)
        return int(out.split()[0]) * 1024
    except (subprocess.CalledProcessError, ValueError, OSError):
        return 0


def is_trim_dir(path: Path) -> bool:
    name = path.name
    if name in KEEP_DIRS:
        return False
    if name in TRIM_EXACT:
        return True
    if name.startswith(TRIM_PREFIXES) or name.endswith(TRIM_SUFFIXES):
        return True
    # Chromium / Playwright profile dirs are often random or named after a PR.
    for marker in ("Default", "Crashpad", "DevToolsActivePort", "QuotaManager"):
        if (path / marker).exists():
            return True
    return False


def enforce(work_dir: Path, max_gib: float, dry_run: bool) -> int:
    if not work_dir.is_dir():
        print(f"not a directory: {work_dir}", file=sys.stderr)
        return 2
    before = dir_size_bytes(work_dir)
    removed = []
    if before / (1024 ** 3) > max_gib:
        for child in list(work_dir.iterdir()):
            if not child.is_dir() or child.name in KEEP_DIRS:
                continue
            if not is_trim_dir(child):
                continue
            size = dir_size_bytes(child)
            removed.append((child, size))
            if not dry_run:
                shutil.rmtree(child, ignore_errors=True)
    after = dir_size_bytes(work_dir) if not dry_run else before - sum(s for _, s in removed)
    print(
        f"work_dir={work_dir} before_gib={before / (1024 ** 3):.2f} "
        f"after_gib={after / (1024 ** 3):.2f} cap_gib={max_gib:.2f} "
        f"trimmed={len(removed)}"
    )
    for path, size in removed:
        print(f"  trimmed {path} ({size / (1024 ** 3):.2f} GiB)")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Enforce the PR media raw-capture size cap")
    parser.add_argument("--dir", required=True, help="Capture work directory")
    parser.add_argument("--max-gib", type=float, default=MAX_RAW_GIB)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    return enforce(Path(os.path.expanduser(args.dir)), args.max_gib, args.dry_run)


if __name__ == "__main__":
    sys.exit(main())
