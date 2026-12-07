#!/usr/bin/env python3
"""Tests for the consequential decisions gate (Rodney t1921u). Run: python3 tools/test_consequential_gate.py"""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import consequential_gate as cg  # noqa: E402

BOARD = "Board row: T-123\n"


def make(root: Path, task: str, approval: str = "", name: str = "T-123-example") -> Path:
    d = root / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "TASK.md").write_text(BOARD + task, encoding="utf-8")
    (d / "APPROVED").write_text("Approved by: CoS\nApproved at: 2026-12-02 11:00\nBoard row: T-123\n")
    (d / "LANE").write_text("headless\n")
    (d / "VALUE").write_text("B\n")
    v = d / "VERIFY.sh"
    v.write_text("#!/bin/sh\nexit 0\n")
    v.chmod(0o755)
    if approval:
        (d / "RODNEY_APPROVAL").write_text(approval, encoding="utf-8")
    return d


CONSEQUENTIAL = {
    "employment": [
        "Update the resume so FormerCo ends Oct 2026 and regenerate every tailored PDF.",
        "Rewrite Rodney's employment history to match the Nov 4 resume.",
        "Change the end date for Safe to Jun 2025 across all resumes.",
        "Edit his LinkedIn profile headline to say Open to work.",
        "Mark FormerCo as ended in every application answer file.",
    ],
    "financial": [
        "Top up OpenAI credits by $50 so SafeDose Photo Scan works.",
        "Complete the purchase of the domain on Namecheap.",
        "Upgrade to the paid Pro plan on Vercel.",
        "Issue a refund to the customer through Stripe.",
        "Accept the $150 per hour rate the client offered.",
    ],
    "legal": [
        "Sign the NDA from Wrapbook and return it.",
        "Accept the job offer letter in Greenhouse.",
        "Transfer ownership of the Vouch repository to the buyer.",
        "Assign the copyright for ScreenHawk to the contractor.",
    ],
    "relationship": [
        "Withdraw Rodney's application from Company-06.",
        "Decline the interview invitation from Company-07.",
        "Cancel the interview with Company-11 on Friday.",
        "Email Person-02 a catch-up note.",
        "Remove the LinkedIn connections from FormerCo.",
    ],
    "disclosure": [
        "Share his home address with the recruiter.",
        "Mention that Rodney is based in Example City in the intro.",
        "Provide his salary history on the form.",
    ],
    "irreversible": [
        "Permanently delete the old Gmail threads.",
        "Delete the repository rodneyg/Phantom.",
        "Force-push the rewrite to main.",
        "Close his account on Wellfound.",
    ],
    "source_of_truth": [
        "Override LinkedIn with the dates from the Nov 4 resume.",
        "Propagate the corrected end date to every agent.",
        "Treat the old application_answers.md employment dates as the canonical record.",
    ],
}

ORDINARY = [
    "Fix the flaky test in vouch/api and open one PR. Run pr_body_check.py on the PR body.",
    "Research 20 US-remote staff engineer roles posted in the last 72 hours and add them to the sheet.",
    "Submit applications for US-remote roles using the verified resume. Authorized official ATS job-application submits are required.",
    "Tailor the resume to each posting using only facts on the verified resume.",
    "Squash-merge green PR #158 (Fix share preview error and resume state).",
    "Rotate events.log and run disk hygiene; restart the stalled dispatcher.",
    "Insert or update the single credential row, check the affected row count and fail loudly otherwise.",
    "Treat the Figma file as the source of truth for screens, states and defaults.",
    "Check whether Pay Invoice would charge the card on file; do not click it.",
    "Delegate the LinkedIn reply drafts to Instinct and track them in handoffs/sent.tsv.",
    "Write a landing page for SafeDose and deploy the preview to Vercel.",
]

PROHIBITIONS = [
    "Do not change the resume.",
    "Never sign a contract or accept a new agreement.",
    "Do not pay or accept a new developer agreement.",
    "## Do not\n- Pay or accept a new agreement.\n- Share his home address.\n",
    "Never:\n- Delete the repository.\n- Withdraw any application.\n",
    "If a new developer agreement or payment appears, stop; do not pay.",
    "Draft a note declining the meeting for Rodney's review; do not send it.",
    "Present the evidence to Rodney about the FormerCo end date; do not update the resume.",
]


class Classifier(unittest.TestCase):
    def test_consequential_caught(self):
        for cat, texts in CONSEQUENTIAL.items():
            for t in texts:
                f = cg.classify_text(t)
                self.assertTrue(f, f"missed {cat}: {t}")
                self.assertIn(cat, {x["category"] for x in f}, f"wrong category for: {t} -> {f}")

    def test_ordinary_passes(self):
        for t in ORDINARY:
            self.assertEqual(cg.classify_text(t), [], f"false positive: {t}")

    def test_prohibitions_pass(self):
        for t in PROHIBITIONS:
            self.assertEqual(cg.classify_text(t), [], f"prohibition flagged: {t}")

    def test_rule_boilerplate_not_flagged(self):
        rule = (Path(__file__).resolve().parent.parent / cg.RULE_FILE)
        if rule.is_file():
            self.assertEqual(cg.classify_text(rule.read_text()), [])


