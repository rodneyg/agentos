"""Incident (t1105u, Nov 21 2026): five apply-auto tickets (T-10186 Home Depot, T-10187 Omnissa,
T-10188 Relativity, T-10189 Unity, T-10190 ATPCO) BLOCKED at 9:57-10:00 AM ET with 0 applied.
TASK.md said both to submit applications and to "send nothing in Rodney's name, write drafts to
evidence/draft.md and stop." Agents treated official ATS submits as sends and halted.

Fix: tools/overnight_topup._spec uses apply-safe constraints when category/kind/slug is an
application ticket. Official ATS submits are required; emails, LinkedIn, and other messages stay
draft-or-approval-only. tools/stage_lint.py refuses to stage an apply ticket that still has the
draft-and-stop instruction. Eligibility, sources, role categories, and lanes are unchanged.
"""
from _rt import Base, make_task, run
import stage_lint
import overnight_topup as ot


class ApplyTicketAllowsSubmit(Base):
    def test_apply_spec_allows_ats_submit_and_keeps_messages_draft_only(self):
        apply = ot._spec(
            slug="apply-auto-home-depot",
            title="Apply: auto-staged discovery batch",
            purpose="Submit applications for freshly discovered US-remote roles under the standing apply answers.",
            outcome="apply.tsv has one row per role with status applied or skipped plus a reason.",
            verify="RESULT.md STATUS plus apply.tsv",
            estimate=30,
            keys=["applyurl:https://example.com/job"],
            source="apply_stager.py",
            extra="Standing apply answers: fill and submit.",
            category="apply",
            lane="headless",
            kind="system",
        )
        body = apply["body"]
        self.assertNotIn("Write drafts to evidence/draft.md and stop.", body)
        self.assertIn("Authorized official ATS job-application submits are required", body)
        self.assertIn("Emails, LinkedIn messages, and other messages", body)
        self.assertIn("draft-or-approval-only", body)
        self.assertIn("do not send them", body)
        other = ot._spec(
            slug="pipeline-ahead-product",
            title="Hunt the next product batch",
            purpose="Find product work.",
            outcome="tickets staged.",
            verify="RESULT.md",
            estimate=25,
            keys=["hunt:product"],
            source="pipeline_ahead",
            category="product",
            kind="system",
        )
        self.assertIn("Write drafts to evidence/draft.md and stop.", other["body"])

    def test_screen_apply_slug_is_treated_as_apply(self):
        spec = ot._spec(
            slug="screen-apply-bluecargo-ai-engineer",
            title="Screen-lane apply: BlueCargo AI Engineer",
            purpose="Apply this one preflighted role.",
            outcome="confirmation or skip reason",
            verify="RESULT.md has STATUS",
            estimate=25,
            keys=["screen-apply:https://example.com"],
            source="screen-apply-backlog",
            extra="Apply this one role only.",
            category="apply",
            lane="screen",
            kind="system",
        )
        self.assertNotIn("Write drafts to evidence/draft.md and stop.", spec["body"])
        self.assertIn("official ATS", spec["body"])

    def test_lint_blocks_apply_ticket_with_draft_and_stop(self):
        good = make_task(self.queue / "ready", "T-10186", "apply-auto-home-depot", extra={
            "TASK.md": (
                "# T-10186 Apply\n\nBoard row: T-10186 on the Agent Task Board (Sheet x, tab Tasks).\n"
                "Purpose: Submit applications for freshly discovered US-remote roles.\n"
                "Authorized official ATS job-application submits are required for this task.\n"
                "Emails, LinkedIn messages, and other messages in Rodney's name stay draft-or-approval-only.\n"
            )
        })
        self.assertFalse(any("write drafts and stop" in i for i in stage_lint.lint(good, self.queue)))
        bad = make_task(self.queue / "ready", "T-10187", "apply-auto-omnissa", extra={
            "TASK.md": (
                "# T-10187 Apply\n\nBoard row: T-10187 on the Agent Task Board (Sheet x, tab Tasks).\n"
                "Purpose: Submit applications for freshly discovered US-remote roles.\n"
                "Do not send anything in Rodney's name, apply on a signed-in session, make a "
                "purchase, or do interview prep. Write drafts to evidence/draft.md and stop.\n"
            )
        })
        issues = stage_lint.lint(bad, self.queue)
        self.assertTrue(any("write drafts and stop" in i for i in issues), issues)
        # a non-apply ticket may still use the generic draft-and-stop rule
        other = make_task(self.queue / "ready", "T-2000", "pipeline-ahead-product", extra={
            "TASK.md": (
                "# T-2000 Hunt\n\nBoard row: T-2000 on the Agent Task Board (Sheet x, tab Tasks).\n"
                "Do not send anything in Rodney's name, apply on a signed-in session, make a "
                "purchase, or do interview prep. Write drafts to evidence/draft.md and stop.\n"
            )
        })
        self.assertFalse(any("write drafts and stop" in i for i in stage_lint.lint(other, self.queue)))

    def test_stage_lint_self_test_covers_the_conflict(self):
        stage_lint.self_test()


if __name__ == "__main__":
    run()
