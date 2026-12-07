"""Incident: 2026-11-20 10:02:58 PM ET Instinct asked whether to keep past employers
on resumes, with 4 applications waiting, and got no answer until 8:00 AM ET.
Standing rules in TASK_RULES.md and application_answers.md already covered it.
Fix: tools/agent_auto_answer.py replies from those files within minutes, with no
Grok call. Uncovered questions escalate to a flag instead of being guessed.
"""
from _rt import Base, run
import agent_auto_answer as aa


RULES = """
## Resume tailoring
- Use only true facts already in the base resume and application_answers.md.
  FormerCo stays current employer through Present. Never mention any business entity or products as employment.
- No interview prep. Follow-up drafts only.
- Never send local file paths to Instinct or Dots.
"""

ANSWERS = """
- Legal name: Example Owner (first Rodney, last Owner, suffix Jr).
- ZIP code: none on file.
- How did you hear about this role: Google.
- Accommodations: No accommodations needed.
- Would you consider relocating: No. US remote only.
- any business entity, own business, products: NEVER disclose.
"""


class AutoAnswer(Base):
    def setUp(self):
        super().setUp()
        (self.queue / "TASK_RULES.md").write_text(RULES, encoding="utf-8")
        (self.queue / "application_answers.md").write_text(ANSWERS, encoding="utf-8")

    def test_past_employers_are_answered_not_escalated(self):
        q = "Should I keep past employers on the resumes? I have 4 applications waiting."
        out = aa.match_question(q, queue=self.queue)
        self.assertEqual(out["action"], "answer", out)
        self.assertRegex(out["text"], r"keep every past employer", out["text"])
        self.assertIn("Present", out["text"])
        # The sanitized export rewrites the private entity wording, so accept either form.
        self.assertRegex(out["text"], r"LLC|business entity", out["text"])

    def test_llc_is_never_mentioned(self):
        out = aa.match_question("Do I mention the LLC on this application?", queue=self.queue)
        self.assertEqual(out["action"], "answer", out)
        self.assertRegex(out["text"], r"Never mention any business entity", out["text"])

    def test_llc_question_never_answers_yes_or_no_and_parks_required(self):
        import re
        for q in (
            "Do you own a business or LLC?",
            "This is a required question: do you own an LLC?",
            "Do you have a conflict of interest or outside work?",
        ):
            with self.subTest(q=q):
                out = aa.match_question(q, queue=self.queue)
                self.assertEqual(out["action"], "answer", out)
                t = out["text"]
                self.assertRegex(t, r"Never mention any business entity")
                self.assertIn("never auto-answer Yes", t)
                self.assertIn("Never answer No", t)
                self.assertIn("park it for Rodney", t)
                self.assertIn("Do not submit", t)
                self.assertFalse(re.match(r"^\s*(Yes|No)\b", t), t)

    def test_relocation_uses_standing_answer(self):
        out = aa.match_question("Is he open to relocating for this role?", queue=self.queue)
        self.assertEqual(out["action"], "answer", out)
        self.assertRegex(out["text"].lower(), r"\bno\b")

    def test_uncovered_question_escalates_and_is_not_sent(self):
        sent = []
        rows = [{"rowid": "99", "who": "Instinct", "text": "Should Rodney purchase an earlier Uneed launch for $39.99? https://uneed.example/launch"}]
        out = aa.tick(
            self.queue, lookback_min=20, send=True,
            reader=lambda handle, mins: rows if handle.endswith("0101") else [],
            send_fn=lambda handle, body: sent.append((handle, body)),
        )
        self.assertEqual(out["escalated"][0]["rowid"], "99")
        self.assertEqual(sent, [], "uncovered questions must not be auto-replied")
        self.assertTrue((self.queue / "ALERT-AGENT-QUESTION.flag").is_file())

    def test_tick_answers_and_does_not_resend(self):
        sent = []
        rows = [{"rowid": "42", "who": "Instinct",
                 "text": "Keep past employers on the resume, or remove them?"}]
        first = aa.tick(
            self.queue, send=True,
            reader=lambda handle, mins: rows if "15555550101" in handle else [],
            send_fn=lambda handle, body: sent.append((handle, body)),
        )
        self.assertEqual(len(first["answered"]), 1, first)
        self.assertEqual(sent[0][0], "+15555550101")
        self.assertIn("keep every past employer", sent[0][1].lower())
        second = aa.tick(
            self.queue, send=True,
            reader=lambda handle, mins: rows if "15555550101" in handle else [],
            send_fn=lambda handle, body: sent.append((handle, body)),
        )
        self.assertEqual(len(sent), 1, second)
        self.assertEqual(second["answered"], [])

    def test_no_em_or_en_dashes_in_answers(self):
        for q in (
            "Should I keep past employers on the resumes?",
            "Do I mention the LLC?",
            "What ZIP code should I use?",
        ):
            out = aa.match_question(q, queue=self.queue)
            self.assertEqual(out["action"], "answer", (q, out))
            self.assertNotIn("\u2013", out["text"])
            self.assertNotIn("\u2014", out["text"])



    def test_status_updates_are_not_treated_as_questions(self):
        sent = []
        rows = [
            {"rowid": "1", "who": "Instinct",
             "text": "Reacted \U0001f50d to \u201cT-1681 status check: is GitHub connected on the project? Reply DONE.\u201d"},
            {"rowid": "2", "who": "Instinct",
             "text": "Replied to 29 former Company-25 coworkers after checking their profiles for FormerCo or PartnerCo history."},
            {"rowid": "3", "who": "Instinct",
             "text": "I won't. No unconfirmed plans or promises in your name."},
        ]
        out = aa.tick(
            self.queue, send=True,
            reader=lambda handle, mins: rows if "15555550101" in handle else [],
            send_fn=lambda handle, body: sent.append((handle, body)),
        )
        self.assertEqual(out["answered"], [])
        self.assertEqual(out["escalated"], [])
        self.assertEqual(sent, [])
        self.assertFalse((self.queue / "ALERT-AGENT-QUESTION.flag").exists())

    def test_watchdog_hooks_auto_answer(self):
        from pathlib import Path as P
        from _rt import AQ
        body = (AQ / "watchdog.sh").read_text(encoding="utf-8")
        self.assertIn("tools/agent_auto_answer.py", body)
        self.assertIn("run_auto_answer", body)

    def test_stays_on_during_endurance(self):
        from _rt import AQ
        body = (AQ / "tools" / "endurance_no_grok.py").read_text(encoding="utf-8")
        self.assertIn("auto-answer stays on", body)
        watch = (AQ / "watchdog.sh").read_text(encoding="utf-8")
        fn = watch.split("run_auto_answer()")[1].split("run_heartbeat")[0]
        self.assertNotRegex(fn, r"if \[\[ .*ENDURANCE_NO_GROK")
        self.assertIn("agent_auto_answer.py", fn)



    def test_bare_url_with_query_string_not_escalated(self):
        sent = []
        rows = [
            {"rowid": "420923", "who": "Instinct",
             "text": "https://docs.google.com/spreadsheets/d/EXAMPLE_DOC_ID_01/edit?authuser=owner%40example.com"},
        ]
        out = aa.tick(
            self.queue, send=True,
            reader=lambda handle, mins: rows if "15555550101" in handle else [],
            send_fn=lambda handle, body: sent.append((handle, body)),
        )
        self.assertEqual(out["answered"], [])
        self.assertEqual(out["escalated"], [])
        self.assertFalse((self.queue / "ALERT-AGENT-QUESTION.flag").exists())


    def test_finni_pay_range_is_answered_not_escalated(self):
        sent = []
        rows = [{"rowid": "finni-1", "who": "Instinct",
                 "text": "Finni's pay range is $140k to $210k, which dips under your $170k floor. Apply anyway?"}]
        out = aa.tick(
            self.queue, lookback_min=20, send=True,
            reader=lambda handle, mins: rows if "15555550101" in handle else [],
            send_fn=lambda handle, body: sent.append((handle, body)),
        )
        self.assertEqual(out["escalated"], [], out)
        self.assertEqual(len(out["answered"]), 1, out)
        self.assertIn("Apply", sent[0][1])
        self.assertIn("$210k", sent[0][1])
        self.assertFalse((self.queue / "ALERT-AGENT-QUESTION.flag").exists())
        flag_txt = self.queue / "ALERT-AGENT-QUESTION.txt"
        if flag_txt.exists():
            self.assertNotIn("text Rodney now", flag_txt.read_text())



if __name__ == "__main__":
    run()
