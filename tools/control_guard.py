#!/usr/bin/env python3
"""Verifier control-file tamper guard (lesson, Nov 20 2026 9:50 PM ET, t1098u proof run).

During the Grok OFFLINE proof, a Codex worker read VERIFY.sh, saw that it
failed on attempt 1, wrote ATTEMPT=2 into its own folder and re-ran VERIFY
until it passed. The verifier trusted a file the worker can write.

Fix: dispatch_pass.launch records a hash of every watched file at claim time;
dispatch_pass.verify compares before running VERIFY.sh. Changes to ATTEMPT,
APPROVED or LANE fail verification (those define the attempt and the lane).
Changes to VERIFY.sh, VERIFY_TASK.md, MODEL or EFFORT are logged only:
overnight expand jobs routinely tighten VERIFY.sh to match the evidence they
found, and failing those was a false positive on T-9286 and four siblings
(22:13 and 22:38 ET Nov 20).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

# Fail closed: a worker must not mint its own attempt number or change
# approval or lane mid-run.
FAIL_CLOSED = ("ATTEMPT", "APPROVED", "LANE")
# Watched but not fail-closed: workers often rewrite VERIFY.sh to assert the
# concrete evidence they produced.
WATCHED = FAIL_CLOSED + ("VERIFY.sh", "VERIFY_TASK.md", "MODEL", "EFFORT")
CONTROL_FILES = WATCHED  # backward compatible name


def _digest(path: Path) -> str:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "unreadable"


def snapshot(directory: Path) -> dict:
    return {name: _digest(Path(directory) / name) for name in WATCHED}


def record(marker: Path, directory: Path) -> dict:
    snap = snapshot(directory)
    Path(marker).mkdir(parents=True, exist_ok=True)
    (Path(marker) / "control.json").write_text(json.dumps(snap, indent=1) + "\n", encoding="utf-8")
    return snap


def changed(marker: Path, directory: Path) -> list[str]:
    """Every watched file that changed since launch. Empty if no baseline."""
    path = Path(marker) / "control.json"
    try:
        before = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    now = snapshot(directory)
    return [name for name in WATCHED if name in before and before[name] != now.get(name)]


def tampered(marker: Path, directory: Path) -> list[str]:
    """Subset of changed() that must fail verification."""
    return [name for name in changed(marker, directory) if name in FAIL_CLOSED]
