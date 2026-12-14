import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _base import ROOT
from core.legacy_export import export_legacy


class LegacyExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentos-legacy-export-"))
        self.source = self.tmp / ".agentos"
        (self.source / "tickets").mkdir(parents=True)
        (self.source / "breaker").mkdir()
        self.dest = self.tmp / "legacy"
        (self.source / "tickets" / "T-1.json").write_text(json.dumps({
            "id": "T-1", "title": "Example task", "kind": "task", "lane": "default",
            "state": "done", "created": "2026-12-14T05:00:00-05:00",
            "updated": "2026-12-14T05:01:00-05:00", "attempts": 1,
            "prompt": "PRIVATE PROMPT", "playbook": "private.md", "meta": {"secret": "PRIVATE META"},
            "history": [{"reason": "PRIVATE HISTORY"}],
        }))
        (self.source / "outcomes.jsonl").write_text(json.dumps({
            "at": "2026-12-14T05:01:00-05:00", "ticket": "T-1", "lane": "default",
            "runner": "mock", "verdict": "PASS", "state": "done",
            "reasons": ["PRIVATE REASON"], "outbound": [{"body": "PRIVATE BODY"}],
        }) + "\n")
        (self.source / "breaker" / "default.json").write_text(json.dumps({
            "state": "closed", "consecutive_failures": 0, "trips": 0,
            "private": "PRIVATE BREAKER DATA",
        }))
        (self.source / "approvals").mkdir()
        (self.source / "approvals" / "items").mkdir()
        (self.source / "approvals" / "items" / "O-secret.json").write_text(
            '{"to":"private@example.com","body":"PRIVATE APPROVAL"}')

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_export_matches_golden_and_excludes_private_data(self):
        paths = export_legacy(self.source, self.dest)
        expected = ROOT / "tests" / "fixtures" / "legacy-export"
        self.assertEqual((self.dest / "tickets" / "T-1.json").read_bytes(),
                         (expected / "tickets" / "T-1.json").read_bytes())
        self.assertEqual((self.dest / "outcomes.jsonl").read_bytes(),
                         (expected / "outcomes.jsonl").read_bytes())
        self.assertEqual((self.dest / "breaker" / "default.json").read_bytes(),
                         (expected / "breaker" / "default.json").read_bytes())
        exported = "".join(path.read_text() for path in paths)
        for marker in ("PRIVATE PROMPT", "PRIVATE META", "PRIVATE HISTORY", "PRIVATE REASON",
                       "PRIVATE BODY", "PRIVATE BREAKER DATA", "private@example.com"):
            self.assertNotIn(marker, exported)
        self.assertFalse((self.dest / "approvals").exists())

    def test_missing_source_fails_with_path_and_original_cause(self):
        path = self.source / "outcomes.jsonl"
        path.unlink()
        with self.assertRaisesRegex(RuntimeError, str(path)) as caught:
            export_legacy(self.source, self.dest)
        self.assertIsInstance(caught.exception.__cause__, FileNotFoundError)

    def test_unreadable_source_fails_with_path_and_original_cause(self):
        path = self.source / "outcomes.jsonl"
        path.unlink()
        path.mkdir()
        with self.assertRaisesRegex(RuntimeError, str(path)) as caught:
            export_legacy(self.source, self.dest)
        self.assertIsInstance(caught.exception.__cause__, OSError)

    def test_destination_inside_source_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "outside AgentOS state"):
            export_legacy(self.source, self.source / "legacy")

    def test_missing_state_directory_fails_closed(self):
        missing = self.tmp / "missing"
        with self.assertRaisesRegex(RuntimeError, str(missing)):
            export_legacy(missing, self.dest)


    def test_cli_exports_to_explicit_destination(self):
        root = self.tmp / "repo"
        root.mkdir()
        import shutil
        shutil.copytree(ROOT / "core", root / "core")
        shutil.copy(ROOT / "agentos", root / "agentos")
        (root / "agentos.json").write_text(json.dumps({"state_dir": str(self.source)}))
        env = dict(os.environ, AGENTOS_ROOT=str(root))
        result = subprocess.run([sys.executable, str(root / "agentos"), "export-legacy",
                                 "--dest", str(self.dest)], env=env, capture_output=True,
                                text=True, check=True)
        self.assertIn("exported 3 dashboard files", result.stdout)
        self.assertTrue((self.dest / "tickets" / "T-1.json").exists())


if __name__ == "__main__":
    unittest.main()
