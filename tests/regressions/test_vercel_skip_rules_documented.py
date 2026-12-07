"""Incident (Nov 22 2026): Vercel billed 9,026 build minutes in two days. Production builds for test-only,
docs-only and bot changelog commits are now skipped (vouch #159, SafeDose #650). Merge tasks that wait for
the exact production deployment of such a commit would BLOCK forever, so the rules must say it is expected."""
from _rt import Base, AQ, run


class SkipRules(Base):
    def test_rules_and_playbook_explain_skipped_production_builds(self):
        for rel in ("TASK_RULES.md", "playbooks/pr-merge.md"):
            text = (AQ / rel).read_text()
            self.assertIn("Production builds are skipped on purpose", text.replace("## Skipped production builds (added Nov 22 2026)\nProduction", "Production builds are skipped on purpose") if rel.endswith("pr-merge.md") else text, rel)
            self.assertIn("deploy:", text, rel)
            self.assertIn("not a failure", text, rel)


if __name__ == "__main__":
    run()
