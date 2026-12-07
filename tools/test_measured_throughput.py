#!/usr/bin/env python3
"""Tests: replenishment sizes from MEASURED minutes, not ESTIMATE_MIN counts."""
from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
import measured_throughput as mt  # noqa: E402
import overnight_topup as ot  # noqa: E402
import pipeline_ahead as pa  # noqa: E402
import capacity_guardian as cg  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))
NOW = dt.datetime(2026, 11, 20, 22, 0, tzinfo=ET)


def _task(root: Path, name: str, est: int, title: str = "safedose bugfix verify.sh") -> Path:
    f = root / name
    f.mkdir(parents=True)
    (f / "TITLE").write_text(title + "\n")
    (f / "TASK.md").write_text("# t\n")
    (f / "ESTIMATE_MIN").write_text(f"{est}\n")
    (f / "LANE").write_text("headless\n")
    return f


def _history(queue: Path, home: Path, n: int, est: int, actual_min: float) -> None:
    """n finished product tasks that took actual_min against est."""
    (queue / "dispatch").mkdir(parents=True, exist_ok=True)
    rows = []
    for i in range(n):
        tid = f"T-{5000 + i}"
        _task(home, f"{tid}-safedose-bugfix", est)
        start = NOW - dt.timedelta(hours=2, minutes=i)
        end = start + dt.timedelta(minutes=actual_min)
        rows.append(f"{tid}\t{start.isoformat()}\t{end.isoformat()}\tSUCCESS\tscript\t0.1\tPASS")
    (queue / "dispatch" / "outcomes.tsv").write_text("\n".join(rows) + "\n")


