"""Nov 24 2026 9:19 PM ET: Positron AI was submitted on a Rippling posting created
Sep 8 (77 days old) because apply_guard.py did not check posting age and the
createdOn value was only in the embedded payload."""
from __future__ import annotations

import csv
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "tools"
sys.path.insert(0, str(TOOLS))

NOW = dt.datetime(2026, 11, 24, 21, 19, tzinfo=dt.timezone(dt.timedelta(hours=-5)))


class PostingDateExtract(unittest.TestCase):
    def setUp(self):
        import apply_guard as ag
        self.ag = ag

    def gate(self, text, url=""):
        return self.ag.posting_age_gate(text, now=NOW, url=url)

    def test_rippling_created_on_in_embedded_payload_is_blocked(self):
        html = (
            "<html><body>Posted recently. Apply now.</body>"
            '<script id="__NEXT_DATA__" type="application/json">'
            '{"props":{"pageProps":{"job":{"id":"55febce8-e184-4683-978e-61024b78c853",'
            '"title":"AI Forward Deployed Engineer, Lead",'
            '"createdOn":"2026-07-08T20:38:01.377000-07:00"}}}}'
            "</script></html>"
        )
        url = "https://ats.rippling.com/positron/jobs/55febce8-e184-4683-978e-61024b78c853"
        out = self.gate(html, url=url)
        self.assertFalse(out["ok"], out)
        self.assertEqual(out["age_days"], 139)
        self.assertIn("createdOn", out["source"])
        self.assertIn("139 days old (limit 92)", out["reason"])

    def test_positron_77_day_posting_is_inside_three_month_window(self):
        """t1459u: Rodney's campaign allows three months; 77 days is eligible, not blocked."""
        out = self.gate('{"job":{"createdOn":"2026-09-08T20:38:01.377000-07:00"}}')
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["age_days"], 77)
        self.assertEqual(out["limit"], 92)

    def test_rippling_recent_created_on_is_allowed(self):
        payload = '{"job":{"createdOn":"2026-11-10T12:00:00-08:00","title":"Engineer"}}'
        out = self.gate(payload)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["age_days"], 14)

    def test_greenhouse_uses_first_published_not_updated_at(self):
        payload = (
            '{"jobs":[{"first_published":"2026-07-15T10:00:00-05:00",'
            '"updated_at":"2026-11-23T10:00:00-05:00","title":"Senior iOS"}]}'
        )
        out = self.gate(payload)
        self.assertFalse(out["ok"], out)
        self.assertIn("first_published", out["source"])
        self.assertGreater(out["age_days"], 30)

    def test_ashby_published_date_recent(self):
        out = self.gate('{"job":{"publishedDate":"2026-11-01T00:00:00.000Z"}}')
        self.assertTrue(out["ok"], out)
        self.assertIn("publishedDate", out["source"])

    def test_lever_created_at_epoch(self):
        # 2026-11-01 00:00:00 UTC
        out = self.gate('{"createdAt":1793491200000,"text":"Engineer"}')
        self.assertTrue(out["ok"], out)
        self.assertIn("createdAt", out["source"])

    def test_teamtailor_meta_published_time_old_is_blocked(self):
        html = (
            "<html><head>"
            '<meta property="article:published_time" content="2026-07-01T08:00:00+00:00">'
            "</head><body>DevOps Engineering Lead</body></html>"
        )
        out = self.gate(html)
        self.assertFalse(out["ok"], out)
        self.assertIn("article:published_time", out["source"])

    def test_json_ld_date_posted_used_when_no_ats_key(self):
        html = (
            '<script type="application/ld+json">'
            '{"@type":"JobPosting","datePosted":"2026-11-20","title":"Engineer"}'
            "</script>"
        )
        out = self.gate(html)
        self.assertTrue(out["ok"], out)
        self.assertIn("datePosted", out["source"])
        self.assertEqual(out["age_days"], 4)

    def test_comeet_time_updated_is_fallback_only(self):
        ok = self.gate('{"time_updated":"2026-11-15T12:00:00Z"}')
        self.assertTrue(ok["ok"], ok)
        self.assertEqual(ok["kind"], "fallback")
        self.assertIn("time_updated", ok["source"])
        blocked = self.gate('{"time_updated":"2026-07-01T12:00:00Z"}')
        self.assertFalse(blocked["ok"], blocked)

    def test_unknown_date_is_blocked(self):
        out = self.gate("<html><body>This role was posted recently. Apply today.</body></html>")
        self.assertFalse(out["ok"], out)
        self.assertIn("posting date unknown", out["reason"])

    def test_visible_text_does_not_override_embedded_created_on(self):
        html = (
            "<html><body>Posted 2 days ago</body>"
            '<script>{"createdOn":"2026-07-08T20:38:01.377000-07:00"}</script>'
        )
        out = self.gate(html)
        self.assertFalse(out["ok"], out)
        self.assertEqual(out["age_days"], 139)


