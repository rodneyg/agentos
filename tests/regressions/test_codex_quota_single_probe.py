"""Incident: Nov 22 2026 12:42-15:00 ET (COS-30 verdict window). Codex hit its usage limit at 12:42
("try again at Nov 28"). The breaker paused 30 minutes, then the dispatcher relaunched every held
Codex task at once: waves of 10 to 12 at 13:14, 13:46, 14:18 and 14:51 ET, every one FAIL "no
RESULT.md" in under 2 minutes, burning attempts 2 and 3 of the same tasks.
Fix: after a pause ends, codex_quota allows ONE probe launch; others stay held until the probe
finishes clean (flag cleared, lanes reopen) or hits the limit again (fresh pause).
"""
import datetime as dt
from _rt import Base, dispatch_harness, make_task, events_named, run


def _expired_flag(codex_quota, queue):
    past = codex_quota.now_et() - dt.timedelta(minutes=1)
    codex_quota.write_flag(queue, past, "Codex usage limit reached; Codex says try again 2026-11-28 09:05 ET")


class CodexSingleProbe(Base):
    def test_one_probe_after_pause_then_reopen_on_clean_finish(self):
        import codex_quota
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        _expired_flag(codex_quota, self.queue)
        for i in range(4):
            make_task(self.queue / "ready", f"T-77{i:02d}", f"held-{i}")
        mod.dispatch()
        self.assertEqual(len(launched), 1, f"only one Codex probe may launch after the pause, got {launched}")
        self.assertTrue(events_named(events, "dispatch-codex-probe-launched"))
        probe_key, started = codex_quota.probe_info(self.queue)
        self.assertIsNotNone(probe_key)
        allowed, why = codex_quota.launch_allowance(self.queue)
        self.assertEqual(allowed, 0, "while the probe is in flight nothing else launches")
        self.assertIn("probe", why)
        # The probe finishes without a usage-limit line: the flag clears.
        self.assertTrue(codex_quota.probe_finished_clean(self.queue, probe_key))
        self.assertFalse((self.queue / "CODEX_QUOTA.txt").exists())
        self.assertTrue((self.queue / "CODEX_QUOTA.txt.cleared").exists())
        self.assertEqual(codex_quota.launch_allowance(self.queue), (None, ""))

    def test_probe_that_hits_limit_rearms_pause(self):
        import codex_quota
        _expired_flag(codex_quota, self.queue)
        codex_quota.mark_probe(self.queue, "T-7801")
        d = make_task(self.home, "T-7801", "probe", result="STATUS: FAILED\n")
        (d / "codex.log").write_text("ERROR: You've hit your usage limit. try again at Nov 28th, 2026 9:05 AM.\n")
        hit, until = codex_quota.record_from_dir(self.queue, d)
        self.assertTrue(hit)
        blocked, _, _ = codex_quota.is_blocked(self.queue)
        self.assertTrue(blocked, "a probe that hits the limit starts a fresh pause")
        self.assertEqual(codex_quota.probe_info(self.queue), (None, None), "the rewritten flag has no stale probe")

    def test_stale_probe_allows_new_probe(self):
        import codex_quota
        _expired_flag(codex_quota, self.queue)
        old = codex_quota.now_et() - dt.timedelta(minutes=codex_quota.PROBE_TIMEOUT_MIN + 5)
        codex_quota.mark_probe(self.queue, "T-7802", now=old)
        self.assertEqual(codex_quota.launch_allowance(self.queue)[0], 1)

    def test_other_task_finish_does_not_clear(self):
        import codex_quota
        _expired_flag(codex_quota, self.queue)
        codex_quota.mark_probe(self.queue, "T-7803")
        self.assertFalse(codex_quota.probe_finished_clean(self.queue, "T-9999"))
        self.assertTrue((self.queue / "CODEX_QUOTA.txt").exists())

    def test_no_flag_means_no_limit(self):
        import codex_quota
        self.assertEqual(codex_quota.launch_allowance(self.queue), (None, ""))


if __name__ == "__main__":
    run()
