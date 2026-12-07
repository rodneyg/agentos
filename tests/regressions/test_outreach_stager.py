#!/usr/bin/env python3
"""Regression (t1146u, Nov 22 2026): the Mini stages its own authorized outreach send ticket (no Grok).

Screens candidates against the ledger, Gmail Sent index, suppression and the standing exclusions; respects the
daily cap and an open ticket; the ticket text carries the send rules (check, reserve, Gmail plugin send,
record-sent immediately, sent.tsv with message ids) and no dashes.
"""
import datetime as dt
import sys
import tempfile
import os
import unittest
from pathlib import Path

sys.path.insert(0, str(Path.home() / "agent-queue" / "tools"))
import outreach_stager as os_  # noqa: E402

ET = os_.ET
HDR = "company\tdomain\tto\tsubject\tgmail_message_id\tstatus\tskip_reason\tsent_at_et\n"


def build(td: Path):
    q, home = td / "q", td / "home"
    (q / "ready").mkdir(parents=True)
    (q / "next-queue").mkdir()
    f = home / "T-10796-ada-outreach-send-remaining-1121" / "evidence"
    f.mkdir(parents=True)
    rows = [("Ledge Lounger", "ledgeloungers.com", "contact-9cf8d549@example.com"),
            ("ABC Home", "fixture-home.example", "contact-f9bff457@example.com"),
            ("Company-04 Co", "company-04.com", "contact-64bc5055@example.com"),
            ("Company-01 Shop", "x.com", "contact-b3438260@example.com"),
            ("Dup Co", "dupco.com", "contact-e79f6ca9@example.com"),
            ("Supp Co", "suppco.com", "contact-034e0637@example.com")]
    (f / "sends.tsv").write_text(HDR + "".join(f"{c}\t{d}\t{t}\ts\t\tskipped\tdaily-cap-reached\t\n" for c, d, t in rows))
    (q / "sent-ledger.tsv").write_text("sent_at_et\tto_norm\tgmail_message_id\tstatus\n2026-11-21 10:00\contact-066019bd@example.com\tabc\tsent\n")
    (q / "suppression.tsv").write_text("email\contact-0b717f29@example.com\n")
    (q / "gmail-sent-index.tsv").write_text("2026-11-20 10:00\contact-a6cfe2e3@example.com\tsubj\tid1\n")
    os.environ["BOUNCED_ADDRESSES_PATH"] = str(td / "no-bounces.tsv")   # isolate from the live bounce list
    return q, home


class Stager(unittest.TestCase):
    def test_screen(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = build(Path(td))
            got = [c["company"] for c in os_.candidates(q, home)]
            self.assertEqual(got, ["Ledge Lounger", "ABC Home"])

    def test_cap_and_open_ticket(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = build(Path(td))
            when = dt.datetime(2026, 11, 22, 12, 0, tzinfo=ET)
            (q / "ready" / "T-1-ada-outreach-send-1122-1100").mkdir()
            self.assertIn("open:", os_.stage(q, home, when=when, dry_run=True)["reason"])
            (q / "ready" / "T-1-ada-outreach-send-1122-1100").rmdir()
            import outreach_cap
            cap = outreach_cap.daily_cap(q)
            ledger = "sent_at_et\tto_norm\tgmail_message_id\tstatus\n" + "".join(
                f"2026-11-22 09:{i:02d}\ta{i}@b.com\tid{i}\tsent\n" for i in range(cap))
            (q / "sent-ledger.tsv").write_text(ledger)
            self.assertEqual(os_.stage(q, home, when=when, dry_run=True)["reason"], "daily cap used")
            self.assertEqual(os_.sent_today(q, when), cap)

    def test_pause_skips(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = build(Path(td))
            (q / "MEETING_PAUSE").write_text("x")
            self.assertEqual(os_.stage(q, home)["reason"], "paused")

    def test_task_text_rules(self):
        t = os_.task_text([{"company": "A", "domain": "a.com", "to": "contact-81865e77@example.com"}], 1, "Nov 22 2026")
        for needle in ("send_queue.py check", "send_queue.py reserve", "record-sent", "codex_apps gmail send",
                       "sent.tsv", "Person-02", "Person-01", "FormerCo", "PartnerCo", "Company-04", "Never send the same"):
            self.assertIn(needle, t)
        self.assertNotIn("\u2014", t)
        self.assertNotIn("\u2013", t)
        self.assertNotRegex(t.lower(), r"\bllc\b")


if __name__ == "__main__":
    unittest.main()
