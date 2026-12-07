"""Incident: T-2454 finished STATUS: SUCCESS at 9:07 PM ET Nov 20 2026, but its gemini.log discussed
earlier RESOURCE_EXHAUSTED 429 failures; the loose pattern treated that as a live quota hit and
blocked the Gemini lane until 2:07 AM ET.
Guard: QUOTA_RE matches only real runner errors (pins test_quota_detector_ignores_narrative).
"""
from _rt import Base, run_unit, run
import gemini_quota


class FalseQuota(Base):
    def test_narrative_is_not_quota(self):
        run_unit(self, "test_gemini_lane", ["test_quota_detector_ignores_narrative"])
        self.assertFalse(gemini_quota.text_hits_quota(
            "Summary: earlier runs hit RESOURCE_EXHAUSTED 429 errors; this run used the fallback and passed."))
        self.assertTrue(gemini_quota.text_hits_quota('{"error": {"status": "RESOURCE_EXHAUSTED"}}'.replace(
            '{"status"', '"status"').replace('{"error": ', '')) or gemini_quota.text_hits_quota("AGY_ERROR quota"))


if __name__ == "__main__":
    run()
