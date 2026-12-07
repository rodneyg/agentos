#!/usr/bin/env python3
"""t1415u: the ai_spam copy gate. Person-33 (Cloudflare) said nearly every job email he gets now opens with
"Your post on [summary of my blog post] caught my eye". Rodney: never be like this.

Guards: tools/copy_gate.py ai_spam_check + evaluate + policy_quality + CLI, consulting_copy.lint_bad_outreach_copy
(outreach_sender and direct_send), the cold_followup templates, and the voice rule in every draft generator
prompt and the Instinct and Dots standing instruction. No send, no network, no model."""
from __future__ import annotations

import csv
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from _rt import AQ, Base, run  # noqa: F401  (also puts AQ/tools on sys.path and blocks send subprocesses)

import copy_gate as cg

EM = "\u2014"
EN = "\u2013"

PERSON_33 = ("Hi Person-33,\n\nYour post on how Workers isolates tenants caught my eye. I have built edge apps for years and would "
         "love to be considered for a role at Cloudflare.\n\nBest,\nRodney")
PLAIN = ("Hi Steve,\n\nI'm writing to offer a two day regression suite for DibsText missed call alerts. It would cover repeat "
         "calls, a crew member claiming the lead, and escalation when nobody claims it.\n\nWould a short scope help?\n\nBest,\nRodney")


def spam(body, item=None, mode="cold", subject="Missed call tests - DibsText"):
    return cg.ai_spam_check(subject, body, item or {"company": "DibsText"}, mode)


def hard_text(res):
    return " | ".join(res["hard"])


class Person_33Pattern(unittest.TestCase):
    def test_exact_person_33_opener_hard_fails_with_both_reasons(self):
        r = spam(PERSON_33)
        self.assertTrue(r["hard"])
        self.assertIn("content opener", hard_text(r))
        self.assertIn("caught my eye", hard_text(r))

    def test_content_noun_variants_all_fail(self):
        for noun in ("post", "article", "talk", "tweet", "thread", "blog post", "essay", "podcast episode", "newsletter", "keynote"):
            body = f"Hi Sam,\n\nYour {noun} on queue design caught my eye. I build queues and can help with yours.\n\nRodney"
            self.assertTrue(spam(body)["hard"], noun)

    def test_other_stock_praise_phrases_fail(self):
        for line in ("Your talk about testing resonated with me.", "Your article stood out to me.", "That piqued my interest.",
                     "It really spoke to me.", "Your post grabbed my attention."):
            body = f"Hi Sam,\n\n{line} I can help with your tests.\n\nRodney"
            self.assertTrue(spam(body)["hard"], line)

    def test_came_across_impressed_hope_finds_you_well(self):
        cases = {
            "came across": "I came across your repo and wanted to write.",
            "stumbled": "I stumbled upon your site last week.",
            "impressed": "I was impressed by your launch and the team.",
            "inspired": "I'm so inspired by your career.",
            "hope1": "I hope this finds you well.",
            "hope2": "Hope this email finds you well.",
            "hope3": "I hope you're doing well.",
            "read": "I read your blog post last night and had a thought.",
            "saw": "I saw your LinkedIn post this week.",
        }
        for k, line in cases.items():
            self.assertTrue(spam(f"Hi Sam,\n\n{line} Can I help with tests?\n\nRodney")["hard"], k)

    def test_recap_of_recipients_own_content_in_first_two_sentences(self):
        for first in ("Your front-end engineering post calls out quote comparison and reusable components.",
                      "Your 2024 collab listing says you are interested in guest posting.",
                      "The careers page lists a React role for quote review.",
                      "You wrote that your team is rebuilding search."):
            body = f"Hi Person-34,\n\n{first} I can take one piece of that on contract.\n\nWould a short scope help?\n\nRodney"
            r = spam(body)
            self.assertIn("summarizes the recipient's own content", hard_text(r), first)

    def test_recap_later_in_the_email_is_not_the_opener_rule(self):
        body = ("Hi Person-34,\n\nI'm writing to offer a two week React sprint on your quote comparison table.\n\n"
                "I'd start with reusable components and regression tests for missing fields.\n\n"
                "Your careers page lists the same stack, so the handoff would be easy.\n\nWould a short scope help?\n\nRodney")
        self.assertFalse([h for h in spam(body)["hard"] if "summarizes" in h])

    def test_generic_flattery_pick_brain_and_buzzwords(self):
        self.assertIn("generic flattery", hard_text(spam("Hi A,\n\nI'm a huge fan. Amazing work on the product.\n\nRodney")))
        self.assertIn("generic flattery", hard_text(spam("Hi A,\n\nI love what you're building, keep up the great work.\n\nRodney")))
        self.assertIn("pick your brain", hard_text(spam("Hi A,\n\nI'd love to pick your brain on search.\n\nRodney")))
        buzz = "Hi A,\n\nWe ship innovative, scalable, robust software that unlocks seamless growth.\n\nRodney"
        self.assertIn("stacked buzzwords", hard_text(spam(buzz)))

    def test_one_or_two_buzzwords_only_score_down(self):
        r = spam("Hi A,\n\nI build a robust billing sync for small shops and can start Monday.\n\nRodney")
        self.assertEqual(r["hard"], [])
        self.assertGreater(r["penalty"], 0)


