"""Incident: duplicate Gemini launches against the same repo/PR and bursts past the cap
(Rodney Nov 20 2026 5:54 PM ET hard rules: max 3 concurrent, 180 s spacing, dedupe by target).
Pins tools/test_gemini_lane.py test_cap_and_spacing and test_dedupe_targets.
"""
from _rt import Base, run_unit, run


class GeminiRules(Base):
    def test_cap_spacing_dedupe(self):
        run_unit(self, "test_gemini_lane", ["test_cap_and_spacing", "test_dedupe_targets"])


if __name__ == "__main__":
    run()
