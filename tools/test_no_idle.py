#!/usr/bin/env python3
"""Tests for tools/no_idle.py (rules/NO_IDLE_RULE.md). Run: python3 tools/test_no_idle.py"""
import json, os, sys, tempfile, time, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
import no_idle
import health_sweep

CAPS = {"codex_effective": 5, "codex_configured": 16, "headless_state": "ok", "cloud": 7, "claude": 4, "gemini": 2, "pressure_level": 0}


def util(**kw):
    u = {"codex_live": 5, "codex_eligible": 0, "cloud_live": 7, "cloud_slots": 7, "cloud_eligible": 0, "claude_live": 0,
         "claude_provider": "out: no live Claude window"}
    u.update(kw)
    return u


class T(unittest.TestCase):
    def setUp(self):
        self.q = Path(tempfile.mkdtemp())
        (self.q / "dispatch").mkdir(); (self.q / "ready").mkdir(); (self.q / "state").mkdir()
        self.g = {"lanes": {"gemini": {"last_live": 0, "last_eligible": 3, "idle_since": 0},
                            "screen": {"last_live": 0, "last_eligible": 2, "idle_since": 0}}}
        (self.q / "dispatch" / "capacity-guardian.state.json").write_text(json.dumps(self.g))
        (self.q / "state" / "CLAUDE_PACER.json").write_text(json.dumps({"throttle": True, "window_reason": "weekly 99.0% at 99% ceiling"}))
        self.kicks = []

    def kick(self, q, lane):
        self.kicks.append(lane); return "stub-kick"

    def run_at(self, t, u=None, pause=None, hid=10_000):
        return no_idle.check(self.q, CAPS, u or util(), pause or {}, now=t, kick=self.kick, hid=hid)

    def state(self, r, lane):
        return next(x for x in r["lanes"] if x["lane"] == lane)

    def test_grace_attempt_then_digest_then_resolve(self):
        t0 = 1_800_000_000.0
        r = self.run_at(t0)
        self.assertEqual(self.state(r, "gemini")["state"], "idle-with-work")
        self.assertEqual(self.kicks, [])                       # inside 10 min grace: no attempt
        self.run_at(t0 + 601)
        self.assertIn("gemini", self.kicks)                     # >10 min: one auto-fill attempt
        n = len(self.kicks); self.run_at(t0 + 700)
        self.assertEqual(len(self.kicks), n)                    # no re-attempt within 10 min
        self.assertEqual(list((self.q / no_idle.INBOX_REL).glob("*.json")) if (self.q / no_idle.INBOX_REL).exists() else [], [])
        self.run_at(t0 + 1202)                                  # second attempt, still idle -> digest item
        items = list((self.q / no_idle.INBOX_REL).glob("no-idle-gemini-*.json"))
        self.assertEqual(len(items), 1)
        obj = json.loads(items[0].read_text())
        sev, _, why = health_sweep.classify("", obj["title"] + " " + obj["detail"], obj.get("category"))
        self.assertEqual(sev, "routine", why)                   # never severe
        g = json.loads((self.q / "dispatch" / "capacity-guardian.state.json").read_text())
        g["lanes"]["gemini"]["last_live"] = 2  # both slots busy
        (self.q / "dispatch" / "capacity-guardian.state.json").write_text(json.dumps(g))
        r = self.run_at(t0 + 1300)
        self.assertTrue(any(e.startswith("gemini: resolved") for e in r["events"]))
        self.assertIn("resolved", (self.q / no_idle.TSV_REL).read_text())

    def test_hid_yield_and_meeting_hold_screen(self):
        t0 = 1_800_000_000.0
        r = self.run_at(t0, hid=30)
        self.assertEqual(self.state(r, "screen")["state"], "held")
        self.run_at(t0 + 1300, hid=30)
        self.assertNotIn("screen", self.kicks)
        r = self.run_at(t0 + 1400, pause={"MEETING_PAUSE": True})
        self.assertEqual(self.state(r, "screen")["hold"], "meeting guard")

    def test_claude_quota_hold_and_full_lane(self):
        t0 = 1_800_000_000.0
        r = self.run_at(t0, u=util(codex_eligible=29))
        self.assertEqual(self.state(r, "codex-local")["state"], "full")   # at load-aware cap: not idle
        self.assertTrue(self.state(r, "claude")["hold"].startswith("Claude quota"))
        self.run_at(t0 + 2000, u=util(codex_eligible=29))
        self.assertNotIn("claude", self.kicks)
        self.assertNotIn("codex-local", self.kicks)

    def test_global_pause_holds_everything(self):
        r = self.run_at(1_800_000_000.0, pause={"PAUSED": True})
        self.assertTrue(all(x["hold"] for x in r["lanes"]))

    def test_unparsed_folder_flagged_after_30_min(self):
        d = self.q / "ready" / "T-CFIX-123-bad-name"; d.mkdir()
        ok = self.q / "ready" / "T-12345-good-name"; ok.mkdir()
        old = time.time() - 3600; os.utime(d, (old, old)); os.utime(ok, (old, old))
        r = no_idle.check(self.q, CAPS, util(), {}, kick=self.kick, hid=10_000)
        self.assertEqual(r["unparsed_flagged"], ["T-CFIX-123-bad-name"])
        r = no_idle.check(self.q, CAPS, util(), {}, kick=self.kick, hid=10_000)
        self.assertEqual(r["unparsed_flagged"], [])                 # deduped for 6 h

    def test_cloud_no_change_allowed(self):
        import cloud_run
        d = self.q / "ready" / "T-55555-deps"; d.mkdir(exist_ok=True)
        (d / "TASK.md").write_text("One PR that bumps patch versions, or RESULT.md showing zero actionable advisories.")
        self.assertTrue(cloud_run.empty_diff_is_ok(d))
        (d / "TASK.md").write_text("Fix the crash in the scanner and add a test.")
        self.assertFalse(cloud_run.empty_diff_is_ok(d))


if __name__ == "__main__":
    unittest.main(verbosity=1)
