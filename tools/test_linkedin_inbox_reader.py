"""COS-270 regression tests: LinkedIn reads must enumerate unanswered threads, self-heal, and escalate."""
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import linkedin_inbox_reader as r  # noqa: E402

NOW = dt.datetime(2026, 12, 3, 21, 30, tzinfo=r.ET)
THREADS = [
    {"name": "Person-04", "time": "9:18 PM", "snippet": "You: I think so", "mine": True, "sys": False},
    {"name": "Queens, a puzzle by LinkedIn", "time": "7:01 PM", "snippet": "LinkedIn Offer", "mine": False, "sys": True},
    {"name": "Person-21", "time": "4:30 PM", "snippet": "Person-21: Perfect", "mine": False, "sys": False,
     "msgs": [{"sender": "Example Owner", "text": "thanks"}, {"sender": "Person-21", "text": "Is there a number he can reach you at?"}]},
    {"name": "Person-22", "time": "Dec 2", "snippet": "Jack: Hey Rodney", "mine": False, "sys": False},
    {"name": "Old Thread", "time": "Nov 28", "snippet": "Thanks!", "mine": False, "sys": False,
     "msgs": [{"sender": "Old Thread", "text": "hi"}, {"sender": "Example Owner", "text": "Thanks!"}]},
]


def ok_runner(*_a, **_k):
    return {"ok": True, "signed_in": True, "url": "https://www.linkedin.com/messaging/", "threads": THREADS}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name)
        (self.q / "state").mkdir()

    def tearDown(self):
        self.tmp.cleanup()


class TimeParse(unittest.TestCase):
    def test_formats(self):
        self.assertEqual(r.list_time_to_dt("4:30 PM", NOW).hour, 16)
        self.assertEqual(r.list_time_to_dt("Dec 2", NOW).day, 2)
        self.assertEqual(r.list_time_to_dt("Tue", NOW).weekday(), 1)
        self.assertEqual(r.list_time_to_dt("Dec 20", NOW).year, 2025)
        self.assertIsNone(r.list_time_to_dt("", NOW))


class Unanswered(unittest.TestCase):
    def test_enumerates_only_threads_where_they_spoke_last(self):
        names = [x["name"] for x in r.unanswered_rows(THREADS, NOW)]
        self.assertEqual(names, ["Person-21", "Person-22"])

    def test_opened_thread_beats_snippet(self):
        t = {"name": "X", "time": "1:00 PM", "snippet": "X: hi", "mine": False, "sys": False,
             "msgs": [{"sender": "Example Owner", "text": "sent"}]}
        self.assertFalse(r.is_unanswered(t))


class FalsePositives(unittest.TestCase):
    """COS-270 regressions: Person-23 (InMail subject preview) and Person-24 (deleted messages)."""
    PERSON_23 = {"name": "Person-23", "time": "Dec 1", "snippet": "Sr. Mobile Applications Developer Opportunity (Direct Hire)",
                "mine": False, "sys": False,
                "msgs": [{"sender": "Person-23", "text": "I don't have any opportunities that would align right now."},
                         {"sender": "Example Owner", "text": "Thanks Person-23, I appreciate you getting back to me."}]}
    PERSON_24 = {"name": "Person-24", "time": "Dec 2", "snippet": "This message has been deleted.", "mine": False, "sys": False,
                "msgs": [{"sender": "Person-24", "text": "I actually moved on in September"},
                         {"sender": "Example Owner", "text": "Ah, makes sense. What are you working on now, Person-24?"},
                         {"sender": "Example Owner", "text": "This message has been deleted."},
                         {"sender": "Example Owner", "text": "This message has been deleted."}]}

    def test_inmail_subject_preview_uses_opened_thread(self):
        self.assertTrue(r.preview_ambiguous(self.PERSON_23))
        self.assertFalse(r.is_unanswered(self.PERSON_23))

    def test_deleted_messages_do_not_hide_last_speaker(self):
        self.assertTrue(r.preview_ambiguous(self.PERSON_24))
        self.assertFalse(r.is_unanswered(self.PERSON_24))

    def test_their_deleted_message_after_our_reply_is_ignored(self):
        t = {"name": "Pat Q", "time": "1:00 PM", "snippet": "This message has been deleted.", "mine": False, "sys": False,
             "msgs": [{"sender": "Pat Q", "text": "hi"}, {"sender": "Example Owner", "text": "hey"},
                      {"sender": "Pat Q", "text": "This message has been deleted."}]}
        self.assertFalse(r.is_unanswered(t))

    def test_real_message_after_deleted_still_counts(self):
        t = dict(self.PERSON_24, msgs=self.PERSON_24["msgs"] + [{"sender": "Person-24", "text": "A startup in NYC"}])
        self.assertTrue(r.is_unanswered(t))
        self.assertEqual(r.unanswered_rows([t], NOW)[0]["gist"], "A startup in NYC")

    def test_unopened_ambiguous_preview_is_unknown_not_unanswered(self):
        t = {k: v for k, v in self.PERSON_23.items() if k != "msgs"}
        self.assertIsNone(r.is_unanswered(t))
        self.assertEqual(r.unanswered_rows([t], NOW), [])

    def test_named_preview_still_counts_without_opening(self):
        t = {"name": "Person-22", "time": "Dec 2", "snippet": "Jack: Hey Rodney", "mine": False, "sys": False}
        self.assertFalse(r.preview_ambiguous(t))
        self.assertTrue(r.is_unanswered(t))

    def test_unanswered_rows_excludes_both_false_positives(self):
        self.assertEqual(r.unanswered_rows([self.PERSON_23, self.PERSON_24], NOW), [])