class PostingDateCli(Base):
    def setUp(self):
        super().setUp()
        self.temp = tempfile.TemporaryDirectory(prefix="posting-age-", dir=str(self.home))
        self.addCleanup(self.temp.cleanup)
        self.csv = Path(self.temp.name) / "jobs.csv"
        with self.csv.open("w", newline="", encoding="utf-8") as stream:
            writer = csv.writer(stream)
            writer.writerows([["Company", "Status"], ["Clean Company", "Researching"]])
        self.recon = Path(self.temp.name) / "reconciliation.tsv"
        self.html = Path(self.temp.name) / "page.html"

    def run_guard(self, *extra):
        import subprocess
        return subprocess.run(
            [sys.executable, str(TOOLS / "apply_guard.py"), "Clean Company", "Engineer",
             "--csv", str(self.csv), "--reconciliation", str(self.recon),
             "--now", "2026-11-24", *extra],
            capture_output=True, text=True, check=False,
        )

    def test_cli_blocks_old_rippling_payload(self):
        self.html.write_text(
            '{"job":{"createdOn":"2026-07-08T20:38:01.377000-07:00"}}',
            encoding="utf-8",
        )
        result = self.run_guard("--html", str(self.html),
                                "--url", "https://ats.rippling.com/positron/jobs/55febce8-e184-4683-978e-61024b78c853")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("BLOCK:", result.stdout)
        self.assertIn("139 days old", result.stdout)

    def test_cli_allows_recent_date(self):
        self.html.write_text('{"job":{"createdOn":"2026-11-20T00:00:00-08:00"}}', encoding="utf-8")
        result = self.run_guard("--html", str(self.html))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK:", result.stdout)

    def test_cli_without_url_still_does_cap_only_check(self):
        result = self.run_guard()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK:", result.stdout)

    def test_cli_campaign_hiringcafe_allows_three_month_window(self):
        self.html.write_text(
            '{"job":{"createdOn":"2026-09-08T20:38:01.377000-07:00"}}',
            encoding="utf-8",
        )
        result = self.run_guard("--html", str(self.html), "--campaign", "hiringcafe")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("OK:", result.stdout)

    def test_cli_campaign_hiringcafe_blocks_over_92_days(self):
        self.html.write_text(
            '{"job":{"createdOn":"2026-08-23T12:00:00-07:00"}}',
            encoding="utf-8",
        )
        result = self.run_guard("--html", str(self.html), "--campaign", "hiringcafe")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("93 days old (limit 92)", result.stdout)

    def test_cli_unknown_campaign_blocks(self):
        self.html.write_text('{"job":{"createdOn":"2026-11-20T00:00:00-08:00"}}', encoding="utf-8")
        result = self.run_guard("--html", str(self.html), "--campaign", "nonexistent")
        self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
        self.assertIn("unknown campaign", result.stdout)

    def test_apply_rules_include_mandatory_only_rule(self):
        root = TOOLS.parent
        phrase = "only verified gaps against mandatory requirements hold a role"
        self.assertIn(phrase, (root / "templates/apply-task-rules.md").read_text(encoding="utf-8"))
        self.assertIn(phrase, (root / "TASK_RULES.md").read_text(encoding="utf-8"))
