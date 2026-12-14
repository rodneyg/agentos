import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.compat import export_legacy


class CompatibilityExportTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.source = self.root / ".agentos"
        (self.source / "tickets").mkdir(parents=True)
        (self.source / "breaker").mkdir()
        (self.source / "approvals" / "items").mkdir(parents=True)
        (self.source / "tickets" / "T-1.json").write_text(json.dumps({
            "id": "T-1", "title": "Example", "kind": "task", "lane": "default",
            "state": "queued", "created": "2026-12-14T05:00:00-05:00",
            "updated": "2026-12-14T05:01:00-05:00", "attempts": 1,
            "prompt": "PRIVATE PROMPT", "meta": {"private": "PRIVATE META"},
        }))
        (self.source / "breaker" / "default.json").write_text(json.dumps({
            "state": "closed", "consecutive_failures": 0, "trips": 0,
            "private": "PRIVATE BREAKER DATA",
        }))
        (self.source / "approvals" / "items" / "O-secret.json").write_text(
            '{"to":"private@example.com","body":"PRIVATE APPROVAL"}')
        (self.source / "private.json").write_text('{"secret":"PRIVATE CONFIG"}')
        fixture = Path(__file__).parent / "fixtures" / "legacy_dashboard" / "excluded-outcomes.jsonl"
        (self.source / "outcomes.jsonl").write_bytes(fixture.read_bytes())
        (self.source / "notes.txt").write_text("not exported")
        self.output = self.root / "state"

    def tearDown(self):
        self.temp.cleanup()

    def test_exports_allowlisted_files_with_golden_bytes_and_no_private_data(self):
        result = export_legacy(self.source, self.output)
        self.assertEqual(set(result), {"tickets/T-1.json", "breaker/default.json"})
        golden = Path(__file__).parent / "fixtures" / "legacy_dashboard"
        for relative in ("tickets/T-1.json", "breaker/default.json"):
            self.assertEqual((self.output / relative).read_bytes(), (golden / relative).read_bytes())
        output = "".join(path.read_text() for path in map(Path, result.values()))
        for secret in ("PRIVATE PROMPT", "PRIVATE META", "PRIVATE BREAKER DATA",
                       "PRIVATE APPROVAL", "private@example.com", "PRIVATE CONFIG"):
            self.assertNotIn(secret, output)
        self.assertFalse((self.output / "approvals").exists())
        self.assertFalse((self.output / "private.json").exists())
        self.assertFalse((self.output / "outcomes.jsonl").exists())
        self.assertFalse((self.output / "notes.txt").exists())

    def test_skips_symlinked_state_files(self):
        outside = self.root / "outside.json"
        outside.write_text('{"id":"T-2","title":"outside","state":"queued"}')
        (self.source / "tickets" / "T-2.json").symlink_to(outside)
        result = export_legacy(self.source, self.output)
        self.assertNotIn("tickets/T-2.json", result)

    def test_missing_source_raises_with_path_and_original_cause(self):
        source = self.root / ".agentos-missing"
        with self.assertRaisesRegex(RuntimeError, str(source)) as caught:
            export_legacy(source, self.output)
        self.assertIsInstance(caught.exception.__cause__, OSError)

    def test_unreadable_directory_raises_with_path_and_original_cause(self):
        with mock.patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
            with self.assertRaisesRegex(RuntimeError, str(self.source)) as caught:
                export_legacy(self.source, self.output)
        self.assertIsInstance(caught.exception.__cause__, PermissionError)

    def test_unreadable_state_file_raises_with_path_and_original_cause(self):
        source_file = (self.source / "tickets" / "T-1.json").resolve()
        original_read_text = Path.read_text

        def read_text(path, *args, **kwargs):
            if path == source_file:
                raise PermissionError("denied")
            return original_read_text(path, *args, **kwargs)

        with mock.patch.object(Path, "read_text", read_text):
            with self.assertRaisesRegex(RuntimeError, str(source_file)) as caught:
                export_legacy(self.source, self.output)
        self.assertIsInstance(caught.exception.__cause__, PermissionError)

    def test_refuses_output_inside_source(self):
        with self.assertRaisesRegex(ValueError, "outside the AgentOS state directory"):
            export_legacy(self.source, self.source / "legacy")


if __name__ == "__main__":
    unittest.main()
