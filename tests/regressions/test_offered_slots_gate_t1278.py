"""t1278u (Rodney, Nov 25 2026 9:10 AM, "this is a big failure"): today's sweep found the same slots offered to
several people and offered slots clashing with booked calls (Company-07 and Company-10 Mon 11/30). state/offered_slots.tsv
is now a hard pre-send gate for every agent. Replays of the real cases must be BLOCKED; clean offers must pass.
Offline: calendar snapshot and ledger are fixtures, nothing is sent."""
import datetime as dt
import json
import os
import subprocess
import unittest
from pathlib import Path
from zoneinfo import ZoneInfo

from _rt import AQ, Base, _REAL_POPEN
import offered_slots as o
import outreach_sender

ET = ZoneInfo("America/Detroit")
NOW = dt.datetime(2026, 11, 24, 11, 0, tzinfo=ET)   # Tue Nov 24, when the double offers went out
TODAY = dt.datetime(2026, 11, 25, 9, 10, tzinfo=ET)  # Wed Nov 25 corrected sends

BUSY = [("2026-11-30T13:00", "2026-11-30T13:30", "Rodney x Wendy - Company-07 Intro Chat"),
        ("2026-11-30T15:00", "2026-11-30T15:30", "Company-10 phone interview (Person-44)"),
        ("2026-12-01T16:00", "2026-12-01T16:30", "Rodney <> Mike (Company-13)"),
        ("2026-12-02T15:00", "2026-12-02T15:30", "Rodney // Yoni"),
        ("2026-11-25T14:00", "2026-11-25T14:25", "Rodney / Person-25 (Mydas)")]


def cal(q, fetched):
    (q / "state").mkdir(exist_ok=True)
    (q / "state" / "calendar-busy.json").write_text(json.dumps({"fetched_at": fetched.isoformat(), "busy": [
        {"start": a + ":00-05:00", "end": b + ":00-05:00", "summary": n} for a, b, n in BUSY]}))


def blocked(test, ok, problems, slot, needle):
    test.assertFalse(ok, problems)
    test.assertIn(slot, problems)
    test.assertTrue(any(needle in w for w in problems[slot]), problems[slot])


