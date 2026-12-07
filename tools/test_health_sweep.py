#!/usr/bin/env python3
"""Tests for tools/health_sweep.py. Everything runs in throwaway queues with mock posters.
No real Slack post, no iMessage, no launchctl. Run: python3 tools/test_health_sweep.py"""
from __future__ import annotations

import datetime as dt
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import health_sweep as hs  # noqa: E402

ET = hs.ET
T0 = dt.datetime(2026, 12, 4, 20, 0, tzinfo=ET)


def mkq(td):
    q = Path(td)
    (q / "state" / "health-sweep" / "inbox").mkdir(parents=True)
    return q


def drop(q, name, obj):
    (q / "state" / "health-sweep" / "inbox" / name).write_text(json.dumps(obj))


FAKE_SEVERE = {"id": "TEST-SEVERE", "title": "FAKE: unapproved $199 charge waiting on Rodney for a new tool", "category": "money"}
FAKE_ROUTINE = {"id": "TEST-ROUTINE", "title": "FAKE: scratch folder is 41 percent full, cleanup job owns it"}


class Poster:
    def __init__(self):
        self.calls = []

    def __call__(self, channel, text, **kw):
        self.calls.append((channel, text))
        return 200


class ClassifyTests(unittest.TestCase):
    def test_five_severe_categories_and_routine(self):
        c = hs.classify
        self.assertEqual(c("", "x", category="security")[:2], ("severe", "security"))
        self.assertEqual(c("", "Slack webhook token was committed to a public repo")[:2], ("severe", "security"))
        self.assertEqual(c("", "unapproved $225 charge, pay now with card")[:2], ("severe", "money"))
        self.assertEqual(c("", "pay $12 for a domain")[0], "routine")  # under $25
        self.assertEqual(c("", "charge of $90 already approved by rodney")[0], "routine")
        self.assertEqual(c("", "about to force-push main and permanently delete the branch")[:2], ("severe", "destructive"))
        self.assertEqual(c("", "reply to a real person under his name needs the send card")[:2], ("severe", "outward"))
        self.assertEqual(c("SCHEDULING", "offered 2pm")[:2], ("severe", "calendar"))
        self.assertEqual(c("", "double-booked Tuesday 2pm")[:2], ("severe", "calendar"))
        for routine in ("iMessage or local jobs stalled: T-1", "Docs freshness STALE", "merge conflict in PR 12", "Deadlines passed: T-2",
                        "Vercel deploy ERROR on vouch", "Swap heavy: 8 GB", "Parked 1 failed jobs after retry"):
            self.assertEqual(c("STALL", routine)[0], "routine", routine)
        self.assertEqual(c("", "x", category="nonsense")[0], "routine")

    def test_every_old_alert_kind_is_mapped_routine_or_severe(self):
        for kind in hs.ROUTINE_KINDS:
            self.assertEqual(hs.classify(kind, "generic text")[0], "routine", kind)

    def test_calendar_conflicts_ignore_optional_and_duplicates(self):
        now = T0.timestamp()
        ev = lambda s, e, n: {"start": s, "end": e, "summary": n}  # noqa: E731
        evs = [ev("2026-12-05T10:00:00-05:00", "2026-12-05T11:00:00-05:00", "Interview with Acme"),
               ev("2026-12-05T10:30:00-05:00", "2026-12-05T11:30:00-05:00", "Dentist"),
               ev("2026-12-05T10:15:00-05:00", "2026-12-05T10:55:00-05:00", "Gym (optional)"),
               ev("2026-12-05T19:30:00-05:00", "2026-12-05T21:30:00-05:00", "Dinner reservation (with Rodney, Guest)"),
               ev("2026-12-05T19:30:00-05:00", "2026-12-05T21:30:00-05:00", "Rodney, Guest"),
               ev("2026-12-05T19:30:00-05:00", "2026-12-05T20:30:00-05:00", "Reservation at Example Restaurant")]
        got = hs.calendar_conflicts(evs, now)
        self.assertEqual(len(got), 1)
        self.assertEqual({got[0][0][2], got[0][1][2]}, {"Interview with Acme", "Dentist"})

    def test_calendar_same_start_haircut_listed_twice_is_one_event(self):
        now = T0.timestamp()
        ev = lambda s, e, n: {"start": s, "end": e, "summary": n}  # noqa: E731
        evs = [ev("2026-12-05T11:00:00-05:00", "2026-12-05T12:00:00-05:00", "The Hair Cut"),
               ev("2026-12-05T11:00:00-05:00", "2026-12-05T11:45:00-05:00", "[In person] Haircut with Person-12")]
        self.assertEqual(hs.calendar_conflicts(evs, now), [])


