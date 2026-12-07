#!/usr/bin/env python3
"""Reconnect/reboot survival: stale running locks clear, refill resumes, no duplicate launch or send."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

QUEUE = Path(os.environ.get("AQ_ROOT", Path.home() / "agent-queue"))
sys.path.insert(0, str(QUEUE / "tools"))

import reconnect_recovery as rr  # noqa: E402
import headless_guard as hg  # noqa: E402


def _write(path: Path, text: str, mtime: float | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mtime is not None:
        os.utime(path, (mtime, mtime))


class ReconnectSurvival(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name) / "agent-queue"
        (self.q / "state").mkdir(parents=True)
        (self.q / "ready").mkdir()
        (self.q / "next-queue").mkdir()
        (self.q / "completed").mkdir()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.now = 1_800_000_000.0
        self.boot = self.now - 60
        self.events = []

    def tearDown(self):
        self.tmp.cleanup()

    def _log(self, task, event, detail):
        self.events.append((task, event, detail))

    def test_pre_boot_locks_clear_and_live_pid_is_kept(self):
        stale_cf = self.q / "state" / "claude-feed.running"
        stale_es = self.q / "state" / "econ-supply.running"
        live = self.q / "state" / "other.running"
        _write(stale_cf, "1732000000.0", mtime=self.boot - 120)
        _write(stale_es, "pid=999999\nstarted=%s\n" % (self.boot - 30), mtime=self.boot - 30)
        rr.write_running_lock(live, now=self.now, pid=os.getpid())
        os.utime(live, (self.now, self.now))
        rec = rr.recover(
            self.q,
            now=self.now,
            boot=self.boot,
            log=self._log,
            locks=rr.RUNNING_LOCKS + ("state/other.running",),
        )
        self.assertEqual(
            sorted(rec["cleared"]),
            ["state/claude-feed.running", "state/econ-supply.running"],
        )
        self.assertEqual(rec["kept"], ["state/other.running"])
        self.assertFalse(stale_cf.exists())
        self.assertFalse(stale_es.exists())
        self.assertTrue(live.exists())
        self.assertTrue(any(e[1] == "reconnect-recovery" for e in self.events))

    def test_dead_pid_clears_even_when_lock_is_newer_than_boot(self):
        lock = self.q / "state" / "claude-feed.running"
        _write(lock, "pid=999999\nstarted=%s\n" % (self.now - 5), mtime=self.now - 5)
        rec = rr.recover(self.q, now=self.now, boot=self.boot, log=self._log)
        self.assertEqual(rec["cleared"], ["state/claude-feed.running"])
        self.assertFalse(lock.exists())

    def test_aged_lock_clears_even_if_pid_is_alive(self):
        lock = self.q / "state" / "econ-supply.running"
        old = self.now - (rr.STALE_RUNNING_SEC + 10)
        rr.write_running_lock(lock, now=old, pid=os.getpid())
        os.utime(lock, (old, old))
        rec = rr.recover(self.q, now=self.now, boot=self.boot)
        self.assertEqual(rec["cleared"], ["state/econ-supply.running"])
        self.assertFalse(lock.exists())

    def test_econ_supply_tick_resumes_after_stale_lock(self):
        lock = self.q / "state" / "econ-supply.running"
        _write(lock, "pid=999999\nstarted=1\n", mtime=self.boot - 30)
        calls = []

        def popen(cmd, **_kw):
            calls.append(cmd)
            return mock.Mock()

        started = hg.econ_supply_tick(self.q, now=self.now, popen=popen)
        self.assertTrue(started)
        self.assertEqual(len(calls), 1)
        self.assertTrue(lock.exists())
        body = lock.read_text(encoding="utf-8")
        self.assertIn("pid=", body)
        self.assertIn("pid=%s" % os.getpid(), body)

    def test_no_duplicate_decline_launch_for_open_home_ticket(self):
        mid = self.home / "T-17081-econ-decline-qualified-lead-discovery-1125-1049-01"
        mid.mkdir()
        (mid / "TASK.md").write_text("open mid-run after disconnect\n", encoding="utf-8")
        cands = hg._supply_decline_candidates(
            self.q, index={"by_slug": {}}, snap={}, want=9, home=self.home
        )
        kinds = [c.get("decline_kind") for c in cands]
        self.assertNotIn("qualified-lead-discovery", kinds)
        self.assertGreaterEqual(len(cands), 1)

    def test_guardian_tick_clears_stale_locks_then_refills_once(self):
        import datetime as dt
        import capacity_guardian as cg

        _write(
            self.q / "state" / "claude-feed.running",
            "1732000000.0",
            mtime=self.boot - 90,
        )
        refill_calls = []

        def snap(_q):
            return {
                "eligible": 0,
                "live": 0,
                "live_total": 0,
                "free_gib": 80.0,
                "disk_free_gib": 80.0,
                "lanes": {},
                "paused": False,
            }

        def fake_refill(q, snap, lg, dry, hooks=None):
            refill_calls.append((q, dry))
            return {"action": "refilled", "staged": ["T-1"], "notes": []}

        hooks = {
            "snapshot": snap,
            "boot": lambda: self.boot,
            "idle_seconds": 10_000,
            "retry_failures": lambda *a, **k: {"retried": []},
            "run_windows": False,
        }
        idle = {
            "need_refill": False,
            "idle_long": [],
            "empty_ready": False,
            "reasons": {},
            "state": {},
        }
        decline = {"declining": True, "eligible": 0, "reasons": ["eligible below floor"]}
        when = dt.datetime.fromtimestamp(self.now, dt.timezone.utc)
        with mock.patch.object(cg, "health_checks", return_value={}), mock.patch.object(
            cg, "measured_concurrency", return_value={}
        ), mock.patch.object(cg, "apply_measured_concurrency"), mock.patch.object(
            cg, "maybe_util_log"
        ), mock.patch.object(cg, "relieve_disk", return_value=False), mock.patch.object(
            cg, "load_state", return_value={}
        ), mock.patch.object(cg, "idle_detect", return_value=idle), mock.patch.object(
            cg, "supply_decline_check", return_value=decline
        ), mock.patch.object(cg, "auto_refill", side_effect=fake_refill), mock.patch.object(
            cg, "save_state"
        ):
            cg.tick(self.q, log=self._log, dry_run=False, now=when, hooks=hooks)

        self.assertFalse((self.q / "state" / "claude-feed.running").exists())
        self.assertEqual(len(refill_calls), 1)
        self.assertTrue(any(e[1] == "reconnect-recovery" for e in self.events))

    def test_already_sent_alt_is_not_resent_after_recover(self):
        import csv
        import json
        import handoff_runner as hr

        task = "T-17099"
        d = self.q / "ready" / ("%s-handoff-instinct-alt" % task)
        d.mkdir(parents=True)
        (d / "HANDOFF_ALT.json").write_text(
            json.dumps({"category": "research", "slug": "alt-research", "body": "Verify X. Do not send."}),
            encoding="utf-8",
        )
        sent = self.q / "handoffs" / "sent.tsv"
        sent.parent.mkdir(parents=True, exist_ok=True)
        sent.write_text(
            "time\ttask\tagent\tkind\tslug\turl\tstatus\n"
            "2026-11-25 10:50 ET\tT-17099\tinstinct\talt:research\talt-research\tn/a\tsent\n",
            encoding="utf-8",
        )
        rec = rr.recover(self.q, now=self.now, boot=self.boot, log=self._log)
        self.assertEqual(rec["cleared"], [])
        with mock.patch.object(hr, "Q", self.q), mock.patch.object(
            hr, "read_thread", return_value=[]
        ), mock.patch.object(hr, "rodney_active", return_value=False), mock.patch(
            "subprocess.run"
        ) as run:
            rc = hr.run(d, dry_run=False)
        self.assertEqual(rc, 0)
        result = (d / "RESULT.md").read_text(encoding="utf-8")
        self.assertIn("already sent earlier", result)
        self.assertNotIn("SENT", result)
        run.assert_not_called()
        with sent.open() as fh:
            rows = list(csv.reader(fh, delimiter="\t"))
        self.assertEqual(sum(1 for r in rows if len(r) > 1 and r[1].strip() == task), 1)


if __name__ == "__main__":
    unittest.main()
