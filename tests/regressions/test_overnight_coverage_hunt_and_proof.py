"""Incident: 11:45 PM Nov 20 2026 overnight watch.

Measured ready-pile coverage was 0.41h against the 8h overnight target (later
about 1.10h at 11:56 PM ET) even with a large ready count. pipeline_ahead
hunt_short_streams returned hunt=none because every stream already met its
own depth target, so the guardian staged almost no new work. Held and
RESULT tickets were already excluded. Gemini quota until 01:30 ET made
gemini-lane tickets un-runnable; those minutes must not count as coverage.

Fix: hunt when overnight measured coverage is below the 3h floor or the
hours left until 7 AM, even if per-stream shortfall is 0. Exclude blocked
gemini-lane tickets from staged_minutes. The 5 AM morning proof reads
state/overnight_*.log (the file the watch creates when no night log exists).
"""
import datetime as dt
from pathlib import Path

from _rt import Base, make_task, run
import capacity_guardian as cg
import overnight_topup as ot
import pipeline_ahead as pa


WHEN = dt.datetime(2026, 11, 20, 23, 45)


def _quota_flag(queue: Path, reset="2026-11-21 01:30:54"):
    (queue / "GEMINI_QUOTA.txt").write_text(
        f"RESET_ET={reset}\nSOURCE=regression\n", encoding="utf-8"
    )


def _ready_job(queue: Path, tid: str, slug: str, lane="headless", estimate=30,
               hold=False, result=None):
    folder = make_task(
        queue / "ready", tid, slug=slug, lane=lane, approved=True,
        hold=hold, result=result,
        extra={
            "ESTIMATE_MIN": str(estimate) + "\n",
            "TASK.md": f"# {tid} {slug}\n\nWorkstream: product\nPurpose: regression fixture.\n",
        },
    )
    return folder