class Closers(Base):
    CLOSERS = [
        ("Person-25", "Sounds great. I'll get that over to you sometime this month. Really appreciate it!"),
        ("Person-26", "ok, i will share relevant job opportunities once i receive from client."),
        ("Person-48 (LION)", "Person-48: You're very welcome"),
        ("Person-27", "Person-27: Nice well there are a lot of great opportunities right now"),
        ("Person-28", "Person-28: Thank you and very nice man! Always more out there! I'll keep an eye out for you."),
        ("Person-70", "Person-70: And to you too. Hope you have a great weekend"),
        ("Person-21", "Perfect he should be reaching out soon!"),
    ]
    NEEDED = [
        ("Person-13", "Do you want to send the zoom link or me?"),
        ("Person-14", "I'm happy for the weekend early morning if that works for you. Thanks"),
        ("Person-22", "Jack: Hey Rodney, doing alright -- how are you?"),
        ("Person-15", "Required Education, Experience, and Skills Bachelor's degree in Computer Science"),
        ("Person-16", "Text me - 555-010-0177"),
        ("Person-17", "Hey Rodney! let me know if you're still available to meet now"),
        ("Person-18", "I would stay clear of it, I am open to other opportunities currently"),
        ("Person-19, MBA", "Thanks! The client wants to schedule a call for Monday"),
        ("Recruiter X", "Thanks for connecting. I have a Staff AI Engineer position you'd be great for"),
    ]

    def test_closers_are_no_reply_needed(self):
        for name, text in self.CLOSERS:
            self.assertEqual(r.classify_reply_needed(text, name), (False, "closer"), name)

    def test_questions_asks_scheduling_opportunities_stay_reply_needed(self):
        for name, text in self.NEEDED:
            self.assertTrue(r.classify_reply_needed(text, name)[0], name)

    def test_unknown_banter_errs_toward_reply_needed(self):
        self.assertEqual(r.classify_reply_needed("Jason: Bold is my middle name", "Person-20"), (True, "unrecognized"))

    def test_manual_mark_expires_on_new_message(self):
        (self.q / r.NO_REPLY_TSV).write_text("name\tgist_prefix\tmarked_at\treason\nPerson-20\tBold is my middle name\tx\tbanter\n")
        t = {"name": "Person-20", "time": "Nov 27", "snippet": "Jason: Bold is my middle name", "mine": False, "sys": False}
        self.assertEqual(r.unanswered_rows([t], NOW, queue=self.q), [])
        t2 = dict(t, snippet="Jason: Are you free next week?")
        self.assertEqual(len(r.unanswered_rows([t2], NOW, queue=self.q)), 1)

    def test_closers_do_not_trigger_alert(self):
        threads = [{"name": "Person-48 (LION)", "time": "Dec 2", "snippet": "Person-48: You're very welcome", "mine": False, "sys": False}]
        res = r.read_inbox(self.q, now=NOW, send_imsg=False, healer=lambda: "x",
                           runner=lambda *a, **k: {"ok": True, "signed_in": True, "threads": threads})
        self.assertEqual(res["unanswered"], [])
        self.assertEqual(len(res["closers"]), 1)
        self.assertFalse((self.q / "ALERT-LINKEDIN-UNANSWERED.flag").exists())
        self.assertIn("Person-48", (self.q / r.CLOSERS_TSV).read_text())


