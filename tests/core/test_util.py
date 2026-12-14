"""Offline tests for core/util.py: atomic JSON, tolerant JSONL reads, locked appends."""
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core import util  # noqa: E402


class UtilCase(unittest.TestCase):
    def setUp(self):
        self._td = tempfile.TemporaryDirectory(prefix="agentos-util-test-")
        self.tmp = Path(self._td.name)

    def tearDown(self):
        self._td.cleanup()

    def test_write_json_creates_parents_and_round_trips(self):
        p = self.tmp / "a" / "b" / "x.json"
        util.write_json(p, {"b": 1, "a": [1, 2]})
        self.assertEqual(util.read_json(p), {"b": 1, "a": [1, 2]})
        text = p.read_text()
        self.assertTrue(text.endswith("\n"))
        self.assertLess(text.index('"a"'), text.index('"b"'))  # sorted keys

    def test_write_json_leaves_no_temp_files(self):
        p = self.tmp / "x.json"
        util.write_json(p, {"v": 1})
        util.write_json(p, {"v": 2})
        self.assertEqual([f.name for f in self.tmp.iterdir()], ["x.json"])
        self.assertEqual(util.read_json(p), {"v": 2})

    def test_write_json_failure_keeps_old_file(self):
        p = self.tmp / "x.json"
        util.write_json(p, {"v": 1})
        with self.assertRaises(TypeError):
            util.write_json(p, {"v": object()})
        self.assertEqual(util.read_json(p), {"v": 1})

    def test_read_json_missing_returns_default(self):
        self.assertIsNone(util.read_json(self.tmp / "nope.json"))
        self.assertEqual(util.read_json(self.tmp / "nope.json", default={"d": 1}), {"d": 1})

    def test_read_json_corrupt_uses_default_or_raises(self):
        p = self.tmp / "bad.json"
        p.write_text("{not json")
        self.assertEqual(util.read_json(p, default={}), {})
        self.assertEqual(util.read_json(p, default=[]), [])
        with self.assertRaises(json.JSONDecodeError):
            util.read_json(p)

    def test_jsonl_missing_file_is_empty(self):
        self.assertEqual(util.read_jsonl(self.tmp / "nope.jsonl"), [])

    def test_jsonl_skips_blank_and_corrupt_lines(self):
        p = self.tmp / "l.jsonl"
        p.write_text('{"a": 1}\n\n   \nnot json\n{"b": 2}\n{"c": ')
        self.assertEqual(util.read_jsonl(p), [{"a": 1}, {"b": 2}])

    def test_append_jsonl_appends_in_order_and_creates_lock_sidecar(self):
        p = self.tmp / "l.jsonl"
        util.append_jsonl(p, {"n": 1})
        util.append_jsonl(p, {"n": 2, "z": 0, "a": 0})
        self.assertEqual(util.read_jsonl(p), [{"n": 1}, {"n": 2, "z": 0, "a": 0}])
        self.assertTrue((self.tmp / "l.jsonl.lock").exists())
        self.assertLess(p.read_text().splitlines()[1].index('"a"'), p.read_text().splitlines()[1].index('"z"'))

    def test_append_jsonl_threads_do_not_interleave(self):
        p = self.tmp / "l.jsonl"
        def work(i):
            for j in range(20):
                util.append_jsonl(p, {"t": i, "j": j, "pad": "x" * 200})
        threads = [threading.Thread(target=work, args=(i,)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        rows = util.read_jsonl(p)
        self.assertEqual(len(rows), 100)
        self.assertEqual(len(p.read_text().splitlines()), 100)

    def test_locked_creates_parent_and_releases_on_error(self):
        p = self.tmp / "deep" / "dir" / "f"
        with self.assertRaises(RuntimeError):
            with util.locked(p):
                raise RuntimeError("boom")
        self.assertTrue((self.tmp / "deep" / "dir").is_dir())
        with util.locked(p):  # would hang if the lock leaked from the failed block
            pass

    def test_iso_parse_round_trip_and_timezone(self):
        t = util.now()
        self.assertIsNotNone(t.tzinfo)
        s = util.iso(t)
        self.assertNotIn(".", s)  # seconds precision
        self.assertEqual(util.parse_iso(s), t.replace(microsecond=0))


if __name__ == "__main__":
    unittest.main()
