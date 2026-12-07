"""Incident: Nov 23 2026 evening (t1166u). Outreach cap 150, but only 14 qualified leads waited for the 00:00 reset:
the docket source (791 dockets, 0 new) and the public store-list source (0 new at 19:05) were exhausted, and the
scout had no third source. Fix: lead_scout_tranco walks the public Tranco top-sites list from a saved rank cursor
(never re-checking a range), keeps USD Shopify stores with a first-party generic email, and writes the T-11165
report rows outreach_stager already reads (axe findings still required before any send)."""
import json
from pathlib import Path
from _rt import Base, run
import lead_scout_tranco as lt


class TrancoLeads(Base):
    def setup_list(self):
        p = Path(self.queue) / lt.LIST_REL
        p.parent.mkdir(parents=True, exist_ok=True)
        rows = ["1,google.com", "25000,usdstore.com", "25001,eurostore.com", "25002,notshop.com",
                "25003,county-hospital.com", "25004,another.co.uk", "25005,nomail.com", "25006,goodshop.com"]
        p.write_text("\n".join(rows) + "\n")
        import os, time
        os.utime(p, (time.time(), time.time()))

    def test_usd_shopify_with_email_and_cursor(self):
        self.setup_list()
        saved = lt.START_RANK
        lt.START_RANK = 20000
        self.addCleanup(setattr, lt, "START_RANK", saved)
        carts = {"usdstore.com": '{"items":[],"currency":"USD"}', "eurostore.com": '{"items":[],"currency":"EUR"}',
                 "nomail.com": '{"items":[],"currency":"USD"}', "goodshop.com": '{"items":[],"currency":"USD"}'}
        calls = []

        def get(url, timeout=8):
            calls.append(url)
            d = url.split("/")[2]
            return (200, url, carts[d]) if d in carts else (404, url, "")

        def emails(d):
            return None if d == "nomail.com" else (f"hello@{d}", f"https://{d}/pages/contact")
        hits, st = lt.run(10, dry=False, q=Path(self.queue), get=get, emails=emails, fetch=lambda u: b"",
                          home=Path(self.home), known=lambda: (set(), set()))
        self.assertEqual(sorted(h["domain"] for h in hits), ["goodshop.com", "usdstore.com"])
        self.assertFalse(any("google.com" in c or "hospital" in c or ".co.uk" in c for c in calls), calls)
        cur = json.loads((Path(self.queue) / lt.CURSOR_REL).read_text())
        self.assertEqual(cur["next_rank"], 25007)
        rep = Path(self.home) / st["folder"] / "evidence" / "report.tsv"
        self.assertTrue(rep.exists())
        lines = rep.read_text().splitlines()
        self.assertTrue(lines[1].startswith("Qualified\tTranco top-sites list rank"))
        calls.clear()
        hits2, st2 = lt.run(10, dry=True, q=Path(self.queue), get=get, emails=emails, fetch=lambda u: b"",
                            home=Path(self.home), known=lambda: (set(), set()))
        self.assertEqual(hits2, [])
        self.assertEqual(calls, [])  # cursor moved past every ranked domain: no repeat of an exhausted range


if __name__ == "__main__":
    run()
