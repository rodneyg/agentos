"""Incident: from 9:52 PM ET Nov 20, capacity_guardian seed refill logged
capacity-seeds-stage-error TypeError: stage_specs() missing 1 required positional
argument: 'log'. SEEDS.md items never staged, and eligible coverage stayed at 0.
Fix: the default seed path must call overnight_topup.stage_specs with want_minutes
and log, matching apply_stager and cloud_fill.
"""
import inspect
from _rt import Base, run
import capacity_guardian as cg
import overnight_topup as ot


class SeedsStageCall(Base):
    def test_default_seed_path_passes_want_minutes_and_log(self):
        src = inspect.getsource(cg.auto_refill)
        start = src.index("stage_specs(")
        call = src[start:start + 400]
        self.assertIn("want_minutes=", call)
        self.assertIn("log=log", call)
        self.assertNotIn("Path.home()", call)

    def test_stage_specs_signature_requires_log(self):
        params = inspect.signature(ot.stage_specs).parameters
        self.assertIn("want_minutes", params)
        self.assertIn("log", params)


class SeedsConsumedOnce(Base):
    """Nov 21 2026 8:52 AM ET: after the stage_specs fix, the guardian re-staged the same
    seed every minute (11 copies of seed 6) because staging never marked it consumed."""

    def test_second_refill_does_not_restage_same_seed(self):
        nq = self.queue / "next-queue"
        nq.mkdir(parents=True, exist_ok=True)
        (nq / "SEEDS.md").write_text(
            "## Seeds\n6. Add regression tests for the Lever form parser in the apply backlog tools.\n",
            encoding="utf-8")
        events = []
        log = lambda a, b, c="": events.append((a, b, c))
        snap = {"ready_total": 0, "lanes": {}}
        hooks = {"promote": lambda q, lg: {}, "generate": lambda q, s, lg, dry: {"action": "none"}}
        first = cg.auto_refill(self.queue, snap, log, False, hooks)
        folders1 = sorted(p.name for p in nq.iterdir() if p.name.startswith("T-"))
        second = cg.auto_refill(self.queue, snap, log, False, hooks)
        folders2 = sorted(p.name for p in nq.iterdir() if p.name.startswith("T-"))
        self.assertEqual(len(folders1), 1, (folders1, first))
        self.assertEqual(folders1, folders2, "a consumed seed must not be staged again")
        self.assertEqual(ot.unconsumed_seeds(self.queue), [])


class ChannelSeedsNotStagedHeadless(Base):
    """Nov 21 2026 8:52-9:10 AM ET: seed 6 (deliver a batch to Dots) was staged on the headless lane
    11 times and every copy returned BLOCKED, because headless excludes Messages and the ChatGPT app.
    Seeds that need Dots, Instinct or Messages are recorded for the Instinct lane, never staged headless."""

    def test_dots_seed_is_recorded_not_staged(self):
        nq = self.queue / "next-queue"
        nq.mkdir(parents=True, exist_ok=True)
        (nq / "SEEDS.md").write_text(
            "## Seeds\n6. Route the Lever rows of the apply backlog to Dots as one batch of 5 roles.\n"
            "7. Add regression tests for the Lever form parser in the apply backlog tools.\n", encoding="utf-8")
        log = lambda a, b, c="": None
        hooks = {"promote": lambda q, lg: {}, "generate": lambda q, s, lg, dry: {"action": "none"}}
        cg.auto_refill(self.queue, {"ready_total": 0, "lanes": {}}, log, False, hooks)
        staged = [p for p in nq.iterdir() if p.name.startswith("T-")]
        self.assertEqual(len(staged), 1, [p.name for p in staged])
        rec = (self.queue / "dispatch" / "seeds-needing-instinct.tsv").read_text()
        self.assertIn("needs-instinct-or-dots-lane", rec)
        self.assertEqual(ot.unconsumed_seeds(self.queue), [])
        cg.auto_refill(self.queue, {"ready_total": 0, "lanes": {}}, log, False, hooks)
        self.assertEqual(len([p for p in nq.iterdir() if p.name.startswith("T-")]), 1)
        self.assertEqual(len((self.queue / "dispatch" / "seeds-needing-instinct.tsv").read_text().splitlines()), 1)


if __name__ == "__main__":
    run()
