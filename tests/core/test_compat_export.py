import json
import tempfile
import unittest
from pathlib import Path

from core.compat import export_legacy


class CompatibilityExportTest(unittest.TestCase):
    def test_exports_legacy_json_tree_and_ignores_non_json(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / ".agentos"
            (source / "tickets").mkdir(parents=True)
            (source / "tickets" / "T-1.json").write_text('{"state":"queued","id":"T-1"}\n')
            (source / "counts.json").write_text('{"queued":1}\n')
            (source / "secret.txt").write_text("not exported")
            output = root / "state"

            result = export_legacy(source, output)

            expected = {
                "counts.json": output / "counts.json",
                "tickets/T-1.json": output / "tickets" / "T-1.json",
            }
            self.assertEqual(set(result), set(expected))
            self.assertEqual(json.loads((output / "tickets" / "T-1.json").read_text()),
                             {"id": "T-1", "state": "queued"})
            self.assertEqual((output / "tickets" / "T-1.json").read_text(),
                             '{\n  "id": "T-1",\n  "state": "queued"\n}\n')
            self.assertFalse((output / "secret.txt").exists())

    def test_refuses_output_inside_source(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / ".agentos"
            source.mkdir()
            with self.assertRaises(ValueError):
                export_legacy(source, source / "legacy")


if __name__ == "__main__":
    unittest.main()
