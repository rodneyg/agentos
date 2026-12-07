"""Nov 24 2026 (lesson L0226, Nov 17): Greenhouse freshness must use first_published, never updated_at.
opportunity_engine.fetch_ats still preferred updated_at, so a role first published months ago and edited
yesterday scored as fresh."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from _rt import Base  # noqa: E402


class AtsFreshness(Base):
    def test_greenhouse_uses_first_published(self):
        sys.modules.pop("opportunity_engine", None)
        import opportunity_engine as oe
        job = {"title": "Senior iOS Engineer", "location": {"name": "Remote - US"}, "absolute_url": "https://x/1",
               "company_name": "Acme", "updated_at": "2026-11-23T10:00:00-05:00",
               "first_published": "2026-07-15T10:00:00-05:00"}
        ctx = {"get": lambda url: {"jobs": [job]}}
        got = oe.fetch_ats("greenhouse:acme", ctx)
        self.assertEqual(len(got), 1, got)
        self.assertEqual(got[0]["posted"], oe.parse_time("2026-07-15T10:00:00-05:00"))

    def test_falls_back_to_updated_at(self):
        sys.modules.pop("opportunity_engine", None)
        import opportunity_engine as oe
        job = {"title": "Senior iOS Engineer", "location": {"name": "Remote - US"}, "absolute_url": "https://x/2",
               "company_name": "Acme", "updated_at": "2026-11-23T10:00:00-05:00"}
        got = oe.fetch_ats("greenhouse:acme", {"get": lambda url: {"jobs": [job]}})
        self.assertEqual(got[0]["posted"], oe.parse_time("2026-11-23T10:00:00-05:00"))


if __name__ == "__main__":
    unittest.main(verbosity=1)