class SweepTests(unittest.TestCase):
    def test_fake_severe_alerts_and_fake_routine_does_not_dry_run(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            drop(q, "a.json", FAKE_SEVERE)
            drop(q, "b.json", FAKE_ROUTINE)
            poster = Poster()
            r = hs.sweep(q, dry_run=True, checks=["inbox"], now=T0, poster=poster)
            self.assertEqual(poster.calls, [], "dry-run must never post")
            self.assertEqual([a[0] for a in r["alerted"]], ["inbox:TEST-SEVERE"])
            self.assertIn("FAKE: unapproved $199", r["would_post"])
            self.assertNotIn("scratch folder", r["would_post"])
            self.assertEqual(r["routine"], 1)
            self.assertTrue(r["alert_status"].startswith("dry-run"))
            # dry-run leaves everything in place: inbox untouched, no state saved
            self.assertEqual(len(list((q / "state" / "health-sweep" / "inbox").glob("*.json"))), 2)
            self.assertFalse((q / "state" / "health-sweep" / "state.json").exists())

    def test_cli_dry_run_end_to_end(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            drop(q, "a.json", FAKE_SEVERE)
            drop(q, "b.json", FAKE_ROUTINE)
            p = subprocess.run([sys.executable, str(TOOLS / "health_sweep.py"), "--queue", str(q), "--dry-run", "--checks", "inbox"],
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            out = json.loads(p.stdout)
            self.assertEqual(len(out["alerted"]), 1)
            self.assertEqual(out["severe"], 1)
            self.assertEqual(out["routine"], 1)
            self.assertNotIn("scratch folder", out["would_post"])

    def test_live_path_with_mock_poster_posts_only_severe_once_per_24h(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            poster = Poster()
            hs.sweep(q, checks=["inbox", "flags"], now=T0, poster=poster)  # first run seeds silently
            self.assertEqual(poster.calls, [])
            drop(q, "a.json", FAKE_SEVERE)
            drop(q, "b.json", FAKE_ROUTINE)
            r1 = hs.sweep(q, checks=["inbox"], now=T0 + dt.timedelta(minutes=15), poster=poster)
            self.assertEqual(len(poster.calls), 1)
            self.assertEqual(poster.calls[0][0], "needs-rodney")
            self.assertIn("199", poster.calls[0][1])
            self.assertNotIn("scratch", poster.calls[0][1])
            self.assertTrue(r1["alert_status"].startswith("posted"))
            # same severe item again 15 min later, same content: deduped
            drop(q, "a2.json", FAKE_SEVERE)
            r2 = hs.sweep(q, checks=["inbox"], now=T0 + dt.timedelta(minutes=30), poster=poster)
            self.assertEqual(len(poster.calls), 1)
            self.assertEqual(r2["alerted"], [])
            self.assertIn("deduped", r2["suppressed"][0][1])
            # changed content: alerts again
            changed = dict(FAKE_SEVERE, title="FAKE: unapproved $450 charge waiting on Rodney for a new tool")
            drop(q, "a3.json", changed)
            hs.sweep(q, checks=["inbox"], now=T0 + dt.timedelta(minutes=45), poster=poster)
            self.assertEqual(len(poster.calls), 2)
            # routine item never reaches Slack and lands in the digest file
            digest = next((q / "state" / "health-sweep" / "digests").glob("*.md")).read_text()
            self.assertIn("scratch folder", digest)
            self.assertTrue(all("scratch" not in c[1] for c in poster.calls))

    def test_reminder_after_24h_then_silent(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            poster = Poster()
            hs.sweep(q, checks=["inbox"], now=T0, poster=poster)
            flag = q / "ALERT-SCHEDULING.flag"
            flag.write_text("1796430000\t2026-12-04 19:00:00 ET\tCONFLICT: X offered 2026-12-10 14:00 clashes with Y\n")
            hs.sweep(q, checks=["flags"], now=T0 + dt.timedelta(minutes=5), poster=poster)
            self.assertEqual(len(poster.calls), 1)
            hs.sweep(q, checks=["flags"], now=T0 + dt.timedelta(hours=12), poster=poster)
            self.assertEqual(len(poster.calls), 1)
            hs.sweep(q, checks=["flags"], now=T0 + dt.timedelta(hours=25), poster=poster)
            self.assertEqual(len(poster.calls), 2)
            hs.sweep(q, checks=["flags"], now=T0 + dt.timedelta(hours=50), poster=poster)
            self.assertEqual(len(poster.calls), 2, "only one reminder, then silent")

    def test_flags_fold_in_routine_stall_does_not_alert(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            poster = Poster()
            hs.sweep(q, checks=["flags"], now=T0, poster=poster)
            (q / "ALERT-STALL.flag").write_text("1796430000\t2026-12-04 19:00:00 ET\tiMessage or local jobs stalled: T-1:Instinct\n")
            (q / "ALERT-GSYNC.flag").write_text("1796430000\t2026-12-04 19:00:00 ET\tGoogle writes are not landing: 155 pending\n")
            r = hs.sweep(q, checks=["flags"], now=T0 + dt.timedelta(minutes=15), poster=poster)
            self.assertEqual(poster.calls, [])
            self.assertEqual(r["severe"], 0)
            self.assertEqual(r["routine"], 2)

    def test_core_down_over_an_hour_is_severe_but_flag_is_routine_before(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            young = int(T0.timestamp()) - 20 * 60
            old = int(T0.timestamp()) - 90 * 60
            (q / "ALERT-GUARDIAN-DOWN.flag").write_text("%d\tx\tguardian not completing passes\n" % young)
            (q / "ALERT-DISPATCHER-DOWN.flag").write_text("%d\tx\tdispatcher not completing passes\n" % old)
            items = hs.finalize_items(hs.check_flags({"queue": q, "now_ts": T0.timestamp()}))
            sev = {i["id"]: i["severity"] for i in items}
            self.assertEqual(sev["flag:GUARDIAN-DOWN"], "routine")
            self.assertEqual(sev["flag:DISPATCHER-DOWN"], "severe")

    def test_seed_does_not_post_existing_severe(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            (q / "ALERT-SCHEDULING.flag").write_text("1796430000\tx\tCONFLICT: offered slot clashes with an existing event\n")
            poster = Poster()
            r = hs.sweep(q, checks=["flags"], now=T0, poster=poster)
            self.assertEqual(poster.calls, [])
            self.assertTrue(r["seeded"])
            self.assertIn("baseline", r["suppressed"][0][1])


class DispositionTests(unittest.TestCase):
    """Every severe finding gets an eligible flag and a disposition; the Poster is the local recording sink."""

    def test_qualifying_once_repeat_dedup_routine_zero(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            sink = Poster()
            hs.sweep(q, checks=["inbox"], now=T0, poster=sink)  # seed
            drop(q, "a.json", FAKE_SEVERE)
            r1 = hs.sweep(q, checks=["inbox"], now=T0 + dt.timedelta(minutes=15), poster=sink)
            self.assertEqual(len(sink.calls), 1)
            d1 = r1["dispositions"]
            self.assertEqual(len(d1), r1["severe"])
            self.assertEqual((d1[0]["disposition"], d1[0]["eligible"]), ("alerted", True))
            drop(q, "a2.json", FAKE_SEVERE)
            r2 = hs.sweep(q, checks=["inbox"], now=T0 + dt.timedelta(minutes=30), poster=sink)
            self.assertEqual(len(sink.calls), 1, "repeat must not send a second alert")
            self.assertEqual(r2["dispositions"][0]["disposition"], "deduplicated")
            self.assertIn("deduped", r2["dispositions"][0]["reason"])
            rows = (q / "state" / "health-sweep" / "dispositions.tsv").read_text().splitlines()
            self.assertEqual(rows[0].split("\t"), hs.DISP_COLS)
            self.assertEqual(len(rows) - 1, r1["severe"] + r2["severe"], "one row per severe finding per sweep")

    def test_routine_fixture_zero_alerts_zero_dispositions(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            sink = Poster()
            hs.sweep(q, checks=["inbox"], now=T0, poster=sink)
            drop(q, "b.json", FAKE_ROUTINE)
            r = hs.sweep(q, checks=["inbox"], now=T0 + dt.timedelta(minutes=15), poster=sink)
            self.assertEqual(sink.calls, [])
            self.assertEqual(r["dispositions"], [])

    def test_baseline_seed_is_recorded_not_eligible(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            drop(q, "a.json", FAKE_SEVERE)
            sink = Poster()
            r = hs.sweep(q, checks=["inbox"], now=T0, poster=sink)
            self.assertEqual(sink.calls, [])
            d = r["dispositions"][0]
            self.assertEqual((d["disposition"], d["eligible"]), ("suppressed", False))
            self.assertIn("baseline", d["reason"])

    def test_failed_delivery_is_suppressed_with_reason(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            hs.sweep(q, checks=["inbox"], now=T0, poster=Poster())
            drop(q, "a.json", FAKE_SEVERE)

            def boom(channel, text, **kw):
                raise RuntimeError("sink down")
            r = hs.sweep(q, checks=["inbox"], now=T0 + dt.timedelta(minutes=15), poster=boom)
            self.assertEqual(r["dispositions"][0]["disposition"], "suppressed")
            self.assertIn("delivery failed", r["dispositions"][0]["reason"])

    def test_drift_trigger_type(self):
        import taskboard_drift as td
        self.assertEqual(td.trigger_type("event:delegation_log"), "event")
        self.assertEqual(td.trigger_type(""), "scheduled")
        with tempfile.TemporaryDirectory() as d:
            q = mkq(d)
            (q / "state" / "taskboard_drift.tsv").write_text("date_et\tstatus\tnote\tstreak\n2026-12-04 19:46\tdrift\tevent:delegation_log\t0\n")
            ctx = hs.drift_trigger_context(q)
            self.assertEqual((ctx["status"], ctx["trigger"], ctx["streak"]), ("drift", "event", "0"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
