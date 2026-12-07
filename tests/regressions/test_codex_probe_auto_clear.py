"""Lockout detector must auto-clear CODEX_QUOTA.txt when a probe succeeds (e.g. plan upgrade or early reset),
rather than leaving tasks stranded until an old multi-day STATED_ET (Nov 25 2026)."""
import datetime as dt
import json
import os
import sys
import tempfile
from pathlib import Path

import unittest
from _rt import Base

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
if len(sys.argv) < 2 or not Path(sys.argv[1]).is_dir():
    sys.argv[1:] = [tempfile.mkdtemp(prefix="dp-argv-")]


class CodexProbeAutoClear(Base):
    def _seed_confirmed_lockout(self, cq, t0):
        reset = t0 + dt.timedelta(days=5)
        cq.write_flag(
            self.queue,
            reset,
            f"Codex usage limit reached; Codex says try again {reset.strftime('%Y-%m-%d %H:%M ET')}",
            source="test/codex.log",
            now=t0,
            stated=reset,
            confirms=2,
        )
        (self.queue / "ALERT-CODEX-DOWN.flag").write_text("2026-11-25 20:35:02 ET\tALERT\tlimit\n")
        (self.queue / "state").mkdir(parents=True, exist_ok=True)
        (self.queue / "state" / "HEADLESS_HELD").write_text("Codex held\n")
        return reset

    def _write_session(self, mtime_ts, used_percent=0.0, plan="pro", resets_at=None):
        sdir = self.home / ".codex" / "sessions" / "2026" / "11" / "25"
        sdir.mkdir(parents=True, exist_ok=True)
        f = sdir / "rollout-probe.jsonl"
        resets_at = resets_at or (mtime_ts + 7 * 86400)
        line = json.dumps({
            "timestamp": "2026-11-26T01:55:17.000Z",
            "type": "event_msg",
            "payload": {
                "type": "token_count",
                "rate_limits": {
                    "limit_id": "codex",
                    "primary": {"used_percent": used_percent, "window_minutes": 10080, "resets_at": resets_at},
                    "plan_type": plan,
                    "rate_limit_reached_type": None,
                    "spend_control_reached": None,
                },
            },
        })
        f.write_text(line + "\n", encoding="utf-8")
        os.utime(f, (mtime_ts, mtime_ts))
        return f

    def test_session_recovery_auto_clears_confirmed_lockout_and_allows_full_cap(self):
        import codex_quota as cq
        import dispatch_pass as dp

        t0 = cq.now_et() - dt.timedelta(minutes=20)
        self._seed_confirmed_lockout(cq, t0)
        self.assertTrue(cq.is_blocked(self.queue, now=t0 + dt.timedelta(minutes=5))[0])
        self.assertEqual(cq.launch_allowance(self.queue, now=t0 + dt.timedelta(minutes=5))[0], 0)

        # A probe run after WRITTEN_ET records upgraded pro plan at 0% used
        probe_time = t0 + dt.timedelta(minutes=10)
        self._write_session(probe_time.timestamp(), used_percent=0.0, plan="pro")

        blocked, reset_at, why = cq.is_blocked(self.queue, now=probe_time + dt.timedelta(seconds=5))
        self.assertFalse(blocked, why)
        self.assertIsNone(reset_at)
        self.assertEqual(cq.launch_allowance(self.queue, now=probe_time + dt.timedelta(seconds=5)), (None, ""))
        self.assertFalse((self.queue / "CODEX_QUOTA.txt").exists())
        self.assertTrue((self.queue / "CODEX_QUOTA.txt.cleared").exists())
        self.assertFalse((self.queue / "ALERT-CODEX-DOWN.flag").exists())
        self.assertFalse((self.queue / "state" / "HEADLESS_HELD").exists())
        cap, ramped = dp.post_clear_ramp_cap(20, self.queue, now=probe_time.timestamp() + 10)
        self.assertFalse(ramped)
        self.assertEqual(cap, 20)

    def test_stale_pre_lockout_session_does_not_clear(self):
        import codex_quota as cq

        t0 = cq.now_et() - dt.timedelta(minutes=10)
        self._seed_confirmed_lockout(cq, t0)
        self._write_session((t0 - dt.timedelta(minutes=5)).timestamp(), used_percent=0.0, plan="pro")

        blocked, _, _ = cq.is_blocked(self.queue, now=t0 + dt.timedelta(minutes=1))
        self.assertTrue(blocked)
        self.assertTrue((self.queue / "CODEX_QUOTA.txt").exists())

    def test_probe_cli_clears_on_success_and_keeps_on_limit(self):
        import codex_quota as cq

        t0 = cq.now_et()
        self._seed_confirmed_lockout(cq, t0)

        ok, msg = cq.probe_cli(
            self.queue,
            now=t0 + dt.timedelta(minutes=5),
            run_fn=lambda cmd: (1, "", "ERROR: You've hit your usage limit. try again at Nov 30th, 2026 5:53 AM."),
        )
        self.assertFalse(ok, msg)
        self.assertTrue((self.queue / "CODEX_QUOTA.txt").exists())

        ok, msg = cq.probe_cli(
            self.queue,
            now=t0 + dt.timedelta(minutes=10),
            run_fn=lambda cmd: (0, "OK", ""),
        )
        self.assertTrue(ok, msg)
        self.assertFalse((self.queue / "CODEX_QUOTA.txt").exists())
        self.assertFalse((self.queue / "ALERT-CODEX-DOWN.flag").exists())
        self.assertFalse((self.queue / "state" / "HEADLESS_HELD").exists())

    def test_probe_if_due_respects_interval(self):
        import codex_quota as cq

        t0 = cq.now_et()
        self._seed_confirmed_lockout(cq, t0)
        calls = []

        def fake_limit(cmd):
            calls.append(cmd)
            return (1, "", "ERROR: You've hit your usage limit.")

        ok1, _ = cq.probe_if_due(self.queue, now=t0 + dt.timedelta(minutes=5), interval_sec=3600, run_fn=fake_limit)
        self.assertFalse(ok1)
        self.assertEqual(len(calls), 1)
        ok2, msg2 = cq.probe_if_due(self.queue, now=t0 + dt.timedelta(minutes=20), interval_sec=3600, run_fn=fake_limit)
        self.assertFalse(ok2)
        self.assertIn("not due", msg2)
        self.assertEqual(len(calls), 1)

        ok3, _ = cq.probe_if_due(
            self.queue,
            now=t0 + dt.timedelta(minutes=70),
            interval_sec=3600,
            run_fn=lambda cmd: (0, "OK", ""),
        )
        self.assertTrue(ok3)
        self.assertFalse(cq.is_blocked(self.queue, now=t0 + dt.timedelta(minutes=70))[0])


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], verbosity=1)
