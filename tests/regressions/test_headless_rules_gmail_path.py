"""Incident: Nov 21 2026 headless_guard._rules told every agent 'Gmail via the MetaMCP Gmail tools'.
MetaMCP's personal namespace has no Gmail upstream (T-1229 proved it), so 9 outreach tickets finished
BLOCKED. The Codex Gmail plugin tools (codex_apps gmail.*) are loaded in headless runs and are the
working path. The rules must name that path and must not send agents to MetaMCP for Gmail.
"""
import re
from pathlib import Path
from _rt import Base, run
import headless_guard as hg


class GmailRule(Base):
    def test_rules_name_the_codex_gmail_plugin_not_metamcp(self):
        text = hg._rules("T-1")
        line = next(l for l in text.splitlines() if "Gmail" in l and "Lane: headless" in text)
        self.assertRegex(text, r"Codex Gmail plugin tools")
        self.assertIn("gmail.search_email_ids", text)
        self.assertNotRegex(text, r"Gmail via the MetaMCP")
        self.assertRegex(text, r"MetaMCP has NO Gmail tools")
        self.assertNotIn("\u2014", text)
        self.assertNotIn("\u2013", text)

    def test_seed_templates_do_not_point_gmail_at_metamcp(self):
        src = (Path(hg.__file__).parent / "seed_next_queue.py").read_text()
        self.assertNotRegex(src, r"Gmail via the MetaMCP Gmail tools")


if __name__ == "__main__":
    run()
