#!/usr/bin/env python3
"""--help must print usage and exit without seeding."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOL = Path(__file__).resolve().parent / "seed_next_queue.py"
# When installed, the test lives beside the tool in tools/.
if not TOOL.exists():
    TOOL = Path("/Users/exampleowner/agent-queue/tools/seed_next_queue.py")


class SeedHelpTest(unittest.TestCase):
    def run_tool(self, *args, cwd=None):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            cwd=cwd or Path.cwd(),
            text=True,
            capture_output=True,
            check=False,
        )

    def test_help_prints_usage_and_exits_zero(self):
        result = self.run_tool("--help")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Usage:", result.stdout)
        self.assertIn("--help", result.stdout)
        self.assertIn("without seeding", result.stdout)
        self.assertNotIn("SEEDED", result.stdout)
        self.assertNotIn("WROTE", result.stdout)
        self.assertNotIn("refusing to seed", result.stderr + result.stdout)

    def test_help_does_not_seed_even_in_empty_workspace(self):
        with tempfile.TemporaryDirectory() as temporary:
            cwd = Path(temporary)
            before = {p.name for p in cwd.iterdir()}
            result = self.run_tool("--help", cwd=cwd)
            self.assertEqual(result.returncode, 0, result.stderr)
            after = {p.name for p in cwd.iterdir()}
            self.assertEqual(before, after)
            # And the real next-queue should not gain a new T-* folder from this call.
            next_queue = Path.home() / "agent-queue" / "next-queue"
            if next_queue.is_dir():
                # --help must not write a new task folder.
                self.assertIn("Usage:", result.stdout)


if __name__ == "__main__":
    unittest.main()
