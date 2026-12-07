"""Tests for the email 24h reply SLA checker."""

from __future__ import annotations

import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import email_reply_sla as sla

ET = ZoneInfo("America/Detroit")
NOW = datetime(2026, 11, 24, 11, 30, tzinfo=ET)


def _sender(email, name):
    return {"email": email, "name": name}


def inbound_row(tid, email, name, subject, hours_ago, extra_senders=None):
    when = NOW - timedelta(hours=hours_ago)
    senders = [_sender(email, name)]
    if extra_senders:
        senders.extend(extra_senders)
    return {
        "id": tid,
        "senders": senders,
        "subject": subject,
        "date": when.strftime("%a, %b %-d, %Y, %-I:%M %p").replace("  ", " "),
        # The Mini's Gmail dates use a space before AM/PM. Avoid platform %-d issues.
        "date_iso": when,
    }


def write_days(queue: Path, inbound, sent=None):
    days = {}
    for row in inbound:
        when = row.pop("date_iso")
        # Force a parseable date string in the Gmail list format.
        row["date"] = when.strftime("%a, %b %d, %Y, %I:%M %p").lstrip("0").replace(" 0", " ")
        # parse_gmail_date expects zero-padded day? "%b %d" is space-padded. Safer ISO-like also works.
        row["date"] = when.strftime("%Y-%m-%d %H:%M")
        day = when.date().isoformat()
        days.setdefault(day, {"inbound": {"complete": True, "rows": []}, "sent": {"complete": True, "rows": []}})
        days[day]["inbound"]["rows"].append(row)
    for row in sent or []:
        when = row.pop("date_iso")
        row["date"] = when.strftime("%Y-%m-%d %H:%M")
        day = when.date().isoformat()
        days.setdefault(day, {"inbound": {"complete": True, "rows": []}, "sent": {"complete": True, "rows": []}})
        days[day]["sent"]["rows"].append(row)
    dest = queue / "funnels" / "inputs"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "gmail-days.json").write_text(json.dumps({"days": days}), encoding="utf-8")


