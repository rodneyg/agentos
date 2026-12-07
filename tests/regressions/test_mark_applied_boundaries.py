"""Error and boundary coverage for tools/mark_applied.py.

The APPLIED_AT marker says which staged rows are already applied. It must only
move forward: a cutoff without a timezone offset is refused (exit 2), a path
that is not a directory is refused before any marker is written, a cutoff
earlier than the existing marker is refused and leaves the marker unchanged,
an invalid existing marker is never replaced, an equal cutoff is accepted, and
the written value is the same instant converted to America/Detroit.
"""
import datetime as dt
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _rt  # noqa: E402

TOOL = _rt.TOOLS / "mark_applied.py"


class MarkAppliedBoundaries(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="aq-markapplied-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.task = self.dir / "T-1"
        self.task.mkdir()
        self.marker = self.task / "APPLIED_AT"

    def run_tool(self, through, *dirs):
        args = [sys.executable, str(TOOL), "--through", through] + [str(d) for d in (dirs or (self.task,))]
        return subprocess.run(args, capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL)

    def leftovers(self, d=None):
        return sorted(p.name for p in (d or self.task).iterdir() if p.name.startswith(".applied-"))

    def test_naive_cutoff_is_refused_without_writing(self):
        q = self.run_tool("2026-12-07T01:00:00")
        self.assertEqual(q.returncode, 2, q.stderr)
        self.assertIn("timezone offset required", q.stderr)
        self.assertFalse(self.marker.exists())

    def test_unparseable_cutoff_is_refused(self):
        q = self.run_tool("not-a-time")
        self.assertEqual(q.returncode, 2, q.stderr)
        self.assertFalse(self.marker.exists())

    def test_non_directory_is_refused_before_any_marker(self):
        missing = self.dir / "missing"
        q = self.run_tool("2026-12-07T01:00:00-05:00", self.task, missing)
        self.assertEqual(q.returncode, 2, q.stderr)
        self.assertIn("not a directory", q.stderr)
        # The good directory listed first must not be marked when a later path is bad.
        self.assertFalse(self.marker.exists())

    def test_first_write_converts_utc_to_eastern(self):
        q = self.run_tool("2026-12-07T06:30:00+00:00")
        self.assertEqual(q.returncode, 0, q.stderr)
        self.assertEqual(self.marker.read_text(), "2026-12-07T01:30:00-05:00\n")
        self.assertEqual(self.leftovers(), [])

    def test_equal_cutoff_is_accepted(self):
        self.marker.write_text("2026-12-07T01:30:00-05:00\n")
        # Same instant, different offset: not earlier, so it is allowed.
        q = self.run_tool("2026-12-07T06:30:00+00:00")
        self.assertEqual(q.returncode, 0, q.stderr)
        self.assertEqual(self.marker.read_text(), "2026-12-07T01:30:00-05:00\n")

    def test_later_cutoff_moves_marker_forward(self):
        self.marker.write_text("2026-12-07T01:30:00-05:00\n")
        q = self.run_tool("2026-12-07T01:30:01-05:00")
        self.assertEqual(q.returncode, 0, q.stderr)
        self.assertEqual(self.marker.read_text(), "2026-12-07T01:30:01-05:00\n")

    def test_backward_cutoff_is_refused_and_marker_kept(self):
        self.marker.write_text("2026-12-07T01:30:00-05:00\n")
        q = self.run_tool("2026-12-07T01:29:59-05:00")
        self.assertNotEqual(q.returncode, 0)
        self.assertIn("cannot move marker backward", q.stderr)
        self.assertEqual(self.marker.read_text(), "2026-12-07T01:30:00-05:00\n")
        self.assertEqual(self.leftovers(), [])

    def test_naive_existing_marker_is_not_replaced(self):
        self.marker.write_text("2026-12-07T01:30:00\n")
        q = self.run_tool("2026-12-08T00:00:00-05:00")
        self.assertNotEqual(q.returncode, 0)
        self.assertIn("replace invalid marker", q.stderr)
        self.assertEqual(self.marker.read_text(), "2026-12-07T01:30:00\n")

    def test_garbage_existing_marker_is_not_replaced(self):
        self.marker.write_text("garbage\n")
        q = self.run_tool("2026-12-08T00:00:00-05:00")
        self.assertNotEqual(q.returncode, 0)
        self.assertEqual(self.marker.read_text(), "garbage\n")
        self.assertEqual(self.leftovers(), [])

    def test_dst_offset_follows_the_date(self):
        # July is EDT (-04:00): the conversion must use the zone, not a fixed -05:00.
        q = self.run_tool("2026-07-01T12:00:00+00:00")
        self.assertEqual(q.returncode, 0, q.stderr)
        written = dt.datetime.fromisoformat(self.marker.read_text().strip())
        self.assertEqual(written.isoformat(), "2026-07-01T08:00:00-04:00")


if __name__ == "__main__":
    unittest.main(verbosity=1)
