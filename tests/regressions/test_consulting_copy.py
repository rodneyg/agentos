#!/usr/bin/env python3
"""Two-sided lint and renderer tests for consulting outreach copy (Rodney, Nov 25 2026).

Blocks:
  - company-as-product openers ('building a <Company>', 'building a betterStay that can...')
  - 'X - X' duplicate subjects
  - 'team team' greeting duplication
  - broken verb fragments ('that can reminders', 'a save a tour', 'an ask if', 'an one tap', 'a saved trips')
  - raw 'noticed this:' lowercase pastes, >1 colon, >90 words, dashes, missing opt-out
Allows:
  - real product descriptions like CleanScan ('Let a crew member scan...') and 2manybooks ('barcode scan to add books, offline shelf')
  - neutral fallback ('I saw what you're building.') when product == company or description is missing/ungrammatical
This test never sends mail.
"""
from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

TOOLS = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue")) / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import consulting_copy as cc


def _body(hi: str, obs: str) -> str:
    return (
        f"{hi}\n\n"
        f"{obs} I help small teams ship mobile features like that. "
        f"If it'd help, reply and I'll send a short plan.\n\n"
        f"Example Owner Jr.\n\n"
        f"{cc.OPT_OUT}\n"
    )


CLEAN = (
    "Hi InviteVia team,\n\n"
    "I saw you're building a host app that pings on each RSVP and lets guests reply from the link. "
    "I help small teams ship mobile features like that. If it'd help, reply and I'll send a short plan.\n\n"
    "Example Owner Jr.\n\n"
    f"{cc.OPT_OUT}\n"
)


