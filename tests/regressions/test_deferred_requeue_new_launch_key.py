"""PM-994841232299592121521125 (Nov 29 2026): deferred retries never launched.

after_finish sets bump False for a DEFERRED run, so requeue kept ATTEMPT and attempt_key returned the
key that was already claimed. dispatch_pass refused it every pass (43 tickets, 7429 duplicate-refused
lines since midnight), and because each deferred run overwrote the same attempts.json entry the
MAX_ATTEMPTS HOLD was never reached either.

Fix: a deferred requeue writes DEFER_COUNT and the launch key gains a .dN suffix. ATTEMPT does not
change, claim markers are never deleted, the 60 minute hold off and the HOLD cap still apply.
"""
from __future__ import annotations

import datetime as dt
from pathlib import Path

from _rt import Base, dispatch_harness, events_named, make_task, run

import attempts


def _iso():
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class DeferredRequeueGetsNewLaunchKey(Base):
    tid = "T-99501"
    name = "T-99501-deferred-product-fix"

    def _task(self, extra=None):
        d = make_task(self.home, self.tid, "deferred-product-fix", lane="headless",
                      result="STATUS: BLOCKED\n\nCI still pending.\n", extra=extra)
        return d

    def _claim(self, key):
        (self.queue / "dispatch" / "claimed" / key).mkdir(parents=True, exist_ok=True)

    def _run_deferred(self, directory, key, status="BLOCKED"):
        """One real run that the verify gate deferred, finished through after_finish."""
        self._claim(key)
        (directory / "RESULT.md").write_text(f"STATUS: {status}\n\nrun for {key}\n")
        return attempts.after_finish(self.queue, key, directory, _iso(), _iso(), status, "script", 0.1,
                                     "DEFERRED", "deferred by verify gate")

    def _ready(self):
        return self.queue / "ready" / self.name

    def test_requeued_key_is_new_and_dispatcher_launches_it(self):
        d = self._task()
        self.assertEqual(self._run_deferred(d, self.tid), "REQUEUED")
        parked = self._ready()
        self.assertTrue(parked.is_dir())
        key = attempts.attempt_key(self.tid, parked)
        self.assertNotEqual(key, self.tid, "deferred requeue must not reuse the claimed launch key")
        self.assertEqual(key, f"{self.tid}.d1")
        self.assertEqual(attempts.attempt_no(parked), 1, "a deferral must not raise ATTEMPT")
        self.assertTrue((self.queue / "dispatch" / "claimed" / self.tid).is_dir(), "claim marker must stay")
        nb = (parked / "NOT_BEFORE").read_text()
        self.assertGreater(dt.datetime.fromisoformat(nb.strip()), dt.datetime.now() + dt.timedelta(minutes=50))
        brief = (parked / "TASK.md").read_text()
        self.assertIn("## Deferred relaunch brief", brief)
        self.assertIn("Do not repeat any outside action", brief)
        self.assertIn("attempt-1.d0/run/", brief)
        self.assertTrue((parked / "attempt-1.d0" / "run" / "RESULT.md").is_file(), "old run output kept aside")

        # Hold off expired: the real dispatcher must launch the new key, not log duplicate-refused.
        (parked / "NOT_BEFORE").unlink()
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        mod.dispatch()
        refused = [e for e in events_named(events, "duplicate-refused") if e[0].startswith(self.tid)]
        self.assertEqual(refused, [], f"refused: {refused}")
        self.assertEqual([k for k, _, _ in launched], [f"{self.tid}.d1"])

    def test_three_deferred_runs_hold_and_keys_never_repeat(self):
        d = self._task()
        keys = []
        key = self.tid
        for i in range(3):
            keys.append(key)
            self.assertEqual(self._run_deferred(d, key), "REQUEUED")
            parked = self._ready()
            key = attempts.attempt_key(self.tid, parked)
            if i < 2:
                self.assertFalse((parked / "HOLD").exists(), f"HOLD too early after run {i + 1}")
                (parked / "NOT_BEFORE").unlink()
                d = self.home / self.name
                parked.rename(d)
        self.assertEqual(keys, [self.tid, f"{self.tid}.d1", f"{self.tid}.d2"])
        self.assertNotIn(key, keys)
        self.assertTrue((parked / "HOLD").is_file(), "HOLD after MAX_ATTEMPTS deferred real runs")
        self.assertEqual(attempts.attempt_no(parked), 1)
        data = attempts.load_json(parked)
        deferred = [a for a in data["attempts"] if a.get("stage") == "DEFERRED"]
        self.assertEqual([a.get("deferral") for a in deferred], [0, 1, 2])
        for k in keys:
            self.assertTrue((self.queue / "dispatch" / "claimed" / k).is_dir(), f"claim marker {k} deleted")
        # Only one brief, not stacked.
        self.assertEqual((parked / "TASK.md").read_text().count("## Deferred relaunch brief"), 1)
        mod, events, launched, _ = dispatch_harness(self.queue, self.home)
        mod.dispatch()
        self.assertEqual(launched, [], "HOLD must keep the ticket out of dispatch")

    def test_no_retry_wins(self):
        d = self._task(extra={"NO_RETRY": "no\n"})
        self.assertEqual(self._run_deferred(d, self.tid), "BLOCKED")
        self.assertFalse(self._ready().exists())

    def test_key_parsing_and_fresh_attempt_resets_deferral(self):
        d = self._task(extra={"REPO": "rodneyg/agent-os\n"})
        self._run_deferred(d, self.tid)
        parked = self._ready()
        (parked / "NOT_BEFORE").unlink()
        d = self.home / self.name
        parked.rename(d)
        self._claim(f"{self.tid}.d1")
        (d / "RESULT.md").write_text("STATUS: SUCCESS\n")
        stage = attempts.after_finish(self.queue, f"{self.tid}.d1", d, _iso(), _iso(), "SUCCESS", "script", 0.1,
                                      "FAIL", "verify said no")
        self.assertEqual(stage, "REQUEUED")
        parked = self._ready()
        self.assertEqual(attempts.attempt_no(parked), 2)
        self.assertEqual(attempts.attempt_key(self.tid, parked), f"{self.tid}.a2")
        data = attempts.load_json(parked)
        self.assertEqual([(a["attempt"], a.get("deferral"), a["stage"]) for a in data["attempts"]],
                         [(1, 0, "DEFERRED"), (1, 1, "VERIFY_FAILED")])
        self.assertEqual(attempts.key_attempt(f"{self.tid}.a2.d1.y1", 1), 2)
        self.assertEqual(attempts.key_deferral(f"{self.tid}.a2.d1.y1"), 1)
        self.assertEqual(attempts.key_deferral(f"{self.tid}.d3-verify"), 3)
        self.assertEqual(attempts.base_id(f"{self.tid}.a2.d1"), self.tid)

    def test_rekey_releases_stuck_ticket_without_touching_claims(self):
        # A ticket left by the old code: in ready/, key already claimed, no DEFER_COUNT.
        d = make_task(self.queue / "ready", self.tid, "deferred-product-fix")
        self._claim(self.tid)
        new = attempts.rekey_deferred(self.queue, d)
        self.assertEqual(new, f"{self.tid}.d1")
        self.assertTrue((self.queue / "dispatch" / "claimed" / self.tid).is_dir())
        with self.assertRaises(SystemExit):
            attempts.rekey_deferred(self.queue, d)  # new key is not claimed: nothing to release
        (d / "HOLD").write_text("held\n")
        self._claim(new)
        with self.assertRaises(SystemExit):
            attempts.rekey_deferred(self.queue, d)


if __name__ == "__main__":
    run()
