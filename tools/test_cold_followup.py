"""Tests for cold follow-up staging gates and the missing-follow-up guard."""

from __future__ import annotations

import csv
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import cold_followup as cf  # noqa: E402
import consulting_copy  # noqa: E402

ET = ZoneInfo("America/Detroit")
NOW = dt.datetime(2026, 11, 25, 17, 15, tzinfo=ET)
LEDGER_FIELDS = [
    "sent_at_et", "to_norm", "subject_norm", "body_hash", "to", "subject",
    "gmail_message_id", "thread_id", "source", "task", "status",
]
OUTCOME_FIELDS = [
    "sent_at_et", "to", "subject", "campaign", "variant_id", "task", "source",
    "gmail_message_id", "thread_id", "ledger_status", "is_cold", "inbox_type",
    "subject_pattern", "lint_flags", "hours_old", "outcome", "failure_cluster",
    "bounce_reason", "reply_summary", "notes",
]
QUEUE_FIELDS = ["send_at_et", "task", "to", "subject", "gmail_draft_id", "status"]


def write_tsv(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({k: row.get(k, "") for k in fields})


def outcome(**kwargs) -> dict:
    row = {k: "" for k in OUTCOME_FIELDS}
    row.update(kwargs)
    return row


def ledger(**kwargs) -> dict:
    row = {k: "" for k in LEDGER_FIELDS}
    row.update(kwargs)
    if row.get("to") and not row.get("to_norm"):
        row["to_norm"] = row["to"]
    if row.get("subject") and not row.get("subject_norm"):
        row["subject_norm"] = row["subject"].lower()
    return row


class QueueFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="cold-fu-"))
        (self.tmp / "state").mkdir()
        (self.tmp / "dispatch").mkdir()
        write_tsv(self.tmp / "sent-ledger.tsv", LEDGER_FIELDS, [])
        write_tsv(self.tmp / "gmail-sent-index.tsv", LEDGER_FIELDS, [])
        write_tsv(self.tmp / "send-queue.tsv", QUEUE_FIELDS, [])
        write_tsv(self.tmp / "send-queue-holds.tsv", cf.send_queue.HOLD_FIELDS, [])
        write_tsv(self.tmp / "bounced-addresses.tsv", ["email"], [])
        write_tsv(self.tmp / "state" / "outreach-outcomes-20261125.tsv", OUTCOME_FIELDS, [])

    def seed(self, *, outcomes=None, ledgers=None, sent=None, queue_rows=None, holds=None, bounces=None):
        if outcomes is not None:
            write_tsv(self.tmp / "state" / "outreach-outcomes-20261125.tsv", OUTCOME_FIELDS, outcomes)
        if ledgers is not None:
            write_tsv(self.tmp / "sent-ledger.tsv", LEDGER_FIELDS, ledgers)
        if sent is not None:
            write_tsv(self.tmp / "gmail-sent-index.tsv", LEDGER_FIELDS, sent)
        if queue_rows is not None:
            write_tsv(self.tmp / "send-queue.tsv", QUEUE_FIELDS, queue_rows)
        if holds is not None:
            write_tsv(self.tmp / "send-queue-holds.tsv", cf.send_queue.HOLD_FIELDS, holds)
        if bounces is not None:
            write_tsv(self.tmp / "bounced-addresses.tsv", ["email"], [{"email": b} for b in bounces])

    def due_row(self, to="contact-fc1b5bfa@example.com", **kwargs):
        rec = outcome(
            sent_at_et="2026-11-20 05:47",
            to=to,
            subject="Recommendation swap?",
            campaign="recommendation-swap",
            ledger_status="sent",
            is_cold="yes",
            inbox_type="named_or_other",
            outcome="no_reply",
            thread_id="thread-lee",
        )
        rec.update(kwargs)
        return rec

    def due_ledger(self, to="contact-fc1b5bfa@example.com", **kwargs):
        rec = ledger(
            sent_at_et="2026-11-20 05:47",
            to=to,
            subject="Recommendation swap?",
            status="sent",
            thread_id="thread-lee",
        )
        rec.update(kwargs)
        return rec


class AddressGateTest(QueueFixture):
    def test_cx_support_is_rejected(self):
        self.assertFalse(cf.is_published_contact_or_founder("contact-7ecaab01@example.com", "cx_queue"))
        self.assertFalse(cf.is_published_contact_or_founder("contact-82adc498@example.com", "named_or_other"))
        self.assertFalse(cf.is_published_contact_or_founder("info@example.com", "named_or_other"))

    def test_published_founder_and_contact_are_allowed(self):
        self.assertTrue(cf.is_published_contact_or_founder("contact-fc1b5bfa@example.com", "named_or_other"))
        self.assertTrue(cf.is_published_contact_or_founder("contact-4c745410@example.com", "named_or_other"))
        self.assertTrue(cf.is_published_contact_or_founder("contact-02817358@example.com", "named_or_other"))
        self.assertFalse(cf.is_published_contact_or_founder("Person-06", "named_or_other"))


