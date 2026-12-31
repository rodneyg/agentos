#!/usr/bin/env python3
"""Comms coverage: a live unanswered LinkedIn thread with no NEWER handling record is a gap (Dec 4 2026: Spradlin and Person-30
looked handled because of Dec 2 staging and resolutions that predate today's messages)."""
import datetime as dt, json, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import comms_coverage as C

NOW = dt.datetime(2026, 12, 4, 20, 0, tzinfo=C.ET)
URL = "https://www.linkedin.com/messaging/thread/2-AAAAAAAAAAAAAAAAAAAA/"


def mk(q, rows):
    (q / "state").mkdir(parents=True, exist_ok=True)
    (q / "state" / "linkedin-inbox-live.json").write_text(json.dumps({"unanswered": rows}))


def row(name="Pat", t="1:00 PM", w=7.0, url=URL):
    return {"name": name, "last_from_them": t, "waiting_hours": str(w), "thread_url": url, "reply_needed": True, "reply_reason": "question-or-ask"}


class Gap(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory(); self.q = Path(self.t.name)

    def tearDown(self):
        self.t.cleanup()

    def test_unhandled_thread_is_listed(self):
        mk(self.q, [row()])
        self.assertEqual([g["name"] for g in C.linkedin_handling_gap(self.q, NOW)], ["Pat"])

    def test_old_staging_does_not_count_new_staging_does(self):
        from stage_linkedin_instinct_replies import conversation_key
        key = conversation_key({"link": URL})
        mk(self.q, [row()])
        hdr = "staged_at_et\ttask_id\tconversation_key\tperson\tcompany\tsource\tlink\tstatus\n"
        (self.q / "linkedin-instinct-staged.tsv").write_text(hdr + f"2026-12-02 11:28:18 ET\tT-1\t{key}\tPat\t\t\t{URL}\tstaged\n")
        self.assertEqual(len(C.linkedin_handling_gap(self.q, NOW)), 1)
        (self.q / "linkedin-instinct-staged.tsv").write_text(hdr + f"2026-12-04 14:00:00 ET\tT-2\t{key}\tPat\t\t\t{URL}\tstaged\n")
        self.assertEqual(C.linkedin_handling_gap(self.q, NOW), [])

    def test_resolution_older_than_their_message_does_not_count(self):
        from stage_linkedin_instinct_replies import conversation_key
        key = conversation_key({"link": URL})
        mk(self.q, [row()])
        hdr = "resolved_at_et\tconversation_key\tperson\tverdict\tevidence\ttask_id\n"
        p = self.q / "state" / "linkedin-resolutions.tsv"
        p.write_text(hdr + f"2026-12-02 11:31 ET\t{key}\tPat\treplied-verified\tx\tT-1\n")
        self.assertEqual(len(C.linkedin_handling_gap(self.q, NOW)), 1)
        p.write_text(hdr + f"2026-12-04 15:00 ET\t{key}\tPat\treplied-verified\tx\tT-1\n")
        self.assertEqual(C.linkedin_handling_gap(self.q, NOW), [])


class Emit(unittest.TestCase):
    def test_emits_once_then_stays_quiet_and_items_are_routine(self):
        with tempfile.TemporaryDirectory() as d:
            q = Path(d)
            f = [{"key": "li-unhandled", "title": "2 LinkedIn thread(s) waiting on a reply with no handling record: A (5 h), B (6 h)", "detail": "list only"}]
            self.assertEqual(C._emit(q, f, NOW), 1)
            self.assertEqual(C._emit(q, f, NOW), 0)
            self.assertEqual(C._emit(q, [], NOW), 0)     # resolved clears the memory
            self.assertEqual(C._emit(q, f, NOW), 1)      # a recurrence alerts again
            try:
                import health_sweep as H
            except ImportError:
                self.skipTest('health_sweep.py is not part of this tree')
            sev, cat, _ = H.classify("", f[0]["title"] + " " + f[0]["detail"])
            self.assertEqual(sev, "routine")


if __name__ == "__main__":
    unittest.main()
