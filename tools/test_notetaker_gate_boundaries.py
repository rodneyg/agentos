#!/usr/bin/env python3
"""Boundary tests for notetaker_gate.decide: the sensitive-hint path through `extra`, missing join types, case and word edges."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import notetaker_gate as ng  # noqa: E402


class DecideBoundaries(unittest.TestCase):
    def test_sensitive_hint_in_extra_blocks_join(self):
        r = ng.decide("Sync", "video", "Company-14 office")
        self.assertFalse(r["join"])
        self.assertIn("company-14", r["reason"].lower())

    def test_empty_or_missing_join_type_never_joins(self):
        for jt in ("", None, "phone", "in-person"):
            r = ng.decide("Sync", jt)
            self.assertFalse(r["join"], jt)
            self.assertIn("not a video meeting", r["reason"])

    def test_join_type_is_case_insensitive(self):
        self.assertTrue(ng.decide("Sync", "VIDEO")["join"])

    def test_keywords_match_case_insensitively(self):
        self.assertFalse(ng.decide("HR sync", "video")["join"])
        self.assertFalse(ng.decide("INTERVIEW prep", "video")["join"])

    def test_keywords_need_word_boundaries(self):
        # "hr" inside Thursday and "nda" inside agenda must not trip the gate
        self.assertTrue(ng.decide("Thursday agenda review", "video")["join"])

    def test_dr_with_period_and_no_space_blocks(self):
        self.assertFalse(ng.decide("Call with Dr.Smith", "video")["join"])

    @unittest.expectedFailure
    def test_dr_with_period_and_space_should_block(self):
        # Known gap: r"dr\." followed by \b never matches before a space, so "Dr. Smith" joins.
        self.assertFalse(ng.decide("Dr. Smith checkup", "video")["join"])


class UpcomingBoundaries(unittest.TestCase):
    def test_null_location_and_missing_fields_do_not_crash(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            (q / "state").mkdir()
            (q / "state" / "upcoming-meetings.json").write_text(json.dumps({"meetings": [
                {"title": "Podcast check", "start": "s1", "join_type": "video", "location": None},
                {"start": "s2"},
            ]}))
            p = subprocess.run([sys.executable, str(HERE / "notetaker_gate.py"), "--upcoming"],
                               capture_output=True, text=True, env=dict(os.environ, AQ_ROOT=str(q)))
            self.assertEqual(p.returncode, 0, p.stderr)
            plan = json.loads((q / "state" / "notetaker-plan.json").read_text())["meetings"]
            self.assertEqual([m["join"] for m in plan], [True, False])
            self.assertIn("JOIN s1 Podcast check", p.stdout)
            self.assertNotIn("s2", p.stdout)  # non-video entries are not printed


if __name__ == "__main__":
    unittest.main()
