"""Incident class: stale or contradictory rules at the authoritative source.
- Rodney Nov 20 9:17 PM ET: do not use Linear. README still told agents to write Linear comments and
  states through handoff.sh and to keep a Linear API key; TASK_RULES listed Linear as a discovery source.
- README said "Recovery stays with the hourly Agent task monitor" (a Grok dependency) after the
  launchd split moved recovery onto the Mini.
- Standing rule: merge PRs when CI is green; never send them to Rodney for review.
"""
import re
from _rt import Base, AQ, run


class RulesConsistent(Base):
    def _read(self, name):
        p = AQ / name
        return p.read_text(errors="replace") if p.exists() else ""

    def test_no_linear_write_instructions(self):
        for name in ("README.md", "TASK_RULES.md", "handoff.sh"):
            text = self._read(name)
            self.assertNotRegex(text, r"adds a Linear comment|moves the issue to (In Progress|Done)",
                                f"{name} still instructs Linear writes")
            self.assertNotRegex(text, r"Linear writes need `?LINEAR_API_KEY", f"{name} still asks for a Linear key")
            self.assertNotRegex(text, r"Linear \(if `LINEAR_API_KEY` is set\)", f"{name} lists Linear as a source")

    def test_recovery_not_owned_by_grok_monitor(self):
        self.assertNotIn("Recovery stays with the hourly Agent task monitor", self._read("README.md"))

    def test_no_pr_review_by_rodney(self):
        for name in ("README.md", "TASK_RULES.md"):
            text = self._read(name)
            self.assertNotRegex(text, r"(?i)send (the )?PRs? to Rodney for review|wait for Rodney to (review|merge)",
                                f"{name} conflicts with merge-when-green")


if __name__ == "__main__":
    run()
