#!/usr/bin/env python3
"""Regression tests for reddit_guard.py using isolated fixtures."""
import csv
import datetime as dt
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ET = dt.timezone(dt.timedelta(hours=-5))
GUARD = Path(os.environ.get("REDDIT_GUARD_PATH", Path(__file__).with_name("reddit_guard.py")))
sys.path.insert(0, str(GUARD.parent))
import reddit_guard  # noqa: E402


FORHIRE_BAD = """# T-1829 Post Inbox Fix on r/forhire

Check the live r/forhire rules first. Post the following only if a For Hire post may include a link and a price. If a post is not allowed, skip that post and tell me the rule.

Title: [For Hire] I will fix SPF, DKIM, and DMARC on one domain so your mail is less likely to hit spam. $149.

Body:
I'm Rodney. I've been shipping software since I was 13 and built at Company-25 and Ford.

If your mail is going to spam, it is often DNS. I map the senders, give you the exact records, and write down what changed.

$149, one domain, 48 hours after I can see the DNS. You keep your logins.

Details and checkout: https://inbox-fix-offer.vercel.app
"""

FORHIRE_OK = """# T-9999 Post Inbox Fix on r/forhire

Read the live r/forhire rules first the same day. If a post is not allowed, skip that post and log why.

Title: [For Hire] I will fix SPF, DKIM, and DMARC on one domain so your mail is less likely to hit spam. $149.

Body:
I'm Rodney. I build software and have shipped production systems at Company-25 and Ford.

If your mail is going to spam, it is often DNS. I map the senders, give you the exact records, and write down what changed.

Rate: $149 flat for one domain, delivered within 48 hours after I can see the DNS. You keep your logins.

Portfolio: https://github.com/rodneyg
Details: https://inbox-fix-offer.vercel.app
"""


FORHIRE_EDIT_OK = """# T-2172 Edit the live r/forhire Inbox Fix post

Edit the body of the live post only. Do not post a new post. Do not reply to AutoModerator or leave any comment.

Post URL: https://www.reddit.com/r/forhire/comments/1y1gc5x/

Replacement body:

I'm Rodney. I build software and have shipped production systems at Company-25 and Ford.

Rate: $149 flat for one domain, delivered within 48 hours after I can see the DNS. That is a fixed project price, not an hourly job.

Portfolio: https://github.com/rodneyg
Details: https://inbox-fix-offer.vercel.app
"""

FORHIRE_EDIT_BAD = """# T-2173 Edit the live r/forhire Inbox Fix post

Edit the body of the live post only. Do not post a new post.

Post URL: https://www.reddit.com/r/forhire/comments/1y1gc5x/

Replacement body:

I'm Rodney. I've been shipping software since I was 13 and built at Company-25 and Ford.
Details and checkout: https://inbox-fix-offer.vercel.app
"""

FORHIRE_COMMENT = """# T-4001 Comment on the live r/forhire post

Reply to the AutoModerator comment on https://www.reddit.com/r/forhire/comments/1y1gc5x/ with this text: Thanks, the rate is $149 flat for one domain.
Do not post a new post.
"""

SIDPROJECT_OK = """# T-1465 Vouch PH launch day: one r/SideProject post after reading live rules

On Nov 24 read r/SideProject's live rules and posting guidance first; if they forbid it that day, skip and log why. Otherwise post one text post as u/rodneyg_ about Vouch. Check the account's posts first so it is posted once.
"""

SIDPROJECT_NO_RULES = """# T-1466 Post Vouch to r/SideProject

Post one text post as u/rodneyg_ about Vouch on r/SideProject today.
"""

DRAFT_ONLY = """# T-2101 ScreenHawk community drafts only

Write drafts for r/chrome_extensions and r/SideProject. Read current subreddit rules first. If agents or the format are not allowed, write blocked-by-rules.md and skip the draft body.

Nothing is posted, uploaded, or sent.
Do not post, comment, upload, schedule, or send anything.
Do not post on r/forhire (not in scope; that subreddit is one post per 7 days if it is ever used later).
"""

SCOUT = """# T-1579 public scout

Search public boards and Reddit threads for opportunities. Record permalinks. Do not apply and do not post or comment.
"""

PEPTIDES = """# T-3000 Post SafeDose on r/Peptides

Read the live r/Peptides rules first. If they forbid it, skip and log why. Otherwise post one text post as u/rodneyg_ about the dosing tool, with checkout: https://buy.stripe.com/example
"""

