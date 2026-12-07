#!/usr/bin/env python3
"""Fail if VERIFY.sh was rewritten mid-run away from the sealed approved copy (PM-013)."""
from __future__ import annotations

import sys
from pathlib import Path


def check(task_dir) -> list[str]:
    d = Path(task_dir)
    script = d / "VERIFY.sh"
    sealed = d / "VERIFY.sh.sealed"
    if not script.is_file() or not sealed.is_file():
        return []
    try:
        a = script.read_bytes()
        b = sealed.read_bytes()
    except OSError as e:
        return [f"VERIFY.sh unreadable: {e}"]
    if a != b:
        return ["VERIFY.sh differs from VERIFY.sh.sealed (rewritten mid-run)"]
    return []


if __name__ == "__main__":
    d = sys.argv[1] if len(sys.argv) > 1 else "."
    fails = check(d)
    for f in fails:
        print("FAIL", f)
    if fails:
        sys.exit(1)
    print("PASS verify script matches sealed copy or no seal present")
