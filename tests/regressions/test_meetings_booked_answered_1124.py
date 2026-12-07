"""Nov 24, 2026, 7:35 PM ET: MEETINGS.tsv starts with '#' comment lines, so email_reply_sla's DictReader used a comment
as the header and never read meeting start/end; and the LinkedIn tracker kept alerting on Person-31 (Company-18 AI)
although the Company-18 call was booked on MEETINGS.tsv for Wed Nov 25 12:30 PM ET. Comments are skipped and a booked
meeting counts as answered."""
import datetime as dt, os, sys, tempfile, unittest
from pathlib import Path
from zoneinfo import ZoneInfo

QUEUE = Path(os.environ.get("AQ_ROOT", str(Path(__file__).resolve().parents[2])))
sys.path.insert(0, str(QUEUE / "tools"))
import email_reply_sla as es  # noqa: E402
import linkedin_reply_sla as lr  # noqa: E402

ET = ZoneInfo("America/Detroit")
MEET = ("# Meeting windows for meeting_guard.sh. Columns are tab-separated.\n# start_iso and end_iso must include an offset.\n"
        "start_iso\tend_iso\ttitle\n2026-11-25T12:30:00-05:00\t2026-11-25T12:45:00-05:00\tCompany-18 AI call (Person-67, moved from noon)\n")


class BookedAnswered(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.q = Path(self.tmp.name)
        (self.q / "MEETINGS.tsv").write_text(MEET)

    def test_comment_lines_skipped(self):
        ev = [e for e in es.load_calendar_events(self.q) if "Company-18" in (e.get("summary") or "")]
        self.assertEqual(len(ev), 1)
        self.assertEqual(ev[0]["start"], "2026-11-25T12:30:00-05:00")
        self.assertEqual(ev[0]["end"], "2026-11-25T12:45:00-05:00")

    def test_booked_meeting_counts_as_answered(self):
        now = dt.datetime(2026, 11, 24, 19, 35, tzinfo=ET)
        events = lr.booked_events(self.q, now)
        row = {"person": "Person-31", "company": "Company-18 AI", "status": "waiting", "notes": ""}
        out = lr.mark_booked(dict(row), events)
        self.assertEqual(out["status"], "replied")
        self.assertIn("meeting booked", out["notes"])
        self.assertFalse(lr.should_escalate(out, now))
        other = lr.mark_booked({"person": "Ann Lee", "company": "Acme", "status": "waiting", "notes": ""}, events)
        self.assertEqual(other["status"], "waiting")

    def test_run_sla_keeps_booked_thread_answered(self):
        now = dt.datetime(2026, 11, 24, 19, 35, tzinfo=ET)
        row = lr.empty_row(person="Person-31", company="Company-18 AI", kind="recruiter-hiring",
                           last_from_them="2026-11-24 13:09:22 ET", our_last_reply="2026-11-24 11:03:46 ET",
                           status="waiting", conversation_key="linkedin:x", link="https://www.linkedin.com/messaging/thread/x")
        lr.save_ledger(self.q / lr.LEDGER_TSV, [row])
        out = lr.run_sla(self.q, now=now, dry_run=True, enqueue=False)
        self.assertNotIn("Person-31", str(out.get("waiting") if isinstance(out, dict) else out))


if __name__ == "__main__":
    unittest.main()
