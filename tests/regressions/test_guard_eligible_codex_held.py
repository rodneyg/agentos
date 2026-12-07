"""COS-44 (Nov 22 2026): retest (b) reported 85.7 idle minutes with eligible work from 20:04, but every eligible ticket was a
Codex-held headless ticket the dispatcher refuses. While Codex is held, only handoff and outreach tickets count as eligible."""
import re
import unittest
from _rt import Base


class DP:
    HANDOFF_RE = re.compile(r"^T-\d+[a-z]?-handoff-(instinct|dots)(-apply)?-")
    OUTREACH_RE = re.compile(r"^T-\d+[a-z]?-ada-outreach-send-")


class GuardEligible(Base):
    def test_held_counts_only_codex_free(self):
        import headless_guard as hg
        self.assertFalse(hg.runnable_now("T-1264-vouch-submit-sourced-g", DP, self.q if hasattr(self, "q") else ".", held=True))
        self.assertTrue(hg.runnable_now("T-12128-handoff-instinct-apply-1122-2147", DP, ".", held=True))
        self.assertTrue(hg.runnable_now("T-12127-ada-outreach-send-1123-0005", DP, ".", held=True))

    def test_not_held_counts_everything(self):
        import headless_guard as hg
        self.assertTrue(hg.runnable_now("T-1264-vouch-submit-sourced-g", DP, ".", held=False))

    def test_generate_skips_when_held(self):
        import headless_guard as hg
        from pathlib import Path
        orig = hg.codex_held
        hg.codex_held = lambda q: True
        seen = []
        try:
            out = hg.generate(Path("/nonexistent-q"), {}, lambda *a: seen.append(a[1]), dry_run=True)
        finally:
            hg.codex_held = orig
        self.assertEqual(out, [])
        self.assertIn("headless-guard-generate-codex-held-skip", seen)


if __name__ == "__main__":
    unittest.main()