class ReadInbox(Base):
    def test_success_enumerates_writes_heartbeat_and_escalates_old(self):
        res = r.read_inbox(self.q, now=NOW, send_imsg=False, runner=ok_runner, healer=lambda: "x")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(len(res["unanswered"]), 2)
        self.assertIn("2026-12-03 21:30 ET", (self.q / "state/linkedin-last-read.txt").read_text())
        tsv = (self.q / r.UNANSWERED_TSV).read_text()
        self.assertIn("Person-21", tsv)
        self.assertIn("Person-22", tsv)
        # Jack waited > 12 h -> real alert, not just a log line
        self.assertTrue((self.q / "ALERT-LINKEDIN-UNANSWERED.flag").exists())

    def test_failure_self_heals_then_alerts_and_writes_no_heartbeat(self):
        calls, healed = [], []
        def bad(*_a, **_k):
            calls.append(1)
            return {"ok": False, "signed_in": False, "error": "auth-wall", "threads": []}
        res = r.read_inbox(self.q, now=NOW, send_imsg=False, runner=bad, healer=lambda: healed.append(1) or "rc=0")
        self.assertEqual(res["status"], "failed")
        self.assertEqual(len(calls), 2)
        self.assertEqual(len(healed), 1)
        self.assertFalse((self.q / "state/linkedin-last-read.txt").exists())
        self.assertTrue((self.q / "ALERT-LINKEDIN-AUTH.flag").exists())

    def test_heal_then_success(self):
        seq = [{"ok": False, "error": "timeout-600s", "threads": []}, ok_runner()]
        res = r.read_inbox(self.q, now=NOW, send_imsg=False, runner=lambda *a, **k: seq.pop(0), healer=lambda: "rc=0")
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["healed"], "rc=0")

    def test_zero_threads_is_not_a_read(self):
        res = r.read_inbox(self.q, now=NOW, send_imsg=False, healer=lambda: "rc=0",
                           runner=lambda *a, **k: {"ok": False, "signed_in": True, "error": "zero-threads", "threads": []})
        self.assertEqual(res["status"], "failed")
        self.assertFalse((self.q / "state/linkedin-last-read.txt").exists())
        self.assertTrue((self.q / "ALERT-LINKEDIN-READ-FAILED.flag").exists())

    def test_pause_skips_and_force_overrides(self):
        (self.q / "MEETING_PAUSE.flag").write_text("x")
        self.assertEqual(r.read_inbox(self.q, now=NOW, send_imsg=False, runner=ok_runner)["status"], "skipped-paused")
        self.assertEqual(r.read_inbox(self.q, now=NOW, send_imsg=False, runner=ok_runner, force=True)["status"], "ok")


class SlaIntegration(Base):
    def test_stale_sla_runs_headless_reader_before_sweep(self):
        import linkedin_reply_sla as sla
        calls = []
        (self.q / "state/linkedin-sla-refresh-last").write_text("recent\n")  # no real sweep launch in tests
        orig = sla._headless_read
        sla._headless_read = lambda queue: calls.append(queue) or {"status": "ok"}
        try:
            info = sla.ensure_fresh_linkedin(self.q, now=NOW, launch=True, send_imsg=False, self_heal=True)
        finally:
            sla._headless_read = orig
        self.assertEqual(len(calls), 1)
        self.assertIn("headless_read", info)

    def test_stale_beyond_escalation_raises_real_alert(self):
        import linkedin_reply_sla as sla
        (self.q / "state/linkedin-last-read.txt").write_text("2026-12-03 07:00 ET\n")
        (self.q / "state/linkedin-sla-refresh-last").write_text("recent\n")
        orig = sla._headless_read
        sla._headless_read = lambda queue: {"status": "failed", "error": "auth-wall"}
        try:
            sla.ensure_fresh_linkedin(self.q, now=NOW, launch=True, send_imsg=False, self_heal=True)
        finally:
            sla._headless_read = orig
        self.assertTrue((self.q / "ALERT-LINKEDIN-STALE.flag").exists())
        esc = self.q / "ESCALATIONS.md"
        self.assertTrue(esc.exists() and "LINKEDIN-STALE" in esc.read_text())