class NegativeExamples(unittest.TestCase):
    def test_plain_reason_first_copy_passes(self):
        r = spam(PLAIN)
        self.assertEqual(r["hard"], [])
        self.assertEqual(r["penalty"], 0)

    def test_rfp_interest_note_passes(self):
        body = ("Hi Frank,\n\nI'm confirming my interest in the Project Constellation RFP, and I plan to submit a proposal by "
                "December 11.\n\nTwo questions. Will Meridian consider a proposal led by an independent engineer? Is there a budget "
                "range for Stage 1?\n\nThanks,\nExample Owner Jr.")
        self.assertEqual(spam(body, {"company": "Meridian"})["hard"], [])

    def test_reply_can_restate_what_the_sender_said(self):
        body = "Hi Dana,\n\nYou mentioned that Tuesday works. Tuesday at 2 PM works for me.\n\nRodney"
        self.assertEqual(spam(body, mode="reply")["hard"], [])

    def test_reply_still_blocks_stock_openers(self):
        body = "Hi Dana,\n\nYour post on hiring caught my eye. Tuesday at 2 PM works for me.\n\nRodney"
        self.assertTrue(spam(body, mode="reply")["hard"])

    def test_rfp_noun_is_not_a_content_noun(self):
        body = "Hi Michelle,\n\nI read the RFP for the 311 migration. It asks for data conversion testing.\n\nRodney"
        self.assertEqual(spam(body, {"company": "City of Austin"})["hard"], [])


