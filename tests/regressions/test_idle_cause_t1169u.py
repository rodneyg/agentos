"""Incident t1169u (Nov 24 2026 00:15-08:55 ET): the 30-minute checks reported IDLE for ~6 h (headless 0-4 of 20) and
never named or acted on the cause. Fix: tools/idle_cause.py classifies a low pass as EMPTY_QUEUE, ARTIFICIAL_LIMIT,
AUTH_FAILURE, AGENT_UNAVAILABLE or QUOTA_PACED and takes one legitimate alternative per cause; headless_guard starts
it every 10 min while low; the monitor brief prints the cause and the actions."""
import time
import unittest
from _rt import Base, make_task, TOOLS
import idle_cause as ic

LOW = {"cap": 20, "live": 2, "free": 18, "eligible": 0}
HIGH = {"cap": 20, "live": 15, "free": 5, "eligible": 4}


class IdleCause(Base):
    def _cls(self, **kw):
        base = dict(snap=LOW, econ_exec=10, quota=None, skips=(0, 0), disp_age=60)
        base.update(kw)
        return ic.classify(self.queue, **base)

    def test_not_low_is_not_idle(self):
        self.assertEqual(self._cls(snap=HIGH)["primary"], "NONE")

    def test_half_full_with_nothing_eligible_is_low(self):
        c = self._cls(snap={"cap": 20, "live": 10, "free": 10, "eligible": 0}, econ_exec=0)
        self.assertTrue(c["low"])
        self.assertEqual(c["primary"], "EMPTY_QUEUE")
        self.assertFalse(self._cls(snap={"cap": 20, "live": 10, "free": 10, "eligible": 6})["low"])

    def test_empty_queue(self):
        c = self._cls(econ_exec=0)
        self.assertTrue(c["low"])
        self.assertEqual(c["primary"], "EMPTY_QUEUE")

    def test_artificial_limit_outranks_pacing_and_lifts_count(self):
        c = self._cls(skips=(5, 12))
        self.assertEqual(c["primary"], "ARTIFICIAL_LIMIT")
        (self.queue / "state").mkdir(exist_ok=True)
        (self.queue / "state" / "CODEX_DAILY_BUDGET").write_text("40\n")
        calls = []
        acts = ic.act(self.queue, c, runner=lambda cmd: calls.append(cmd) or "rc=0")
        self.assertEqual((self.queue / "state" / "CODEX_DAILY_BUDGET").read_text().strip(), "60")
        self.assertTrue(any("apply_stager.py" in " ".join(x) for x in calls))
        self.assertTrue(any("econ_supply.py" in " ".join(x) and "--fast-scouts" in x for x in calls))
        self.assertTrue(acts)

    def test_quota_paced_reroutes_to_economic_and_codex_free(self):
        c = self._cls(skips=(30, 0))
        self.assertEqual(c["primary"], "QUOTA_PACED")
        calls = []
        ic.act(self.queue, c, runner=lambda cmd: calls.append(cmd) or "rc=0")
        self.assertEqual(len(calls), 2)
        self.assertFalse((self.queue / "state" / "CODEX_DAILY_BUDGET").exists())  # real limits are never "lifted"

    def test_dispatcher_down_is_unavailable(self):
        (self.queue / "DISPATCH_ON").unlink()
        self.assertEqual(self._cls()["primary"], "AGENT_UNAVAILABLE")
        (self.queue / "DISPATCH_ON").write_text("on\n")
        self.assertEqual(self._cls(disp_age=3600)["primary"], "AGENT_UNAVAILABLE")

    def test_reddit_block_holds_reddit_tickets(self):
        f = make_task(self.queue / "ready", "T-50", "vouch-ph-launch-day-reddit-post")
        (self.queue / "ALERT-REDDIT.flag").write_text("x\n")
        c = self._cls()
        self.assertEqual(c["primary"], "AUTH_FAILURE")
        ic.act(self.queue, c, runner=lambda cmd: "rc=0")
        self.assertTrue((f / "HOLD").exists())

    def test_paused_is_not_acted_on(self):
        (self.queue / "PAUSED").write_text("x\n")
        c = self._cls(econ_exec=0)
        self.assertEqual(c["primary"], "PAUSED")
        self.assertEqual(ic.act(self.queue, c, runner=lambda cmd: "rc=0"), [])

    def test_guard_tick_only_when_low_and_due(self):
        import headless_guard as hg
        calls = []
        fake = lambda cmd, **kw: calls.append(cmd)
        now = time.time()
        self.assertFalse(hg.idle_cause_tick(self.queue, low=False, now=now, popen=fake))
        self.assertTrue(hg.idle_cause_tick(self.queue, low=True, now=now, popen=fake))
        self.assertIn("idle_cause.py", calls[0][-1])
        self.assertFalse(hg.idle_cause_tick(self.queue, low=True, now=now + 60, popen=fake))

    def test_brief_prints_cause_and_allocation(self):
        src = (TOOLS / "build_monitor_brief.py").read_text()
        self.assertIn("idle_cause.status_line", src)
        self.assertIn("allocation_status", src)


if __name__ == "__main__":
    unittest.main()
