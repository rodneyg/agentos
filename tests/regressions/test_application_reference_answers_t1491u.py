#!/usr/bin/env python3
"""Reference answers and cover-letter style are loaded on every apply path (t1491u, t1492u)."""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

AQ = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(AQ / "tools"))
import apply_prefilter as pf
import handoff_runner as hr
import job_rules
import seed_next_queue as snq
import econ_supply as es

EM, EN = "\u2014", "\u2013"
REF = AQ / "config" / "application_reference_answers.md"
BRIEF_MARKERS = (
    "inspiration only",
    "never copy verbatim",
    "FormerCo why-join",
    "mission fit",
    "Cover letters must follow this same style",
    "ExampleProduct",
    "Do not apply to FormerCo or PartnerCo",
)
PATH_RE = re.compile(r"(/Users/|/private/|/tmp/|~/|file://|agent-queue/)")


def _no_fancy(text: str, label: str) -> None:
    assert EM not in text and EN not in text, f"{label} has em/en dash"


class ReferenceAnswers(unittest.TestCase):
    def test_reference_file_exists_and_guides_agents(self):
        self.assertTrue(REF.is_file())
        text = REF.read_text(encoding="utf-8")
        _no_fancy(text, "reference file")
        for needle in (
            "inspiration",
            "Never copy verbatim",
            "Never reuse the FormerCo-specific why-join",
            "Lead with mission fit",
            "Quantify impact",
            "plain voice",
            "Never mention any business entity or protected product",
            "Do not apply to FormerCo or PartnerCo",
            "Cover letters",
            "SafeDose",
            "200K-member Peptides subreddit",
            "$500k",
            "$1.5M",
            "Person-54",
        ):
            self.assertIn(needle, text, needle)
        self.assertNotIn("ExampleProduct was", text)

    def test_job_campaign_points_at_the_reference_file(self):
        data = json.loads((AQ / "config" / "policy_rules.json").read_text(encoding="utf-8"))
        self.assertIn("application_reference_answers.md", data["job_campaign"]["_doc"])
        self.assertIn("application_reference_answers.md", (AQ / "tools" / "job_rules.py").read_text(encoding="utf-8"))

    def test_codex_and_claude_apply_paths_load_the_file(self):
        files = {
            "apply-task-rules.md": (AQ / "templates" / "apply-task-rules.md").read_text(encoding="utf-8"),
            "jobs-daily-TASK.tmpl": (AQ / "templates" / "jobs-daily-TASK.tmpl").read_text(encoding="utf-8"),
            "APPLY_BODY": snq.APPLY_BODY,
            "TASK_RULES.md": (AQ / "TASK_RULES.md").read_text(encoding="utf-8"),
            "cover-letters.md": (AQ / "playbooks" / "cover-letters.md").read_text(encoding="utf-8"),
            "email-apply-drafts.md": (AQ / "playbooks" / "email-apply-drafts.md").read_text(encoding="utf-8"),
        }
        src = Path(es.__file__).read_text(encoding="utf-8")
        files["econ_supply.py"] = src
        for label, text in files.items():
            _no_fancy(text, label)
            self.assertIn("application_reference_answers.md", text, label)
            self.assertIn("inspiration", text.lower(), label)
            self.assertTrue("cover letter" in text.lower() or "cover-letter" in text.lower(), label)
            self.assertIn("FormerCo", text, label)

    def test_instinct_dots_brief_inlines_guidance_with_no_paths(self):
        brief = job_rules.reference_answers_brief()
        for needle in BRIEF_MARKERS:
            self.assertIn(needle, brief, needle)
        self.assertNotIn("LLC", brief)
        self.assertFalse(PATH_RE.search(brief))
        self.assertFalse(hr.LOCAL_PATH_RE.search(brief))
        msg = hr.render(
            "instinct",
            "T-1",
            [{"company": "Acme", "role": "Engineer", "url": "https://acme.example/j/1"}],
            False,
        )
        self.assertIn(brief, msg)
        self.assertFalse(hr.LOCAL_PATH_RE.search(msg))
        self.assertNotIn("agent-queue/", msg)
        self.assertNotIn("LLC", msg)
        self.assertNotIn("555-010-0100", msg)
        self.assertNotIn("55555", msg)
        _no_fancy(msg, "handoff render")
        dots = hr.render(
            "dots",
            "T-2",
            [{"company": "Co", "role": "Senior Engineer", "url": "https://jobs.ashbyhq.com/co/1"}],
            False,
        )
        self.assertIn(brief, dots)
        self.assertFalse(hr.LOCAL_PATH_RE.search(dots))
        self.assertNotIn("LLC", dots)

    def test_prefilter_does_not_drop_cover_letter_or_why_join(self):
        ctx = {"queue": None, "applied_counts": {}, "rules": {"always_block_orgs": ["formerco", "partnerco"], "interview_hold": []}, "cap": 2}
        base = {"company": "Acme", "role": "Senior Software Engineer", "location": "Remote, United States", "workplace": "remote"}
        for title in (
            "Why are you interested in joining the team?",
            "Cover letter",
            "What specifically at Acme interests you?",
        ):
            drop, reason = pf.assess({**base, "form_fields": [ {"isRequired": True, "field": {"title": title}} ]}, ctx)
            self.assertFalse(drop, f"{title}: {reason}")
        drop, reason = pf.assess({**base, "form_fields": [{"isRequired": True, "field": {"title": "Preferred hourly rate"}}]}, ctx)
        self.assertTrue(drop, "hourly rate should still be unverified")
        self.assertIn("unverified", reason)


if __name__ == "__main__":
    unittest.main()