class T(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        (self.tmp / "funnels" / "inputs").mkdir(parents=True)
        (self.tmp / "dispatch").mkdir()

    def _run(self, inbound, sent=None):
        write_days(self.tmp, inbound, sent)
        return sla.run_sla(self.tmp, now=NOW, dry_run=True, enqueue=False)

    def test_aging_thread_gets_flagged(self):
        report = self._run([
            inbound_row(
                "thread-aging",
                "contact-6301fbb2@example.com",
                "Alex Buyer",
                "Re: accessibility contrast on the homepage",
                21,
            )
        ])
        row = [r for r in report["rows"] if r["thread_id"] == "thread-aging"][0]
        self.assertEqual(row["waiting_hours"], "21.0")
        self.assertEqual(row["kind"], "economic")
        self.assertIn(row, report["actions"]["send_allowed"])
        self.assertEqual(row["status"], "escalated")
        self.assertEqual(row["owner"], "send-allowed")
        self.assertIn("didn't get buried", row["proposed_reply"])
        self.assertNotIn("\u2013", row["proposed_reply"])
        self.assertNotIn("\u2014", row["proposed_reply"])

    def test_we_replied_last_is_not_flagged(self):
        inbound = [
            inbound_row(
                "thread-answered",
                "contact-6301fbb2@example.com",
                "Alex Buyer",
                "Re: accessibility contrast on the homepage",
                21,
            )
        ]
        sent = [{
            "id": "thread-answered",
            "senders": [_sender("contact-1adc806f@example.com", "me")],
            "subject": "Re: accessibility contrast on the homepage",
            "date_iso": NOW - timedelta(hours=2),
        }]
        report = self._run(inbound, sent)
        row = [r for r in report["rows"] if r["thread_id"] == "thread-answered"][0]
        self.assertEqual(row["waiting_hours"], "0.0")
        self.assertEqual(row["status"], "replied")
        self.assertEqual(report["actions"]["send_allowed"], [])
        self.assertEqual(report["actions"]["flagged_rodney"], [])

    def test_excluded_contact_routes_to_rodney(self):
        report = self._run([
            inbound_row(
                "thread-company-11",
                "contact-3ce86140@example.com",
                "Person-37",
                "Company-11 Interview Request",
                25,
            )
        ])
        row = [r for r in report["rows"] if r["thread_id"] == "thread-company-11"][0]
        self.assertEqual(row["kind"], "excluded")
        self.assertEqual(row["owner"], "Rodney")
        self.assertEqual(row["status"], "held-for-Rodney")
        self.assertIn("Rodney first", row["route"])
        self.assertIn(row, report["actions"]["flagged_rodney"])
        self.assertEqual(report["actions"]["send_allowed"], [])
        cos = (self.tmp / sla.COS_REPORT).read_text(encoding="utf-8")
        self.assertIn("Person-37", cos)
        self.assertIn("do not send", cos.lower())

    def test_recruiter_is_draft_for_rodney_not_send_allowed(self):
        report = self._run([
            inbound_row(
                "thread-person-62",
                "contact-b34c9e3f@example.com",
                "Person-62",
                "Remote Sr. Engineer | Maps + Discovery",
                22,
            )
        ])
        row = [r for r in report["rows"] if r["thread_id"] == "thread-person-62"][0]
        self.assertEqual(row["kind"], "recruiter")
        self.assertEqual(row["owner"], "Rodney")
        self.assertEqual(row["status"], "draft-for-Rodney")
        self.assertIn(row, report["actions"]["flagged_rodney"])
        self.assertEqual(report["actions"]["send_allowed"], [])
        self.assertTrue(row["proposed_reply"])

    def test_quick_auto_ack_is_ignored(self):
        inbound = [
            inbound_row(
                "thread-ack",
                "contact-1baa4d5b@example.com",
                "Brooklinen",
                "Cookie Policy link label",
                21,
            )
        ]
        sent = [{
            "id": "thread-ack",
            "senders": [_sender("contact-1adc806f@example.com", "me")],
            "subject": "Cookie Policy link label",
            "date_iso": NOW - timedelta(hours=21, minutes=1),
        }]
        report = self._run(inbound, sent)
        self.assertEqual([r for r in report["rows"] if r["thread_id"] == "thread-ack"], [])

    def test_transactional_mail_is_ignored(self):
        report = self._run([
            inbound_row(
                "thread-code",
                "contact-75be1974@example.com",
                "Linear",
                "New login to Linear",
                30,
            )
        ])
        self.assertEqual(report["rows"], [])
        self.assertEqual(report["actions"]["flagged_rodney"], [])


    def test_snippet_rejection_is_dropped(self):
        report = self._run([
            inbound_row(
                "thread-reject",
                "contact-da6d8bf6@example.com",
                "Erik Lisk",
                "re: Thank you for applying to Cribl",
                21,
            )
        ])
        # attach snippet through a snippets file
        (self.tmp / sla.SNIPPETS_FILE).write_text(
            __import__("json").dumps({
                "thread-reject": "We have made the decision not to move forward with your application at this time."
            })
        )
        # rewrite inbound with snippet on the row as well
        inbound = [
            inbound_row(
                "thread-reject",
                "contact-da6d8bf6@example.com",
                "Erik Lisk",
                "re: Thank you for applying to Cribl",
                21,
            )
        ]
        inbound[0]["snippet"] = "We have made the decision not to move forward with your application at this time."
        report = self._run(inbound)
        self.assertEqual([r for r in report["rows"] if r["thread_id"] == "thread-reject"], [])

    def test_calendar_event_is_skipped(self):
        import json
        (self.tmp / sla.CALENDAR_FILE).write_text(json.dumps([
            {
                "summary": "Rodney / Person-05",
                "start": "2026-11-25T14:30:00-05:00",
                "end": "2026-11-25T14:45:00-05:00",
                "attendees": "contact-3a102f39@example.com",
            }
        ]))
        report = self._run([
            inbound_row(
                "thread-company-05",
                "contact-3a102f39@example.com",
                "Person-05",
                "Senior Backend Engineer application",
                47,
            )
        ])
        self.assertEqual([r for r in report["rows"] if r["thread_id"] == "thread-company-05"], [])

    def test_linkedin_handled_is_skipped(self):
        # LinkedIn ledger says Person-62 already got a reply.
        path = self.tmp / sla.LINKEDIN_LEDGER
        path.write_text(
            "person\tcompany\tkind\tstatus\tnotes\n"
            "Person-62\tDay One Partners\teconomic\treplied\talready handled\n",
            encoding="utf-8",
        )
        inbound = [
            inbound_row(
                "thread-person-62",
                "contact-b34c9e3f@example.com",
                "Person-62",
                "Remote Sr. Engineer",
                22,
            )
        ]
        inbound[0]["snippet"] = "Would you be open to a short call next week about a new role?"
        report = self._run(inbound)
        self.assertEqual([r for r in report["rows"] if r["thread_id"] == "thread-person-62"], [])

    def test_auto_body_is_skipped(self):
        inbound = [
            inbound_row(
                "thread-auto",
                "contact-7d805d2d@example.com",
                "Brooklinen",
                "Cookie Policy link label",
                28,
            )
        ]
        inbound[0]["snippet"] = "We've received your request and will follow up shortly. We aim to respond within 1 business day."
        report = self._run(inbound)
        self.assertEqual([r for r in report["rows"] if r["thread_id"] == "thread-auto"], [])

    def test_stale_cold_inbound_is_dropped_unless_active(self):
        stale = inbound_row(
            "thread-stale",
            "contact-c7c58e05@example.com",
            "Shai Eliash",
            "Here AI Founding Partnership Opportunity",
            40 * 24,
        )
        stale["snippet"] = "If this aligns, let's arrange a brief conversation to explore the fit."
        report = self._run([stale])
        self.assertEqual([r for r in report["rows"] if r["thread_id"] == "thread-stale"], [])

        active = inbound_row(
            "thread-active",
            "contact-c7272588@example.com",
            "Person-55",
            "Senior/Lead Software Engineer",
            40 * 24,
        )
        active["snippet"] = "Before proceeding, could you please clarify a few details? 1. How many years of Python?"
        sent = [{
            "id": "thread-active",
            "senders": [_sender("contact-1adc806f@example.com", "me")],
            "subject": "Senior/Lead Software Engineer",
            "date_iso": NOW - __import__("datetime").timedelta(hours=40 * 24 + 2),
        }]
        report = self._run([active], sent)
        rows = [r for r in report["rows"] if r["thread_id"] == "thread-active"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "recruiter")
        self.assertEqual(rows[0]["owner"], "Rodney")

    def test_other_channel_requires_same_company_for_first_name(self):
        path = self.tmp / sla.LINKEDIN_LEDGER
        path.write_text(
            "person\tcompany\tkind\tstatus\tnotes\n"
            "Person-71\tHarbinger\teconomic\treplied\tasked how PartnerCo is going\n",
            encoding="utf-8",
        )
        inbound = [
            inbound_row(
                "thread-person-71",
                "contact-427b6a7d@example.com",
                "Person-71",
                "Re: DevelopmentNow opportunity",
                22,
            )
        ]
        inbound[0]["snippet"] = "Before moving forward we ask that all candidates provide a Linkedin account link and a Github account link."
        report = self._run(inbound)
        rows = [r for r in report["rows"] if r["thread_id"] == "thread-person-71"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["kind"], "recruiter")


if __name__ == "__main__":
    unittest.main()