DRUGNERDS = """# T-3001 Post on r/DrugNerds

Read the live r/DrugNerds rules first. If a post is not allowed, skip and log why. Post one text post as u/rodneyg_ introducing a dosing calculator.
"""

HOURLY_LOW = """# T-3002 r/forhire cheap hourly

Read the live r/forhire rules first. If a post is not allowed, skip that post and log why.

Title: [For Hire] I will fix DNS. $10/hr.

Body:
I'm Rodney. Portfolio: https://github.com/rodneyg
Rate: $10/hr.
"""

HANDOFF_MINI = """# T-1829 Post Inbox Fix and n8n offers on Fiverr and r/forhire (Instinct)

Do not post from the Mini screen. Do not send this handoff twice.

Rodney approved posting both offers on Fiverr and r/forhire.

""" + FORHIRE_BAD


class RedditGuardTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="reddit-guard-", dir=Path.cwd())
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.queue = self.root / "queue"
        self.queue.mkdir()
        self.ledger = self.queue / "reddit-posts.tsv"
        with self.ledger.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=reddit_guard.LEDGER_COLUMNS, delimiter="\t", lineterminator="\n")
            writer.writeheader()
            writer.writerow({
                "posted_at_et": "2026-11-20 17:11",
                "subreddit": "forhire",
                "kind": "post",
                "url": "https://www.reddit.com/r/forhire/comments/1y1gc5x/",
                "task_id": "T-1829",
                "title": "[For Hire] I will fix SPF, DKIM, and DMARC on one domain so your mail is less likely to hit spam. $149.",
            })
        self.now = dt.datetime(2026, 11, 20, 18, 34, tzinfo=ET)

    def write_task(self, name, body):
        folder = self.root / name
        folder.mkdir()
        (folder / "TASK.md").write_text(body, encoding="utf-8")
        return folder

    def check(self, body, name="T-100-sample-task"):
        folder = self.write_task(name, body)
        return reddit_guard.check_task(folder, queue=self.queue, ledger_path=self.ledger, now=self.now)

    def test_draft_only_screenhawk_ticket_is_allowed(self):
        ok, reasons = self.check(DRAFT_ONLY, "T-2101-screenhawk-community-drafts")
        self.assertTrue(ok, reasons)
        self.assertEqual(reasons, [])

    def test_research_scout_is_allowed(self):
        ok, reasons = self.check(SCOUT, "T-1579-headless-public-scout")
        self.assertTrue(ok, reasons)

    def test_t1829_forhire_text_is_blocked(self):
        ok, reasons = self.check(FORHIRE_BAD, "T-1829-fiverr-forhire-offers-instinct")
        self.assertFalse(ok)
        joined = " ".join(reasons)
        self.assertIn("one [For Hire] post per 7 days", joined)
        self.assertIn("portfolio or resume", joined)
        self.assertIn("personal story", joined)

    def test_forhire_without_rate_is_blocked(self):
        text = FORHIRE_OK.replace("$149 flat", "a fair price").replace("$149.", "a fair price.")
        # Move the clock past the 7-day window so frequency is not the reason.
        later = dt.datetime(2026, 11, 28, 12, 0, tzinfo=ET)
        folder = self.write_task("T-4000-forhire-no-rate", text)
        ok, reasons = reddit_guard.check_task(folder, queue=self.queue, ledger_path=self.ledger, now=later)
        self.assertFalse(ok)
        self.assertTrue(any("budget or rate" in r for r in reasons), reasons)

    def test_forhire_hourly_under_15_is_blocked(self):
        later = dt.datetime(2026, 11, 28, 12, 0, tzinfo=ET)
        folder = self.write_task("T-3002-forhire-cheap-hourly", HOURLY_LOW)
        ok, reasons = reddit_guard.check_task(folder, queue=self.queue, ledger_path=self.ledger, now=later)
        self.assertFalse(ok)
        self.assertTrue(any("$15/hr" in r and "$10/hr" in r for r in reasons), reasons)

    def test_compliant_forhire_after_seven_days_is_allowed(self):
        later = dt.datetime(2026, 11, 28, 12, 0, tzinfo=ET)
        folder = self.write_task("T-9999-forhire-ok", FORHIRE_OK)
        ok, reasons = reddit_guard.check_task(folder, queue=self.queue, ledger_path=self.ledger, now=later)
        self.assertTrue(ok, reasons)

    def test_compliant_forhire_inside_seven_days_is_blocked(self):
        ok, reasons = self.check(FORHIRE_OK, "T-9999-forhire-too-soon")
        self.assertFalse(ok)
        self.assertTrue(any("7 days" in r for r in reasons), reasons)

    def test_sideproject_with_live_rules_preflight_is_allowed(self):
        ok, reasons = self.check(SIDPROJECT_OK, "T-1465-vouch-ph-launch-day-sideproject")
        self.assertTrue(ok, reasons)

    def test_sideproject_without_live_rules_is_blocked(self):
        ok, reasons = self.check(SIDPROJECT_NO_RULES, "T-1466-sideproject-no-rules")
        self.assertFalse(ok)
        self.assertTrue(any("live subreddit rules" in r for r in reasons), reasons)

    def test_peptides_vendor_post_is_blocked(self):
        ok, reasons = self.check(PEPTIDES, "T-3000-peptides-vendor")
        self.assertFalse(ok)
        self.assertTrue(any("Peptides" in r or "peptides" in r for r in reasons), reasons)

    def test_drugnerds_post_is_blocked(self):
        ok, reasons = self.check(DRUGNERDS, "T-3001-drugnerds")
        self.assertFalse(ok)
        self.assertTrue(any("DrugNerds" in r or "drugnerds" in r for r in reasons), reasons)


    def test_instinct_handoff_is_not_treated_as_draft_only(self):
        ok, reasons = self.check(HANDOFF_MINI, "T-1829-fiverr-forhire-offers-instinct")
        self.assertFalse(ok)
        joined = " ".join(reasons)
        self.assertIn("one [For Hire] post per 7 days", joined)
        self.assertIn("portfolio or resume", joined)


    def test_compliant_forhire_edit_is_allowed_inside_seven_days(self):
        ok, reasons = self.check(FORHIRE_EDIT_OK, "T-2172-forhire-edit-body-instinct")
        self.assertTrue(ok, reasons)
        self.assertFalse(any("7 days" in r for r in reasons), reasons)

    def test_noncompliant_forhire_edit_is_blocked_for_content_not_frequency(self):
        ok, reasons = self.check(FORHIRE_EDIT_BAD, "T-2173-forhire-edit-bad")
        self.assertFalse(ok)
        joined = " ".join(reasons)
        self.assertNotIn("7 days", joined)
        self.assertIn("portfolio or resume", joined)
        self.assertIn("personal story", joined)

    def test_forhire_comment_is_allowed_inside_seven_days(self):
        ok, reasons = self.check(FORHIRE_COMMENT, "T-4001-forhire-comment")
        self.assertTrue(ok, reasons)
        self.assertFalse(any("7 days" in r for r in reasons), reasons)

    def test_cli_ok_and_block_exit_codes(self):
        ok_dir = self.write_task("T-1465-vouch-ph-launch-day-sideproject", SIDPROJECT_OK)
        bad_dir = self.write_task("T-1829-fiverr-forhire-offers-instinct", FORHIRE_BAD)
        good = subprocess.run(
            [sys.executable, str(GUARD), str(ok_dir), "--queue", str(self.queue), "--ledger", str(self.ledger)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(good.returncode, 0, good.stdout + good.stderr)
        self.assertIn("OK:", good.stdout)
        blocked = subprocess.run(
            [sys.executable, str(GUARD), str(bad_dir), "--queue", str(self.queue), "--ledger", str(self.ledger)],
            capture_output=True, text=True, check=False,
        )
        self.assertEqual(blocked.returncode, 3, blocked.stdout + blocked.stderr)
        self.assertIn("BLOCK:", blocked.stdout)

    def test_alert_once_does_not_repeat_and_skips_imsg(self):
        result = reddit_guard.alert_once(self.queue, "T-1829", "test block", send_imsg=False, now=self.now)
        self.assertTrue(result.get("alerted") or result.get("imsg") in {"disabled", "skipped"} or (self.queue / "ALERT-REDDIT.flag").exists())
        again = reddit_guard.alert_once(self.queue, "T-1829", "test block", send_imsg=False, now=self.now)
        self.assertEqual(again.get("imsg"), "already-alerted")


if __name__ == "__main__":
    unittest.main(verbosity=2)
