"""Boundary and error coverage for tools/pr_media_cap.py.

The capture size cap must only trim raw intermediates, never final media:
a missing work dir is an error (exit 2), a dir at exactly the cap is left
alone (the check is strictly greater than), evidence/ and screenshots/ always
survive, unknown folders and loose files survive, and dry-run deletes nothing.
"""
import io
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _rt  # noqa: E402,F401  (puts tools/ on sys.path)

sys.modules.pop("pr_media_cap", None)
import pr_media_cap as pmc  # noqa: E402

GIB = 1024 ** 3


class PrMediaCapBoundaries(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="aq-prmedia-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def make(self, rel, size=8192):
        p = self.dir / rel
        p.mkdir(parents=True, exist_ok=True)
        (p / "blob.bin").write_bytes(b"x" * size)
        return p

    def run_enforce(self, max_gib, dry_run=False, work_dir=None):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = pmc.enforce(work_dir or self.dir, max_gib, dry_run)
        return rc, out.getvalue(), err.getvalue()

    def test_missing_dir_returns_2_and_touches_nothing(self):
        missing = self.dir / "nope"
        rc, out, err = self.run_enforce(0.0, work_dir=missing)
        self.assertEqual(rc, 2)
        self.assertIn("not a directory", err)
        self.assertEqual(out, "")
        self.assertFalse(missing.exists())

    def test_file_path_is_not_a_directory(self):
        f = self.dir / "file.txt"
        f.write_text("x")
        rc, _, err = self.run_enforce(0.0, work_dir=f)
        self.assertEqual(rc, 2)
        self.assertIn("not a directory", err)
        self.assertTrue(f.exists())

    def test_exactly_at_cap_trims_nothing(self):
        frames = self.make("frames-pr1")
        size = pmc.dir_size_bytes(self.dir)
        self.assertGreater(size, 0)
        rc, out, _ = self.run_enforce(size / GIB)
        self.assertEqual(rc, 0)
        self.assertIn("trimmed=0", out)
        self.assertTrue(frames.exists())

    def test_just_over_cap_trims_raw_but_keeps_final_media(self):
        trim = [self.make(n) for n in ("frames-pr1", "node_modules", "tmp.abc",
                                       "pw-profile", "clip-frames")]
        profile = self.make("pr-142-profile")
        (profile / "Default").mkdir()
        keep = [self.make(n) for n in ("evidence", "screenshots", "notes")]
        loose = self.dir / "frames-loose.bin"
        loose.write_bytes(b"y" * 4096)
        size = pmc.dir_size_bytes(self.dir)
        rc, out, _ = self.run_enforce((size - 1024) / GIB)
        self.assertEqual(rc, 0)
        self.assertIn("trimmed=6", out)
        for p in trim + [profile]:
            self.assertFalse(p.exists(), p.name)
        for p in keep:
            self.assertTrue(p.exists(), p.name)
        self.assertTrue(loose.exists(), "loose files are never trimmed")

    def test_keep_dirs_win_over_browser_profile_markers(self):
        ev = self.make("evidence")
        (ev / "Default").mkdir()
        self.assertFalse(pmc.is_trim_dir(ev))
        rc, out, _ = self.run_enforce(0.0)
        self.assertEqual(rc, 0)
        self.assertIn("trimmed=0", out)
        self.assertTrue(ev.exists())

    def test_dry_run_reports_but_deletes_nothing(self):
        frames = self.make("frames-pr1", size=16384)
        cache = self.make("npm-cache", size=16384)
        before = pmc.dir_size_bytes(self.dir)
        rc, out, _ = self.run_enforce(0.0, dry_run=True)
        self.assertEqual(rc, 0)
        self.assertIn("trimmed=2", out)
        self.assertIn(f"trimmed {frames}", out)
        self.assertTrue(frames.exists())
        self.assertTrue(cache.exists())
        self.assertEqual(pmc.dir_size_bytes(self.dir), before)

    def test_dir_size_of_missing_path_is_zero(self):
        self.assertEqual(pmc.dir_size_bytes(self.dir / "gone"), 0)


if __name__ == "__main__":
    unittest.main()
