"""Incident: a screen.sh job that started after 120s idle can still collide
if Rodney comes back mid-job (t1107u follow-up).

The runner must poll HIDIdleTime every 1-2s, ignore synthetic agent input,
never cut an apply between the duplicate check and the submit click, stop
the agent's input without touching his foreground app, and park the ticket
to resume at the next idle window without failing or burning an attempt.
"""
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path

from _rt import AQ, TOOLS, Base, dispatch_harness, make_task, run

import desktop_guard as dg


class DesktopYield(Base):
    def _env(self, **extra):
        env = os.environ.copy()
        env["AQ_TEST_NO_IMSG"] = "1"
        env["RAISE_ALERT_NO_IMSG"] = "1"
        env.pop("DESKTOP_GUARD_FORCE", None)
        env.pop("DESKTOP_GUARD_PROBES", None)
        env.update(extra)
        return env

    def _run_timeout(self, task, cmd, yield_force=None, extra_env=None, default_min=5):
        env = self._env()
        if yield_force:
            env["DESKTOP_YIELD_FORCE"] = yield_force
        if extra_env:
            env.update(extra_env)
        proc = subprocess.run(
            [
                sys.executable,
                str(TOOLS / "run_with_timeout.py"),
                "--dir", str(task),
                "--queue", str(self.queue),
                "--default-min", str(default_min),
                "--lane", "screen",
                "--cwd", str(task),
                "--stdout", str(task / "codex.log"),
                "--",
                *cmd,
            ],
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return proc

    def test_user_input_stops_job_writes_marker_not_result(self):
        task = make_task(self.queue / "work", "T-8801", "screen-yield", lane="screen")
        started = time.time()
        proc = self._run_timeout(task, ["/bin/sleep", "20"], yield_force="yield")
        elapsed = time.time() - started
        self.assertEqual(proc.returncode, 75, proc.stderr[-400:] if proc.stderr else "no stderr")
        self.assertLess(elapsed, 8, "yield must stop input quickly, not wait out the job")
        self.assertTrue((task / "YIELD.md").is_file(), "YIELD.md must be written")
        body = (task / "YIELD.md").read_text(encoding="utf-8")
        self.assertIn("do_not_fail=1", body)
        self.assertIn("resume=next_idle_window", body)
        self.assertFalse((task / "RESULT.md").exists(), "yield must not write RESULT.md")
        self.assertEqual(dg.yield_count(task), 1)
        if (task / "ATTEMPT").is_file():
            self.assertEqual((task / "ATTEMPT").read_text().strip(), "1")

    def test_critical_submit_window_lets_job_finish_then_can_yield(self):
        task = make_task(self.queue / "work", "T-8802", "apply-submit", lane="screen")
        # Hold critical for the whole short job: FORCE=yield must defer, job exits 0,
        # no YIELD.md (submit in flight is allowed to finish).
        dg.critical_enter(task, reason="apply-submit")
        proc = self._run_timeout(task, ["/bin/sleep", "1"], yield_force="yield")
        self.assertEqual(proc.returncode, 0, proc.stderr[-400:] if proc.stderr else "no stderr")
        self.assertFalse((task / "YIELD.md").exists(), "must not interrupt the submit window")

        # After leave, a longer job with FORCE=yield must stop.
        dg.critical_leave(task)
        proc = self._run_timeout(task, ["/bin/sleep", "20"], yield_force="yield")
        self.assertEqual(proc.returncode, 75)
        self.assertTrue((task / "YIELD.md").is_file())

    def test_critical_leave_mid_run_then_yields(self):
        task = make_task(self.queue / "work", "T-8803", "submit-then-yield", lane="screen")
        dg.critical_enter(task, reason="apply-submit")
        script = task / "run.sh"
        script.write_text(
            "#!/bin/bash\n"
            "sleep 1\n"
            f'"{sys.executable}" "{TOOLS / "desktop_guard.py"}" critical-leave --dir "{task}"\n'
            "sleep 20\n"
        )
        script.chmod(0o755)
        started = time.time()
        proc = self._run_timeout(task, ["/bin/bash", str(script)], yield_force="yield")
        elapsed = time.time() - started
        self.assertEqual(proc.returncode, 75, proc.stderr[-400:] if proc.stderr else "no stderr")
        self.assertGreaterEqual(elapsed, 0.9)
        self.assertLess(elapsed, 8)
        self.assertTrue((task / "YIELD.md").is_file())

    def test_verify_parks_to_ready_without_fail_or_attempt_burn(self):
        # Job already finished (dead pid) with YIELD.md, sitting in HOME.
        task = make_task(self.home, "T-8804", "park-yield", lane="screen", extra={"ATTEMPT": "1\n"})
        dg.write_yield_marker(task, reason="user_input", hid_idle=0.04)
        self.assertEqual((task / "ATTEMPT").read_text().strip(), "1")

        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        # Restore the real verifier; quiet_dispatch stubs it out.
        mod.verify = real["verify"]
        ledger = [["T-8804", str(task), mod.stamp(), "1"]]  # pid 1 is not this job
        # pid 1 is usually alive (launchd/init). Use a definitely dead pid.
        ledger = [["T-8804", str(task), mod.stamp(), "99999999"]]
        budget = real["verify"](ledger, 8, launch_only=False, cap=8)

        self.assertTrue((self.queue / "ready" / task.name).is_dir(), "must return to ready/")
        self.assertFalse(task.is_dir(), "must leave HOME")
        parked = self.queue / "ready" / task.name
        self.assertEqual((parked / "ATTEMPT").read_text().strip(), "1")
        self.assertTrue((parked / "YIELD.md").is_file())
        self.assertFalse((parked / "RESULT.md").exists())
        self.assertFalse((parked / "VERIFIED.md").exists())
        outcomes = (self.queue / "dispatch" / "outcomes.tsv").read_text() if (self.queue / "dispatch" / "outcomes.tsv").exists() else ""
        # rows() path may differ; find OUTCOMES
        out_path = Path(mod.OUTCOMES)
        text = out_path.read_text() if out_path.is_file() else ""
        self.assertIn("YIELDED", text)
        self.assertNotIn("Runner exited without RESULT.md", text)
        self.assertTrue(any(ev[1] == "dispatch-yielded" for ev in events), events)
        # No retry storm: a second verify must not FAIL the parked folder as missing
        # and must not increment ATTEMPT.
        events.clear()
        real["verify"](ledger, 8, launch_only=False, cap=8)
        self.assertEqual((parked / "ATTEMPT").read_text().strip(), "1")
        text2 = out_path.read_text() if out_path.is_file() else ""
        self.assertNotIn("MISSING_FOLDER", text2)
        fail_count = text2.count("FAIL")
        self.assertEqual(fail_count, 0, text2)

        # Next idle dispatch resumes with the same attempt and a .yN key, not .a2.
        os.environ["DESKTOP_GUARD_FORCE"] = "idle"
        try:
            launched.clear()
            # Rebind launch tracker; dispatch_harness already faked launch.
            mod.dispatch()
        finally:
            os.environ.pop("DESKTOP_GUARD_FORCE", None)
        keys = [item[0] for item in launched]
        self.assertTrue(any(k == "T-8804.y1" for k in keys), f"expected T-8804.y1 resume, got {launched}")
        self.assertFalse(any(k.startswith("T-8804.a") for k in keys), f"must not burn attempts: {launched}")
        attempt_file = None
        for loc in (self.queue / "ready" / task.name, self.home / task.name):
            if (loc / "ATTEMPT").is_file():
                attempt_file = loc / "ATTEMPT"
                break
        self.assertIsNotNone(attempt_file)
        self.assertEqual(attempt_file.read_text().strip(), "1")


if __name__ == "__main__":
    run()
