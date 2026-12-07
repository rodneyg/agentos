"""t1151u: stall detector rules, replaying the Nov 23 overnight collapse."""
import unittest
from _rt import Base


class StallDetector(Base):
    def test_supply_collapse_switches_strategy(self):
        import stall_detector as s
        # 02:45 Nov 23: Instinct had 2 empty handoffs (T-12171, T-12175), Dots 3, outreach cap-reserved,
        # Codex held; nothing live for 60 min.
        snap = {"agents": {"instinct": {"empty_streak": 2, "open_batch": None, "fallback_ready": 2},
                           "dots": {"empty_streak": 3, "open_batch": None}},
                "economic_live": 0, "below_floor_min": 60, "outreach_room": 13, "outreach_open": False,
                "codex_held": True, "headless_codex_only": 1}
        acts = {a["action"] for a in s.decide(snap, {})}
        self.assertEqual(acts, {"expand-discovery", "hand-fallback", "release-outreach", "mark-headless-held"})
        self.assertEqual(sum(1 for a in s.decide(snap, {}) if a["action"] == "expand-discovery"), 1)

    def test_silent_agent_nudged_once(self):
        import stall_detector as s
        snap = {"agents": {"instinct": {"open_batch": "T-12141", "open_batch_age_min": 60, "last_reply_age_min": 50}},
                "economic_live": 3, "below_floor_min": 0}
        self.assertEqual([a["action"] for a in s.decide(snap, {})], ["nudge"])
        self.assertEqual(s.decide(snap, {"nudged": ["T-12141"]}), [])

    def test_short_dip_no_action(self):
        import stall_detector as s
        snap = {"agents": {"instinct": {"open_batch": "T-1", "open_batch_age_min": 20, "last_reply_age_min": 5}},
                "economic_live": 1, "below_floor_min": 15, "outreach_room": 5}
        self.assertEqual(s.decide(snap, {}), [])


if __name__ == "__main__":
    unittest.main()