class OvernightCoverageHuntAndProof(Base):
    def test_gemini_blocked_tickets_are_not_coverage(self):
        _ready_job(self.queue, "T-1001", "headless-ok", lane="headless", estimate=60)
        _ready_job(self.queue, "T-1002", "gemini-blocked", lane="gemini", estimate=600)
        have_open, n_open = ot.staged_minutes(self.queue, WHEN, home=self.home)
        self.assertEqual(n_open, 2, "both tickets count while quota is clear")
        self.assertGreaterEqual(have_open, 600)
        _quota_flag(self.queue)
        have, n = ot.staged_minutes(self.queue, WHEN, home=self.home)
        self.assertEqual(n, 1, "blocked gemini ticket must drop out of coverage")
        self.assertLess(have, 120)
        # Held and finished tickets stay excluded either way.
        _ready_job(self.queue, "T-1003", "held-out", estimate=400, hold=True)
        _ready_job(self.queue, "T-1004", "done-out", estimate=400, result="STATUS: SUCCESS\n")
        have2, n2 = ot.staged_minutes(self.queue, WHEN, home=self.home)
        self.assertEqual(n2, 1)
        self.assertEqual(have2, have)

    def test_hunt_runs_when_stream_depth_ok_but_coverage_is_low(self):
        # rate=0 and inflight=0 => target_min=0, so shortfall is 0 (depth ok)
        # even with only a little staged work. Coverage at 23:45 is far below 3h.
        _ready_job(self.queue, "T-1100", "tiny-product", estimate=20)
        cover = pa.overnight_cover_gap(self.queue, WHEN, home=self.home)
        self.assertLess(cover["coverage_h"], 3.0, cover)
        self.assertGreater(cover["gap_min"], 0, cover)
        depth = pa.workstream_depth(self.queue, "product", home=self.home)
        self.assertEqual(depth["shortfall_min"], 0, depth)

        hunted = []

        def fake_stage(queue, stream, launched, log, dry_run, when=None, home=None,
                       max_tickets=6):
            hunted.append((stream, list(launched), int(max_tickets)))
            return [{"id": f"T-hunt-{stream}"}]

        saved = pa.stage_discovery
        pa.stage_discovery = fake_stage
        try:
            out = pa.hunt_short_streams(
                self.queue, log=None, dry_run=True, now=WHEN, home=self.home
            )
        finally:
            pa.stage_discovery = saved
        self.assertTrue(out["hunted"], out)
        self.assertTrue(any(t[1] == ["overnight-coverage"] for t in hunted), hunted)
        # Daytime: overnight_cover_gap still applies the 3h floor (t1100u work
        # supply), so a thin depth-ok pile must keep hunting after the
        # overnight window closes.
        hunted.clear()
        pa.stage_discovery = fake_stage
        try:
            day = pa.hunt_short_streams(
                self.queue, log=None, dry_run=True,
                now=dt.datetime(2026, 11, 20, 15, 0), home=self.home,
            )
        finally:
            pa.stage_discovery = saved
        self.assertTrue(day["hunted"], day)
        self.assertTrue(any(t[1] == ["overnight-coverage"] for t in hunted), hunted)

    def test_morning_proof_includes_tonight_watch_log(self):
        state = self.queue / "state"
        state.mkdir(parents=True, exist_ok=True)
        marker = "GEMINI-QUOTA until 01:30 ET, OVERNIGHT coverage 0.41h, STALL SAF-327"
        (state / "overnight_nov20-21.log").write_text(
            "2026-11-20 23:45 ET overnight-autonomy-watch: " + marker + "\n",
            encoding="utf-8",
        )
        # An older night log must not leak into this window.
        (state / "overnight_nov19-20.log").write_text(
            "2026-11-19 23:45 ET leftover from the previous night\n",
            encoding="utf-8",
        )
        (self.queue / "overnight-topup.stdout.log").write_text(
            "this is topup stdout, not a watch log\n",
            encoding="utf-8",
        )
        start = dt.datetime(2026, 11, 20, 22, 0)
        end = dt.datetime(2026, 11, 21, 5, 0)
        report = cg.build_morning_proof(
            self.queue, now=end, window_start=start, window_end=end,
            docs_fn=lambda *a, **k: {},
        )
        names = [row["name"] for row in report.get("overnight_logs") or []]
        self.assertIn("overnight_nov20-21.log", names, names)
        self.assertNotIn("overnight_nov19-20.log", names, names)
        self.assertNotIn("overnight-topup.stdout.log", names, names)
        text = cg.format_morning_proof(report)
        self.assertIn("Overnight watch log", text)
        self.assertIn("overnight_nov20-21.log", text)
        self.assertIn("0.41h", text)
        self.assertIn("SAF-327", text)
        self.assertNotIn("leftover from the previous night", text)
        self.assertNotIn("topup stdout", text)

    def test_pre_7am_marker_uses_previous_evening(self):
        after_midnight = dt.datetime(2026, 11, 21, 0, 3)
        self.assertEqual(ot.topup_day(after_midnight), "2026-11-20")
        self.assertEqual(ot.topup_day(dt.datetime(2026, 11, 20, 23, 45)), "2026-11-20")
        self.assertEqual(ot.topup_day(dt.datetime(2026, 11, 21, 7, 0)), "2026-11-21")
        self.assertEqual(ot.topup_day(dt.datetime(2026, 11, 21, 21, 30)), "2026-11-21")
        # A leftover 11-21 marker written at 12:01 AM must not hide the
        # previous evening's marker, and must not count as already-ran
        # for the 9:30 PM Nov 21 window.
        (self.queue / "dispatch").mkdir(parents=True, exist_ok=True)
        (self.queue / "dispatch" / "overnight-topup-2026-11-20.marker").write_text("{}\n")
        (self.queue / "dispatch" / "overnight-topup-2026-11-21.marker").write_text("{}\n")
        self.assertTrue(ot.already_ran(self.queue, after_midnight))
        self.assertEqual(
            ot.marker_path(self.queue, after_midnight).name,
            "overnight-topup-2026-11-20.marker",
        )
        self.assertTrue(ot.already_ran(self.queue, dt.datetime(2026, 11, 21, 21, 30)))
        self.assertEqual(
            ot.marker_path(self.queue, dt.datetime(2026, 11, 21, 21, 30)).name,
            "overnight-topup-2026-11-21.marker",
        )


if __name__ == "__main__":
    run()
