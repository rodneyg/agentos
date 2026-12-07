#!/usr/bin/env python3
"""Verify the Dots handoff stops looping after three deferrals."""
import importlib.util
import sys
import os
import tempfile
from pathlib import Path

sys.path.insert(0, "/Users/exampleowner/agent-queue/tools")
TASK_TMPDIR = Path(os.environ.get("T994_TMPDIR", Path.cwd()))
import handoff_runner as hr


def run():
    with tempfile.TemporaryDirectory(dir=TASK_TMPDIR) as td:
        root = Path(td) / "ticket"
        root.mkdir()
        results = []
        for i in range(1, 4):
            attempt = root / f"attempt-1.d{i}"
            attempt.mkdir()
            results.append(hr.defer(attempt, "T-TEST", "dots", "Desktop busy.", "desktop idle"))
        assert results == [75, 75, 0], results
        d = root / "attempt-1.d3"
        result = (d / "RESULT.md").read_text()
        batch = (d / "batch.json").read_text()
        assert (root / "HANDOFF_DEFER_COUNT").read_text().strip() == "3"
        assert result.startswith("STATUS: BLOCKED\n")
        assert "Defer cap reached after 3 deferrals." in result
        assert '"status": "blocked"' in batch
        assert '"deferrals": 3' in batch
        assert "Agent busy" not in result
    print("PASS: third defer is surfaced and terminal")


if __name__ == "__main__":
    run()
