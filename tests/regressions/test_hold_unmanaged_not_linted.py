"""Incident: 873 dispatch-lint-failed lines in about 3 hours (Nov 20 2026, 6 PM to 9 PM ET).

Root cause: 17 HOLD folders and the OS-20261120-2000-opportunity-sweep folder (no T-ID, launched by
its own LaunchAgent) were linted and logged on every 60 s pass, burying real lint failures.
Fix: dispatch_pass skips HOLD and non T-ID folders before lint and logs one dispatch-skipped summary.
"""
from _rt import Base, dispatch_harness, make_task, events_named, run


class HoldNotLinted(Base):
    def test_hold_and_sweep_folders_are_skipped_quietly(self):
        make_task(self.queue / "ready", "T-6201", "held-job", hold=True)
        sweep = self.queue / "ready" / "OS-20261120-2000-opportunity-sweep"
        sweep.mkdir()
        (sweep / "TASK.md").write_text("sweep\n")
        make_task(self.queue / "ready", "T-6202", "real-job")
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        mod.dispatch()
        self.assertNotIn("T-6201-held-job", mod._lint_calls)
        self.assertNotIn(sweep.name, mod._lint_calls)
        self.assertEqual(events_named(events, "dispatch-lint-failed"), [])
        self.assertTrue(any("held=1 unmanaged=1" in e[2] for e in events_named(events, "dispatch-skipped")))
        self.assertEqual([l[0] for l in launched], ["T-6202"], "only the approved, unheld task launches")


if __name__ == "__main__":
    run()