class ConsultingCopyLint(unittest.TestCase):
    def test_clean_copy_passes(self):
        self.assertEqual(cc.lint_consulting_body(CLEAN), [])
        self.assertLessEqual(cc.word_count(CLEAN), 90)
        self.assertIn(cc.OPT_OUT, CLEAN)

    def test_fails_more_than_one_colon(self):
        body = (
            "Hi Acme team,\n\n"
            "I noticed this: a phone app in the store aisle: check off the list. "
            "I help small teams ship mobile features like that. If it'd help, reply and I'll send a short plan.\n\n"
            "Example Owner Jr.\n\n"
            f"{cc.OPT_OUT}\n"
        )
        self.assertIn("more than one colon in the body", cc.lint_consulting_body(body))

    def test_fails_lowercase_fragment_after_noticed_this(self):
        body = (
            "Hi Acme team,\n\n"
            "I noticed this: phone app in the store aisle. "
            "I help small teams ship mobile features like that. If it'd help, reply and I'll send a short plan.\n\n"
            "Example Owner Jr.\n\n"
            f"{cc.OPT_OUT}\n"
        )
        self.assertIn("fragment starting lowercase after 'noticed this:'", cc.lint_consulting_body(body))

    def test_fails_body_over_90_words(self):
        filler = " ".join(["word"] * 80)
        body = (
            f"Hi Acme team,\n\n{filler} extra words to cross the limit here and there.\n\n"
            f"Example Owner Jr.\n\n{cc.OPT_OUT}\n"
        )
        self.assertGreater(cc.word_count(body), 90)
        self.assertIn("body over 90 words", cc.lint_consulting_body(body))

    def test_fails_any_dash_character(self):
        for dash in ("-", "–", "—"):
            body = (
                f"Hi Acme team,\n\n"
                f"I saw you're building a host{dash}app that pings on each RSVP. "
                f"I help small teams ship mobile features like that. If it'd help, reply and I'll send a short plan.\n\n"
                f"Example Owner Jr.\n\n{cc.OPT_OUT}\n"
            )
            self.assertIn("dash character", cc.lint_consulting_body(body), dash)

    def test_blocks_company_as_product_x_x_and_team_team(self):
        cases = [
            ("Hoplite - Hoplite", _body("Hi Hoplite team,", "I saw you're building a Hoplite."), "Hoplite"),
            ("North.cloud - North.cloud", _body("Hi North.cloud team,", "I saw you're building a North.cloud."), "North.cloud"),
            ("Phone app - BetterStay", _body("Hi BetterStay team,", "I saw you're building a betterStay that can push alerts when a listing opens."), "BetterStay"),
            ("Phone app - Just Say Yes to Me", _body("Hi Just Say Yes to Me team,", "I saw you're building a just Say Yes to Me that can make links from contacts and push on reply."), "Just Say Yes to Me"),
            (
                "Shopify Marketplace Connect team - Shopify Marketplace Connect team",
                _body("Hi Shopify Marketplace Connect team team,", "I saw you're building a Shopify Marketplace Connect team."),
                "Shopify Marketplace Connect team",
            ),
        ]
        for subj, body, comp in cases:
            errs = cc.lint_consulting_draft(subj, body, company=comp)
            self.assertTrue(errs, f"expected lint failure for {comp}")
        self.assertIn("duplicate subject 'X - X'", cc.lint_consulting_draft("Hoplite - Hoplite", _body("Hi Hoplite team,", "I saw what you're building."), "Hoplite"))
        self.assertIn("'team team' duplication", cc.lint_consulting_draft("A build assist - Acme", _body("Hi Acme team team,", "I saw what you're building."), "Acme"))

    def test_blocks_broken_verb_fragments_and_bad_grammar(self):
        bad_openers = [
            ("Parent phone app - ParentMate", "Hi ParentMate team,", "I saw you're building a parent phone app that can reminders for saved plans and log what worked.", "ParentMate"),
            ("Field app for crews - VORA", "Hi VORA team,", "I saw you're building a field app for crews that can job list, photo of finished work, and a push when a schedule changes.", "VORA"),
            ("Native app - ExactPour", "Hi ExactPour team,", "I saw you're building a native app that can offline counting and camera entry.", "ExactPour"),
            ("Save a tour - SimilarTours", "Hi SimilarTours team,", "I saw you're building a save a tour, get a price drop alert and open the booking on the phone.", "SimilarTours"),
            ("Log a dose - TRT Monitor", "Hi TRT Monitor team,", "I saw you're building a log a dose and a symptom right after the injection.", "TRT Monitor"),
            ("Ask if the founder - 3 & Done", "Hi 3 & Done team,", "I saw you're building an ask if the founder could use help with a quick voice capture shortcut.", "3 & Done"),
            ("One tap alert - Red Halo", "Hi Red Halo team,", "I saw you're building an one tap alert from the lock screen.", "Red Halo"),
            ("Saved trips - Capy Trips", "Hi Capy Trips team,", "I saw you're building a saved trips offline on the phone.", "Capy Trips"),
            ("Camera capture - Pet Decoder AI", "Hi Pet Decoder AI team,", "I saw you're building a camera capture, quick share, saved pet profiles.", "Pet Decoder AI"),
            ("Saved tropes - Rotten Tropes", "Hi Rotten Tropes team,", "I saw you're building a saved loved and avoided tropes at the moment of choosing a film.", "Rotten Tropes"),
        ]
        for subj, hi, obs, comp in bad_openers:
            errs = cc.lint_consulting_draft(subj, _body(hi, obs), company=comp)
            self.assertTrue(errs, f"expected lint failure for: {obs}")

    def test_allows_real_descriptions_cleanscan_and_2manybooks(self):
        cleanscan = cc.render_consulting_draft(
            "CleanScan",
            "CleanScan",
            "let a crew member scan a room code, tick off tasks and snap a photo, even with a weak signal",
        )
        self.assertEqual(cc.lint_consulting_draft(cleanscan["subject"], cleanscan["body"], "CleanScan"), [], cleanscan)
        self.assertIn("let a crew member scan a room code", cleanscan["body"])

        books = cc.render_consulting_draft(
            "2manybooks",
            "2manybooks",
            "barcode scan to add books, offline shelf",
        )
        self.assertEqual(cc.lint_consulting_draft(books["subject"], books["body"], "2manybooks"), [], books)
        self.assertIn("a barcode scan to add books, offline shelf", books["body"])

    def test_renderer_neutral_fallback_and_messy_angles(self):
        # Missing description or company == product uses neutral opener and non-duplicate subject
        for comp, prod, angle in [
            ("Hoplite", "Hoplite", ""),
            ("Shopify Marketplace Connect team", "Shopify Marketplace Connect team", ""),
            ("3 & Done", "3 & Done", "Ask if the founder could use help with a quick voice capture shortcut"),
        ]:
            d = cc.render_consulting_draft(comp, prod, angle)
            self.assertEqual(cc.lint_consulting_draft(d["subject"], d["body"], comp), [], d)
            self.assertIn("I saw what you're building.", d["body"])
            self.assertNotIn("team team", d["body"].lower())
            left, right = [p.strip().lower() for p in d["subject"].split(" - ", 1)]
            self.assertNotEqual(left, right)

        # Phone app: <verbs> keeps "phone app" instead of company name
        bs = cc.render_consulting_draft("BetterStay", "BetterStay", "Phone app: push alerts when a listing opens")
        self.assertEqual(cc.lint_consulting_draft(bs["subject"], bs["body"], "BetterStay"), [], bs)
        self.assertIn("a phone app that can push alerts when a listing opens", bs["body"])

        cases = [
            ("InviteVia", "InviteVia", "Host phone app: push on each RSVP, guest reply from the link"),
            ("Allontas", "Allontas", "phone app in the store aisle: check off the list, scan a barcode for a swap, and see budget left"),
            ("CarToru", "CarToru", "Check a listing against comps while standing on the lot"),
            ("ParentMate", "ParentMate", "Parent phone app: reminders for saved plans, log what worked"),
            ("Settilo", "Settilo", "Look up a neighborhood from the street while house hunting, save favorites and compare two areas side by side"),
        ]
        for name, product, angle in cases:
            draft = cc.render_consulting_draft(name, product, angle)
            self.assertEqual(cc.lint_consulting_draft(draft["subject"], draft["body"], name), [], draft["body"])
            self.assertNotIn("noticed this:", draft["body"])
            self.assertLessEqual(draft["body"].count(":"), 1)
            self.assertIn(cc.OPT_OUT, draft["body"])
            self.assertIn(" - ", draft["subject"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
