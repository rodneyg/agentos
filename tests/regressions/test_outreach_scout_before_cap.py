#!/usr/bin/env python3
"""Regression (R8, Nov 23 2026): outreach_stager.stage() returned "daily cap used" before it ever called
maybe_scout(), so after the cap was spent (151/150) no leads were discovered and only 14 waited for the
00:00 reset. The scout now runs first, even with the cap used or a send ticket open, and stocks a full
day's cap of leads; nothing is staged for sending while the cap is used."""
import datetime as dt
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path.home() / "agent-queue" / "tests" / "regressions"))
sys.path.insert(0, str(Path.home() / "agent-queue" / "tools"))
import outreach_stager as os_  # noqa: E402
import outreach_cap  # noqa: E402
from test_outreach_stager import build  # noqa: E402


class ScoutBeforeCap(unittest.TestCase):
    def _cap_used(self, q, when):
        cap = outreach_cap.daily_cap(q)
        (q / "sent-ledger.tsv").write_text("sent_at_et\tto_norm\tgmail_message_id\tstatus\n" + "".join(
            f"{when:%Y-%m-%d} 09:{i % 60:02d}\ta{i}@b.com\tid{i}\tsent\n" for i in range(cap)))
        return cap

    def test_scout_runs_when_cap_used_and_nothing_staged(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = build(Path(td))
            when = dt.datetime(2026, 11, 23, 19, 0, tzinfo=os_.ET)
            cap = self._cap_used(q, when)
            with mock.patch.object(os_, "maybe_scout", return_value=True) as sc:
                out = os_.stage(q, home, when=when)
            self.assertEqual(out["reason"], "daily cap used")
            self.assertEqual(out["staged"], [])
            self.assertTrue(out.get("scouted"))
            sc.assert_called_once()
            self.assertEqual(sc.call_args.kwargs["low"], max(6, cap))

    def test_scout_runs_with_open_ticket(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = build(Path(td))
            (q / "ready" / "T-1-ada-outreach-send-1123-1800").mkdir()
            with mock.patch.object(os_, "maybe_scout", return_value=False) as sc:
                out = os_.stage(q, home, when=dt.datetime(2026, 11, 23, 19, 0, tzinfo=os_.ET))
            self.assertIn("open:", out["reason"])
            sc.assert_called_once()

    def test_dry_run_never_scouts(self):
        with tempfile.TemporaryDirectory() as td:
            q, home = build(Path(td))
            with mock.patch.object(os_, "maybe_scout") as sc:
                os_.stage(q, home, when=dt.datetime(2026, 11, 23, 19, 0, tzinfo=os_.ET), dry_run=True)
            sc.assert_not_called()

    def test_maybe_scout_threshold(self):
        with tempfile.TemporaryDirectory() as td:
            q = Path(td)
            spawned = []
            self.assertFalse(os_.maybe_scout(q, 1000.0, spawn=lambda *a, **k: spawned.append(a), low=150, have=150))
            self.assertTrue(os_.maybe_scout(q, 1000.0, spawn=lambda *a, **k: spawned.append(a), low=150, have=14))
            self.assertFalse(os_.maybe_scout(q, 1001.0, spawn=lambda *a, **k: spawned.append(a), low=150, have=14))  # hourly gap
            self.assertEqual(len(spawned), 1)


if __name__ == "__main__":
    unittest.main()
