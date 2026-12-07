#!/usr/bin/env python3
"""Exercise send queue preflight through its CLI without sending email."""

import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import send_queue

TOOL = Path(send_queue.__file__)
TO = "contact-81efbfe1@example.com"
SUBJECT = "Checkout retries - Pat"
DRAFT_ID = "fixture-commercial"
FOOTER = send_queue.COMMERCIAL_FOOTER   # opt-out only; no postal address (Rodney, Nov 23 2026)
# Passing commercial copy (same fixture as test_policy_paths_t1392u) so footer-guard tests still
# reach the footer check after the copy gate; this does not relax the gate.
GOOD_BODY = (
    "Hi Pat,\n\nI'm writing to offer a one-week review of the Acme checkout retries that double charge some "
    "Android users. I build React Native payment flows and have fixed that exact retry race twice this year.\n\n"
    "I offer a one-week reliability review for $2,500 that leaves regression tests in a pull request covering "
    "the retry path. Would that help before your December release?\n\nRodney"
)
GOOD_META = {
    "company": "Acme",
    "recipient": {"name": "Pat Kim", "title": "CTO", "title_source_url": "https://acme.io/about"},
    "offer": {"summary": "one-week reliability review", "price_usd": 2500},
    "facts": [{"text": "checkout retries double charge some Android users", "url": "https://acme.io/blog/retries"}],
}


