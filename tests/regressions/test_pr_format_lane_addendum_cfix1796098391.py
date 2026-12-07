"""T-CFIX-1796098391 (Nov 30 2026): the Claude lane addendum made non-PR tickets "PR-opening".

claude_window_supervisor appends a standing addendum to every ticket it moves to LANE=claude. Its
conditional policy text ("Open a PR as a draft only when ...", older: "If you open a pull request ...
gh pr create --draft") matched pr_body_check.task_needs_pr_format, so stage_lint refused the ticket on
every pass once it was back in ready/ (84 dispatch-lint-failed events when the fix ticket was cut).

Historical failures replayed below, one class each:
  T-99484123229959212179547222   Gmail refund review moved to claude, never launched.
  T-99484123229959212179547551   inbound completeness check, deferred relaunch refused as .d1.
The gate must stay closed for tickets whose own text opens a PR without the format.
"""
from __future__ import annotations

import unittest

from _rt import Base, make_task

import claude_window_supervisor as supervisor
import pr_body_check
import stage_lint

ISSUE = "mandatory PR format"
OLD_ADDENDUM = """
## Claude window addendum
This job is running on LANE=claude. Split work into cloud parts and machine parts. Cloud parts run remotely: use GitHub Actions or other remote CI for full builds and full test suites. Do not start a Claude cloud/web session if it would open a browser or the desktop. Machine parts on the Mini must not freeze it: no heavy local builds, no full test suites, no large downloads, no npm ci of a whole monorepo. Run only small targeted tests locally if needed. Keep at least 10 GB free. If you open a pull request, open it as a draft (`gh pr create --draft`) and do not merge it. Do not post to Linear. Finish and write RESULT.md as soon as the completion criteria are met.
"""
DEFERRED_BRIEF = """
## Deferred relaunch brief (automatic, attempts.py)
This is deferred relaunch 1 of attempt 1, not a new attempt. Do not repeat any outside action it already
completed (sent, applied, posted, commented, submitted, merged, deployed, PR opened): check the live state.
"""


class LintBase(Base):
    def lint_issues(self, tid, slug, body, tail):
        folder = make_task(self.home, tid, slug, lane="claude")
        task = folder / "TASK.md"
        task.write_text(task.read_text() + body + tail)
        return [x for x in stage_lint.lint(folder, self.queue) if ISSUE in x]


class RefundReviewTicket222(LintBase):
    BODY = ("\nList every return or refund from the last 45 days using order emails. Save to a Google Sheet "
            "or Doc with an https link. If a shareable https link is missing, publish a Google Doc, Google "
            "Sheet, or PR and log that link on the Board.\n")

    def test_current_addendum_does_not_make_it_pr_opening(self):
        self.assertEqual(self.lint_issues("T-99501", "t1761u-d", self.BODY, supervisor.ADDENDUM), [])

    def test_older_addendum_does_not_make_it_pr_opening(self):
        self.assertEqual(self.lint_issues("T-99502", "t1761u-d-old", self.BODY, OLD_ADDENDUM), [])


class InboundCompletenessDeferredTicket551(LintBase):
    BODY = ("\nRead the thread and decide under standing rules: draft the reply or record no-action. "
            "Do not send or enqueue an email from this ticket.\n")

    def test_deferred_relaunch_with_addendum_lints_clean(self):
        tail = supervisor.ADDENDUM + DEFERRED_BRIEF
        self.assertEqual(self.lint_issues("T-99503", "completeness-inbound", self.BODY, tail), [])


class GateStaysClosed(LintBase):
    def assert_refused(self, tid, body, tail):
        self.assertEqual(len(self.lint_issues(tid, "pr-ticket", body, tail)), 1)

    def test_pr_ticket_with_addendum_still_needs_format(self):
        self.assert_refused("T-99504", "\nFix the bug and open a pull request.\n", supervisor.ADDENDUM)
        self.assert_refused("T-99505", "\nFix the bug, then run gh pr create.\n", OLD_ADDENDUM)

    def test_instructions_after_the_addendum_are_still_read(self):
        self.assert_refused("T-99506", "\nFix it.\n",
                            supervisor.ADDENDUM + "\n## Follow up\nOpen a PR with the fix.\n")
        self.assert_refused("T-99507", "\nFix it.\n", supervisor.ADDENDUM + "Then open a PR with the fix.\n")

    def test_text_added_to_the_addendum_line_is_still_read(self):
        self.assert_refused("T-99508", "\nFix it.\n",
                            supervisor.ADDENDUM.rstrip("\n") + " Then open a PR with the fix.\n")

    def test_staging_still_adds_format_line_only_to_pr_tickets(self):
        plain = "Review refunds.\n" + supervisor.ADDENDUM
        self.assertEqual(pr_body_check.ensure_format_line(plain), plain)
        opened = pr_body_check.ensure_format_line("Open a pull request.\n" + supervisor.ADDENDUM)
        self.assertTrue(pr_body_check.task_mentions_format(opened))


if __name__ == "__main__":
    unittest.main()