class JobAskToIndividuals(unittest.TestCase):
    ASK = "Hi Dan,\n\nI applied for the Senior Engineer role at Acme. Can you refer me or put in a good word?\n\nRodney"

    def test_ic_at_applied_company_hard_fails(self):
        r = spam(self.ASK, {"company": "Acme", "recipient": {"title": "Staff Engineer"}, "applied_company": True})
        self.assertIn("job-seeking ask", hard_text(r))

    def test_unknown_title_at_applied_company_hard_fails(self):
        r = spam(self.ASK, {"company": "Acme", "recipient": {"name": "Dan"}, "applied_company": True})
        self.assertIn("job-seeking ask", hard_text(r))

    def test_recruiter_is_allowed(self):
        r = spam(self.ASK, {"company": "Acme", "recipient": {"title": "Senior Technical Recruiter"}, "applied_company": True})
        self.assertEqual(r["hard"], [])

    def test_hiring_manager_needs_a_stated_open_role(self):
        item = {"company": "Acme", "recipient": {"title": "Engineering Manager"}, "applied_company": True}
        self.assertTrue(spam(self.ASK, item)["hard"])
        item["open_role_url"] = "https://acme.example/jobs/1234"
        self.assertEqual(spam(self.ASK, item)["hard"], [])

    def test_not_applied_company_is_a_score_down_only(self):
        r = spam(self.ASK, {"company": "Nowhere", "recipient": {"title": "Staff Engineer"}, "applied_company": False})
        self.assertEqual(r["hard"], [])
        self.assertTrue(any("job-seeking" in s for s in r["soft"]))

    def test_replies_to_a_recruiter_thread_are_not_checked(self):
        r = spam(self.ASK, {"company": "Acme", "recipient": {}, "applied_company": True}, mode="reply")
        self.assertEqual(r["hard"], [])

    def test_applied_lookup_reads_the_jobs_export_and_fails_closed(self):
        old = os.environ.get("AQ_JOBS_CSV")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "jobs.csv"
            with p.open("w", newline="") as fh:
                w = csv.writer(fh)
                w.writerow(["Company", "Role", "Status"])
                w.writerow(["Acme Robotics", "Senior Engineer", "Submitted"])
            try:
                os.environ["AQ_JOBS_CSV"] = str(p)
                cg._APPLIED_CACHE.clear()
                self.assertTrue(cg.applied_to("Acme Robotics"))
                self.assertFalse(cg.applied_to("Other Co"))
                item = {"company": "Acme Robotics", "recipient": {"title": "Software Engineer"}}
                self.assertTrue(spam(self.ASK, item)["hard"])
                item = {"company": "Other Co", "recipient": {"title": "Software Engineer"}}
                self.assertEqual(spam(self.ASK, item)["hard"], [])
                os.environ["AQ_JOBS_CSV"] = str(Path(d) / "missing.csv")
                cg._APPLIED_CACHE.clear()
                self.assertIsNone(cg.applied_to("Acme Robotics"))
                item = {"company": "Acme Robotics", "recipient": {"title": "Software Engineer"}}
                self.assertIn("unreadable", hard_text(spam(self.ASK, item)))
            finally:
                cg._APPLIED_CACHE.clear()
                if old is None:
                    os.environ.pop("AQ_JOBS_CSV", None)
                else:
                    os.environ["AQ_JOBS_CSV"] = old


