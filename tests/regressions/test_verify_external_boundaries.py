"""Boundary and error coverage for tools/verify_external.py.

verify_external.py is the model-free gate that stops a task from claiming an
outcome (merged, listed, submitted, sent) without external proof. These tests
run fully offline: fetch() and the gh subprocess call are stubbed.

Covered paths:
- no arguments prints usage and returns 2
- rows whose status is not a claim are skipped (ok=0, fail=0)
- merged with no PR url fails; merged with gh state OPEN fails; MERGED passes
- launch_date exactly 90 days out passes, 91 days out is a content error
- a year more than one ahead of today is a content error
- a 16 hex char Gmail id is evidence, a 15 char id is not
- a listed url that loads but lacks the expected text fails
- a listed url behind a 403 bot wall passes only with a matching screenshot
"""
import datetime
import io
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _rt  # noqa: E402,F401  (puts tools/ on sys.path)

sys.modules.pop("verify_external", None)
import verify_external as ve  # noqa: E402


def _no_fetch(url):
    raise AssertionError("unexpected network fetch: %s" % url)


class VerifyExternalBoundaries(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp(prefix="aq-verify-ext-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        (self.dir / "evidence").mkdir()
        self.today = datetime.date.today()

    def write_tsv(self, header, rows):
        p = self.dir / "listings.tsv"
        lines = ["\t".join(header)] + ["\t".join(r) for r in rows]
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return p

    def run_main(self, argv, fetch=_no_fetch, gh_state=None):
        def fake_run(cmd, **kw):
            if gh_state is None:
                raise AssertionError("unexpected subprocess: %s" % cmd)
            self.assertEqual(cmd[:3], ["gh", "pr", "view"])
            return mock.Mock(stdout=gh_state + "\n", returncode=0)

        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["verify_external.py"] + argv), \
                mock.patch.object(ve, "fetch", side_effect=fetch), \
                mock.patch.object(ve.subprocess, "run", side_effect=fake_run), \
                redirect_stdout(out):
            rc = ve.main()
        return rc, out.getvalue()

    def test_no_args_prints_usage_and_returns_2(self):
        rc, out = self.run_main([])
        self.assertEqual(rc, 2)
        self.assertIn("usage:", out)

    def test_unclaimed_status_rows_are_skipped(self):
        p = self.write_tsv(["platform", "status", "url"],
                           [["Acme", "queued", ""], ["Beta", "draft", ""]])
        rc, out = self.run_main([str(p)])
        self.assertEqual(rc, 0)
        self.assertIn("ok=0 fail=0", out)

    def test_merged_without_pr_url_fails(self):
        p = self.write_tsv(["task", "status", "url"],
                           [["T-1", "merged", "https://example.com/x"]])
        rc, out = self.run_main([str(p)])
        self.assertEqual(rc, 1)
        self.assertIn("T-1: merged but no PR url", out)

    def test_merged_with_open_pr_fails_and_merged_pr_passes(self):
        p = self.write_tsv(["task", "status", "url"],
                           [["T-2", "merged", "https://github.com/o/r/pull/7"]])
        rc, out = self.run_main([str(p)], gh_state="OPEN")
        self.assertEqual(rc, 1)
        self.assertIn("PR o/r#7 state OPEN, not MERGED", out)
        rc, out = self.run_main([str(p)], gh_state="MERGED")
        self.assertEqual(rc, 0)
        self.assertIn("ok=1 fail=0", out)

    def test_launch_date_90_days_passes_and_91_days_fails(self):
        d90 = (self.today + datetime.timedelta(days=90)).isoformat()
        d91 = (self.today + datetime.timedelta(days=91)).isoformat()
        gmail = "0123456789abcdef"
        p = self.write_tsv(["platform", "status", "proof", "launch_date"],
                           [["AtNinety", "submitted", gmail, d90],
                            ["AtNinetyOne", "submitted", gmail, d91]])
        rc, out = self.run_main([str(p)])
        self.assertEqual(rc, 1)
        self.assertNotIn("AtNinety: launch_date", out)
        self.assertIn("AtNinetyOne: launch_date %s is more than 90 days out" % d91, out)

    def test_far_future_year_is_content_error(self):
        far = str(self.today.year + 2)
        near = str(self.today.year + 1)
        gmail = "0123456789abcdef"
        p = self.write_tsv(["platform", "status", "proof", "note"],
                           [["Far", "sent", gmail, "launch " + far],
                            ["Near", "sent", gmail, "launch " + near]])
        rc, out = self.run_main([str(p)])
        self.assertEqual(rc, 1)
        self.assertIn("Far: mentions year %s" % far, out)
        self.assertNotIn("Near: mentions year", out)

    def test_gmail_id_must_be_16_hex_chars(self):
        p = self.write_tsv(["company", "status", "receipt"],
                           [["Sixteen", "applied", "0123456789abcdef"],
                            ["Fifteen", "applied", "0123456789abcde"]])
        rc, out = self.run_main([str(p)])
        self.assertEqual(rc, 1)
        self.assertIn("Fifteen: status applied with no external evidence", out)
        self.assertNotIn("Sixteen:", out)
        self.assertIn("ok=1 fail=1", out)

    def test_listed_page_without_expected_text_fails(self):
        p = self.write_tsv(["platform", "status", "url", "product"],
                           [["Dir", "listed", "https://dir.example/app", "Glowmeter"]])
        rc, out = self.run_main([str(p)],
                                fetch=lambda u: (200, "<html>some other app</html>"))
        self.assertEqual(rc, 1)
        self.assertIn("loads but does not mention ['Glowmeter', 'Vouch']", out)
        rc, out = self.run_main([str(p)], fetch=lambda u: (200, "<h1>GLOWMETER</h1>"))
        self.assertEqual(rc, 0)

    def test_bot_wall_needs_matching_screenshot(self):
        p = self.write_tsv(["platform", "status", "url"],
                           [["Product Hunt", "live", "https://ph.example/p"]])
        wall = lambda u: (403, "")  # noqa: E731
        rc, out = self.run_main([str(p)], fetch=wall)
        self.assertEqual(rc, 1)
        self.assertIn("returned 403 and no screenshot", out)
        (self.dir / "evidence" / "producthunt-listing.png").write_bytes(b"png")
        rc, out = self.run_main([str(p)], fetch=wall)
        self.assertEqual(rc, 0)
        self.assertIn("ok=1 fail=0", out)

    def test_server_error_is_not_a_bot_wall(self):
        p = self.write_tsv(["platform", "status", "url"],
                           [["Product Hunt", "live", "https://ph.example/p"]])
        (self.dir / "evidence" / "producthunt-listing.png").write_bytes(b"png")
        rc, out = self.run_main([str(p)], fetch=lambda u: (500, ""))
        self.assertEqual(rc, 1)
        self.assertIn("returned 500 and no screenshot", out)


if __name__ == "__main__":
    unittest.main()
