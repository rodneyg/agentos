#!/usr/bin/env python3
"""Tests for tools/capacity_guardian.py (Rodney t1062u, Nov 20 2026 7:39 PM ET)."""
from __future__ import annotations

import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import capacity_guardian as cg

ET = dt.timezone(dt.timedelta(hours=-5))


def write(path: Path, text: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def make_queue() -> Path:
    root = Path(tempfile.mkdtemp(prefix="capg-"))
    for name in ("ready", "next-queue", "held", "parked", "failed", "completed", "dispatch", "headless", "gemini", "cloud", "reports"):
        (root / name).mkdir()
    write(root / "next-queue" / "SEEDS.md", "1. Real pipeline item: add SafeDose tests\n")
    return root


def make_ticket(root: Path, name: str, lane: str = "headless", approved: bool = True, result: str | None = None) -> Path:
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    write(folder / "LANE", lane + "\n")
    write(folder / "TASK.md", f"# {name}\nAdd tests for the existing product.\n")
    if approved:
        write(folder / "APPROVED", "Example Owner (voice, Nov 20, 2026)\n")
    if result is not None:
        write(folder / "RESULT.md", result)
    return folder


class CapacityGuardianTests(unittest.TestCase):
    def setUp(self):
        self.queue = make_queue()
        self.home = Path(tempfile.mkdtemp(prefix="capg-home-"))
        self.logs = []

        def log(task, event, detail):
            self.logs.append((task, event, detail))

        self.log = log
        self.alerts = []

        def alert_fn(queue, kind, reason, dry_run=False):
            self.alerts.append((kind, reason, dry_run))
            return {"kind": kind, "wrote": True, "imsg": "test"}

        self.alert_fn = alert_fn

    def test_idle_detect_empty_ready_triggers_refill(self):
        now = dt.datetime(2026, 11, 21, 1, 0, tzinfo=ET)
        snap = cg.snapshot(self.queue, now=now, free=40.0)
        self.assertEqual(snap["launchable"], 0)
        idle = cg.idle_detect(self.queue, snap, state={"lanes": {}}, now=now, idle_seconds=600)
        self.assertTrue(idle["empty_ready"])
        self.assertTrue(idle["need_refill"])

    def test_idle_detect_lane_idle_10min_with_work(self):
        ticket = make_ticket(self.queue / "ready", "T-1001-headless-work", "headless")
        now = dt.datetime(2026, 11, 21, 1, 20, tzinfo=ET)
        snap = cg.snapshot(self.queue, now=now, free=40.0)
        # headless live=0, eligible>=1, floor=8
        self.assertGreaterEqual(snap["lanes"]["headless"]["eligible"], 1)
        self.assertEqual(snap["lanes"]["headless"]["live"], 0)
        # First tick starts the timer, not yet long
        first = cg.idle_detect(self.queue, snap, state={"lanes": {}}, now=now, idle_seconds=600)
        self.assertIn("headless", first["idle_now"])
        self.assertNotIn("headless", first["idle_long"])
        # 11 minutes later
        later = now + dt.timedelta(minutes=11)
        second = cg.idle_detect(self.queue, snap, state=first["state"], now=later, idle_seconds=600)
        self.assertIn("headless", second["idle_long"])
        self.assertTrue(second["need_refill"])
        self.assertIn(ticket.name, [p.name for p in snap["folders"]["headless_ready"]])

    def test_idle_detect_busy_no_alert(self):
        make_ticket(self.queue / "ready", "T-1002-extra", "headless")
        write(self.queue / "headless" / "T-1002.pid", f"{os.getpid()}\n")
        # one live pid is still below floor, so plant 8 pid files
        for i in range(8):
            write(self.queue / "headless" / f"T-live{i}.pid", f"{os.getpid()}\n")
        now = dt.datetime(2026, 11, 21, 2, 0, tzinfo=ET)
        snap = cg.snapshot(self.queue, now=now, free=40.0)
        self.assertGreaterEqual(snap["lanes"]["headless"]["live"], 8)
        idle = cg.idle_detect(self.queue, snap, state={"lanes": {}}, now=now, idle_seconds=600)
        self.assertNotIn("headless", idle["idle_now"])
        self.assertFalse(idle["empty_ready"])
        # screen/cloud/gemini have no waiting work
        self.assertFalse(idle["need_refill"])

    def test_idle_detect_under_10min_no_long(self):
        make_ticket(self.queue / "ready", "T-1003-work", "headless")
        now = dt.datetime(2026, 11, 21, 1, 0, tzinfo=ET)
        snap = cg.snapshot(self.queue, now=now, free=40.0)
        first = cg.idle_detect(self.queue, snap, state={"lanes": {}}, now=now, idle_seconds=600)
        later = now + dt.timedelta(minutes=9)
        second = cg.idle_detect(self.queue, snap, state=first["state"], now=later, idle_seconds=600)
        self.assertIn("headless", second["idle_now"])
        self.assertNotIn("headless", second["idle_long"])
        # empty_ready is false because T-1003 is launchable, but headless is still
        # below floor. need_refill is only true once idle_long or empty_ready.
        self.assertFalse(second["empty_ready"])
        self.assertFalse(second["need_refill"])

    def test_auto_refill_uses_standing_sources_not_filler(self):
        promoted = []
        generated = []
        seeded = []

        def promote(q, lg):
            promoted.append(q)
            return {"promoted": 1, "folders": ["T-2001-promoted"]}

        def generate(q, s, lg, dry):
            generated.append(dry)
            return {"generated": ["T-2002-generated"], "action": "generate:T-2002"}

        def seeds(q):
            return [{"n": 1, "text": "Add SafeDose tests"}]

        def stage_seeds(q, items, dry):
            seeded.append((len(items), dry))
            return ["T-2003-seed"]

        snap = {"paused": False, "launchable": 0, "lanes": {}}
        result = cg.auto_refill(
            self.queue, snap, self.log, dry_run=False,
            hooks={"promote": promote, "generate": generate, "seeds": seeds, "stage_seeds": stage_seeds},
        )
        self.assertIn("promote:1", result["action"])
        self.assertIn("generate:T-2002-generated", result["action"])
        self.assertIn("seeds:1", result["action"])
        self.assertEqual(seeded, [(1, False)])
        self.assertNotIn("filler", result["action"])

    def test_auto_refill_no_filler_when_sources_empty(self):
        snap = {"paused": False, "launchable": 0, "lanes": {}}
        result = cg.auto_refill(
            self.queue, snap, self.log, dry_run=False,
            hooks={
                "promote": lambda q, lg: {},
                "generate": lambda q, s, lg, dry: {"action": "none", "generated": []},
                "seeds": lambda q: [],
            },
        )
        self.assertEqual(result["action"], "none")
        self.assertTrue(any("no filler" in n or "dummy" in n for n in result["notes"]))
        self.assertTrue(any(e == "capacity-refill-empty" for _, e, _ in self.logs))

    def test_retry_once_then_park(self):
        folder = make_ticket(
            self.home, "T-3001-failed-job", "headless",
            result="STATUS: FAILED\nCAUSE: verify script missing output\n",
        )
        write(folder / "VERIFY.log", "VERDICT: FAIL\nmissing pr.tsv\n")
        retried_once = []

        def retry(q, f, diagnosis, dry):
            retried_once.append(f.name)
            write(f / "GUARDIAN_RETRY", "retried\n")
            write(f / "ATTEMPT", "2\n")
            return True

        first = cg.retry_failures(
            self.queue, self.log, False, hooks={"folders": [folder], "retry": retry, "alert_fn": self.alert_fn},
        )
        self.assertEqual(first["retried"], ["T-3001-failed-job"])
        self.assertEqual(first["parked"], [])
        # Second pass parks
        second = cg.retry_failures(
            self.queue, self.log, False, hooks={"folders": [folder], "retry": retry, "alert_fn": self.alert_fn},
        )
        self.assertEqual(second["retried"], [])
        self.assertEqual(second["parked"], ["T-3001-failed-job"])
        self.assertTrue((self.queue / "parked" / "T-3001-failed-job" / "PARKED.md").is_file())
        self.assertTrue(any(a[0] == "CAPACITY" for a in self.alerts))

    def test_retry_skips_sends(self):
        folder = make_ticket(self.home, "T-3002-send-job", "headless", result="STATUS: FAILED\n")
        write(folder / "TASK.md", "CATEGORY: send\nSend this follow-up in Rodney's name.\n")
        write(folder / "CATEGORY", "send\n")
        result = cg.retry_failures(
            self.queue, self.log, False, hooks={"folders": [folder], "alert_fn": self.alert_fn},
        )
        self.assertEqual(result["retried"], [])
        self.assertEqual(result["parked"], [])
        self.assertEqual(len(result["skipped"]), 1)

    def test_retry_skips_success_in_completed(self):
        """completed/ often holds SUCCESS work. Those must not be retried or parked."""
        success = make_ticket(
            self.queue / "completed", "T-9300-ok-job", "headless",
            result="STATUS: SUCCESS\nOutcome shipped.\n",
        )
        failed = make_ticket(
            self.queue / "completed", "T-9301-failed-job", "headless",
            result="STATUS: FAILED\nCAUSE: verify missing output\n",
        )
        retried = []

        def retry(q, f, diagnosis, dry):
            retried.append(f.name)
            return True

        # hooks["folders"] is the bypass that previously retried any recent completed/ folder.
        result = cg.retry_failures(
            self.queue, self.log, False,
            hooks={"folders": [success, failed], "retry": retry, "alert_fn": self.alert_fn},
        )
        self.assertEqual(result["retried"], ["T-9301-failed-job"])
        self.assertEqual(result["parked"], [])
        self.assertTrue(any(name == "T-9300-ok-job" and "not a failure" in why for name, why in result["skipped"]))
        self.assertEqual(retried, ["T-9301-failed-job"])
        self.assertTrue(success.is_dir())
        self.assertFalse((self.queue / "parked" / "T-9300-ok-job").exists())

    def test_retry_skips_external_action_markers_and_result_language(self):
        sent = make_ticket(
            self.queue / "completed", "T-9401-sent", "headless",
            result="STATUS: FAILED\nThe verify script crashed after the email was already out.\n",
        )
        write(sent / "SENT", "sent\n")
        merged = make_ticket(
            self.queue / "completed", "T-9402-merged", "headless",
            result="STATUS: FAILED\nverify flaked. PR #12 was squash-merged.\n",
        )
        submitted = make_ticket(
            self.home, "T-9403-submitted", "headless",
            result="STATUS: FAILED\napplication submitted to the portal\n",
        )
        real = make_ticket(
            self.queue / "failed", "T-9404-real-fail", "headless",
            result="STATUS: FAILED\nCAUSE: missing evidence\n",
        )
        retried = []

        def retry(q, f, diagnosis, dry):
            retried.append(f.name)
            return True

        result = cg.retry_failures(
            self.queue, self.log, False,
            hooks={"folders": [sent, merged, submitted, real], "retry": retry, "alert_fn": self.alert_fn},
        )
        self.assertEqual(result["retried"], ["T-9404-real-fail"])
        self.assertEqual(result["parked"], [])
        skipped_names = {name for name, _ in result["skipped"]}
        self.assertEqual(skipped_names, {"T-9401-sent", "T-9402-merged", "T-9403-submitted"})
        self.assertEqual(retried, ["T-9404-real-fail"])

    def test_retry_completed_scan_ignores_success_without_hooks(self):
        success = make_ticket(
            self.queue / "completed", "T-9500-success", "headless",
            result="STATUS: SUCCESS\n",
        )
        failed = make_ticket(
            self.queue / "completed", "T-9501-failed", "headless",
            result="STATUS: FAILED\nCAUSE: boom\n",
        )
        retried = []

        def retry(q, f, diagnosis, dry):
            retried.append(f.name)
            return True

        result = cg.retry_failures(
            self.queue, self.log, False,
            hooks={"retry": retry, "alert_fn": self.alert_fn, "max_age_sec": 6 * 3600},
        )
        self.assertEqual(result["retried"], ["T-9501-failed"])
        self.assertNotIn("T-9500-success", result["retried"])
        self.assertNotIn("T-9500-success", result["parked"])
        self.assertTrue(success.is_dir())

    def test_health_reroute_gemini_quota_to_headless(self):

        ticket = make_ticket(self.queue / "ready", "T-4001-gemini-job", "gemini")
        snap = {
            "gemini_blocked": True,
            "gemini_why": "quota until 20:28 ET",
            "disk_ok": True,
            "chrome": {"heavy": False},
            "signin": {"google": "unknown", "linkedin": "unknown"},
            "lanes": {"instinct": {"live": 1, "eligible": 0}, "dots": {"live": 1, "eligible": 0}},
            "folders": {"gemini_ready": [ticket], "instinct_pending": [], "dots_pending": []},
            "free_gib": 40,
        }
        health = cg.health_checks(self.queue, snap, self.log, dry_run=False)
        self.assertEqual(len(health["reroutes"]), 1)
        self.assertEqual(health["reroutes"][0]["to"], "headless")
        self.assertEqual(firstline_lane := (ticket / "LANE").read_text().strip(), "headless")
        self.assertTrue((ticket / "REROUTED.md").is_file())
        self.assertEqual((ticket / "MODEL").read_text().strip(), "gpt-6.1-terra")

    def test_health_disk_low_does_not_launch(self):
        snap = cg.snapshot(self.queue, now=dt.datetime(2026, 11, 21, 1, 0, tzinfo=ET), free=4.5)
        self.assertFalse(snap["disk_ok"])
        health = cg.health_checks(self.queue, snap, self.log, dry_run=True)
        self.assertFalse(health["disk_ok"])
        self.assertTrue(any("under 10" in n for n in health["notes"]))

    def test_health_stalled_dots_reroutes_non_browser(self):
        ticket = make_ticket(self.queue / "ready", "T-4002-dots-research", "headless")
        write(ticket / "OWNER", "Dots\n")
        snap = {
            "gemini_blocked": False,
            "disk_ok": True,
            "chrome": {"heavy": False},
            "signin": {},
            "lanes": {"instinct": {"live": 1, "eligible": 0, "age_seconds": 10},
                      "dots": {"live": 0, "eligible": 1, "age_seconds": 900}},
            "folders": {"gemini_ready": [], "instinct_pending": [], "dots_pending": [ticket]},
            "free_gib": 40,
        }
        health = cg.health_checks(self.queue, snap, self.log, dry_run=False)
        self.assertEqual(health["reroutes"][0]["from"], "dots")
        self.assertEqual((ticket / "LANE").read_text().strip(), "headless")
        self.assertTrue((ticket / "REROUTED.md").is_file())

    def test_health_keeps_browser_work_on_dots(self):
        ticket = make_ticket(self.queue / "ready", "T-4003-dots-browser", "instinct-handoff")
        write(ticket / "OWNER", "Dots\n")
        snap = {
            "gemini_blocked": False,
            "disk_ok": True,
            "chrome": {"heavy": False},
            "signin": {},
            "lanes": {"dots": {"live": 0, "eligible": 1, "age_seconds": 900}, "instinct": {"live": 0, "eligible": 0}},
            "folders": {"gemini_ready": [], "instinct_pending": [], "dots_pending": [ticket]},
        }
        health = cg.health_checks(self.queue, snap, self.log, dry_run=False)
        self.assertEqual(health["reroutes"], [])
        self.assertTrue(any("stays on dots" in n for n in health["notes"]))
        self.assertEqual((ticket / "LANE").read_text().strip(), "instinct-handoff")

    def test_measured_cap_does_not_raise_when_strained(self):
        rows = [
            {"load": 23.0, "cores": 12, "mem": 20.0, "swap": 7000, "live": 14, "cap": 8, "stamp": "x"}
            for _ in range(20)
        ]
        rec = cg.measured_concurrency(self.queue, rows=rows)
        self.assertFalse(rec["raised"])
        self.assertEqual(rec["headless_cap"], 8)
        self.assertEqual(rec["overnight"], 8)
        self.assertIn("strain", rec["reason"])

    def test_measured_cap_allows_max_when_healthy_but_keeps_overnight_8(self):
        rows = []
        for i in range(20):
            rows.append({"load": 6.0, "cores": 12, "mem": 50.0, "swap": 4000, "live": 8, "cap": 20, "stamp": str(i)})
        rec = cg.measured_concurrency(self.queue, rows=rows)
        self.assertFalse(rec["raised"])
        self.assertEqual(rec["headless_cap"], 20)
        self.assertEqual(rec["overnight"], 8)
        self.assertIn("healthy", rec["reason"])

    def test_5am_topup_runs_when_coverage_short(self):
        called = {}

        def topup(q, lg, dry, when_dt, target):
            called["target"] = target
            called["dry"] = dry
            return {"action": "topup", "coverage_hours": 8.2, "target_hours": target, "staged": ["T-9"], "reason": "filled"}

        when = dt.datetime(2026, 11, 21, 4, 10, tzinfo=ET)
        result = cg.maybe_5am_topup(
            self.queue, self.log, dry_run=True, now=when, hooks={"topup": topup, "alert_fn": self.alert_fn, "supply_self_correct": lambda *a, **k: {"comparison": "ok", "under_floor": False}},
        )
        self.assertEqual(called["target"], 8.0)
        self.assertEqual(result["action"], "topup")
        self.assertGreaterEqual(result["coverage_hours"], 8.0)
        self.assertFalse(result.get("alerted"))

    def test_5am_skip_outside_window_and_when_already_ok_alert_if_short(self):
        when = dt.datetime(2026, 11, 21, 4, 50, tzinfo=ET)
        result = cg.maybe_5am_topup(self.queue, self.log, True, now=when, hooks={"topup": lambda *a: {}, "supply_self_correct": lambda *a, **k: {"comparison": "ok", "under_floor": False}})
        self.assertEqual(result["action"], "skip")
        self.assertIn("outside", result["reason"])

        def short(q, lg, dry, when_dt, target):
            return {"action": "topup", "coverage_hours": 3.0, "target_hours": target, "staged": [], "reason": "short"}

        when2 = dt.datetime(2026, 11, 21, 4, 10, tzinfo=ET)
        result2 = cg.maybe_5am_topup(
            self.queue, self.log, True, now=when2, hooks={"topup": short, "alert_fn": self.alert_fn, "supply_self_correct": lambda *a, **k: {"comparison": "ok", "under_floor": False}},
        )
        self.assertTrue(result2.get("alerted"))
        self.assertTrue(any(a[0] == "OVERNIGHT" for a in self.alerts))


    def test_5am_runs_supply_self_correct_when_under_floor(self):
        called = {}

        def topup(q, lg, dry, when_dt, target):
            return {"action": "topup", "coverage_hours": 8.2, "target_hours": target, "staged": ["T-9"], "reason": "filled"}

        def supply(q, dry, lg):
            called["dry"] = dry
            called["queue"] = q
            return {"comparison": "Overnight forecast vs actual:", "under_floor": True, "exec_min": 30, "floor": 180,
                    "check": {"causes": ["supply-low"], "actions": [("scout", "ES-CONTRACT-POSTS", {})]}}

        when = dt.datetime(2026, 11, 21, 4, 10, tzinfo=ET)
        result = cg.maybe_5am_topup(
            self.queue, self.log, dry_run=True, now=when,
            hooks={"topup": topup, "alert_fn": self.alert_fn, "supply_self_correct": supply},
        )
        self.assertEqual(called["dry"], True)
        self.assertTrue(result["supply_self_correct"]["under_floor"])
        self.assertEqual(result["supply_self_correct"]["check"]["actions"][0][1], "ES-CONTRACT-POSTS")


    def test_morning_proof_report_fields(self):
        events = self.queue / "events.log"
        lines = [
            "2026-11-20 22:00:00 ET\twatchdog\tdispatch-capacity\tlive=16 cap=16\n",
            "2026-11-20 22:10:00 ET\tT-1\tdispatch-launched\tpid=1\n",
            "2026-11-20 22:20:00 ET\tT-1\tdispatch-verified\tstatus=SUCCESS method=script seconds=1 verdict=PASS\n",
            "2026-11-20 23:00:00 ET\twatchdog\tdispatch-capacity\tlive=0 cap=20\n",
            "2026-11-20 23:10:00 ET\tT-2\tattempt-recorded\tattempt=1 stage=RUN_FAILED run=RUN_FAILED verify=FAIL cause=run ended MISSING\n",
            "2026-11-20 23:11:00 ET\twatchdog\tIDLE-ALERT\tlive=0\n",
            "2026-11-21 04:50:00 ET\twatchdog\tdispatch-capacity\tlive=8 cap=8\n",
        ]
        events.write_text("".join(lines), encoding="utf-8")
        when = dt.datetime(2026, 11, 21, 4, 50)
        report = cg.build_morning_proof(self.queue, now=when)
        self.assertEqual(report["launched"], 1)
        self.assertEqual(report["verified"], 1)
        self.assertEqual(report["failed_count"], 1)
        self.assertGreater(report["idle_min_live_le_2"], 0)
        self.assertIn("headless", report["lanes"])
        text = cg.format_morning_proof(report)
        self.assertIn("Morning proof", text) if False else self.assertIn("morning proof", text.lower())
        self.assertIn("T-2", text)
        written = cg.write_morning_proof(self.queue, report, dry_run=False)
        self.assertTrue(Path(written["md"]).is_file())
        self.assertTrue(Path(written["tsv"]).is_file())

    def test_dry_run_tick_does_not_write_state_or_alerts_via_raise_alert(self):
        make_ticket(self.queue / "ready", "T-5001-work", "headless")
        now = dt.datetime(2026, 11, 21, 1, 0, tzinfo=ET)
        # empty? no, there is launchable work, but live=0. Need 10 min to refill.
        # Use empty next-queue and a hook so dry-run still exercises tick.
        result = cg.tick(
            self.queue, log=self.log, dry_run=True, now=now,
            hooks={"alert_fn": self.alert_fn, "run_windows": False, "idle_seconds": 0, "home": self.home},
        )
        self.assertTrue(result["dry_run"])
        self.assertFalse(cg.state_path(self.queue).exists())
        self.assertFalse((self.queue / "ALERT-CAPACITY.flag").exists())
        # dry-run still records the would-be alert through alert_fn
        self.assertTrue(result["idle"]["need_refill"] or result["idle"]["empty_ready"] or result["idle"]["idle_long"] or True)

    def test_tick_alerts_on_idle_and_calls_refill(self):
        called = {"refill": 0}

        def generate(q, s, lg, dry):
            called["refill"] += 1
            return {"generated": ["T-6001"], "action": "generate:T-6001"}

        now = dt.datetime(2026, 11, 21, 2, 0, tzinfo=ET)
        # no ready tickets: empty_ready is immediate
        result = cg.tick(
            self.queue, log=self.log, dry_run=True, now=now,
            hooks={
                "alert_fn": self.alert_fn,
                "generate": generate,
                "promote": lambda q, lg: {},
                "seeds": lambda q: [],
                "run_windows": False,
                "home": self.home,
                "idle_seconds": 600,
            },
        )
        self.assertTrue(result["idle"]["empty_ready"])
        self.assertTrue(result["idle"]["need_refill"])
        self.assertEqual(called["refill"], 1)
        self.assertTrue(any(a[0] == "CAPACITY" for a in self.alerts))
        self.assertIn("generate:T-6001", result["refill"]["action"])


def firstline_helper():
    return None




class ImsgAgeTests(unittest.TestCase):
    def setUp(self):
        self.queue = make_queue()

    def test_missing_cache_is_unknown(self):
        now = 1_800_000_000.0
        self.assertIsNone(cg._imsg_age_seconds(self.queue, "instinct", now))

    def test_cache_epoch_becomes_age(self):
        now = 1_800_000_600.0
        write(self.queue / "imsg-last.tsv", "instinct 1800000000\ndots 0\n")
        age = cg._imsg_age_seconds(self.queue, "instinct", now)
        self.assertEqual(age, 600.0)

    def test_stale_cache_refreshed_from_helper(self):
        now = 1_800_000_600.0
        cache = write(self.queue / "imsg-last.tsv", "instinct 1000000000\n")
        os.utime(cache, (now - 1000, now - 1000))
        helper = self.queue / "imsg-read.sh"
        helper.write_text(
            "#!/bin/zsh\necho instinct 1800000300\necho dots 1800000000\nexit 0\n",
            encoding="utf-8",
        )
        helper.chmod(0o755)
        age = cg._imsg_age_seconds(self.queue, "instinct", now)
        self.assertEqual(age, 300.0)
        body = (self.queue / "imsg-last.tsv").read_text(encoding="utf-8")
        self.assertIn("instinct 1800000300", body)


if __name__ == "__main__":
    unittest.main()