class GuardTest(QueueFixture):
    def test_flags_past_due_thread_with_no_staged_followup(self):
        row = self.due_row()
        self.seed(outcomes=[row], ledgers=[self.due_ledger()], sent=[self.due_ledger()])
        flagged = cf.flag_missing(self.tmp, now=NOW, write=True)
        self.assertEqual(len(flagged), 1)
        self.assertEqual(flagged[0]["to"], "contact-fc1b5bfa@example.com")
        self.assertEqual(flagged[0]["status"], "missing-staged-followup")
        report = (self.tmp / "dispatch" / "missing-cold-followups.md").read_text(encoding="utf-8")
        self.assertIn("contact-fc1b5bfa@example.com", report)

    def test_does_not_flag_when_followup_is_staged(self):
        row = self.due_row()
        self.seed(
            outcomes=[row],
            ledgers=[self.due_ledger()],
            sent=[self.due_ledger()],
            queue_rows=[{
                "send_at_et": "2026-11-30 09:00",
                "task": cf.TASK_ID,
                "to": "contact-fc1b5bfa@example.com",
                "subject": "Recommendation swap follow-up - Lee",
                "gmail_draft_id": "",
                "status": "held-draft",
            }],
            holds=[{
                "send_at_et": "2026-11-30 09:00",
                "task": cf.TASK_ID,
                "to": "contact-fc1b5bfa@example.com",
                "subject": "Recommendation swap follow-up - Lee",
                "gmail_draft_id": "",
                "status": "held-draft",
                "hold_reason": cf.HOLD_REASON,
                "release_at_et": "2026-11-30 09:00",
                "resume_condition": "auto-release",
            }],
        )
        flagged = cf.flag_missing(self.tmp, now=NOW, write=True)
        self.assertEqual(flagged, [])
        report = (self.tmp / "dispatch" / "missing-cold-followups.md").read_text(encoding="utf-8")
        self.assertIn("None.", report)

    def test_does_not_flag_prior_followup_in_gmail_sent(self):
        row = self.due_row()
        prior = self.due_ledger()
        follow = ledger(
            sent_at_et="2026-11-24 09:00",
            to="contact-fc1b5bfa@example.com",
            subject="Recommendation swap follow-up - Lee",
            status="sent",
            thread_id="thread-lee",
        )
        self.seed(outcomes=[row], ledgers=[prior, follow], sent=[prior, follow])
        flagged = cf.flag_missing(self.tmp, now=NOW, write=False)
        self.assertEqual(flagged, [])

    def test_does_not_flag_bounce_cx_or_too_recent(self):
        rows = [
            self.due_row(to="contact-4c745410@example.com", campaign="podcast-sponsor", subject="Sponsoring Beat The Odds (tech + AI podcast)"),
            self.due_row(to="contact-7ecaab01@example.com", campaign="podcast-sponsor", subject="Sponsoring Beat The Odds (tech + AI podcast)", inbox_type="cx_queue"),
            self.due_row(to="contact-7081a930@example.com", outcome="bounce", ledger_status="bounced"),
            self.due_row(to="contact-178897d9@example.com", sent_at_et="2026-11-22 09:00"),  # only 3 days old
            self.due_row(to="contact-baccada4@example.com", campaign="other-cold", subject="Thanks Person-06"),
        ]
        ledgers = [
            self.due_ledger(to=r["to"], sent_at_et=r["sent_at_et"], subject=r["subject"], status="bounced" if r["to"] == "contact-7081a930@example.com" else "sent")
            for r in rows
        ]
        self.seed(
            outcomes=rows,
            ledgers=ledgers,
            sent=[r for r in ledgers if r["status"] == "sent"],
            bounces=["contact-7081a930@example.com"],
        )
        flagged = cf.flag_missing(self.tmp, now=NOW, write=False)
        addrs = {r["to"] for r in flagged}
        self.assertEqual(addrs, {"contact-4c745410@example.com"})

    def test_subject_and_body_pass_copy_lint_and_topic_name(self):
        name = cf.display_name("contact-4c745410@example.com")
        subject = cf.subject_for("podcast-sponsor", "Sponsoring Beat The Odds (tech + AI podcast)", name)
        body = cf.body_for("podcast-sponsor", name, "contact-4c745410@example.com")
        self.assertEqual(subject, "Podcast sponsor follow-up - Mailtrap")
        self.assertIn(" - ", subject)
        self.assertFalse(cf.EM_EN_DASH.search(subject + body))
        self.assertIn(consulting_copy.OPT_OUT, body)
        self.assertEqual(consulting_copy.lint_bad_outreach_copy(subject, body, company="Mailtrap"), [])


class StagePacingTest(QueueFixture):
    def test_slots_respect_hourly_cap(self):
        start = dt.datetime(2026, 11, 30, 6, 1, tzinfo=ET)
        slots = cf.slot_times(start, 21)
        self.assertEqual(len(slots), 21)
        self.assertEqual(len(set(slots)), 21)
        for s in slots:
            self.assertNotIn(s.minute, {0, 15, 30, 45}, s)
            self.assertNotEqual((s.hour, s.minute), (6, 52), s)
            self.assertEqual(s.tzinfo, ET)
        # Rolling cap inside 6:00-7:30 is 33; these 21 slots must stay under it.
        import send_scatter
        cap = send_scatter.window_hourly_cap()
        for s in slots:
            n = sum(1 for o in slots if 0 < (s - o).total_seconds() <= 3600)
            self.assertLess(n, cap, s)
            self.assertLessEqual((s.hour, s.minute), (7, 30), s)
        self.assertLessEqual(slots[0], dt.datetime(2026, 11, 30, 6, 10, tzinfo=ET))
        self.assertGreaterEqual(slots[-1], slots[0])


if __name__ == "__main__":
    unittest.main()
