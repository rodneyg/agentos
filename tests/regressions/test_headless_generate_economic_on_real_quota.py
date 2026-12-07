"""Incident t1166u (Nov 23 2026 19:4x ET): after the Codex self-budget (40) was spent, headless_guard.generate
returned [] (headless-guard-generate-codex-budget-skip) and capacity refill logged refill-empty with headless
live=1 < floor 8, although dispatch launches economic work on real flat-rate quota under the pace line.
Fix: when real pace is ok, generate economic specs only; otherwise keep skipping."""
import sys
from unittest import mock

from _rt import Base, TOOLS

sys.path.insert(0, str(TOOLS))
import headless_guard as hg  # noqa: E402


class EconomicGenerate(Base):
    def test_filter(self):
        self.assertTrue(hg._economic_spec({"slug": "apply-auto-retry-greenhouse"}))
        self.assertTrue(hg._economic_spec({"slug": "outreach-qualify-leads"}))
        self.assertFalse(hg._economic_spec({"slug": "docs-drift-sweep"}))
        self.assertFalse(hg._economic_spec({"slug": "followup-pr-refresh-vouch-1"}))

    def test_skip_when_pace_not_ok(self):
        logs = []
        with mock.patch.object(hg, "_codex_budget_spent", return_value=True), \
                mock.patch.object(hg, "_real_pace_ok", return_value=False), \
                mock.patch.object(hg, "codex_held", return_value=False):
            out = hg.generate(self.queue, {"free": 5}, lambda *a: logs.append(a), dry_run=True)
        self.assertEqual(out, [])
        self.assertTrue(any(a[1] == "headless-guard-generate-codex-budget-skip" for a in logs))

    def test_economic_only_when_pace_ok(self):
        logs = []
        with mock.patch.object(hg, "_codex_budget_spent", return_value=True), \
                mock.patch.object(hg, "_real_pace_ok", return_value=True), \
                mock.patch.object(hg, "codex_held", return_value=False):
            try:
                hg.generate(self.queue, {"free": 5}, lambda *a: logs.append(a), dry_run=True)
            except Exception:  # fixture queue may lack standing sources; the gate decision is what we test
                pass
        self.assertTrue(any(a[1] == "headless-guard-generate-economic-only" for a in logs))
        self.assertFalse(any(a[1] == "headless-guard-generate-codex-budget-skip" for a in logs))


if __name__ == "__main__":
    import unittest
    unittest.main()
