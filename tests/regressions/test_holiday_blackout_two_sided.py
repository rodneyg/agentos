#!/usr/bin/env python3
"""Two-sided holiday outreach gate (Rodney t1290u, Nov 25 2026).

What the blackout must block, and what it must still allow:
  - Wed Nov 25, 10 AM to 5 PM recipient-local: ALLOWED
  - Thu Nov 26 through Sun Nov 29: BLOCKED
  - Mon Nov 30 6:01 AM ET: ALLOWED, and held items auto-release
  - Tue Dec 1: ALLOWED
  - A generic non-holiday Friday (day-after-holiday must not close a normal Friday): ALLOWED

This test never sends mail. It uses a temporary queue fixture only.
"""
from __future__ import annotations

import importlib
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue")) / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

ET = ZoneInfo("America/Detroit")
PT = ZoneInfo("America/Los_Angeles")
BODY = 'Hi team,\n\nI can help with a short implementation plan if useful. Reply and I will share it.\n\nExample Owner Jr.\n\nReply "no thanks" and I won\'t follow up.\n'


def _reload():
    import holidays
    import send_queue
    importlib.reload(holidays)
    importlib.reload(send_queue)
    return holidays, send_queue


class OutreachGateWindows(unittest.TestCase):
    def test_wednesday_nov25_10am_to_5pm_allowed(self):
        holidays, _ = _reload()
        for ts in (
            "2026-11-25T10:00:00-05:00",
            "2026-11-25T12:00:00-05:00",
            "2026-11-25T16:59:00-05:00",
        ):
            gate = holidays.outreach_gate(ts, kind="outreach")
            self.assertTrue(gate.allow, ts)
        # 5 PM is the close: a send may not start at or after 17:00 local.
        late = holidays.outreach_gate("2026-11-25T17:00:00-05:00", kind="outreach")
        self.assertFalse(late.allow)
        self.assertEqual(late.defer_until, datetime(2026, 11, 30, 6, 1, tzinfo=ET))

    def test_wednesday_recipient_local_pacific(self):
        holidays, _ = _reload()
        # t1428u-t1432u: first-touch hours are judged in ET, so 10:00 ET (7:00 PT) is already open.
        early = holidays.outreach_gate("2026-11-25T10:00:00-05:00", recipient_tz="America/Los_Angeles", kind="outreach")
        self.assertTrue(early.allow)
        open_pt = holidays.outreach_gate("2026-11-25T12:00:00-05:00", recipient_tz="America/Los_Angeles", kind="outreach")
        self.assertTrue(open_pt.allow)
        before_et = holidays.outreach_gate("2026-11-25T05:30:00-05:00", recipient_tz="America/Los_Angeles", kind="outreach")
        self.assertFalse(before_et.allow)
        self.assertEqual(before_et.defer_until, datetime(2026, 11, 25, 6, 1, tzinfo=ET))

    def test_blackout_thu_through_sun_blocked(self):
        holidays, _ = _reload()
        for ts in (
            "2026-11-26T10:00:00-05:00",
            "2026-11-27T10:00:00-05:00",
            "2026-11-28T10:00:00-05:00",
            "2026-11-29T16:00:00-05:00",
        ):
            gate = holidays.outreach_gate(ts, kind="outreach")
            self.assertFalse(gate.allow, ts)
            self.assertEqual(gate.defer_until, datetime(2026, 11, 30, 6, 1, tzinfo=ET), ts)

    def test_monday_nov30_open_and_tuesday_dec1_allowed(self):
        holidays, _ = _reload()
        early = holidays.outreach_gate("2026-11-30T05:59:00-05:00", kind="outreach")
        self.assertFalse(early.allow)
        self.assertEqual(early.defer_until, datetime(2026, 11, 30, 6, 1, tzinfo=ET))
        monday_open = holidays.outreach_gate("2026-11-30T06:01:00-05:00", kind="outreach")
        self.assertTrue(monday_open.allow)
        monday_mid = holidays.outreach_gate("2026-11-30T09:00:00-05:00", kind="outreach")
        self.assertTrue(monday_mid.allow)
        tuesday = holidays.outreach_gate("2026-12-01T10:00:00-05:00", kind="outreach")
        self.assertTrue(tuesday.allow)

    def test_non_holiday_friday_allowed(self):
        holidays, _ = _reload()
        # Friday Dec 4, 2026 is a normal business Friday, not the day after a major holiday.
        fri = holidays.outreach_gate("2026-12-04T10:00:00-05:00", kind="outreach")
        self.assertTrue(fri.allow)
        # Friday after Veterans Day (Wed Nov 11) must also stay open.
        after_minor = holidays.outreach_gate("2026-11-13T10:00:00-05:00", kind="outreach")
        self.assertTrue(after_minor.allow)


