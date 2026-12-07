"""t1268u (Nov 25 2026): Person-30 was offered Mon 11/30 3pm, then Company-10 was booked at that time; the correction was
promised and never sent; Instinct offered Tue 12/1 2pm to others. End-to-end replay with a simulated calendar."""
import datetime as dt
import json
import unittest
from zoneinfo import ZoneInfo
from _rt import Base
import offered_slots as o

ET = ZoneInfo("America/Detroit")


def cal(queue, busy, fetched="2026-11-23T22:00:00-05:00"):
    (queue / "state").mkdir(exist_ok=True)
    (queue / "state" / "calendar-busy.json").write_text(json.dumps({"fetched_at": fetched, "busy": busy}))


class OfferedSlots(Base):
    def test_person30_replay_end_to_end(self):
        q = self.queue
        t0 = dt.datetime(2026, 11, 23, 22, 39, tzinfo=ET)
        cal(q, [])
        ok, _ = o.reserve(q, "Person-30", "1a0000000000000d", "gmail", "grok",
                          ["2026-11-30 15:00", "2026-12-01 11:00", "2026-12-01 14:00", "2026-12-02 12:00"],
                          status="offered", now=t0)
        self.assertTrue(ok)
        # (1) one slot is never offered to two people: Instinct's LinkedIn sweep tries Tue 12/1 2pm
        ok, problems = o.reserve(q, "LinkedIn lead", "li-77", "linkedin", "instinct", ["2026-12-01 14:00"], now=t0)
        self.assertFalse(ok)
        self.assertIn("offered to Person-30", json.dumps(problems))
        # Company-10 gets booked at Mon 3pm afterwards (simulated calendar change)
        t1 = dt.datetime(2026, 11, 24, 14, 0, tzinfo=ET)
        cal(q, [{"start": "2026-11-30T15:00:00-05:00", "end": "2026-11-30T15:30:00-05:00", "summary": "Company-10 phone interview"}],
            fetched="2026-11-24T13:55:00-05:00")
        # (2) the monitor cycle detects the overlap and drafts a correction once, escalating only that item
        out = o.check(q, now=t1, alert=False)
        kinds = [k for k, _ in out["findings"]]
        self.assertIn("CONFLICT", kinds)
        acts = o.read(q / "state" / "scheduling-actions.tsv", o.ACT_COLS)
        self.assertEqual([a["kind"] for a in acts], ["correction"])
        draft = (q / acts[0]["draft"]).read_text()
        msg = draft.split("Internal note")[0]
        self.assertIn("Here are the times that work for me", msg)
        self.assertNotIn("Mon 11/30 at 3pm", msg, "t1269u: only list what works")
        self.assertIn("Tue 12/1 at 11am", msg, "still-good offered times come first")
        self.assertNotRegex(msg.lower(), r"no longer works|doesn.t work|does not work|unavailable")
        self.assertNotIn("\u2014", draft)
        self.assertNotIn("\u2013", draft)
        o.check(q, now=t1 + dt.timedelta(minutes=10), alert=False)
        self.assertEqual(len(o.read(q / "state" / "scheduling-actions.tsv", o.ACT_COLS)), 1, "never drafted twice")
        # (3) the promise to send corrected times becomes a due item and alerts when 2 h overdue
        out = o.check(q, now=t1 + dt.timedelta(hours=2, minutes=5), alert=False)
        self.assertIn("PROMISE-OVERDUE", [k for k, _ in out["findings"]])
        # meeting_slots never offers a held/offered time to anyone else
        self.assertIn((dt.datetime(2026, 12, 2, 12, 0, tzinfo=ET), dt.datetime(2026, 12, 2, 12, 30, tzinfo=ET)),
                      o.busy_for_slots(q, now=t1))

    def test_reply_watch_and_holiday_nudge(self):
        q = self.queue
        t0 = dt.datetime(2026, 11, 25, 10, 0, tzinfo=ET)
        cal(q, [], fetched="2026-11-25T09:59:00-05:00")
        o.reserve(q, "Person-30", "th-1", "gmail", "grok", ["2026-12-01 11:00", "2026-12-02 12:00", "2026-12-02 11:00"],
                  status="offered", now=t0)
        # (4b) no answer for 48 h over Thanksgiving: nudge drafted for the next permitted business day (Mon Nov 30)
        t2 = dt.datetime(2026, 11, 27, 11, 0, tzinfo=ET)
        cal(q, [], fetched="2026-11-27T10:55:00-05:00")
        out = o.check(q, now=t2, alert=False)
        self.assertIn("NUDGE", [k for k, _ in out["findings"]])
        nudge = [a for a in o.read(q / "state" / "scheduling-actions.tsv", o.ACT_COLS) if a["kind"] == "nudge"][0]
        self.assertIn("2026-11-30 06:01", (q / nudge["draft"]).read_text())
        # (4a) she replies: booking request is opened (recheck happens in pick)
        (q / "email-reply-sla.tsv").write_text("person\tthread_id\tlast_from_them\nPerson-30\tth-1\t2026-11-30 09:30:00 ET\n")
        out = o.check(q, now=dt.datetime(2026, 11, 30, 9, 40, tzinfo=ET), alert=False)
        self.assertIn("REPLY", [k for k, _ in out["findings"]])
        cal(q, [], fetched="2026-11-30T09:39:00-05:00")
        self.assertTrue(o.reserve is not None)
        self.assertEqual(o.clashes(q, "Person-30", dt.datetime(2026, 12, 1, 11, tzinfo=ET),
                                   dt.datetime(2026, 12, 1, 11, 30, tzinfo=ET), now=dt.datetime(2026, 11, 30, 9, 40, tzinfo=ET)), [])

    def test_stale_calendar_is_flagged(self):
        q = self.queue
        cal(q, [], fetched="2026-11-24T01:00:00-05:00")
        out = o.check(q, now=dt.datetime(2026, 11, 25, 9, 0, tzinfo=ET), alert=False)
        self.assertIn("CALENDAR-STALE", [k for k, _ in out["findings"]])


if __name__ == "__main__":
    unittest.main()
