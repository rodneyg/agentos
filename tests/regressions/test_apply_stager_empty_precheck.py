#!/usr/bin/env python3
"""Regression (R1, Nov 23 2026): 107 Instinct/Dots handoffs ended "zero roles sent" because the stager
counted raw backlog rows while build_batch filtered every one out. The stager now runs build_batch's
filters first, backs off 60 minutes after an empty result, and marks already-sent backlog rows."""
import datetime as dt
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path.home() / "agent-queue" / "tools"))
import apply_stager as a  # noqa: E402

W = dt.datetime(2026, 11, 23, 19, 0).astimezone()
HDR = "queued_at\ttask\tcompany\trole\turl\trequisition\tstage\tanswers\troute\tstatus\n"


def _queue(td):
    q = Path(td) / "q"
    for d in ("ready", "next-queue", "handoffs", "dispatch"):
        (q / d).mkdir(parents=True, exist_ok=True)
    home = Path(td) / "home"
    home.mkdir()
    rows = "".join(f"x\tT-1\tCo{i}\tEngineer\thttps://jobs.ashbyhq.com/co{i}/{i}\t\t\t\tDots\tpending\n" for i in range(4))
    (q / "handoffs" / "ashby-captcha.tsv").write_text(HDR + rows)
    return q, home


class EmptyPrecheck(unittest.TestCase):
    def test_zero_eligible_stages_nothing_and_backs_off(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = _queue(td)
            with mock.patch.object(a, "_live_queue", return_value=True), \
                 mock.patch.object(a, "precheck_eligible", return_value=0) as pre:
                out = a.maybe_stage_dots(q, home, W)
                self.assertEqual(out["staged"], [])
                self.assertIn("0 eligible", out["reason"])
                st = json.loads((q / a.STATE_REL).read_text())
                self.assertAlmostEqual(st["dots_empty_until"], W.timestamp() + 3600, delta=1)
                later = a.maybe_stage_dots(q, home, W + dt.timedelta(minutes=30))
                self.assertIn("backoff", later["reason"])
                self.assertEqual(pre.call_count, 1)  # no re-check inside the backoff window

    def test_backoff_expires_after_60_minutes(self):
        st = {"dots_empty_until": W.timestamp() + 3600}
        self.assertTrue(a._empty_backoff(st, "dots", W + dt.timedelta(minutes=59)))
        self.assertFalse(a._empty_backoff(st, "dots", W + dt.timedelta(minutes=61)))

    def test_recent_empty_result_backs_off(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td)
            d = home / "T-9-handoff-dots-apply-1123-1800"
            d.mkdir()
            (d / "RESULT.md").write_text("STATUS: SUCCESS\nDeferred: zero roles sent, no eligible roles\n")
            now = dt.datetime.fromtimestamp(time.time()).astimezone()
            self.assertTrue(a.last_result_empty(home, a.DOTS_SLUG, now))
            old = time.time() - 2 * 3600
            os.utime(d / "RESULT.md", (old, old))
            self.assertFalse(a.last_result_empty(home, a.DOTS_SLUG, now))

    def test_mark_sent_rows(self):
        with tempfile.TemporaryDirectory() as td:
            q, _ = _queue(td)
            (q / "handoffs" / "sent.tsv").write_text(
                "2026-11-23 10:00 ET\tT-777\tdots\tCo1\tEngineer\thttps://jobs.ashbyhq.com/co1/1/application\tsent\n")
            (q / "handoffs" / "instinct-apply-backlog.tsv").write_text(
                "company\trole\turl\treason\tsource\nCo1\tEngineer\thttps://jobs.ashbyhq.com/co1/1\tx\ty\n"
                "Co9\tEngineer\thttps://example.com/9\tx\ty\n")
            # t1909u reconcile reads live Jobs Sheet/cap data; disable it so this test only covers sent.tsv marking.
            with mock.patch.dict(sys.modules, {"apply_guard": None}):
                out = a.mark_sent_rows(q)
            self.assertEqual(out, {"ashby-captcha.tsv": 1, "instinct-apply-backlog.tsv": 1})
            text = (q / "handoffs" / "ashby-captcha.tsv").read_text()
            self.assertIn("sent T-777", text)
            self.assertEqual(text.count("\tpending"), 3)
            ib = (q / "handoffs" / "instinct-apply-backlog.tsv").read_text().splitlines()
            self.assertTrue(ib[0].endswith("\tstatus"))
            self.assertTrue(ib[1].endswith("sent T-777") and ib[2].endswith("\t"))
            with mock.patch.dict(sys.modules, {"apply_guard": None}):
                self.assertEqual(a.mark_sent_rows(q), {"ashby-captcha.tsv": 0, "instinct-apply-backlog.tsv": 0})

    def test_precheck_restores_cursors(self):
        import build_batch as bb
        with tempfile.TemporaryDirectory() as td:
            h = Path(td)
            (h / "ashby-slug-cursor").write_text("7")
            def fake_dots(args, *rest):
                (bb.H / "ashby-slug-cursor").write_text("99")
                bb.note_form_blockers("c", "r", "u", ["q"])
                return [{"x": 1}], []
            with mock.patch.object(bb, "H", h), mock.patch.object(bb, "dots", fake_dots), \
                 mock.patch.object(bb, "jobs_seen", return_value=(set(), set(), None)), \
                 mock.patch.object(bb, "sent_rows", return_value=(set(), set())):
                self.assertEqual(a.precheck_eligible("dots"), 1)
            self.assertEqual((h / "ashby-slug-cursor").read_text(), "7")
            self.assertFalse((h / "lever-site-cursor").exists())
            self.assertFalse((h / "form-blockers.tsv").exists())


if __name__ == "__main__":
    unittest.main()
