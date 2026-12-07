"""Incident COS-43 (Nov 22 2026, T-12074): Dots got 10 roles and submitted 0. 7 were hybrid (Ashby marks isRemote=True
on Hybrid postings) and 3 were non-US (Xero NZ, 42dot Pangyo). Fixture is the real Ashby data for that batch.
A plain hybrid posting is not US remote; NZ and Korea are non-US. True remote and hybrid-optional still pass."""
import json
from pathlib import Path
from _rt import Base, run

FX = Path(__file__).with_name("fixtures_t12074_locations.json")


class BatchLocation(Base):
    def test_real_t12074_roles_are_rejected_except_remote(self):
        import build_batch as b
        rows = json.loads(FX.read_text())
        kept = [r["company"] for r in rows if b.us_remote_ok(r["location"], title=r["title"], workplace=r["workplace"],
                                                             is_remote=r["is_remote"], description=r["description"])]
        self.assertEqual(kept, ["Company-12"], kept)  # Company-12's location is plain "remote"

    def test_real_remote_cases_still_pass(self):
        import build_batch as b
        self.assertTrue(b.us_remote_ok("Remote - US", workplace="remote", is_remote=True))
        self.assertTrue(b.us_remote_ok("San Francisco or Remote", workplace="hybrid", is_remote=True))
        self.assertTrue(b.us_remote_ok("New York", workplace="hybrid", is_remote=True, description="This role is fully remote within the US."))
        self.assertFalse(b.us_remote_ok("Seoul, South Korea", workplace="remote", is_remote=True))
        self.assertFalse(b.us_remote_ok("Santiago, Chile", workplace="remote", is_remote=True))


class InstinctBacklogTitles(Base):
    def test_backlog_rows_use_the_title_rule(self):
        import build_batch as b
        src = (b.Path(b.__file__)).read_text()
        i = src.index("for r in screen_backlog_rows():")
        self.assertIn("TITLE_BAD.search(role) or not TITLE_OK.search(role)", src[i:i + 900])
        for bad in ("Head of Customer Success (US, Remote)", "Senior Product Designer", "Growth Marketing"):
            self.assertTrue(b.TITLE_BAD.search(bad) or not b.TITLE_OK.search(bad), bad)
        self.assertTrue(b.TITLE_OK.search("Senior Full Stack Engineer, Premium"))


if __name__ == "__main__":
    run()
