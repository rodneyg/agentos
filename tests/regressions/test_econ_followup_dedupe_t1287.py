"""t1287u live finding (10:12 ET): verified follow-up rows did not retire the original email-less lead, so the
same lead would be re-verified in a new batch. Verified/no-public-email rows close the original; opportunities
already handed to a follow-up ticket are never handed out again."""
import datetime as dt, unittest
from _rt import Base
import econ_stage_ledger as L
import claude_feed as cf

class FollowupDedupe(Base):
    def test_verified_and_closed_rows_retire_originals_and_taken_skipped(self):
        d = self.home / "T-1-econ-scout-x" / "evidence"; d.mkdir(parents=True)
        (d / "leads.tsv").write_text("company\tfit\turl\nAcme\t5\thttps://acme.example\nBeta\t4\thttps://beta.example/\nGamma\t4\thttps://gamma.example\nDelta\t4\thttps://delta.example\n")
        f = self.home / "T-2-econ-advance-verified-leads-aaaa" / "evidence"; f.mkdir(parents=True)
        (f / "qualified.tsv").write_text("opp_id\tcompany\tfit\tbusiness_email\temail_source_url\turl\tdecision\n"
            "x\tAcme Inc\t5\contact-f68d64f0@example.com\thttps://acme.example/contact\thttps://acme.example\tverified\n"
            "y\tBeta forum poster\t4\t\t\thttps://beta.example\tno-public-email\n")
        r = {x["name"]: x for x in L.build(self.queue, self.home)}
        self.assertNotIn("Acme", r); self.assertEqual(r["Acme Inc"]["stage"], "contactable")
        self.assertNotIn("Beta", r); self.assertEqual(r["Beta forum poster"]["stage"], "no-public-email")
        self.assertEqual({r["Gamma"]["stage"], r["Delta"]["stage"]}, {"qualified"})
        t = self.home / "T-3-econ-advance-verified-leads-bbbb"; t.mkdir()
        (t / "TASK.md").write_text(f"- Gamma | opportunity {r['Gamma']['opp_id']} | ...\n")
        s = cf.opportunity_followups(self.queue, set(), now=dt.datetime(2026, 11, 25, 10, tzinfo=L.ET), home=self.home)
        self.assertEqual(len(s), 1)
        self.assertIn("Delta | opportunity", s[0]["purpose"]); self.assertNotIn("Gamma", s[0]["purpose"])

if __name__ == "__main__": unittest.main()
