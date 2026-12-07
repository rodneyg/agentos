"""readme_sync.py had no tests. The readme-sync workflow runs it on every push to main and
nightly, and it rewrites README.md, so a slip in its --check path, its merged-PR filter or its
UTC to ET conversion would silently publish a wrong Status block. These cover those error and
boundary paths offline: the GitHub API is replaced with a fake and the README is a temp file."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS))
import readme_sync

ST_START, ST_END = readme_sync.ps.ST_START, readme_sync.ps.ST_END


def pr(number, merged_at, title=None):
    return {"number": number, "merged_at": merged_at, "title": title or "pr %d" % number}


class FakeApi:
    def __init__(self, prs, total):
        self.prs, self.total, self.calls = prs, total, []

    def __call__(self, path, raw=False):
        self.calls.append(path)
        if path.startswith("/search/issues"):
            return {"total_count": self.total}
        if "/pulls?" in path:
            return self.prs
        return {"default_branch": "main"}


class ReadmeSyncBoundaries(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="readme-sync-")
        self.readme = Path(self._tmp.name) / "README.md"
        self._api = readme_sync.ps.api
        self.fake = FakeApi([pr(7, "2026-12-07T03:30:00Z", "fix(x): late night"), pr(6, None)], 42)
        readme_sync.ps.api = self.fake

    def tearDown(self):
        readme_sync.ps.api = self._api
        self._tmp.cleanup()

    def run_main(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = readme_sync.main(["--repo", "o/r", "--readme", str(self.readme), *extra])
        return rc, out.getvalue().strip()

    def test_et_crosses_date_line_and_honors_dst(self):
        # 03:30Z in December is the previous evening in EST (UTC-5).
        self.assertEqual(readme_sync.et("2026-12-07T03:30:00Z").strftime("%Y-%m-%d %H:%M"), "2026-12-06 22:30")
        # In July the offset is EDT (UTC-4), not a fixed -5.
        self.assertEqual(readme_sync.et("2026-07-01T03:30:00Z").strftime("%Y-%m-%d %H:%M"), "2026-06-30 23:30")

    def test_render_with_no_merges_has_no_last_merge_row(self):
        out = readme_sync.render("o/r", "main", 0, [])
        self.assertNotIn("Last merge", out)
        self.assertIn("- none yet", out)
        self.assertIn("| Merged PRs | 0 |", out)

    def test_fetch_drops_unmerged_sorts_newest_first_and_caps_at_five(self):
        prs = [pr(n, "2026-12-0%dT12:00:00Z" % n) for n in (3, 1, 6, 2, 5, 4, 7)] + [pr(99, None)]
        readme_sync.ps.api = FakeApi(prs, 7)
        total, recent = readme_sync.fetch("o/r", "main")
        self.assertEqual(total, 7)
        self.assertEqual([p["number"] for p in recent], [7, 6, 5, 4, 3])

    def test_check_mode_reports_stale_and_writes_nothing(self):
        original = "# Repo\n\nIntro text.\n"
        self.readme.write_text(original)
        rc, out = self.run_main("--check")
        self.assertEqual((rc, out), (1, "CHANGED"))
        self.assertEqual(self.readme.read_text(), original)
        self.assertFalse(Path(str(self.readme) + ".tmp").exists())

    def test_write_is_idempotent_and_keeps_text_outside_markers(self):
        self.readme.write_text("# Repo\n\nIntro text.\n\n## Status\n\n%s\nold status\n%s\n\nFooter stays.\n" % (ST_START, ST_END))
        rc, out = self.run_main()
        self.assertEqual((rc, out), (0, "CHANGED"))
        text = self.readme.read_text()
        self.assertTrue(text.startswith("# Repo\n\nIntro text.\n"))
        self.assertIn("Footer stays.", text)
        self.assertNotIn("old status", text)
        self.assertIn("| Last merge | 2026-12-06 22:30 ET, #7 fix(x): late night |", text)
        self.assertIn("| Merged PRs | 42 |", text)
        self.assertNotIn("#6", text)  # closed without merge
        # A second run against the same API data changes nothing, and --check then passes.
        self.assertEqual(self.run_main(), (0, "UNCHANGED"))
        self.assertEqual(self.readme.read_text(), text)
        self.assertEqual(self.run_main("--check"), (0, "UNCHANGED"))


if __name__ == "__main__":
    unittest.main()
