#!/usr/bin/env python3
"""Focused regressions for pullforward input dependency filtering."""
import datetime as dt
import importlib.util
import sys
import os
import tempfile
from pathlib import Path

TOOLS = Path("/Users/exampleowner/agent-queue/tools")
TASK_TMPDIR = Path(os.environ.get("T994_TMPDIR", Path.cwd()))
sys.path.insert(0, str(TOOLS))
import headless_guard as hg


def task(root, name, body, when):
    p = root / "ready" / name
    p.mkdir(parents=True)
    (p / "TASK.md").write_text(f"Board row: {"-".join(name.split("-")[:2])}\n" + body)
    (p / "LANE").write_text("headless\n")
    (p / "NOT_BEFORE").write_text(when.strftime("%Y-%m-%d %H:%M") + "\n")
    (p / "APPROVED").write_text(f"Approved by: Example Owner\nApproved at: {when.strftime('%Y-%m-%d %H:%M')}\nBoard row: {"-".join(name.split("-")[:2])}\n")
    (p / "VERIFY.sh").write_text("#!/bin/bash\nexit 0\n")
    (p / "VERIFY.sh").chmod(0o755)
    (p / "VALUE").write_text("C\n")
    return p


def run():
    with tempfile.TemporaryDirectory(dir=TASK_TMPDIR) as td:
        q = Path(td) / "agent-queue"
        (q / "ready").mkdir(parents=True)
        (q / "dispatch" / "claimed").mkdir(parents=True)
        now = dt.datetime.now()
        later = now + dt.timedelta(hours=4)
        missing = task(q, "T-22303-fact-check", "Board row: T-22303\nInputs: /Users/exampleowner/agent-queue/muse-out/2026-12-02/*.md from T-22302. Read them before fact checking.", later)
        chosen = hg.pull_forward(q, {"paused": False, "free": 1, "eligible": 0, "live": 0, "cloud_cap": 0, "cloud_live": 0, "cloud_waiting": []}, lambda *a: None, True)
        assert missing.name not in chosen, chosen

    with tempfile.TemporaryDirectory(dir=TASK_TMPDIR) as td:
        q = Path(td) / "agent-queue"
        (q / "ready").mkdir(parents=True)
        (q / "dispatch" / "claimed").mkdir(parents=True)
        now = dt.datetime.now()
        upstream = task(q, "T-22302-muse-collector", "Board row: T-22302\nCollect evidence.", now + dt.timedelta(hours=5))
        downstream = task(q, "T-22303-fact-check", "Board row: T-22303\nWait for T-22302-muse-collector evidence before fact checking.", now + dt.timedelta(hours=4))
        chosen = hg.pull_forward(q, {"paused": False, "free": 1, "eligible": 0, "live": 0, "cloud_cap": 0, "cloud_live": 0, "cloud_waiting": []}, lambda *a: None, True)
        assert downstream.name not in chosen, chosen

    with tempfile.TemporaryDirectory(dir=TASK_TMPDIR) as td:
        q = Path(td) / "agent-queue"
        (q / "ready").mkdir(parents=True)
        (q / "dispatch" / "claimed").mkdir(parents=True)
        candidate = task(q, "T-991-independent", "Board row: T-991\nRun a self-contained static check.", dt.datetime.now() + dt.timedelta(hours=4))
        chosen = hg.pull_forward(q, {"paused": False, "free": 1, "eligible": 0, "live": 0, "cloud_cap": 0, "cloud_live": 0, "cloud_waiting": []}, lambda *a: None, True)
        assert candidate.name.split("-")[0] + "-" + candidate.name.split("-")[1] in chosen, chosen
    print("PASS: missing input and later upstream skipped; independent work pulled forward")


if __name__ == "__main__":
    run()
