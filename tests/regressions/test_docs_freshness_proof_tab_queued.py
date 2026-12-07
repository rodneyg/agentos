"""Incident (silent Google sync, docs_freshness side): "proof Docs tab: skipped (no Google token)"
printed on every 9:15 PM and 5:20 AM run, so the Proof Sheet Docs tab never updated.
Fix: the no-token branch queues the Docs!A1 write in tools/google_outbox.py (key proof-sheet:Docs).
Needs Rodney tab: needs_rodney_guard.write_tab_tsv queues the tab for the live queue only.
"""
from _rt import Base, AQ, run


class ProofTabQueued(Base):
    def test_no_silent_skip(self):
        text = (AQ / "tools" / "docs_freshness.py").read_text()
        self.assertNotIn('print("proof Docs tab: skipped (no Google token)")', text)
        self.assertIn('"key": "proof-sheet:Docs"', text)

    def test_needs_rodney_tab_queued(self):
        text = (AQ / "tools" / "needs_rodney_guard.py").read_text()
        self.assertIn('enqueue_sheet_delta(queue, "needs-rodney-tab"', text)

    def test_watchdog_flushes_outbox_detached(self):
        text = (AQ / "watchdog.sh").read_text()
        self.assertIn("google_outbox.py", text)
        self.assertIn("flush --detach", text)


if __name__ == "__main__":
    run()
