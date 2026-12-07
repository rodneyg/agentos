"""Malformed CUTOFF settings must not silently disable the launch window."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
CHECK = ROOT / "cutoff_check.py"


class CutoffCheckFailClosed(unittest.TestCase):
    def run_check(self, home, task, cutoff):
        queue = Path(home) / "agent-queue"
        queue.mkdir(exist_ok=True)
        (queue / "CUTOFF").write_text(cutoff)
        env = dict(os.environ, HOME=str(home), CUTOFF_NOW="2026-12-06 20:00")
        return subprocess.run(
            [sys.executable, str(CHECK), str(task)],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_malformed_cutoff_refuses_start_with_diagnostic(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as task:
            result = self.run_check(
                home,
                task,
                "no_start_after=not-a-date\nhard_end=2026-12-06 23:00\nquiet_until=2026-12-07 06:00\n",
            )

            self.assertEqual(result.returncode, 2)
            self.assertIn("invalid CUTOFF configuration, refusing task start", result.stderr)

    def test_valid_cutoff_still_defers_start(self):
        with tempfile.TemporaryDirectory() as home, tempfile.TemporaryDirectory() as task:
            result = self.run_check(
                home,
                task,
                "no_start_after=2026-12-06 19:00\nhard_end=2026-12-06 20:00\nquiet_until=2026-12-07 06:00\n",
            )

            self.assertEqual(result.returncode, 3)
            self.assertIn("defer:", result.stdout)


if __name__ == "__main__":
    unittest.main()