class MeasuredRatioTests(unittest.TestCase):
    def test_ratio_from_outcomes(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            q.mkdir(); h.mkdir()
            _history(q, h, 12, est=30, actual_min=6)
            data = mt.compute(q, home=h, now=NOW)
            self.assertAlmostEqual(data["ratio_by_stream"]["product"], 0.2, places=2)
            self.assertEqual(data["samples"], 12)

    def test_no_history_falls_back_to_estimate(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            q.mkdir(); h.mkdir()
            self.assertEqual(mt.ratio_for(q, "jobs", home=h), 1.0)

    def test_staged_minutes_scaled_by_measured_ratio(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); h.mkdir()
            _history(q, h, 12, est=30, actual_min=6)
            for i in range(10):
                _task(q / "ready", f"T-70{i:02d}-safedose-bugfix", 30)
            est_total, _ = ot.staged_minutes(q, NOW, home=h, measured=False)
            meas_total, n = ot.staged_minutes(q, NOW, home=h, measured=True)
            self.assertEqual(est_total, 300)
            self.assertEqual(n, 10)
            self.assertLess(meas_total, est_total * 0.3)
            self.assertGreater(meas_total, est_total * 0.15)

    def test_pipeline_depth_uses_measured_minutes(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); h.mkdir()
            _history(q, h, 12, est=30, actual_min=6)
            _task(q / "ready", "T-7100-safedose-bugfix", 30)
            depth = pa.workstream_depth(q, "product", home=h)
            self.assertEqual(depth["ratio"], 0.2)
            self.assertEqual(depth["staged_min"], 6)

    def test_hunt_ticket_count_grows_with_shortfall(self):
        small = pa.tickets_for_shortfall(10, 0.15)
        big = pa.tickets_for_shortfall(400, 0.15)
        self.assertEqual(small, pa.MIN_TICKETS_PER_HUNT)
        self.assertGreater(big, small)
        self.assertLessEqual(big, pa.MAX_TICKETS_PER_HUNT)


class WatermarkTests(unittest.TestCase):
    def _queue(self, d):
        q, h = Path(d) / "q", Path(d) / "h"
        (q / "ready").mkdir(parents=True); (q / "dispatch").mkdir(); h.mkdir()
        return q, h

    def test_restocks_below_floor_with_measured_coverage(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = self._queue(d)
            _history(q, h, 12, est=30, actual_min=6)
            # 40 tasks x 30 est = 1200 est min (2.5 h at cap 8) but only 240 measured min.
            for i in range(40):
                _task(q / "ready", f"T-71{i:02d}-safedose-bugfix", 30)
            calls = []
            hooks = {"home": h, "watermark_topup": lambda *a: calls.append(a) or {"action": "topup", "staged": ["T-1"], "coverage_hours": 1.0}}
            out = cg.measured_watermark(q, None, False, now=NOW, hooks=hooks, cap=8)
            self.assertEqual(out["action"], "restock")
            self.assertLess(out["coverage_hours"], 1.0)
            self.assertEqual(len(calls), 1)

    def test_ok_when_measured_coverage_meets_floor(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = self._queue(d)
            _history(q, h, 12, est=30, actual_min=6)
            for i in range(300):
                _task(q / "ready", f"T-72{i:03d}-safedose-bugfix", 30)
            out = cg.measured_watermark(q, None, False, now=NOW, hooks={"home": h}, cap=8)
            self.assertEqual(out["action"], "ok")

    def test_never_runs_during_pause_states(self):
        for flag in ("PAUSED", "MEETING_PAUSE", "CUTOFF"):
            with tempfile.TemporaryDirectory() as d:
                q, h = self._queue(d)
                (q / flag).write_text("x\n")
                out = cg.measured_watermark(q, None, False, now=NOW, hooks={"home": h, "watermark_topup": lambda *a: self.fail("ran")}, cap=8)
                self.assertEqual(out["action"], "skip")
                self.assertTrue((q / flag).exists())

    def test_cooldown_blocks_repeat_restock(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = self._queue(d)
            cg.save_state(q, {"last_watermark_epoch": NOW.timestamp() - 60}, False)
            out = cg.measured_watermark(q, None, False, now=NOW, hooks={"home": h, "watermark_topup": lambda *a: self.fail("ran")}, cap=8)
            self.assertEqual(out["action"], "skip")
            self.assertIn("cooldown", out["reason"])


if __name__ == "__main__":
    unittest.main()


class CloudFillTests(unittest.TestCase):
    def test_untested_files_skip_tested_and_static(self):
        import cloud_fill as cf
        blobs = [
            ("src/shared/crypto.ts", 3500), ("src/shared/crypto.test.ts", 900),
            ("src/shared/text.ts", 900), ("app/privacy.tsx", 2000),
            ("lib/dosing/exact.ts", 4000), ("lib/firebase.ts", 3000),
            ("src/shared/config.d.ts", 120), ("src/web/tiny.ts", 40),
        ]
        got = [p for p, _ in cf.untested_files(blobs)]
        self.assertIn("src/shared/text.ts", got)
        self.assertIn("lib/dosing/exact.ts", got)
        for bad in ("src/shared/crypto.ts", "app/privacy.tsx", "lib/firebase.ts",
                    "src/shared/config.d.ts", "src/web/tiny.ts"):
            self.assertNotIn(bad, got)

    def test_fill_sized_to_free_depth_and_dedupes(self):
        import cloud_fill as cf
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); (q / "next-queue").mkdir(); (q / "dispatch").mkdir(); h.mkdir()
            (q / "CLOUD_CAP").write_text("6\n")
            blobs = {"rodneyg/vouch": [(f"src/shared/m{i}.ts", 4000) for i in range(30)],
                     "rodneyg/SafeDose": [(f"lib/m{i}.ts", 4000) for i in range(30)]}
            res = cf.maybe_fill(q, log=None, dry_run=True, now=NOW, home=h, force=True,
                                fetch_blobs=lambda r: blobs[r], fetch_prs=lambda r: {"src/shared/m0.ts"})
            self.assertEqual(res["action"], "staged")
            self.assertEqual(len(res["staged"]), cf.MAX_PER_CALL)
            self.assertEqual(res["target"], cf.target_depth(q, 6))

    def test_pause_state_blocks_fill(self):
        import cloud_fill as cf
        with tempfile.TemporaryDirectory() as d:
            q = Path(d) / "q"
            q.mkdir(); (q / "PAUSED").write_text("x")
            res = cf.maybe_fill(q, dry_run=True, now=NOW, force=True,
                                fetch_blobs=lambda r: self.fail("fetched"), fetch_prs=lambda r: set())
            self.assertEqual(res["action"], "skip")


class ApplyStagerTests(unittest.TestCase):
    def _roles(self, n, company="Acme"):
        return [{"company": f"{company}{i}", "title": "Senior Software Engineer", "location": "Remote, US",
                 "url": f"https://jobs.example.com/{company}{i}", "source": "x", "source_task": "T-1"}
                for i in range(n)]

    def test_title_location_and_exclusion_filters(self):
        import apply_stager as a
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); h.mkdir()
            roles = self._roles(3, "Good") + [
                {"company": "Company-11", "title": "Software Engineer", "location": "Remote, US", "url": "https://x/1", "source": "", "source_task": ""},
                {"company": "Fine", "title": "Account Executive", "location": "Remote, US", "url": "https://x/2", "source": "", "source_task": ""},
                {"company": "Fine2", "title": "Software Engineer", "location": "London, UK", "url": "https://x/3", "source": "", "source_task": ""},
            ]
            got = a.eligible(roles, q, h, dt.date(2026, 11, 20))
            self.assertEqual([r["company"] for r in got], ["Good0", "Good1", "Good2"])

    def test_dedupes_urls_already_in_a_batch(self):
        import apply_stager as a
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); (h / "T-1-apply").mkdir(parents=True)
            roles = self._roles(2, "Dup")
            (h / "T-1-apply" / "candidates.tsv").write_text(
                "company\ttitle\tlocation\turl\nDup0\tSE\tUS\thttps://jobs.example.com/Dup0\n")
            got = a.eligible(roles, q, h, dt.date(2026, 11, 20))
            self.assertEqual([r["company"] for r in got], ["Dup1"])

    def test_waits_for_full_batch_and_respects_pause(self):
        import apply_stager as a
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            q.mkdir(); h.mkdir(); (q / "PAUSED").write_text("x")
            self.assertEqual(a.maybe_stage(q, dry_run=True, now=NOW, home=h, force=True)["action"], "skip")
            (q / "PAUSED").unlink()
            res = a.maybe_stage(q, dry_run=True, now=NOW, home=h, force=True)
            self.assertIn(res["action"], {"skip", "wait"})


class HuntShortStreamsTests(unittest.TestCase):
    def test_hunts_when_queue_is_quiet_and_depth_short(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); (q / "dispatch").mkdir(); h.mkdir()
            _history(q, h, 12, est=30, actual_min=6)   # product consumption > 0, nothing staged
            seen = []
            orig = pa.stage_discovery
            pa.stage_discovery = lambda queue, stream, launched, log, dry, **kw: seen.append((stream, kw.get("max_tickets"))) or [{"id": "T-1"}]
            try:
                out = pa.hunt_short_streams(q, dry_run=True, now=NOW, home=h)
            finally:
                pa.stage_discovery = orig
            self.assertIn("product", [s for s, _ in seen])
            self.assertTrue(out["hunted"])

    def test_watermark_invokes_hunt_hook(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); (q / "dispatch").mkdir(); h.mkdir()
            calls = []
            hooks = {"home": h,
                     "watermark_topup": lambda *a: {"action": "shortfall", "staged": [], "coverage_hours": 0.1},
                     "hunt": lambda *a: calls.append(a) or {"hunted": ["T-5"]}}
            out = cg.measured_watermark(q, None, True, now=NOW, hooks=hooks, cap=8)
            self.assertEqual(out["action"], "restock")
            self.assertEqual(out["hunted"], ["T-5"])
            self.assertEqual(len(calls), 1)


class RecycledHuntTests(unittest.TestCase):
    def test_topup_does_not_recycle_pipeline_ahead_hunts(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); (q / "next-queue").mkdir(); (q / "dispatch").mkdir(); h.mkdir()
            hunt = ot._spec(slug="pipeline-ahead-product", title="Hunt the next product batch",
                            purpose="p", outcome="o", verify="v", estimate=35, keys=["k"],
                            source="tasks-tsv", lane="headless")
            ok = ot._spec(slug="real-fix", title="Fix a real bug", purpose="p", outcome="o",
                          verify="v", estimate=30, keys=["k2"], source="tasks-tsv", lane="headless")
            specs, _blocked, notes = ot.gather_candidates(q, h, NOW, discover_fn=lambda: [], extra=[hunt, ok])
            slugs = [s["slug"] for s in specs]
            self.assertIn("real-fix", slugs)
            self.assertNotIn("pipeline-ahead-product", slugs)
            self.assertTrue(any("recycled hunt" in n for n in notes))

    def test_own_hunt_source_still_allowed(self):
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); (q / "next-queue").mkdir(); (q / "dispatch").mkdir(); h.mkdir()
            hunt = ot._spec(slug="pipeline-ahead-jobs", title="Hunt the next jobs batch", purpose="p",
                            outcome="o", verify="v", estimate=35, keys=["kh"],
                            source="pipeline_ahead.after_dispatch", lane="headless")
            specs, _b, _n = ot.gather_candidates(q, h, NOW, discover_fn=lambda: [], extra=[hunt])
            self.assertIn("pipeline-ahead-jobs", [s["slug"] for s in specs])


class CloudDailyCapTests(unittest.TestCase):
    def test_daily_cap_stops_fill(self):
        import cloud_fill as cf
        import json as _json
        with tempfile.TemporaryDirectory() as d:
            q, h = Path(d) / "q", Path(d) / "h"
            (q / "ready").mkdir(parents=True); (q / "next-queue").mkdir(); (q / "dispatch").mkdir(); h.mkdir()
            (q / cf.STATE_REL).write_text(_json.dumps({"staged_paths": [], "last_epoch": 0,
                                                       "by_day": {"2026-11-20": cf.DAILY_CAP}}))
            res = cf.maybe_fill(q, dry_run=True, now=NOW, home=h,
                                fetch_blobs=lambda r: self.fail("fetched"), fetch_prs=lambda r: set())
            self.assertEqual(res["action"], "ok")
            self.assertIn("daily cap", res["reason"])


class UniqueHuntTests(unittest.TestCase):
    def test_hunt_slug_and_goal_unique_per_wave_but_still_matchable(self):
        spec = pa._discovery_spec("jobs", ["T-1"])
        self.assertTrue(spec["slug"].startswith("pipeline-ahead-jobs-"))
        self.assertIn(" ET wave]", spec["title"])
        self.assertEqual(pa.classify(spec["slug"]), "jobs")
