"""Incident: T-9102 drill folder vanished and dispatch logged dispatch-output-missing 41 times in
3 hours (Nov 20 2026), every pass, forever.
Root cause: verify() logged and continued without recording an outcome, so the ledger row was
revisited on every pass.
Fix: close the row once with an outcomes.tsv MISSING_FOLDER/FAIL row.
"""
from _rt import Base, dispatch_harness, events_named, run


class MissingFolder(Base):
    def test_missing_folder_is_closed_once(self):
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        mod.LEDGER.parent.mkdir(parents=True, exist_ok=True)
        gone = self.home / "T-9102-drill-failed-worker"
        mod.append(mod.LEDGER, ["T-9102", str(gone), mod.stamp(), "1"])
        for _ in range(3):
            real["verify"](mod.rows(mod.LEDGER), 0)
        self.assertEqual(len(events_named(events, "dispatch-output-missing")), 1,
                         "missing folder must be logged once, not every pass")
        outcomes = [r for r in mod.rows(mod.OUTCOMES) if r and r[0] == "T-9102"]
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(outcomes[0][3], "MISSING_FOLDER")
        self.assertEqual(outcomes[0][-1], "FAIL")


if __name__ == "__main__":
    run()