class LiveSummary(Base):
    def test_summary_reads_live_file(self):
        import linkedin_reply_sla as sla
        self.assertIsNone(sla.live_inbox_summary(self.q)["live_unanswered"])
        r.read_inbox(self.q, now=NOW, send_imsg=False, runner=ok_runner, healer=lambda: "x")
        sm = sla.live_inbox_summary(self.q)
        self.assertEqual(sm["live_unanswered"], 2)
        self.assertEqual(sm["live_unanswered_names"], ["Person-21", "Person-22"])


class SandboxSafety(Base):
    def test_non_live_queue_never_self_heals_or_escalates(self):
        import linkedin_reply_sla as sla
        (self.q / "state/linkedin-sla-refresh-last").write_text("recent\n")
        calls = []
        orig = sla._headless_read
        sla._headless_read = lambda queue: calls.append(queue) or {"status": "ok"}
        try:
            info = sla.ensure_fresh_linkedin(self.q, now=NOW, launch=True)
        finally:
            sla._headless_read = orig
        self.assertEqual(calls, [])
        self.assertNotIn("escalated", info)
        self.assertFalse((self.q / "ESCALATIONS.md").exists())


class PartialRead(Base):
    """Dec 4 2026: 4-7 of 40 threads rendered under load; the reader overwrote the unanswered list and refreshed the heartbeat."""

    def _full(self):
        threads = [dict(THREADS[3], name=f"Person {i}", snippet=f"Person {i}: hello?") for i in range(24)]
        return {"ok": True, "signed_in": True, "threads": threads}

    def _short(self):
        return {"ok": True, "signed_in": True, "threads": [THREADS[3]]}

    def test_small_inbox_without_baseline_is_not_partial(self):
        res = r.read_inbox(self.q, now=NOW, send_imsg=False, healer=lambda: "x", runner=lambda *a, **k: self._short(), settle=lambda: None)
        self.assertEqual(res["status"], "ok")

    def test_short_read_after_full_read_keeps_list_and_skips_heartbeat(self):
        r.read_inbox(self.q, now=NOW, send_imsg=False, healer=lambda: "x", runner=lambda *a, **k: self._full(), settle=lambda: None)
        before = (self.q / "state/linkedin-last-read.txt").read_text()
        later = NOW + dt.timedelta(minutes=30)
        res = r.read_inbox(self.q, now=later, send_imsg=False, healer=lambda: "x", runner=lambda *a, **k: self._short(), settle=lambda: None)
        self.assertEqual(res["status"], "partial")
        self.assertEqual((self.q / "state/linkedin-last-read.txt").read_text(), before)
        carried = [x for x in res["unanswered"] if x.get("carried_from_previous_read")]
        self.assertGreaterEqual(len(carried), 20)
        self.assertIn("\tpartial\t", (self.q / r.READER_LOG).read_text())

    def test_retry_recovers_a_truncated_render(self):
        r.read_inbox(self.q, now=NOW, send_imsg=False, healer=lambda: "x", runner=lambda *a, **k: self._full(), settle=lambda: None)
        seq = iter([self._short(), self._full()])
        res = r.read_inbox(self.q, now=NOW + dt.timedelta(minutes=30), send_imsg=False, healer=lambda: "x",
                           runner=lambda *a, **k: next(seq), settle=lambda: None)
        self.assertEqual(res["status"], "ok")
        self.assertEqual(res["threads"], 24)

    def test_three_partials_in_a_row_raise_an_alert(self):
        r.read_inbox(self.q, now=NOW, send_imsg=False, healer=lambda: "x", runner=lambda *a, **k: self._full(), settle=lambda: None)
        for i in range(1, 4):
            r.read_inbox(self.q, now=NOW + dt.timedelta(minutes=30 * i), send_imsg=False, healer=lambda: "x",
                         runner=lambda *a, **k: self._short(), settle=lambda: None)
        self.assertTrue((self.q / "ALERT-LINKEDIN-READ-FAILED.flag").exists())


if __name__ == "__main__":
    unittest.main()
