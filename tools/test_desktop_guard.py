#!/usr/bin/env python3
"""Unit tests for tools/desktop_guard.py (t1107u desktop non-interference)."""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
import sys
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import desktop_guard as dg


class DesktopGuardTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            key: os.environ.get(key)
            for key in (
                "DESKTOP_GUARD_FORCE", "DESKTOP_GUARD_IDLE_SEC",
                "DESKTOP_GUARD_PROBES", "AQ_TEST_NO_IMSG", "DESKTOP_YIELD_FORCE",
            )
        }
        os.environ["AQ_TEST_NO_IMSG"] = "1"
        os.environ.pop("DESKTOP_GUARD_FORCE", None)
        os.environ.pop("DESKTOP_GUARD_PROBES", None)
        os.environ.pop("DESKTOP_GUARD_IDLE_SEC", None)
        os.environ.pop("DESKTOP_YIELD_FORCE", None)

    def tearDown(self):
        for key, val in self._saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val


    def test_dictation_mic_is_not_a_live_call_cos284(self):
        """COS-284: Wispr Flow dictation must not hold a meeting hold open; Zoom still counts."""
        wispr = "x Sorted active attributions: [mic] Wispr Flow (com.electron.wispr-flow)"
        zoom = "x Sorted active attributions: [cam] Zoom (us.zoom.xos), [mic] Zoom (us.zoom.xos)"
        none = "x Sorted active attributions: "
        self.assertFalse(dg.parse_sensor_attributions(wispr)["live"])
        self.assertTrue(dg.parse_sensor_attributions(zoom)["live"])
        self.assertFalse(dg.parse_sensor_attributions(none)["live"])
        pm = "pid 123(coreaudiod): [0x1] PreventUserIdleSystemSleep named: \"com.apple.audio.AppleUSBAudioEngine:input.context\""
        out = dg.live_call(log_text=wispr, pmset_text=pm, use_cache=False)
        self.assertFalse(out["live"], out)
        out2 = dg.live_call(log_text=zoom, pmset_text=pm, use_cache=False)
        self.assertTrue(out2["live"], out2)

    def test_live_call_never_scans_12h_cos343(self):
        """COS-343: live_call must not run `log show --last 12h` and must serialize log reads."""
        src = (TOOLS / "desktop_guard.py").read_text(encoding="utf-8")
        self.assertNotIn('"12h"', src)
        self.assertEqual(dg.LIVE_CALL_LOG_WINDOW, "30m")
        self.assertIn("fcntl.flock", src)

    def test_force_active_queues(self):
        os.environ["DESKTOP_GUARD_FORCE"] = "active"
        self.assertTrue(dg.must_queue())
        self.assertFalse(dg.allow_gui())
        self.assertEqual(dg.assess()["reason"], "active")
        self.assertEqual(dg.main(["check"]), dg.EXIT_QUEUE)

    def test_force_idle_allows(self):
        os.environ["DESKTOP_GUARD_FORCE"] = "idle"
        self.assertFalse(dg.must_queue())
        self.assertEqual(dg.main(["check"]), dg.EXIT_IDLE)

    def test_force_locked_queues(self):
        os.environ["DESKTOP_GUARD_FORCE"] = "locked"
        result = dg.assess()
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "locked")

    def test_probes_active_below_threshold(self):
        os.environ.pop("DESKTOP_GUARD_FORCE", None)
        os.environ.pop("AQ_TEST_NO_IMSG", None)
        result = dg.assess(idle_sec=120, probes={"hid_idle_seconds": 8, "locked": False})
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "active")

    def test_probes_idle_above_threshold(self):
        os.environ.pop("DESKTOP_GUARD_FORCE", None)
        os.environ.pop("AQ_TEST_NO_IMSG", None)
        result = dg.assess(idle_sec=120, probes={"hid_idle_seconds": 180, "locked": False})
        self.assertTrue(result["ok"])
        self.assertEqual(result["reason"], "idle")

    def test_probes_locked_even_when_idle(self):
        os.environ.pop("DESKTOP_GUARD_FORCE", None)
        os.environ.pop("AQ_TEST_NO_IMSG", None)
        result = dg.assess(idle_sec=30, probes={"hid_idle_seconds": 999, "locked": True})
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "locked")

    def test_unknown_idle_fails_closed(self):
        os.environ.pop("DESKTOP_GUARD_FORCE", None)
        os.environ.pop("AQ_TEST_NO_IMSG", None)
        result = dg.assess(probes={"hid_idle_seconds": None, "locked": False})
        self.assertFalse(result["ok"])
        self.assertEqual(result["reason"], "unknown")

    def test_hid_idle_parse_nanoseconds(self):
        text = '  "HIDIdleTime" = 45000000000\n'
        self.assertEqual(dg.hid_idle_seconds(text), 45.0)

    def test_sandbox_defaults_to_idle_without_force(self):
        os.environ["AQ_TEST_NO_IMSG"] = "1"
        os.environ.pop("DESKTOP_GUARD_FORCE", None)
        self.assertFalse(dg.must_queue())
        self.assertEqual(dg.assess()["reason"], "test-sandbox")

    def test_lint_flags_unguarded_and_allows_guarded(self):
        root = Path(tempfile.mkdtemp(prefix="dg-lint-"))
        tools = root / "tools"
        tools.mkdir()
        (tools / "sneaky.sh").write_text("#!/bin/bash\nosascript -e 'tell application \"Google Chrome\" to activate'\n", encoding="utf-8")
        (tools / "safe.sh").write_text(
            "#!/bin/bash\n# uses desktop_guard before any GUI work\n"
            "python3 tools/desktop_guard.py check || exit 3\n"
            "osascript -e 'tell application \"Google Chrome\" to count windows'\n",
            encoding="utf-8",
        )
        (tools / "desktop_guard.py").write_text("# self\n", encoding="utf-8")
        findings = dg.lint_unguarded(root)
        files = {item["file"] for item in findings}
        self.assertIn("tools/sneaky.sh", files)
        self.assertNotIn("tools/safe.sh", files)

    def test_injected_snapshot(self):
        probes = {
            "hid_idle_seconds": 3,
            "locked": False,
            "frontmost": {"name": "Cursor", "bundle": "com.todesktop.20"},
            "focused_window": "Cursor: mission.md",
            "mouse": {"x": 11, "y": 22},
            "clipboard_hash": "abc123",
            "chrome_windows": 2,
        }
        path = Path(tempfile.mkdtemp(prefix="dg-snap-")) / "probes.json"
        path.write_text(json.dumps(probes), encoding="utf-8")
        os.environ["DESKTOP_GUARD_PROBES"] = str(path)
        snap = dg.snapshot()
        self.assertEqual(snap["frontmost"], "Cursor")
        self.assertEqual(snap["focused_window"], "Cursor: mission.md")
        self.assertEqual(snap["mouse"], {"x": 11, "y": 22})
        self.assertEqual(snap["clipboard_hash"], "abc123")
        self.assertEqual(snap["chrome_windows"], 2)
        self.assertEqual(snap["hid_idle_seconds"], 3.0)



