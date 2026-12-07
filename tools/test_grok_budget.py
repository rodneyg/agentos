#!/usr/bin/env python3
"""Tests for grok_budget.py (lesson t1098u: the Mini keeps working when Grok is away)."""
import datetime as dt
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import grok_budget as gb  # noqa: E402

ET = dt.datetime.now().astimezone().tzinfo


def T(s):
    return dt.datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=ET)


FAKE_PS = """\
    1     0 /sbin/launchd
  672     1 /Applications/Grok Bot.app/Contents/MacOS/Grok Bot
 1261   672 /Applications/Grok Bot.app/Contents/Frameworks/Grok Bot Helper.app/Contents/MacOS/Grok Bot Helper --type=utility
 7000  1261 /bin/zsh -c IFS= builtin read -r -d '' __cursor_command <&5
 7001  7000 /usr/bin/python3 something.py
 7002  7000 /bin/bash /Users/x/agent-queue/screen.sh /Users/x/T-1
 8000     1 /Users/x/agent-queue/WatchdogRunner.app/Contents/MacOS/WatchdogRunner --dispatch-only
 8001  8000 /bin/bash /Users/x/agent-queue/headless.sh /Users/x/T-2
 8002  8000 /usr/bin/grep headless.sh
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name) / "agent-queue"
        for d in ("ready", "next-queue", "dispatch", "state", "tickets"):
            (self.q / d).mkdir(parents=True)
        (self.q / "events.log").write_text("")
        (self.q / "dispatch" / "outcomes.tsv").write_text("")

    def tearDown(self):
        self.tmp.cleanup()


class MeasuredMode(Base):
    def test_no_samples_is_conserve(self):
        self.assertEqual(gb.measured_mode([], T("2026-11-20 21:30"))[0], "CONSERVE")

    def test_tonight_low_credits_conserve(self):
        gb.record_usage(self.q, 56.4, "2026-11-21 13:21", 10, 0.39, when=T("2026-11-20 21:22"))
        mode, reasons, m = gb.measured_mode(gb.usage_rows(self.q), T("2026-11-20 21:30"))
        self.assertEqual(mode, "CONSERVE")
        self.assertIn("paid overflow", reasons[0])
        self.assertLess(m["projected_pct_at_reset"], 100)

    def test_abundant_when_credits_fine(self):
        gb.record_usage(self.q, 40, "2026-11-24 13:21", 100, 0.0, when=T("2026-11-20 21:22"))
        self.assertEqual(gb.measured_mode(gb.usage_rows(self.q), T("2026-11-20 21:30"))[0], "ABUNDANT")

    def test_burn_rate_projection_conserve(self):
        gb.record_usage(self.q, 60, "2026-11-21 13:21", 100, 0.0, when=T("2026-11-20 18:00"))
        gb.record_usage(self.q, 70, "2026-11-21 13:21", 100, 0.0, when=T("2026-11-20 20:00"))
        mode, reasons, m = gb.measured_mode(gb.usage_rows(self.q), T("2026-11-20 20:00"))
        self.assertEqual(mode, "CONSERVE")  # 5%/h for 17h -> far over 100
        self.assertGreater(m["projected_pct_at_reset"], 100)

    def test_exhausted_offline(self):
        gb.record_usage(self.q, 100, "2026-11-21 13:21", 0, 0.5, when=T("2026-11-20 20:00"))
        self.assertEqual(gb.measured_mode(gb.usage_rows(self.q), T("2026-11-20 21:00"))[0], "OFFLINE")

    def test_reset_passed_is_abundant(self):
        gb.record_usage(self.q, 95, "2026-11-21 13:21", 0, 0.5, when=T("2026-11-21 10:00"))
        self.assertEqual(gb.measured_mode(gb.usage_rows(self.q), T("2026-11-21 14:00"))[0], "ABUNDANT")


class Heartbeat(Base):
    def test_detects_grok_shell_and_runner_only(self):
        g = gb.grok_processes(FAKE_PS)
        self.assertEqual(g["shells"], [7000])
        self.assertEqual([r["pid"] for r in g["runners"]], [7002])  # launchd headless.sh and grep are not Grok

    def test_stale_heartbeat_means_offline(self):
        gb.record_usage(self.q, 40, "2026-11-24 13:21", 100, 0.0, when=T("2026-11-20 20:00"))
        st = {"last_heartbeat": gb.iso(T("2026-11-20 17:00")), "stale_hours": 3}
        self.assertEqual(gb.effective_mode(self.q, st, T("2026-11-20 20:30"))[0], "OFFLINE")
        st["last_heartbeat"] = gb.iso(T("2026-11-20 20:00"))
        self.assertEqual(gb.effective_mode(self.q, st, T("2026-11-20 20:30"))[0], "ABUNDANT")

    def test_gate_exit_codes(self):
        gb.save_state(self.q, {"mode": "CONSERVE"})
        self.assertFalse(gb.gate(self.q, "routine")[0])
        self.assertTrue(gb.gate(self.q, "discovery")[0])
        gb.save_state(self.q, {"mode": "OFFLINE"})
        self.assertFalse(gb.gate(self.q, "discovery")[0])
        gb.save_state(self.q, {"mode": "ABUNDANT"})
        self.assertTrue(gb.gate(self.q, "routine")[0])


class SimGate(Base):
    def _folder(self, root, name, origin=None):
        f = self.q / root / name
        f.mkdir()
        (f / "APPROVED").write_text("Approved by: x\n")
        if origin:
            (f / "PROVENANCE").write_text(f"origin={origin}\n")
        return f

    def test_sim_holds_grok_staged_and_releases(self):
        old = self._folder("ready", "T-1-old")
        time.sleep(2.2)
        now = dt.datetime.now().astimezone()
        gb.start_sim(self.q, 60, when=now - dt.timedelta(seconds=0.5))
        grok = self._folder("ready", "T-2-grok", origin="grok")
        bare = self._folder("next-queue", "T-3-bare")
        mini = self._folder("next-queue", "T-4-mini", origin="mini")
        retry = self._folder("ready", "T-5-retry")
        (retry / "ATTEMPT").write_text("2\n")
        sim = gb.sim_active(self.q)
        self.assertIsNotNone(sim)
        held = gb.gate_ready(self.q, sim)
        self.assertEqual(sorted(held), ["T-2-grok", "T-3-bare"])
        self.assertFalse((old / "HOLD").exists())
        self.assertFalse((mini / "HOLD").exists())
        self.assertFalse((retry / "HOLD").exists())
        self.assertTrue(gb.sim_blocks(grok, self.q))
        self.assertFalse(gb.sim_blocks(mini, self.q))
        released = gb.finish_sim(self.q)
        self.assertIn("sim-ended", released)
        self.assertFalse((grok / "HOLD").exists())
        self.assertFalse((bare / "HOLD").exists())
        self.assertTrue((self.q / "state" / "while_grok_away.md").exists())
        self.assertIsNone(gb.sim_active(self.q))

    def test_worker_output_admitted_grok_batch_held(self):
        (self.q / "dispatch" / "launched.tsv").write_text(
            "T-9239\t/x/T-9239-hunt\t" + (dt.datetime.now().astimezone() - dt.timedelta(minutes=8)).isoformat() + "\t1\n")
        gb.start_sim(self.q, 60, when=dt.datetime.now().astimezone() - dt.timedelta(seconds=1))
        worker = self._folder("next-queue", "T-9294-opp")
        (worker / "APPROVED").write_text("Approved by: Example Owner (standing T-9239 overnight opportunity top-up)\nBoard row: T-9294\n")
        batch = self._folder("ready", "T-9256-batch")
        (batch / "APPROVED").write_text("Approved by: Example Owner (standing rule)\nBoard row: T-9256\n")
        sim = gb.sim_active(self.q)
        self.assertEqual(gb.gate_ready(self.q, sim), ["T-9256-batch"])

    def test_release_clears_holds_missing_from_tsv(self):
        # Regression: 8 leftover drill holds at 11:06 PM ET Nov 20 were not in the TSV.
        f = self._folder("ready", "T-8-not-in-tsv")
        (f / "HOLD").write_text("GROK-OFFLINE-SIM: leftover\n")
        gb.start_sim(self.q, 30)
        # tsv left empty on purpose
        released = gb.release_sim_holds(self.q)
        self.assertIn("T-8-not-in-tsv", released)
        self.assertFalse((f / "HOLD").exists())

    def test_user_hold_untouched_by_release(self):
        f = self._folder("ready", "T-9-user")
        (f / "HOLD").write_text("Rodney hold\n")
        gb.start_sim(self.q, 30)
        gb.finish_sim(self.q)
        self.assertTrue((f / "HOLD").exists())

    def test_sim_blocks_fails_open(self):
        self.assertFalse(gb.sim_blocks("/nonexistent/x", self.q))

    def test_sim_blocks_ignores_folders_outside_queue(self):
        gb.start_sim(self.q, 30)
        other = Path(self.tmp.name) / "elsewhere" / "ready" / "T-9999-hold-test"
        other.mkdir(parents=True)
        self.assertFalse(gb.sim_blocks(other, self.q))
        self.assertFalse((other / "HOLD").exists())


class TickAndReports(Base):
    def test_tick_records_heartbeat_and_transitions(self):
        gb.record_usage(self.q, 40, "2026-11-24 13:21", 100, 0.0)
        r = gb.tick(self.q, ps_text=FAKE_PS, dry_run=True)
        self.assertEqual(r["mode"], "ABUNDANT")
        self.assertEqual(r["grok_shells"], 1)
        # 4 h later with no Grok shells -> OFFLINE, Mini keeps going
        later = dt.datetime.now().astimezone() + dt.timedelta(hours=4)
        r = gb.tick(self.q, when=later, ps_text="", dry_run=True)
        self.assertEqual(r["mode"], "OFFLINE")
        self.assertTrue(any(a.startswith("discovery:") for a in r["actions"]))
        st = gb.load_state(self.q)
        self.assertTrue(st["offline_since"])
        # Grok comes back -> one catch-up file is written
        back = later + dt.timedelta(minutes=5)
        r = gb.tick(self.q, when=back, ps_text=FAKE_PS, dry_run=True)
        self.assertEqual(r["mode"], "ABUNDANT")
        self.assertTrue(any(a.startswith("away-report") for a in r["actions"]))
        self.assertIn("While Grok was away", (self.q / "state" / "while_grok_away.md").read_text())

    def test_summary_counts(self):
        (self.q / "dispatch" / "outcomes.tsv").write_text(
            "T-1\t2026-11-20T21:00:00-05:00\t2026-11-20T21:10:00-05:00\tSUCCESS\tscript\t0.1\tPASS\n"
            "T-2\t2026-11-20T21:00:00-05:00\t2026-11-20T21:12:00-05:00\tFAILED\tscript\t0.1\tFAIL\n")
        (self.q / "events.log").write_text(
            "2026-11-20 21:05:00 ET\tT-3\theadless-guard-generated\tx\n"
            "2026-11-20 21:06:00 ET\tT-2\tattempt-requeued\tattempt=2\n"
            "2026-11-20 21:07:00 ET\tT-4\tdispatch-launched\tx\n")
        s = gb.summarize(self.q, T("2026-11-20 21:00"), T("2026-11-20 22:00"))
        self.assertEqual((s["verified"], s["not_passed"], len(s["retries"]), len(s["staged_events"]), s["launched"]),
                         (1, 1, 1, 1, 1))
        self.assertEqual(s["finished"], 2)
        self.assertEqual(s["verify_fail"], 1)
        self.assertEqual(s["empty"], 0)
        # T-4 launched and has no outcome in the window: in-flight, not a fail.
        self.assertEqual(s["in_flight"], 1)

    def test_digest_does_not_treat_empty_or_inflight_as_launch_fails(self):
        gb.save_state(self.q, {"mode": "ABUNDANT", "reasons": ["ok"]})
        (self.q / "dispatch" / "outcomes.tsv").write_text(
            "T-1\t2026-11-20T21:00:00-05:00\t2026-11-20T21:10:00-05:00\tSUCCESS\tscript\t0.1\tPASS\n"
            "T-2\t2026-11-20T21:00:00-05:00\t2026-11-20T21:12:00-05:00\tSUCCESS\tscript\t0.1\tEMPTY\n"
            "T-3\t2026-11-20T21:00:00-05:00\t2026-11-20T21:13:00-05:00\tFAILED\tscript\t0.1\tFAIL\n")
        (self.q / "events.log").write_text(
            "2026-11-20 21:01:00 ET\tT-1\tdispatch-launched\tx\n"
            "2026-11-20 21:02:00 ET\tT-2\tdispatch-launched\tx\n"
            "2026-11-20 21:03:00 ET\tT-3\tdispatch-launched\tx\n"
            "2026-11-20 21:04:00 ET\tT-4\tdispatch-launched\tx\n")
        d = gb.digest(self.q, 60, when=T("2026-11-20 22:00"))
        self.assertIn("launched=4", d)
        self.assertIn("finished=3", d)
        self.assertIn("verify_pass=1", d)
        self.assertIn("verify_fail=1", d)
        self.assertIn("empty=1", d)
        self.assertIn("in_flight=1", d)
        self.assertIn("not a launch fail rate", d)
        self.assertNotRegex(d, r"launched=4 verify_pass=1 not_passed=2")

    def test_autonomous_hours(self):
        beats = [T("2026-11-20 09:00"), T("2026-11-20 09:10"), T("2026-11-20 13:00")]
        h, active = gb.autonomous_hours(beats, T("2026-11-20 08:00"), T("2026-11-20 14:00"))
        self.assertEqual(active, 3)
        self.assertAlmostEqual(h, 1 + 3.8333 + 1, places=1)

    def test_efficiency_upsert_and_outbox(self):
        row = gb.efficiency_row(self.q, "2026-11-20", grok_day_pct=4.0, interventions=2, prs="3",
                                when=T("2026-11-20 23:00"))
        p = gb.upsert_efficiency(self.q, row)
        gb.upsert_efficiency(self.q, row)
        self.assertEqual(len(p.read_text().splitlines()), 2)  # header + one row, no duplicate
        os.environ.pop("GOOGLE_SHEETS_ACCESS_TOKEN", None)
        self.assertEqual(gb.publish_outbox(self.q, "Grok Efficiency", ["a", "b"]), "outbox")
        self.assertEqual(gb.outbox_rows(self.q), [["Grok Efficiency", "a", "b"]])

    def test_screen_publish_dedupes_and_respects_ticket_cap(self):
        home = Path(self.tmp.name) / "home"
        home.mkdir()
        gb.publish_outbox(self.q, "While Grok Away", ["x"])
        f = gb.stage_screen_publish(self.q, home=home, launch=False)
        self.assertTrue(f and (f / "TASK.md").exists())
        self.assertEqual(gb.outbox_rows(self.q), [])
        gb.publish_outbox(self.q, "While Grok Away", ["y"])
        self.assertIsNone(gb.stage_screen_publish(self.q, home=home, launch=False))  # one open job
        (f / "RESULT.md").write_text("STATUS: SUCCESS\n")
        for i in range(3):
            (self.q / "tickets" / f"t{i}").write_text("")
        self.assertIsNone(gb.stage_screen_publish(self.q, home=home, launch=False))  # screen cap

    def test_provenance_stamp_from_launchd_is_mini(self):
        f = self.q / "next-queue" / "T-7-x"
        f.mkdir()
        env = {k: os.environ.pop(k) for k in ("CURSOR_AGENT", "CURSOR_CONVERSATION_ID") if k in os.environ}
        try:
            origin = gb.stamp_provenance(f, "test")
        finally:
            os.environ.update(env)
        self.assertIn(origin, ("mini", "grok"))  # grok when this test itself runs from a Grok shell
        self.assertEqual(gb.provenance(f), origin)


class Digest(Base):
    def test_digest_is_compact_and_says_when_nothing_to_do(self):
        gb.save_state(self.q, {"mode": "CONSERVE", "reasons": ["x"]})
        d = gb.digest(self.q, 60)
        self.assertLess(len(d), 1500)
        self.assertIn("none, end the routine", d)
        (self.q / "ALERT-STALL.flag").write_text("")
        self.assertIn("ALERT-STALL.flag", gb.digest(self.q, 60))

    def test_digest_needs_grok_skips_blocked_that_were_deferred(self):
        gb.save_state(self.q, {"mode": "ABUNDANT", "reasons": ["ok"]})
        (self.q / "dispatch" / "outcomes.tsv").write_text(
            "T-282\t2026-11-20T21:00:00-05:00\t2026-11-20T21:12:00-05:00\tBLOCKED\tscript\t0.1\tDEFERRED\n"
            "T-99\t2026-11-20T21:00:00-05:00\t2026-11-20T21:13:00-05:00\tFAILED\tscript\t0.1\tFAIL\n"
            "T-100\t2026-11-20T21:00:00-05:00\t2026-11-20T21:14:00-05:00\tBLOCKED\tscript\t0.1\tFAIL\n")
        d = gb.digest(self.q, 60, when=T("2026-11-20 22:00"))
        self.assertIn("deferred=1", d)
        self.assertIn("needs_grok: T-99:FAILED, T-100:BLOCKED", d)
        self.assertNotIn("T-282", d.split("needs_grok:", 1)[1])
        self.assertIn("look only at the ids and flags above", d)



class InjectedFailure(Base):
    def test_verify_fails_attempt1_passes_attempt2(self):
        import subprocess
        f = gb.stage_injected_failure(self.q, tid="T-1")
        self.assertEqual(gb.provenance(f) in ("mini", "grok"), True)
        (f / "RESULT.md").write_text("STATUS: SUCCESS\n")
        (f / "evidence" / "proof.txt").write_text("grok offline proof\n")
        r1 = subprocess.run(["/bin/bash", str(f / "VERIFY.sh")], capture_output=True, text=True)
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("INJECTED FAILURE", r1.stdout)
        r1b = subprocess.run(["/bin/bash", str(f / "VERIFY.sh")], capture_output=True, text=True)
        self.assertNotEqual(r1b.returncode, 0)  # preflight reruns do not consume the failure
        (f / "ATTEMPT").write_text("2\n")
        r2 = subprocess.run(["/bin/bash", str(f / "VERIFY.sh")], capture_output=True, text=True)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)

    def test_tick_injects_once_during_sim(self):
        start = dt.datetime.now().astimezone() - dt.timedelta(minutes=3)
        gb.start_sim(self.q, 60, when=start, inject_failure=True)
        gb._allocate_id = lambda q: "T-42"
        real = gb.origin_of_current_process
        gb.origin_of_current_process = lambda: "mini"  # launchd context: no Grok ancestry
        try:
            gb.tick(self.q, ps_text="")
            gb.tick(self.q, ps_text="")
        finally:
            gb.origin_of_current_process = real
        made = [p.name for p in (self.q / "ready").iterdir()]
        self.assertEqual(made, ["T-42-grok-offline-injected-failure"])
        self.assertFalse((self.q / "ready" / made[0] / "HOLD").exists())


if __name__ == "__main__":
    unittest.main(verbosity=1)