class Gate(Base):
    def setUp(self):
        super().setUp()
        cal(self.queue, NOW - dt.timedelta(hours=1))

    def test_real_double_offers_are_blocked(self):
        q = self.queue
        # Person-30 was offered Tue 12/1 2pm first (Nov 23)
        ok, _, _ = o.gate(q, "Person-30 <contact-c87e2a55@example.com>", "1a0000000000000d", "gmail", "grok",
                          "Would Tue 12/1 at 11am or 2pm, or Wed 12/2 at 12pm ET work?", now=NOW - dt.timedelta(days=1))
        self.assertTrue(ok)
        # Instinct then offered Tue 12/1 2pm to Person-17 at Halcyon: BLOCKED (offered to someone else)
        ok, _, p = o.gate(q, "Person-17 (Halcyon)", "linkedin-halcyon-person-17", "linkedin", "instinct",
                          "Does Tue 12/1 at 2pm or Wed 12/2 at 1:30pm ET work?", now=NOW)
        blocked(self, ok, p, "2026-12-01 14:00", "offered to Person-30")
        self.assertNotIn("2026-12-02 13:30", [r["slot_start"] for r in o.read(q / "state/offered_slots.tsv", o.SLOTS_COLS)
                                              if "Person-17" in r["person"]], "all or nothing: a blocked message records no slot")
        # PM-021: 11:30 is back-to-back with Person-30's 11:00-11:30, so the 10/5 sibling buffer blocks it.
        ok, _, p = o.gate(q, "Person-71 <contact-427b6a7d@example.com>", "1a0000000000000e", "gmail",
                          "codex", "Would Tue 12/1 at 11:30am ET work?", now=NOW)
        blocked(self, ok, p, "2026-12-01 11:30", "offered to Person-30")
        # Person-71 gets Tue 12/1 12pm, then Person-55 is offered the same slot: BLOCKED
        self.assertTrue(o.gate(q, "Person-71 <contact-427b6a7d@example.com>", "1a0000000000000e", "gmail",
                               "codex", "Would Tue 12/1 at 12pm ET work?", now=NOW)[0])
        ok, _, p = o.gate(q, "Person-55 <contact-c7272588@example.com>", "1a0000000000000f", "gmail", "codex",
                          "Would Tue 12/1 at 12pm ET work for a quick call?", now=NOW)
        blocked(self, ok, p, "2026-12-01 12:00", "offered to Person-71")
        # Person-13 and Person-41: same later Tue 12/1 slot to both over LinkedIn
        self.assertTrue(o.gate(q, "Person-13 (Company-17)", "li-person-13", "linkedin", "instinct", "Tue 12/1 at 1pm ET?", now=NOW)[0])
        ok, _, p = o.gate(q, "Person-41", "li-person-41", "linkedin", "instinct", "Tue 12/1 at 1pm ET?", now=NOW)
        blocked(self, ok, p, "2026-12-01 13:00", "offered to Person-13")

    def test_calendar_clashes_are_blocked(self):
        q = self.queue
        ok, _, p = o.gate(q, "Person-45 <contact-ba3568d5@example.com>", "1a00000000000010", "gmail", "grok",
                          "Would Mon Nov 30 at 1pm ET work?", now=dt.datetime(2026, 11, 23, 7, 17, tzinfo=ET))
        blocked(self, ok, p, "2026-11-30 13:00", "Company-07")
        ok, _, p = o.gate(q, "Person-30", "t", "gmail", "grok", "Mon Nov 30 at 3pm ET?", now=dt.datetime(2026, 11, 23, 7, 17, tzinfo=ET))
        blocked(self, ok, p, "2026-11-30 15:00", "Company-10")
        # the 10-minute buffer before a call also counts: a 2:30pm half hour runs into Company-10 at 3pm
        ok, _, p = o.gate(q, "Someone New", "t2", "gmail", "grok", "Mon Nov 30 at 2:30pm ET?", now=dt.datetime(2026, 11, 23, 7, 17, tzinfo=ET))
        blocked(self, ok, p, "2026-11-30 14:30", "Company-10")

    def test_holiday_recovery_and_lead_time(self):
        q = self.queue
        # Person-46 was offered Fri 11/27 1pm (day after Thanksgiving) and Wed 11/25 1:30pm
        ok, _, p = o.gate(q, "Person-46 <contact-56db456a@example.com>", "1a00000000000011", "gmail", "grok",
                          "Would Fri Nov 27 at 1pm ET work?", now=NOW)
        blocked(self, ok, p, "2026-11-27 13:00", "business day")
        ok, _, p = o.gate(q, "Person-46 <contact-56db456a@example.com>", "1a00000000000011", "gmail", "grok",
                          "Would Wed Nov 25 at 1:30pm ET work?", now=NOW)
        blocked(self, ok, p, "2026-11-25 13:30", "business day(s) out")
        # Sent Wed 11/25: Mon 11/30 is only one business day out (Thu-Sun closed) -> blocked; Tue 12/1 passes
        ok, _, p = o.gate(q, "Person-45 <contact-ba3568d5@example.com>", "1a00000000000010", "gmail", "grok",
                          "Would Mon Nov 30 at 2pm ET work?", now=TODAY)
        blocked(self, ok, p, "2026-11-30 14:00", "1 business day")
        cal(q, TODAY - dt.timedelta(minutes=10))
        self.assertTrue(o.gate(q, "Person-45 <contact-ba3568d5@example.com>", "1a00000000000010", "gmail", "grok",
                               "Would Tue Dec 1 at 2pm ET work?", now=TODAY)[0])

    def test_stale_calendar_blocks(self):
        cal(self.queue, NOW - dt.timedelta(hours=7))
        ok, _, p = o.gate(self.queue, "Person-49 <contact-7aad0640@example.com>", "", "gmail", "grok", "Wed Dec 9 at 3pm ET?", now=NOW)
        blocked(self, ok, p, "2026-12-09 15:00", "stale")

    def test_clean_offers_pass_and_are_recorded_atomically(self):
        q = self.queue
        cal(q, TODAY - dt.timedelta(minutes=10))
        ok, slots, p = o.gate(q, "Person-49 <contact-7aad0640@example.com>", "", "gmail", "grok",
                              "Hi Nik,\n\nWould Wed Dec 9 at 3pm or 4pm ET, or Thu Dec 10 at 11am ET work for you?\n\nRodney", now=TODAY)
        self.assertTrue(ok, p)
        self.assertEqual(slots, ["2026-12-09 15:00", "2026-12-09 16:00", "2026-12-10 11:00"])
        rows = o.read(q / "state/offered_slots.tsv", o.SLOTS_COLS)
        self.assertEqual(sorted(r["slot_start"] for r in rows), slots)
        self.assertTrue(all(r["status"] == "offered" for r in rows))
        # resending to the same person (same email) is idempotent, never a self-clash, never a duplicate row
        self.assertTrue(o.gate(q, "contact-7aad0640@example.com", "", "gmail", "outreach_sender", "Wed Dec 9 at 3pm ET?", now=TODAY)[0])
        self.assertEqual(len(o.read(q / "state/offered_slots.tsv", o.SLOTS_COLS)), 3)
        # Person-72 then asks for the same Wed 12/9 3pm: blocked
        ok, _, p = o.gate(q, "Person-72 <contact-058bfc43@example.com>", "", "gmail", "grok", "Wed Dec 9 at 3pm ET?", now=TODAY)
        blocked(self, ok, p, "2026-12-09 15:00", "offered to Person-49")
        # a message with no proposed times is never touched
        self.assertEqual(o.gate(q, "contact-1f1cecd2@example.com", "", "gmail", "grok", "Thanks, talk soon. We raised $5M in 2 weeks.", now=TODAY), (True, [], {}))

    def test_legacy_ledger_migrates(self):
        q = self.queue
        cal(q, TODAY - dt.timedelta(minutes=10))
        (q / "state" / "offered_slots.tsv").write_text(
            "who\tchannel\tthread\tslots\toffered_at\tstatus\n"
            "Person-30 (contact-c87e2a55@example.com)\tgmail\t1a0000000000000d\t2026-12-01 11:00 ET; 2026-12-02 11:00 ET\t2026-11-25 08:51 ET\tHELD\n"
            "Person-13 (Company-17)\tlinkedin\tli\t2026-11-30 11:30 ET\t2026-11-24 11:17 ET\tCLASH_NEEDS_CORRECTION\n")
        ok, _, p = o.gate(q, "Haris <contact-8990a199@example.com>", "", "gmail", "grok", "Tue Dec 1 at 11am ET?", now=TODAY)
        blocked(self, ok, p, "2026-12-01 11:00", "offered to Person-30")
        self.assertTrue(o.gate(q, "Haris <contact-8990a199@example.com>", "", "gmail", "grok", "Thu Dec 3 at 3pm ET?", now=TODAY)[0])

    def test_handoff_gate_for_instinct_and_dots(self):
        q = self.queue
        cal(q, TODAY - dt.timedelta(minutes=10))
        self.assertTrue(o.gate(q, "Person-17 (Halcyon)", "li-contact17", "linkedin", "grok",
                               "Wed 12/2 at 1:30pm, or Thu 12/3 at 1pm or 2pm ET", now=TODAY)[0])
        ok, p = o.gate_handoff(q, "Send Person-17: Would Wed 12/2 at 1:30pm, or Thu 12/3 at 1pm or 2pm ET work?", now=TODAY)
        self.assertTrue(ok, p)
        ok, p = o.gate_handoff(q, "Send Person-41: Would Thu 12/3 at 1pm ET work?", now=TODAY)
        self.assertFalse(ok, "Thu 12/3 1pm is cleared for Person-17, not Person-41")
        ok, p = o.gate_handoff(q, "Send Person-41: Would Tue 12/8 at 12pm ET work?", now=TODAY)
        self.assertFalse(ok, "never cleared")
        ok, p = o.gate_handoff(q, "Tell Person-25 yes to Wed 11/25 at 2pm (booked)", now=TODAY)
        self.assertTrue(ok, p)

    def test_senders_are_wired(self):
        q = self.queue
        cal(q, TODAY - dt.timedelta(minutes=10))
        o.gate(q, "Person-49 <contact-7aad0640@example.com>", "", "gmail", "grok", "Wed Dec 9 at 3pm ET?", now=TODAY)
        os.environ["AQ_SCHED_NOW"] = TODAY.isoformat()
        try:
            why = outreach_sender.slot_gate({"to": "contact-058bfc43@example.com", "subject": "Re: x", "body": "Would Wed Dec 9 at 3pm ET work?"}, queue=q)
            self.assertIn("offered to Person-49", why)
            self.assertEqual(outreach_sender.slot_gate({"to": "contact-058bfc43@example.com", "subject": "Re: x", "body": "Would Wed Dec 9 at 1pm ET work?"}, queue=q), "")
            self.assertEqual(outreach_sender.slot_gate({"to": "contact-1022b0c3@example.com", "subject": "hi", "body": "no times here"}, queue=q), "")
        finally:
            os.environ.pop("AQ_SCHED_NOW", None)
        sh = (AQ / "tools" / "imsg_send.sh").read_text()
        self.assertIn("gate-handoff", sh)
        self.assertIn("slot-gate-blocked", sh)
        # end to end through the real imsg_send.sh: the gate exits 4 before any reservation or osascript
        msg = self.root / "handoff.txt"
        msg.write_text("Send Person-41: Would Thu 12/3 at 1pm ET work?")
        env = dict(os.environ, AGENT_QUEUE=str(q), IMSG_OSA_BIN="/usr/bin/false", AQ_SCHED_NOW=TODAY.isoformat())
        (q / "tools").mkdir(exist_ok=True)
        for f in ("offered_slots.py", "holidays.py"):
            (q / "tools" / f).write_text((AQ / "tools" / f).read_text())
        proc = _REAL_POPEN(["/bin/bash", str(AQ / "tools" / "imsg_send.sh"), "+15555550101", str(msg)], env=env,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 4, out + err)
        self.assertIn("slot-gate-blocked", out)
        self.assertFalse((q / "handoffs" / "imsg-pending").exists() and any((q / "handoffs" / "imsg-pending").iterdir()))


    def test_offers_are_phrased_in_eastern(self):
        # t1417s7094: offered times are stated in Eastern, never Pacific.
        import offered_slots as o
        from zoneinfo import ZoneInfo
        et = ZoneInfo("America/Detroit")
        text = o.human(dt.datetime(2026, 12, 1, 16, 0, tzinfo=et))
        self.assertTrue(text.endswith(" ET"), text)
        self.assertIn("4pm", text.replace(" ", "").lower())
        self.assertNotIn("PT", text)
        self.assertNotIn("Pacific", text)


if __name__ == "__main__":
    unittest.main()