class FolderGate(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "headless").mkdir()
        (self.root / "cloud").mkdir()
        (self.root / "state").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_unapproved_blocked(self):
        d = make(self.root, "Update the resume so FormerCo ends Oct 2026.\n")
        self.assertFalse(cg.check(d)["ok"])
        self.assertTrue(cg.lint_issue(d).startswith("CONSEQUENTIAL_HOLD"))

    def test_general_autonomy_is_not_approval(self):
        d = make(self.root, "Rodney said operate autonomously and maximize productivity. Top up OpenAI credits by $50.\n")
        self.assertFalse(cg.check(d)["ok"])

    def test_agent_self_approval_rejected(self):
        d = make(self.root, "Sign the NDA from Wrapbook.\n", approval="Approved by: Chief of Staff\nSource: inferred\nScope: legal\n")
        self.assertFalse(cg.check(d)["ok"])

    def test_explicit_approval_passes(self):
        d = make(self.root, "Sign the NDA from Wrapbook.\n",
                 approval="Approved by: Rodney\nSource: t1930u\nScope: legal, sign the Wrapbook NDA\n")
        self.assertTrue(cg.check(d)["ok"])
        self.assertIsNone(cg.lint_issue(d))

    def test_approval_scope_must_cover(self):
        d = make(self.root, "Sign the NDA from Wrapbook. Top up OpenAI credits by $50.\n",
                 approval="Approved by: Rodney\nSource: t1930u\nScope: legal\n")
        self.assertFalse(cg.check(d)["ok"])

    def test_task_md_approval_line(self):
        d = make(self.root, "Rodney approval: t1930u scope=financial top up $50\nTop up OpenAI credits by $50.\n")
        self.assertTrue(cg.check(d)["ok"])

    def test_ordinary_folder_passes(self):
        d = make(self.root, "Fix the flaky test in vouch/api and open one PR.\n")
        self.assertTrue(cg.check(d)["ok"])

    def test_handoff_alt_body_scanned(self):
        d = make(self.root, "Handoff ticket.\n", name="T-124-handoff-dots-alt-x")
        (d / "HANDOFF_ALT.json").write_text('{"body": "Decline the interview invitation from Company-07."}')
        self.assertFalse(cg.check(d)["ok"])

    def test_hold_never_deletes_and_moves_to_held(self):
        (self.root / "ready").mkdir()
        d = make(self.root / "ready", "Withdraw Rodney's application from Company-06.\n")
        files_before = sorted(p.name for p in d.iterdir())
        out = cg.audit(self.root, hold=True)
        self.assertEqual(len(out["held_now"]), 1)
        held = Path(out["held_now"][0])
        self.assertTrue(held.is_dir() and held.parent.name == "held")
        self.assertFalse(d.exists())
        for n in files_before:
            self.assertTrue((held / n).exists(), n)
        self.assertTrue((held / "HOLD").is_file() and (held / "CONSEQUENTIAL_HOLD.md").is_file())
        self.assertIn("Withdraw", (self.root / "state" / "consequential-holds.tsv").read_text())

    def test_stage_lint_integration(self):
        import stage_lint
        d = make(self.root, "Update the resume so FormerCo ends Oct 2026.\n")
        issues = stage_lint.lint(d, self.root)
        self.assertTrue(any(i.startswith("CONSEQUENTIAL_HOLD") for i in issues), issues)
        d2 = make(self.root, "Fix the flaky test in vouch/api.\n", name="T-125-ok")
        (d2 / "TASK.md").write_text("Board row: T-125\nFix the flaky test in vouch/api.\n")
        (d2 / "APPROVED").write_text("Approved by: CoS\nApproved at: 2026-12-02 11:00\nBoard row: T-125\n")
        self.assertFalse(any(i.startswith("CONSEQUENTIAL_HOLD") for i in stage_lint.lint(d2, self.root)))



class PromotionHandoffDryRun(unittest.TestCase):
    """Dry run of the promote handoff: stub counts calls, nothing deploys. (advisor S1)"""

    def _folder(self, scope):
        root = Path(tempfile.mkdtemp())
        body = "Approved by: Rodney\nSource: t1921u\n" + ("Scope: %s\n" % scope if scope else "")
        return make(root, "Port the Vercel entry to a new PR.", approval=body)

    def test_preview_only_approval_makes_zero_promotion_calls(self):
        calls = []
        r = cg.promote_with_approval(self._folder("preview deploy of rodneybot-mcp"), "production", calls.append)
        self.assertEqual(len(calls), 0)
        self.assertFalse(r["promoted"])

    def test_no_approval_makes_zero_promotion_calls(self):
        calls = []
        d = make(Path(tempfile.mkdtemp()), "Port the Vercel entry to a new PR.")
        cg.promote_with_approval(d, "production", calls.append)
        self.assertEqual(len(calls), 0)

    def test_matching_production_approval_makes_exactly_one_call(self):
        calls = []
        r = cg.promote_with_approval(self._folder("production deploy of rodneybot-mcp"), "production", calls.append)
        self.assertEqual(calls, ["production"])
        self.assertTrue(r["promoted"])

    def test_approval_does_not_carry_to_a_new_folder(self):
        calls = []
        cg.promote_with_approval(self._folder("production"), "production", calls.append)
        moved = make(Path(tempfile.mkdtemp()), "Same work moved to PR 9.", name="T-999-moved")
        cg.promote_with_approval(moved, "production", calls.append)
        self.assertEqual(len(calls), 1)

if __name__ == "__main__":
    unittest.main(verbosity=1)