class ScoringAndWiring(Base):
    META = {"company": "Outmarket", "recipient": {"name": "Person-34", "title": "Co-founder and CEO",
                                                    "title_source_url": "https://outmarket.ai/about"},
            "facts": [{"text": "reusable UI components", "url": "https://outmarket.ai/careers/front-end-ai-engineer"},
                      {"text": "document review, entity extraction, and quote comparison",
                       "url": "https://outmarket.ai/careers/front-end-ai-engineer"}],
            "offer": {"deliverable": "Two-week React sprint on quote review"}}
    GOOD = ("Hi Person-34,\n\nI'm writing to offer a two week React sprint on the quote comparison table. I'd build it from reusable UI "
            "components, add regression tests for missing fields, and give brokers a clear way to check the source document, which "
            "fits your document review and entity extraction work.\n\nWould a short scope for that be useful while you hire?\n\n"
            "Best,\nRodney\n\nReply \"no thanks\" and I won't follow up.")
    BAD = GOOD.replace("I'm writing to offer a two week React sprint on the quote comparison table.",
                       "Your front-end engineering post calls out quote comparison and reusable React components.")

    def item(self, body):
        # Pin just outside the holiday greeting window so this file keeps testing ai_spam, not t1422u.
        return dict(self.META, to="contact-a70f8956@example.com", subject="Quote comparison UI - Person-34", body=body, mode="cold",
                    when="2026-11-25T12:00:00-05:00")

    def test_rewritten_copy_passes_and_the_old_opener_is_held(self):
        good = cg.evaluate(self.item(self.GOOD))
        self.assertTrue(good["passed"], good)
        bad = cg.evaluate(self.item(self.BAD))
        self.assertFalse(bad["passed"])
        self.assertTrue([h for h in bad["hard_fails"] if h.startswith("ai_spam:")])

    def test_person_33_in_evaluate_for_cold_followup_and_reply(self):
        for mode in ("cold", "followup", "reply"):
            it = self.item(PERSON_33)
            it["mode"] = mode
            res = cg.evaluate(it)
            self.assertFalse(res["passed"], mode)
            self.assertTrue([h for h in res["hard_fails"] if h.startswith("ai_spam:")], mode)

    def test_uniform_three_paragraph_shape_and_dashes_score_down(self):
        p = ("I build small test suites for payment flows and can start this week on one integration of yours today. "
             "The work covers timeouts and duplicates.")
        uniform = f"Hi Sam,\n\n{p}\n\n{p}\n\n{p}\n\nBest,\nRodney"
        r = spam(uniform)
        self.assertIn("uniform three paragraph shape", r["soft"])
        varied = f"Hi Sam,\n\n{p}\n\nWould a short scope help?\n\nBest,\nRodney"
        self.assertNotIn("uniform three paragraph shape", spam(varied)["soft"])
        dashed = spam(PLAIN.replace("two day", f"two day {EM}"))
        self.assertIn("em or en dash", dashed["soft"])
        self.assertIn("em or en dash", spam(PLAIN.replace("two day", f"two day {EN}"))["soft"])
        a = cg.evaluate(self.item(self.GOOD))["score"]
        b = cg.evaluate(self.item(self.GOOD.replace("a clear way", f"a clear {EM} way")))
        self.assertFalse(b["passed"])
        self.assertLess(b["score"], a)

    def test_style_penalty_lowers_the_score_without_hard_fail(self):
        base = cg.evaluate(self.item(self.GOOD))["score"]
        wordy = cg.evaluate(self.item(self.GOOD.replace("I'm writing to offer", "I'm reaching out to offer")))
        self.assertLess(wordy["score"], base)
        self.assertEqual([h for h in wordy["hard_fails"] if h.startswith("ai_spam:")], [])

    def test_policy_quality_holds_person_33_copy(self):
        held = cg.policy_quality({"kind": "email", "to": "person-33@example.com", "subject": "Workers - Person-33", "body": PERSON_33,
                                  "queue": str(self.queue), "company": "Cloudflare", "name": "Person-33"})
        self.assertEqual(held[0], "hold")
        self.assertIn("ai_spam", held[1])

    def test_consulting_copy_lint_covers_outreach_sender_and_direct_send(self):
        import consulting_copy
        errs = consulting_copy.lint_bad_outreach_copy("Workers - Person-33", PERSON_33, company="Cloudflare")
        self.assertTrue([e for e in errs if e.startswith("ai_spam:")])
        self.assertEqual(consulting_copy.lint_bad_outreach_copy("Missed call tests - DibsText", PLAIN, company="DibsText"), [])
        import direct_send
        errs = direct_send.lint_pitch({"to": "contact-1022b0c3@example.com", "company": "B", "subject": "Workers - Person-33", "body": PERSON_33 + "\n\n" + direct_send.o.CLOSE})
        self.assertTrue([e for e in errs if e.startswith("ai_spam:")])

    def test_cli_spam_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            bad, ok = Path(d) / "bad.txt", Path(d) / "ok.txt"
            bad.write_text(PERSON_33, encoding="utf-8")
            ok.write_text(PLAIN, encoding="utf-8")
            env = dict(os.environ, AQ_ROOT=str(AQ))
            rc_bad = subprocess.run([sys.executable, str(AQ / "tools" / "copy_gate.py"), "spam", "--body-file", str(bad)],
                                    capture_output=True, text=True, env=env).returncode
            rc_ok = subprocess.run([sys.executable, str(AQ / "tools" / "copy_gate.py"), "spam", "--body-file", str(ok)],
                                   capture_output=True, text=True, env=env).returncode
            self.assertEqual((rc_bad, rc_ok), (cg.EXIT_HELD, 0))

    def test_audit_reports_ai_spam_rows(self):
        qdir = self.queue / "send-queue-bodies"
        qdir.mkdir(parents=True, exist_ok=True)
        (self.queue / "send-queue.tsv").write_text(
            "send_at_et\ttask\tto\tsubject\tgmail_draft_id\tstatus\n"
            "2026-11-30 09:00\tT-1\tperson-33@example.com\tWorkers - Person-33\t\theld-draft\n", encoding="utf-8")
        (qdir / "T-1-person_33_at_example.com.txt").write_text(PERSON_33, encoding="utf-8")
        res = cg.audit(self.queue)
        self.assertEqual(res["held"], 1)
        self.assertTrue(res["items"][0]["ai_spam"])


