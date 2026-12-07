"""Nov 23 2026 (Rodney t1157u: no waiting): outreach copy came from Dots or Codex, so a busy desktop stalled the whole consulting lane.
tools/draft_from_scan.py writes the email deterministically from real axe findings; it must pass outreach_sender.lint, state only facts
in the scan, never invent a finding, and return None when nothing can be stated."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


def scan(home: Path, domain: str, results):
    d = home / "T-10155-ada-shopify-docket-remediation-test" / "evidence" / "scans"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{domain}.json").write_text(json.dumps({"base": domain, "results": results}))


CONTRAST = {"id": "color-contrast", "impact": "serious", "nodes": [{
    "html": '<span class="price">$19.99</span>',
    "failure": "Fix any of the following: Element has insufficient color contrast of 2.43 (foreground color: #a6a6a6, background color: #ffffff, font size: 11.3pt (15px)). Expected contrast ratio of 4.5:1"}]}


class DraftFromScan(Base):
    def setUp(self):
        super().setUp()
        for m in ("draft_from_scan", "outreach_sender", "business_footer", "privacy_guard"):
            sys.modules.pop(m, None)
        import draft_from_scan, outreach_sender
        self.d, self.s = draft_from_scan, outreach_sender

    def test_contrast_finding_becomes_a_lint_clean_email(self):
        scan(self.home, "acme-fixture.com", [{"url": "https://acme-fixture.com/collections/all", "violations": [CONTRAST]}])
        dr = self.d.draft("Acme Fixture", "acme-fixture.com", "contact-3b6d10df@example.com", self.home, "T-1")
        self.assertIsNotNone(dr)
        self.assertIn("2.43 to 1", dr["body"])
        self.assertIn("collection page", dr["body"])
        self.assertEqual(self.s.lint(dr, {"contact-3b6d10df@example.com"}), [])

    def test_no_usable_finding_returns_none(self):
        scan(self.home, "empty-fixture.com", [{"url": "https://empty-fixture.com/", "violations": [
            {"id": "region", "impact": "moderate", "nodes": [{"html": "<div>", "failure": "x"}]}]}])
        self.assertIsNone(self.d.draft("Empty", "empty-fixture.com", "contact-3eec59d1@example.com", self.home))
        self.assertIsNone(self.d.draft("None", "nothing-here.com", "contact-b8294325@example.com", self.home))

    def test_passing_contrast_is_not_reported(self):
        ok = json.loads(json.dumps(CONTRAST)); ok["nodes"][0]["failure"] = ok["nodes"][0]["failure"].replace("2.43", "4.6")
        scan(self.home, "fine-fixture.com", [{"url": "https://fine-fixture.com/", "violations": [ok]}])
        self.assertIsNone(self.d.draft("Fine", "fine-fixture.com", "contact-7ea68dd5@example.com", self.home))


if __name__ == "__main__":
    unittest.main()