class DesktopYieldTests(unittest.TestCase):
    def setUp(self):
        self._saved = {key: os.environ.get(key) for key in ("DESKTOP_YIELD_FORCE", "AQ_TEST_NO_IMSG", "DESKTOP_GUARD_PROBES")}
        os.environ.pop("DESKTOP_YIELD_FORCE", None)
        os.environ.pop("DESKTOP_GUARD_PROBES", None)
        self.td = Path(tempfile.mkdtemp(prefix="dg-yield-"))

    def tearDown(self):
        for key, val in self._saved.items():
            if val is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = val
        import shutil
        shutil.rmtree(self.td, ignore_errors=True)

    def test_agent_stamp_within_grace_does_not_yield(self):
        now = 1_000_000.0
        dg.note_agent_input(self.td, now=now)
        age = dg.agent_input_age(self.td, now=now + 0.4)
        self.assertLess(age, dg.AGENT_GRACE_SEC)
        decision = dg.should_yield(
            hid_idle=0.01, prev_hid_idle=30.0, agent_age=age,
            critical_active=False,
        )
        self.assertEqual(decision, "no")

    def test_hid_drop_after_quiet_period_yields(self):
        decision = dg.should_yield(
            hid_idle=0.01, prev_hid_idle=8.0, agent_age=10.0,
            critical_active=False,
        )
        self.assertEqual(decision, "yield")

    def test_continuous_low_hid_without_quiet_does_not_yield(self):
        # Ongoing unstamped motion (or a held mouse) after an already-low sample.
        decision = dg.should_yield(
            hid_idle=0.05, prev_hid_idle=0.2, agent_age=10.0,
            critical_active=False,
        )
        self.assertEqual(decision, "no")

    def test_critical_defers_until_leave_then_yields_if_user_present(self):
        dg.critical_enter(self.td, reason="apply-submit", now=1_000.0, stale_after=90)
        state = dg.critical_state(self.td, now=1_010.0)
        self.assertTrue(state["active"])
        decision = dg.should_yield(
            hid_idle=0.01, prev_hid_idle=20.0, agent_age=30.0,
            critical_active=True,
        )
        self.assertEqual(decision, "defer_critical")
        # Submit finished, HID still low because he is at the Mac.
        dg.critical_leave(self.td)
        decision = dg.should_yield(
            hid_idle=0.01, prev_hid_idle=0.2, agent_age=30.0,
            critical_active=False, leaving_critical=True,
        )
        self.assertEqual(decision, "yield")

    def test_stale_critical_no_longer_defers(self):
        dg.critical_enter(self.td, reason="apply-submit", now=1_000.0, stale_after=90)
        state = dg.critical_state(self.td, now=1_000.0 + 91)
        self.assertFalse(state["active"])
        self.assertTrue(state["stale"])
        decision = dg.should_yield(
            hid_idle=0.01, prev_hid_idle=12.0, agent_age=30.0,
            critical_active=state["active"],
        )
        self.assertEqual(decision, "yield")

    def test_force_yield_still_defers_when_critical(self):
        decision = dg.should_yield(
            hid_idle=0.01, prev_hid_idle=12.0, agent_age=30.0,
            critical_active=True, force="yield",
        )
        self.assertEqual(decision, "defer_critical")

    def test_marker_and_launch_key_do_not_burn_attempt(self):
        (self.td / "ATTEMPT").write_text("1\n", encoding="utf-8")
        path = dg.write_yield_marker(self.td, reason="user_input", hid_idle=0.02)
        self.assertTrue(path.is_file())
        self.assertIn("do_not_fail=1", path.read_text(encoding="utf-8"))
        self.assertEqual(dg.yield_count(self.td), 1)
        self.assertEqual(dg.launch_key_with_yield("T-8801", self.td), "T-8801.y1")
        self.assertEqual((self.td / "ATTEMPT").read_text(encoding="utf-8").strip(), "1")
        self.assertTrue((self.td / "CHECKPOINT.md").is_file())

    def test_sandbox_poll_does_not_yield_without_force(self):
        os.environ["AQ_TEST_NO_IMSG"] = "1"
        os.environ.pop("DESKTOP_YIELD_FORCE", None)
        decision, hid = dg.poll_yield(self.td, 30.0)
        self.assertEqual(decision, "no")
        os.environ["DESKTOP_YIELD_FORCE"] = "yield"
        decision, hid = dg.poll_yield(self.td, 30.0)
        self.assertEqual(decision, "yield")


if __name__ == "__main__":
    unittest.main()
