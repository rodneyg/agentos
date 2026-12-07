"""COS-43 (Nov 22 2026): outreach leads ran dry because lead research was a Codex ticket. tools/lead_scout.py finds docket defendants,
resolves their own Shopify store and the address the store publishes, in plain code. Only generic role addresses are kept.
tools/rescore_outreach.py re-scores real sends that were scored FAIL, only when ledger and Gmail read-back agree. Stubs only."""
import csv
import tempfile
import unittest
from pathlib import Path
from _rt import Base


class LeadScout(Base):
    def setUp(self):
        super().setUp()
        import lead_scout as ls
        self.ls = ls

    def test_domain_guesses_strip_entity_suffix(self):
        self.assertEqual(self.ls.domain_guesses("manly-bands-llc")[0], "manlybands.com")
        self.assertEqual(self.ls.domain_guesses("a-b-c-d-e-f-llc"), [])

    def test_not_store_names_are_skipped(self):
        self.assertTrue(self.ls.NOT_STORE.search("braman hyundai inc"))
        self.assertTrue(self.ls.NOT_STORE.search("49 collins avenue restaurant llc"))
        self.assertFalse(self.ls.NOT_STORE.search("secret charm llc"))

    def test_only_generic_role_addresses_and_same_domain(self):
        html = "write contact-41290c2b@example.com or contact-830f0268@example.com or contact-9ed3509a@example.com"
        self.ls.get = lambda url, timeout=12: (200, url, html)
        self.assertEqual(self.ls.emails("acme.com")[0], "contact-830f0268@example.com")

    def test_personal_only_page_gives_no_lead(self):
        self.ls.get = lambda url, timeout=12: (200, url, "contact contact-0b45ecaa@example.com")
        self.assertIsNone(self.ls.emails("acme.com"))


class Rescore(Base):
    def _ticket(self, mid="1a1", status="STATUS: SUCCESS"):
        t = self.home / "T-9-ada-outreach-send-x"
        (t / "attempt-1").mkdir(parents=True)
        (t / "attempt-1" / "RESULT.md").write_text(status + "\nSent 1.\n\n## How we verified\n1. gmail\n2. ledger\n")
        with open(t / "attempt-1" / "sent.tsv", "w", newline="") as fh:
            w = csv.writer(fh, delimiter="\t")
            w.writerow(["company", "to", "subject", "message_id", "status", "skip_reason", "sent_at_et"])
            w.writerow(["Acme", "contact-f0567108@example.com", "s", mid, "sent", "", "2026-11-22 18:06 ET"])
        return t

    def _ledger(self, q, mid):
        with open(q / "sent-ledger.tsv", "w") as fh:
            fh.write("h\n" + "\t".join(["2026-11-22 18:06", "contact-f0567108@example.com", "s", "hash", "contact-f0567108@example.com", "s", mid, mid, "x", "T-9", "sent"]) + "\n")

    def test_refuses_without_gmail_readback(self):
        import rescore_outreach as r
        t = self._ticket()
        q = Path(tempfile.mkdtemp()); self._ledger(q, "1a1")
        out = r.rescore(t, {}, queue=q)
        self.assertFalse(out["rescored"])
        self.assertIn("read-back", out["why"])

    def test_refuses_without_ledger_row(self):
        import rescore_outreach as r
        t = self._ticket()
        q = Path(tempfile.mkdtemp()); self._ledger(q, "other")
        self.assertFalse(r.rescore(t, {"contact-f0567108@example.com": "1a1"}, queue=q)["rescored"])

    def test_refuses_when_attempt_was_not_success(self):
        import rescore_outreach as r
        t = self._ticket(status="STATUS: DEFERRED")
        q = Path(tempfile.mkdtemp()); self._ledger(q, "1a1")
        self.assertFalse(r.rescore(t, {"contact-f0567108@example.com": "1a1"}, queue=q)["rescored"])


if __name__ == "__main__":
    unittest.main()


class DotsSlugSupply(Base):
    def test_dots_rotation_includes_ats_sweep_ashby_boards(self):
        import build_batch as b
        old = b.Q
        try:
            q = Path(tempfile.mkdtemp())
            (q / "ats-companies.txt").write_text("gh foo\nashby acme-co\nlever bar\nashby bad slug!\n")
            b.Q = q
            got = b.ats_extra_slugs()
            self.assertIn("acme-co", got)
            self.assertNotIn("foo", got)
            self.assertNotIn("bar", got)
            self.assertEqual(len(got), len(set(got)))
        finally:
            b.Q = old


class ScoutTrigger(Base):
    def test_scout_starts_when_leads_low_and_only_once_per_gap(self):
        import outreach_stager as st
        q = Path(tempfile.mkdtemp())
        calls = []
        self.assertTrue(st.maybe_scout(q, 1000.0, spawn=lambda *a, **k: calls.append(a), have=2))
        self.assertFalse(st.maybe_scout(q, 1000.0 + 60, spawn=lambda *a, **k: calls.append(a), have=2))
        self.assertTrue(st.maybe_scout(q, 1000.0 + st.SCOUT_GAP_S + 1, spawn=lambda *a, **k: calls.append(a), have=2))
        self.assertEqual(len(calls), 2)

    def test_scout_not_started_when_enough_leads(self):
        import outreach_stager as st
        calls = []
        self.assertFalse(st.maybe_scout(Path(tempfile.mkdtemp()), 5.0, spawn=lambda *a, **k: calls.append(a), have=9))
        self.assertEqual(calls, [])
