"""Incident: Nov 21 2026 9:11 AM ET the Mini fell to 7.85 GiB free (floor 10) and new launches were
deferred; disk_cleanup only ran every 20 minutes while ten workers each grew about 1.4 GiB of
node_modules. Fix: the guardian tick runs disk_cleanup immediately below 20 GiB, at most every 3 minutes.
"""
from _rt import Base, run
import capacity_guardian as cg


class DiskRelief(Base):
    def test_runs_cleanup_below_threshold_rate_limited(self):
        calls, events = [], []
        log = lambda a, b, c="": events.append(b)
        self.assertTrue(cg.relieve_disk(self.queue, 7.85, log, False, runner=lambda: calls.append(1), now_epoch=1000.0))
        self.assertFalse(cg.relieve_disk(self.queue, 7.85, log, False, runner=lambda: calls.append(1), now_epoch=1060.0))
        self.assertTrue(cg.relieve_disk(self.queue, 7.85, log, False, runner=lambda: calls.append(1), now_epoch=1000.0 + cg.DISK_RELIEF_MIN_GAP_SEC + 1))
        self.assertEqual(len(calls), 2)
        self.assertIn("disk-relief", events)

    def test_no_cleanup_when_space_is_fine_or_dry_run(self):
        calls = []
        log = lambda a, b, c="": None
        self.assertFalse(cg.relieve_disk(self.queue, 40.0, log, False, runner=lambda: calls.append(1), now_epoch=5000.0))
        self.assertFalse(cg.relieve_disk(self.queue, 5.0, log, True, runner=lambda: calls.append(1), now_epoch=5000.0))
        self.assertEqual(calls, [])

    def test_tick_wires_relief(self):
        import inspect
        self.assertIn("relieve_disk", inspect.getsource(cg.tick))


if __name__ == "__main__":
    run()