class FooterGuardTest(unittest.TestCase):
    def run_fixtures(self):
        self.queue = self.fixture / "queue.tsv"
        self.ledger = self.fixture / "ledger.tsv"
        self.env = {
            **os.environ,
            "SEND_QUEUE_PATH": str(self.queue),
            "SENT_LEDGER_PATH": str(self.ledger),
            "GMAIL_SENT_INDEX_PATH": str(self.fixture / "index.tsv"),
            "SEND_QUEUE_LOCK": str(self.fixture / "queue.lock"),
            "SUPPRESSION_PATH": str(self.fixture / "suppression.tsv"),
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        self.suppression = self.fixture / "suppression.tsv"
        self.suppression.write_text("email_norm\tadded_at_et\treason\tsource\n")
        self.meta_path = self.fixture / "outreach-meta.json"
        self.meta_path.write_text(json.dumps(GOOD_META))
        self.env["AQ_OUTREACH_META"] = str(self.meta_path)
        # policy_quality only reads AQ_OUTREACH_META when a task id is set; the send-queue
        # hook also finds the newest send-queue-bodies/*-<addr>.meta.json for this recipient.
        bodies = self.fixture / "send-queue-bodies"
        bodies.mkdir(parents=True, exist_ok=True)
        (bodies / "fixture-pat_at_acme.example.meta.json").write_text(json.dumps(GOOD_META))
        self.queue_rows = [
            dict(zip(send_queue.COMMERCIAL_QUEUE_FIELDS, values))
            for values in (
                ("2026-11-24 10:00", "fixture", TO, SUBJECT, DRAFT_ID, "queued", "yes"),
                ("2026-11-24 10:00", "fixture", TO, f"Re: {SUBJECT}", "fixture-reply", "queued", "no"),
            )
        ]
        self.write_queue(send_queue.COMMERCIAL_QUEUE_FIELDS)

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        directory = temporary.name
        self.fixture = Path(directory)
        # Freeze the clock to Wed Nov 25 noon ET so the Thanksgiving blackout (Thu Nov 26 through
        # Mon Nov 30 9 AM ET) does not hold these footer-guard checks. t1416u / PM-1152.
        old_as_of = os.environ.get("AQ_CONTACT_AS_OF")
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-25T12:00:00-05:00"
        self.addCleanup(lambda: os.environ.pop("AQ_CONTACT_AS_OF", None) if old_as_of is None else os.environ.__setitem__("AQ_CONTACT_AS_OF", old_as_of))
        self.run_fixtures()

    def write_queue(self, fields):
        with self.queue.open("w", newline="") as stream:
            writer = csv.DictWriter(stream, fields, delimiter="\t", extrasaction="ignore")
            writer.writeheader()
            writer.writerows(self.queue_rows)

    def cli(self, *args):
        return subprocess.run(
            [sys.executable, str(TOOL), *args],
            env=self.env,
            text=True,
            capture_output=True,
            check=False,
        )

    def preflight(self, cmd, *args, subject=SUBJECT):
        return self.cli(cmd, "--to", TO, "--subject", subject, *args)

    def test_missing_footer_blocked_in_check_reserve_and_due(self):
        for cmd in ("check", "reserve"):
            with self.subTest(cmd=cmd):
                result = self.preflight(cmd)
                self.assertEqual(result.returncode, 4, result.stderr)
                self.assertIn("commercial-footer-blocked", result.stderr)
        self.assertFalse(self.ledger.exists())
        due = self.cli("due")
        self.assertNotIn(DRAFT_ID, due.stdout)
        self.assertIn("fixture-reply", due.stdout)
        self.assertEqual(self.cli("due", "--draft-id", DRAFT_ID).returncode, 4)

    def test_each_footer_requirement_and_placeholder(self):
        for body in ("Synthetic draft with no opt-out line.", "> " + FOOTER.replace("\n", "\n> ")):
            with self.subTest(body=body):
                self.assertEqual(self.preflight("check", "--body", body).returncode, 4)

    def test_complete_footer_passes_check_reserve_and_due(self):
        body_file = self.fixture / "body.txt"
        body_file.write_text(f"{GOOD_BODY}\n\n{FOOTER}\n")
        args = ("--draft-id", DRAFT_ID, "--body-file", str(body_file))
        checked = self.preflight("check", *args)
        self.assertEqual(checked.returncode, 0, checked.stderr)
        due = self.cli("due", *args)
        self.assertEqual(due.returncode, 0, due.stderr)
        self.assertIn(DRAFT_ID, due.stdout)
        reserved = self.preflight("reserve", *args)
        self.assertEqual(reserved.returncode, 0, reserved.stderr)
        self.assertTrue(self.ledger.exists())
        self.assertEqual(self.preflight("check", *args).returncode, 3)

    def test_one_to_one_reply_is_exempt_with_either_header(self):
        for fields in (send_queue.COMMERCIAL_QUEUE_FIELDS, send_queue.QUEUE_FIELDS):
            with self.subTest(fields=fields):
                self.write_queue(fields)
                result = self.preflight("check", subject=f"Re: {SUBJECT}")
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_mark_preserves_commercial_column(self):
        marked = self.cli("mark", DRAFT_ID, "sent", "fixture-message")
        self.assertEqual(marked.returncode, 0, marked.stderr)
        with self.queue.open(newline="") as stream:
            rows = list(csv.DictReader(stream, delimiter="\t"))
        self.assertEqual((rows[0]["status"], rows[0]["commercial"]), ("sent", "yes"))

    def test_explicit_commercial_reply_requires_footer(self):
        self.queue_rows[1]["commercial"] = "yes"
        self.write_queue(send_queue.COMMERCIAL_QUEUE_FIELDS)
        result = self.preflight("check", subject=f"Re: {SUBJECT}")
        self.assertEqual(result.returncode, 4, result.stderr)


    def test_commercial_flag_requires_footer_without_queue(self):
        self.write_queue(send_queue.QUEUE_FIELDS)
        self.queue_rows = []
        self.write_queue(send_queue.QUEUE_FIELDS)
        missing = self.cli("check", "--to", TO, "--subject", "Checkout retries - Pat", "--commercial")
        self.assertEqual(missing.returncode, 4, missing.stderr)
        body_file = self.fixture / "commercial-body.txt"
        body_file.write_text(f"{GOOD_BODY}\n\n{FOOTER}\n")
        ok = self.cli(
            "check",
            "--to", TO,
            "--subject", "Checkout retries - Pat",
            "--commercial",
            "--body-file", str(body_file),
        )
        self.assertEqual(ok.returncode, 0, ok.stderr)

    def test_suppression_blocks_check_and_reserve(self):
        self.suppression.write_text(
            "email_norm\tadded_at_et\treason\tsource\n"
            f"{TO}\t2000-01-01 09:00\topt-out\tfixture\n"
        )
        body_file = self.fixture / "body.txt"
        body_file.write_text(f"{GOOD_BODY}\n\n{FOOTER}\n")
        args = ("--draft-id", DRAFT_ID, "--body-file", str(body_file), "--commercial")
        checked = self.preflight("check", *args)
        self.assertEqual(checked.returncode, 5, checked.stderr)
        self.assertIn("suppression-blocked", checked.stderr)
        reserved = self.preflight("reserve", *args)
        self.assertEqual(reserved.returncode, 5, reserved.stderr)
        self.assertFalse(self.ledger.exists())




if __name__ == "__main__":
    unittest.main()
