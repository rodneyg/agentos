import json
import tempfile
import unittest
from pathlib import Path
from _base import ROOT
from core.legacy_export import export_legacy

class LegacyExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agentos-export-test-"))
        self.src = self.tmp / ".agentos"
        (self.src / "tickets").mkdir(parents=True)
        (self.src / "breaker").mkdir()
        (self.src / "tickets" / "T-1.json").write_text(json.dumps({"id":"T-1","title":"Example","state":"done","lane":"default","kind":"task","created":"2026-12-14T05:00:00-05:00","updated":"2026-12-14T05:01:00-05:00","attempts":1,"prompt":"PRIVATE PROMPT","meta":{"secret":"PRIVATE"}}))
        (self.src / "outcomes.jsonl").write_text(json.dumps({"at":"2026-12-14T05:01:00-05:00","ticket":"T-1","lane":"default","runner":"mock","verdict":"PASS","state":"done","reasons":["PRIVATE REASON"]})+"\n")
        (self.src / "breaker" / "default.json").write_text(json.dumps({"state":"closed","consecutive_failures":0,"trips":0,"private":"PRIVATE"}))
        (self.src / "approvals" / "items").mkdir(parents=True)
        (self.src / "approvals" / "items" / "O-secret.json").write_text('{"body":"PRIVATE BODY"}')
        self.dst = self.tmp / "legacy"
    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)
    def test_golden_and_private_fields(self):
        paths = export_legacy(self.src, self.dst)
        golden = ROOT / "tests" / "fixtures" / "legacy-export"
        for rel in ("tickets/T-1.json", "breaker/default.json"):
            self.assertEqual((self.dst / rel).read_bytes(), (golden / rel).read_bytes())
        expected = json.loads((golden / "outcomes.json").read_text())
        expected_bytes = "".join(json.dumps(row, sort_keys=True) + "\n" for row in expected).encode()
        self.assertEqual((self.dst / "outcomes.jsonl").read_bytes(), expected_bytes)
        data = "".join(p.read_text() for p in paths)
        for secret in ("PRIVATE PROMPT", "PRIVATE", "PRIVATE REASON", "PRIVATE BODY"):
            self.assertNotIn(secret, data)
        self.assertFalse((self.dst / "approvals").exists())
    def test_missing_and_unreadable_sources_keep_original_cause(self):
        path = self.src / "outcomes.jsonl"
        path.unlink()
        with self.assertRaisesRegex(RuntimeError, str(path)) as missing:
            export_legacy(self.src, self.dst)
        self.assertIsInstance(missing.exception.__cause__, FileNotFoundError)
        path.mkdir()
        with self.assertRaisesRegex(RuntimeError, str(path)) as unreadable:
            export_legacy(self.src, self.dst)
        self.assertIsInstance(unreadable.exception.__cause__, OSError)
    def test_missing_state_and_unsafe_destination(self):
        missing = self.tmp / "missing"
        with self.assertRaisesRegex(RuntimeError, str(missing)):
            export_legacy(missing, self.dst)
        with self.assertRaisesRegex(ValueError, "outside AgentOS state"):
            export_legacy(self.src, self.src / "legacy")

if __name__ == "__main__":
    unittest.main()
