#!/usr/bin/env python3
"""t1422u: holiday first-contact greeting. Fresh emails in the configured window put
"Happy Holidays! Hope you're well." on the line after Hey/Hi. Replies, follow-ups, and
out-of-window emails must not include it. The official line must not trip ai_spam."""
from __future__ import annotations

import datetime as dt
import unittest
from zoneinfo import ZoneInfo

from _rt import Base, run  # noqa: F401

import copy_gate as cg
import holiday_greeting as hg
import policy

ET = ZoneInfo("America/Detroit")
LINE = "Happy Holidays! Hope you're well."
IN_WIN = dt.datetime(2026, 11, 30, 9, 0, tzinfo=ET)
OUT_WIN = dt.datetime(2026, 11, 25, 12, 0, tzinfo=ET)
JAN2 = dt.datetime(2027, 1, 2, 18, 0, tzinfo=ET)
JAN3 = dt.datetime(2027, 1, 3, 9, 0, tzinfo=ET)

FRESH = ("Hi Person-03,\n\n"
         "A founder from Newlab in Detroit is building a medical device for pelvic pain, "
         "and I thought you might want an intro. She's an ex-SpaceX engineer. "
         "Are you open to one?\n\nRodney")
FRESH_WITH = ("Hi Person-03,\n"
              f"{LINE}\n\n"
              "A founder from Newlab in Detroit is building a medical device for pelvic pain, "
              "and I thought you might want an intro. She's an ex-SpaceX engineer. "
              "Are you open to one?\n\nRodney")


def _item(body, *, mode="cold", subject="Intro - Person-03", when=IN_WIN, reply=False, task="T-1", thread_id=""):
    return {"to": "k@example.com", "subject": subject, "body": body, "mode": mode, "task": task,
            "reply": reply, "thread_id": thread_id, "when": when.isoformat(),
            "company": "Example", "recipient": {"name": "Person-03"}}


class WindowAndConfig(Base):
    def test_window_is_yearly_and_comes_from_config(self):
        rules = policy.load_rules()
        cfg = rules["holiday_greeting"]
        self.assertEqual(cfg["line"], LINE)
        self.assertEqual((cfg["start_month"], cfg["start_day"], cfg["end_month"], cfg["end_day"]), (11, 26, 1, 2))
        self.assertTrue(hg.in_window(IN_WIN, rules))
        self.assertTrue(hg.in_window(dt.datetime(2026, 11, 26, 0, 0, tzinfo=ET), rules))
        self.assertTrue(hg.in_window(dt.datetime(2026, 12, 25, 12, 0, tzinfo=ET), rules))
        self.assertTrue(hg.in_window(JAN2, rules))
        self.assertFalse(hg.in_window(OUT_WIN, rules))
        self.assertFalse(hg.in_window(JAN3, rules))
        self.assertFalse(hg.in_window(dt.datetime(2027, 11, 25, 12, 0, tzinfo=ET), rules))
        self.assertTrue(hg.in_window(dt.datetime(2027, 11, 26, 9, 0, tzinfo=ET), rules))
        # A different config moves the window without a code change.
        custom = {"holiday_greeting": {"line": "Happy New Year.", "start_month": 12, "start_day": 31,
                                       "end_month": 12, "end_day": 31}}
        self.assertTrue(hg.in_window(dt.datetime(2026, 12, 31, 12, 0, tzinfo=ET), custom))
        self.assertFalse(hg.in_window(IN_WIN, custom))
        self.assertEqual(hg.line(custom), "Happy New Year.")


