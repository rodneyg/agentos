#!/usr/bin/env python3
"""Tests for never_index markers on agent roots and clone hooks."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import never_index  # noqa: E402
import prefetch_repo  # noqa: E402


class NeverIndexTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        os.environ[never_index.HOME_ENV] = str(self.home)

    def test_mark_path_creates_marker_once(self):
        root = self.home / "code-vouch-test"
        root.mkdir()
        self.assertTrue(never_index.mark_path(root))
        self.assertTrue((root / ".metadata_never_index").is_file())
        self.assertFalse(never_index.mark_path(root))

    def test_apply_markers_covers_code_queue_and_hatchet(self):
        (self.home / "code-phantom-demo").mkdir()
        (self.home / "agent-queue").mkdir()
        (self.home / "hatchet-eval-1120").mkdir()
        (self.home / "dots-jobs").mkdir()
        (self.home / "Documents").mkdir()
        (self.home / "T-100-finished").mkdir()
        result = never_index.apply_markers(self.home)
        names = {Path(p).name for p in result["created"]}
        self.assertIn("code-phantom-demo", names)
        self.assertIn("agent-queue", names)
        self.assertIn("hatchet-eval-1120", names)
        self.assertIn("dots-jobs", names)
        self.assertIn("T-100-finished", names)
        self.assertNotIn("Documents", names)
        # Documents must stay unmarked
        self.assertFalse((self.home / "Documents" / ".metadata_never_index").exists())

    def test_safe_clone_drops_marker_on_new_and_reused_repo(self):
        dest = self.home / "task" / "repo"
        dest.parent.mkdir()

        def runner(cmd, timeout=180):
            dest.mkdir(parents=True, exist_ok=True)
            (dest / ".git").mkdir(exist_ok=True)
            return "ok"

        status = prefetch_repo.safe_clone("rodneyg/vouch", dest, runner=runner)
        self.assertEqual(status, "cloned")
        self.assertTrue((dest / ".metadata_never_index").is_file())
        # reuse path also ensures the marker
        (dest / ".metadata_never_index").unlink()
        status = prefetch_repo.safe_clone("rodneyg/vouch", dest, runner=runner)
        self.assertEqual(status, "reused")
        self.assertTrue((dest / ".metadata_never_index").is_file())

    def test_apply_markers_covers_queue_ticket_trees(self):
        q = self.home / "agent-queue"
        for name in (
            "next-queue", "failed", "canceled", "work", "headless",
            "tickets", "old-tickets",
        ):
            (q / name).mkdir(parents=True, exist_ok=True)
        (q / "staging-1129-test").mkdir()
        (q / "tickets-held-for-T-1").mkdir()
        (q / "T-999-queue-work").mkdir()
        (q / "docs").mkdir()
        result = never_index.apply_markers(self.home)
        created = {Path(p) for p in result["created"]}
        for name in (
            "next-queue", "failed", "canceled", "work", "headless",
            "tickets", "old-tickets", "staging-1129-test",
            "tickets-held-for-T-1", "T-999-queue-work",
        ):
            self.assertIn(q / name, created, name)
            self.assertTrue((q / name / ".metadata_never_index").is_file(), name)
        self.assertFalse((q / "docs" / ".metadata_never_index").exists())


if __name__ == "__main__":
    unittest.main()