class GeneratorAndHandoffTemplates(unittest.TestCase):
    def test_cold_followup_templates_pass_the_gate_and_lint(self):
        import cold_followup as cf
        import consulting_copy
        for camp in ("podcast-sponsor", "recommendation-swap", "other"):
            body = cf.body_for(camp, "Mailtrap", "contact-4c745410@example.com")
            self.assertEqual(cg.ai_spam_check("Follow-up - Mailtrap", body, {}, "followup")["hard"], [], camp)
            self.assertEqual(consulting_copy.lint_bad_outreach_copy("Follow-up - Mailtrap", body, company="Mailtrap"), [], camp)
            self.assertNotRegex(body, r"(?i)circling back|checking back")

    def test_voice_rule_is_in_every_generator_prompt_and_handoff(self):
        for name in ("tools/discover.py", "tools/econ_supply.py", "tools/claude_feed.py"):
            text = (AQ / name).read_text(encoding="utf-8")
            self.assertIn("Outreach voice (Rodney, t1415u", text, name)
            self.assertIn("caught my eye", text, name)
        import holidays
        self.assertIn("Writing rule (Rodney, Nov 26, 2026)", holidays.STANDING_INSTRUCTION)
        self.assertIn("caught my eye", holidays.STANDING_INSTRUCTION)
        self.assertEqual(holidays.validate_public_text(holidays.STANDING_INSTRUCTION), [])
        import handoff_runner
        msg = handoff_runner.render("instinct", "T-1", [{"company": "Acme", "role": "Engineer", "url": "https://acme.example/j/1"}], False)
        self.assertIn("Writing rule (Rodney, Nov 26, 2026)", msg)
        self.assertNotIn("agent-queue/", msg)
        self.assertFalse(EM in msg or EN in msg)
        rules = (AQ / "TASK_RULES.md").read_text(encoding="utf-8")
        self.assertIn("## Outreach voice and the ai_spam gate", rules)
        import claude_feed
        self.assertIn("copy_gate.py check", claude_feed.RULES)
        self.assertIn("copy_gate.py spam", claude_feed.RULES)

    def test_rewritten_held_drafts_pass(self):
        rewritten = {
            "aidan": ("Hi Aidan,\n\nI'm writing to ask for a founding builder spot at AutoMatch. I build the automations on your list, "
                      "missed call handling, lead follow up and appointment booking, for small businesses.\n\nMy standing offers are a "
                      "$300 n8n workflow build and a $150 inbox triage setup. Payments held until the owner approves the work fits how "
                      "I already test every flow with the owner before handoff.\n\nShould I apply through the site form, or is email "
                      "enough for the founding group?\n\nExample Owner Jr."),
            "alix": ("Hi Alix,\n\nI'm writing to ask if you'd join Beat The Odds for one short remote segment on keeping a creative "
                     "practice. I co-host the show, a tech and AI podcast, with Dre and Brylan.\n\nYou marked guest posting or "
                     "cross-posting as open on the 2024 Earth and Verse listing. We'd link your newsletter in our show notes and ask "
                     "for one mention of the episode from you.\n\nWe're a small show, so I'd rather say that up front.\n\nBest,\nRodney"),
        }
        for k, body in rewritten.items():
            self.assertEqual(cg.ai_spam_check("Topic - Name", body, {"company": "X"}, "cold")["hard"], [], k)


if __name__ == "__main__":
    run()
