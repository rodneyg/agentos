import json
import tempfile
import unittest
from unittest import mock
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
            golden = Path(__file__).parent / "fixtures" / "legacy_dashboard" / "tickets" / "T-1.json"
            self.assertEqual((output / "tickets" / "T-1.json").read_bytes(), golden.read_bytes())
            self.assertFalse((output / "secret.txt").exists())

    def test_missing_source_raises_with_path_and_oserror_cause(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / ".agentos-missing"
            with self.assertRaisesRegex(RuntimeError, str(source)) as caught:
                export_legacy(source, Path(temp) / "state")
            self.assertIsInstance(caught.exception.__cause__, OSError)

    def test_unreadable_source_raises_with_path_and_oserror_cause(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / ".agentos"
            source.mkdir()
            with mock.patch.object(Path, "iterdir", side_effect=PermissionError("denied")):
                with self.assertRaisesRegex(RuntimeError, str(source)) as caught:
                    export_legacy(source, Path(temp) / "state")
            self.assertIsInstance(caught.exception.__cause__, PermissionError)

    def test_unreadable_json_file_raises_with_source_path_and_oserror_cause(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / ".agentos"
            source.mkdir()
            state_file = source / "counts.json"
            state_file.write_text('{"queued":1}\n')
            original_read_text = Path.read_text

            def read_text(path, *args, **kwargs):
                if path.resolve() == state_file.resolve():
                    raise PermissionError("denied")
                return original_read_text(path, *args, **kwargs)

            with mock.patch.object(type(state_file), "read_text", read_text):
                with self.assertRaisesRegex(RuntimeError, str(state_file)) as caught:
                    export_legacy(source, Path(temp) / "state")
            self.assertIsInstance(caught.exception.__cause__, PermissionError)

    def test_refuses_output_inside_source(self):
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / ".agentos"
            source.mkdir()
            with self.assertRaises(ValueError):
                export_legacy(source, source / "legacy")


if __name__ == "__main__":
    unittest.main()