class ApplyAndCheck(Base):
    def test_fresh_in_window_includes_line_right_after_greeting(self):
        out = hg.apply(FRESH, subject="Intro - Person-03", mode="cold", when=IN_WIN)
        lines = out.splitlines()
        self.assertEqual(lines[0], "Hi Person-03,")
        self.assertEqual(lines[1], LINE)
        self.assertEqual(hg.check(out, subject="Intro - Person-03", mode="cold", when=IN_WIN), [])
        res = cg.evaluate(_item(out))
        self.assertNotIn("holiday_greeting", " ".join(res["hard_fails"]), res)

    def test_fresh_in_window_missing_line_is_a_hard_fail(self):
        fails = hg.check(FRESH, subject="Intro - Person-03", mode="cold", when=IN_WIN)
        self.assertTrue(fails)
        self.assertTrue(any("missing" in f for f in fails), fails)
        res = cg.evaluate(_item(FRESH))
        self.assertFalse(res["passed"])
        self.assertTrue(any(h.startswith("holiday_greeting:") for h in res["hard_fails"]), res)

    def test_reply_excludes_the_line(self):
        reply_ok = "Hi Person-03,\n\nThursday at 2pm ET works.\n\nRodney"
        self.assertEqual(hg.check(reply_ok, subject="Re: Intro - Person-03", mode="reply", when=IN_WIN), [])
        with_line = hg.apply(FRESH_WITH, subject="Re: Intro - Person-03", mode="reply", when=IN_WIN)
        self.assertNotIn(LINE, with_line)
        res = cg.evaluate(_item(FRESH_WITH, mode="reply", subject="Re: Intro - Person-03", reply=True))
        self.assertTrue(any("holiday_greeting:" in h and "must not appear" in h for h in res["hard_fails"]), res)

    def test_followup_and_continuation_exclude_the_line(self):
        follow = "Hi Mailtrap team,\n\nI'm writing again about sponsoring the show.\n\nRodney"
        self.assertEqual(hg.check(follow, subject="Podcast sponsor follow-up - Mailtrap",
                                  task="cold-followup-20261130", mode="followup", when=IN_WIN), [])
        proposal = ("Hi Ben,\n\nFollowing my earlier note, here is my proposal quote for the site.\n\nRodney")
        self.assertFalse(hg.is_first_contact(proposal, subject="Website RFP proposal - Ben", mode="cold"))
        out = hg.apply(proposal, subject="Website RFP proposal - Ben", mode="cold", when=IN_WIN)
        self.assertNotIn(LINE, out)
        self.assertEqual(hg.check(out, subject="Website RFP proposal - Ben", mode="cold", when=IN_WIN), [])

    def test_out_of_window_excludes_the_line(self):
        out = hg.apply(FRESH, subject="Intro - Person-03", mode="cold", when=OUT_WIN)
        self.assertNotIn(LINE, out)
        self.assertEqual(hg.check(out, subject="Intro - Person-03", mode="cold", when=OUT_WIN), [])
        res = cg.evaluate(_item(FRESH_WITH, when=OUT_WIN))
        self.assertTrue(any("holiday_greeting:" in h and "outside" in h for h in res["hard_fails"]), res)
        # Jan 2 is still in; Jan 3 is out.
        self.assertEqual(hg.check(FRESH_WITH, subject="Intro - Person-03", mode="cold", when=JAN2), [])
        self.assertTrue(hg.check(FRESH_WITH, subject="Intro - Person-03", mode="cold", when=JAN3))

    def test_no_duplicate_lines(self):
        dup = f"Hi Person-03,\n{LINE}\n{LINE}\n\nJust checking in.\n\nRodney"
        fails = hg.check(dup, subject="Intro - Person-03", mode="cold", when=IN_WIN)
        self.assertTrue(any("more than once" in f for f in fails), fails)
        # apply() collapses duplicates into a single correct line
        out = hg.apply(dup, subject="Intro - Person-03", mode="cold", when=IN_WIN)
        self.assertEqual(out.splitlines().count(LINE), 1)
        self.assertEqual(hg.check(out, subject="Intro - Person-03", mode="cold", when=IN_WIN), [])

    def _spam(self, body, *, mode="cold", subject="Intro - Person-03", when=IN_WIN, reply=False, thread_id=""):
        item = {"company": "Example", "when": when.isoformat(), "reply": reply, "thread_id": thread_id, "mode": mode}
        return cg.ai_spam_check(subject, body, item, mode)

    def test_official_line_after_hey_does_not_trip_ai_spam(self):
        # Canonical form: Hey [name], then the exact official line, first contact, in window.
        hey = ("Hey Person-03,\n"
               f"{LINE}\n\n"
               "A founder from Newlab in Detroit is building a medical device for pelvic pain, "
               "and I thought you might want an intro.\n\nRodney")
        self.assertEqual(self._spam(hey)["hard"], [])
        # Existing composers also use Hi; the correctly placed official line is still allowed.
        self.assertEqual(self._spam(FRESH_WITH)["hard"], [])

    def test_hope_this_finds_you_well_still_trips_ai_spam(self):
        still = self._spam("Hey Person-03,\n\nI hope this finds you well. Can I intro a founder?\n\nRodney")
        self.assertTrue(any("hope" in h.lower() or "finds you well" in h.lower() or "stock opener" in h.lower()
                            for h in still["hard"]), still)
        still2 = self._spam("Hi Person-03,\n\nI hope you're doing well. Can I intro a founder?\n\nRodney")
        self.assertTrue(still2["hard"], still2)

    def test_official_line_anywhere_else_still_trips_ai_spam(self):
        mid = ("Hey Person-03,\n\n"
               "A founder from Newlab in Detroit is building a medical device.\n"
               f"{LINE}\n\nAre you open to an intro?\n\nRodney")
        mid_res = self._spam(mid)
        self.assertTrue(any("stock opener" in h or "hope" in h.lower() for h in mid_res["hard"]), mid_res)
        reply = self._spam(f"Hey Person-03,\n{LINE}\n\nThursday at 2pm ET works.\n\nRodney",
                           mode="reply", subject="Re: Intro - Person-03", reply=True)
        self.assertTrue(reply["hard"], reply)
        out = self._spam(FRESH_WITH, when=OUT_WIN)
        self.assertTrue(out["hard"], out)


if __name__ == "__main__":
    run()
