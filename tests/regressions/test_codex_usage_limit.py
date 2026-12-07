"""Incident: Codex usage limit at 1:16 PM ET Nov 20 2026. Every headless run exited in seconds with
"You've hit your usage limit ... try again at ...", burning 5 approved tasks and attempts, and
headless.sh's continuation pass doubled each burn.
Root cause: no Codex circuit breaker (only Gemini had GEMINI_QUOTA.txt).
Fix: tools/codex_quota.py writes CODEX_QUOTA.txt from the first failing run; dispatch defers all
Codex lanes until the reset; headless.sh skips its continuation pass on a usage-limit log.
"""
import datetime as dt
from _rt import Base, dispatch_harness, make_task, events_named, run, AQ


_FUTURE = (dt.datetime.now() + dt.timedelta(days=5)).strftime("%b %d, %Y %I:%M %p")
LOG = ("[2026-11-20T18:16:02] ERROR: You've hit your usage limit. Upgrade to Pro "
       f"(https://chatgpt.com/explore/pro), or try again at {_FUTURE}.\n")


class CodexUsageLimit(Base):
    def test_usage_limit_trips_breaker_and_defers_codex_lanes(self):
        import codex_quota
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        failed = make_task(self.home, "T-6501", "burned", result="STATUS: FAILED\n")
        (failed / "codex.log").write_text("starting\n" + LOG)
        (failed / "VERIFY.sh").write_text("#!/bin/bash\nexit 1\n")
        mod.append(mod.LEDGER, ["T-6501", str(failed), mod.stamp(), "1"])
        real["verify"](mod.rows(mod.LEDGER), 0)
        self.assertTrue((self.queue / "CODEX_QUOTA.txt").exists(), "first usage-limit run must trip the breaker")
        blocked, reset, why = codex_quota.is_blocked(self.queue)
        self.assertTrue(blocked)
        self.assertLessEqual((reset - codex_quota.now_et()).total_seconds(), 31 * 60,
                             "a stated multi-day reset must not stop Codex lanes for days (pause is capped)")
        make_task(self.queue / "ready", "T-6502", "next-headless")
        make_task(self.queue / "ready", "T-6503", "next-cloud", lane="cloud")
        mod.dispatch()
        self.assertEqual(launched, [], "no Codex lane may launch while CODEX_QUOTA.txt is in the future")
        self.assertTrue(events_named(events, "dispatch-codex-quota-deferred"))

    def test_narrative_mention_does_not_trip(self):
        import codex_quota
        d = make_task(self.home, "T-6504", "talks-about-limits", result="STATUS: SUCCESS\n")
        (d / "codex.log").write_text("Notes: if you've hit your usage limit, the breaker pauses Codex.\n")
        hit, _ = codex_quota.record_from_dir(self.queue, d)
        self.assertFalse(hit)
        self.assertFalse((self.queue / "CODEX_QUOTA.txt").exists())

    def test_old_log_is_not_evidence(self):
        import codex_quota, os, time
        d = make_task(self.home, "T-6505", "old-attempt", result="STATUS: FAILED\n")
        (d / "codex.log").write_text(LOG)
        old = time.time() - 6 * 3600
        os.utime(d / "codex.log", (old, old))
        hit, _ = codex_quota.record_from_dir(self.queue, d)
        self.assertFalse(hit, "a 6 hour old usage-limit line must not trip the breaker")

    def test_headless_continuation_checks_breaker(self):
        text = (AQ / "headless.sh").read_text()
        self.assertIn("codex_quota.py", text, "headless.sh must check the usage limit before a continuation pass")


if __name__ == "__main__":
    run()