class HeldDraftAutoRelease(unittest.TestCase):
    def setUp(self):
        self._env = {k: os.environ.get(k) for k in (
            "AQ_CONTACT_AS_OF", "SEND_QUEUE_PATH", "SENT_LEDGER_PATH",
            "GMAIL_SENT_INDEX_PATH", "SEND_QUEUE_LOCK", "SEND_QUEUE_HOLDS_PATH",
            "AQ_ROOT", "VOUCH_STATUS_OVERRIDE", "SUPPRESSION_PATH",
        )}
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        os.environ["VOUCH_STATUS_OVERRIDE"] = "200"
        os.environ["SEND_QUEUE_PATH"] = str(self.root / "send-queue.tsv")
        os.environ["SENT_LEDGER_PATH"] = str(self.root / "sent-ledger.tsv")
        os.environ["GMAIL_SENT_INDEX_PATH"] = str(self.root / "gmail-sent-index.tsv")
        os.environ["SEND_QUEUE_LOCK"] = str(self.root / "send-queue.lock")
        os.environ["SEND_QUEUE_HOLDS_PATH"] = str(self.root / "send-queue-holds.tsv")
        os.environ["SUPPRESSION_PATH"] = str(self.root / "suppression.tsv")
        os.environ["AQ_ROOT"] = str(self.root)
        (self.root / "send-queue.tsv").write_text(
            "send_at_et\ttask\tto\tsubject\tgmail_draft_id\tstatus\n", encoding="utf-8")

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _sq(self):
        _, sq = _reload()
        return sq

    def test_refuses_explicit_send_at_inside_blackout(self):
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-25T10:30:00-05:00"
        sq = self._sq()
        rc = sq.cmd_draft(
            "lead@example.com", "A mobile plan - Example", BODY, "T-TEST",
            commercial=True, send_at="2026-11-27 11:00",
        )
        self.assertEqual(rc, 10)
        fields, rows = sq.load_queue()
        self.assertEqual(rows, [])
        self.assertEqual(sq.load_holds(), [])

    def test_wednesday_afternoon_hold_releases_monday_601am(self):
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-25T17:05:00-05:00"
        sq = self._sq()
        rc = sq.cmd_draft(
            "lead@example.com", "A mobile plan - Example", BODY, "T-TEST",
            commercial=True,
        )
        self.assertEqual(rc, 0)
        _, rows = sq.load_queue()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "held-draft")
        self.assertEqual(rows[0]["send_at_et"], "2026-11-30 06:01")
        holds = sq.load_holds()
        self.assertEqual(len(holds), 1)
        self.assertTrue(holds[0]["hold_reason"])
        self.assertEqual(holds[0]["release_at_et"], "2026-11-30 06:01")
        self.assertTrue(holds[0]["resume_condition"])
        self.assertFalse(any("2026-11-2" in (r.get("send_at_et") or "") and r["send_at_et"][:10] in {
            "2026-11-26", "2026-11-27", "2026-11-28", "2026-11-29"} for r in rows))

        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-29T16:00:00-05:00"
        sq = self._sq()
        released = sq.release_holds()
        self.assertEqual(released, [])
        self.assertEqual(sq.load_queue()[1][0]["status"], "held-draft")
        due_out = []
        import io, contextlib
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = sq.cmd_due()
        self.assertEqual(rc, 0)
        self.assertIn("No queued drafts are due", buf.getvalue())

        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-30T06:01:00-05:00"
        sq = self._sq()
        # t1459u: no per-item authorization -> the hold stays, annotated, and nothing is due.
        released = sq.release_holds()
        self.assertEqual(released, [])
        self.assertEqual(sq.load_queue()[1][0]["status"], "held-draft")
        self.assertIn(sq.AUTH_GATE_TAG, sq.load_holds()[0]["hold_reason"])
        self.assertEqual(
            sq.cmd_authorize("T-TEST", "lead@example.com", "A mobile plan - Example", "t1459u test",
                             "fit,permission,dedupe,copy"), 0)
        sq = self._sq()
        released = sq.release_holds()
        self.assertEqual(len(released), 1)
        self.assertEqual(sq.load_queue()[1][0]["status"], "queued")
        self.assertEqual(sq.load_holds(), [])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = sq.cmd_due()
        self.assertEqual(rc, 0)
        self.assertIn("lead@example.com", buf.getvalue())

    def test_wednesday_morning_stages_as_queued_not_held(self):
        os.environ["AQ_CONTACT_AS_OF"] = "2026-11-25T10:30:00-05:00"
        sq = self._sq()
        rc = sq.cmd_draft(
            "lead@example.com", "A mobile plan - Example", BODY, "T-TEST",
            commercial=True,
        )
        self.assertEqual(rc, 0)
        _, rows = sq.load_queue()
        self.assertEqual(rows[0]["status"], "queued")
        self.assertTrue(rows[0]["send_at_et"].startswith("2026-11-25"))
        self.assertEqual(sq.load_holds(), [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
