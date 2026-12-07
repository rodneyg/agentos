"""Boundary coverage for meeting candidate time and buffered conflicts."""
import datetime as dt
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


class MeetingCandidateBoundary(Base):
    def setUp(self):
        super().setUp()
        sys.modules.pop("meeting_slots", None)
        import meeting_slots as m
        self.m = m

    def test_candidate_must_be_strictly_after_now(self):
        et = self.m.holidays.ET
        candidate = dt.datetime(2026, 12, 9, 10, 0, tzinfo=et)
        self.assertFalse(self.m._is_candidate_time(candidate, candidate, []))
        self.assertTrue(self.m._is_candidate_time(candidate, candidate - dt.timedelta(minutes=1), []))

    def test_candidate_rejects_busy_overlap_inside_buffer(self):
        et = self.m.holidays.ET
        candidate = dt.datetime(2026, 12, 9, 10, 0, tzinfo=et)
        busy = [(candidate + dt.timedelta(minutes=35), candidate + dt.timedelta(minutes=50))]
        self.assertFalse(self.m._is_candidate_time(candidate, candidate - dt.timedelta(hours=1), busy))
        self.assertTrue(self.m._is_candidate_time(candidate, candidate - dt.timedelta(hours=1), []))


if __name__ == "__main__":
    import unittest
    unittest.main(verbosity=1)
