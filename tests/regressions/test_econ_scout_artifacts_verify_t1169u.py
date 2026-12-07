"""Incident t1169u (Nov 24 2026 09:10 ET): econ_supply scout T-13270 qualified 11 funded companies in qualified.tsv and
wrote 6 drafts, yet verify_gate scored it EMPTY ("hunt yielded 0; completed, not verified, never retried") because the
hunt rule only looked for candidates/opportunities/staged/tickets TSVs. Same for T-13016, T-13019, T-13020, T-13271.
Fix: the hunt artifacts include the files econ scouts are told to write (qualified, leads, rfps, sponsors, programs,
channels)."""
import unittest
from _rt import Base, make_task
import verify_gate as vg


class EconScoutArtifacts(Base):
    def test_qualified_tsv_counts_as_yield(self):
        for name in ("qualified.tsv", "leads.tsv", "rfps.tsv", "sponsors.tsv", "programs.tsv", "channels.tsv"):
            d = make_task(self.queue / "ready", f"T-9{len(name)}", f"econ-scout-{name.split('.')[0]}")
            (d / name).write_text("company\turl\nGauge\thttps://example.com\n")
            r = vg._rule_hunt(d, "STATUS: SUCCESS\nQualified 1 company.\n")
            self.assertFalse(r["empty"], name)
            self.assertEqual(r.get("yield"), 1, name)

    def test_header_only_is_still_empty(self):
        d = make_task(self.queue / "ready", "T-99", "econ-scout-x")
        (d / "qualified.tsv").write_text("company\turl\n")
        r = vg._rule_hunt(d, "STATUS: SUCCESS\n0 qualified.\n")
        self.assertTrue(r["empty"])


if __name__ == "__main__":
    unittest.main()
