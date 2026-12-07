#!/usr/bin/env python3
"""Tests for tools/followups.py and its health sweep hook (rules/PROMISED_STEP_FOLLOWUP_RULE.md). Temp queues only."""
from __future__ import annotations

import datetime as dt
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import followups as fu  # noqa: E402
import health_sweep as hs  # noqa: E402

ET = hs.ET
T0 = dt.datetime(2026, 12, 5, 9, 0, tzinfo=ET)
TOOL = Path(__file__).resolve().parent / "followups.py"


def mkq(td):
    q = Path(td)
    (q / "state" / "health-sweep" / "inbox").mkdir(parents=True)
    return q


class FollowupTests(unittest.TestCase):
    def test_add_list_close_with_proof_is_append_only(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            fid = fu.add("pull PostGrid keys", "Chief of Staff", "2026-12-05 09:00", q=q, now=T0)
            self.assertEqual(fid, "F-0001")
            self.assertEqual(fu.add("second", "Mini Ops", "2026-12-06 09:00", q=q, now=T0), "F-0002")
            self.assertEqual(len(fu.current(q)), 2)
            self.assertEqual(fu.close(fid, proof="state/postgrid-letters.jsonl whoami http 200", q=q, now=T0), "closed")
            rows = fu.read_rows(q)
            self.assertEqual(len(rows), 3)  # history kept: add, add, close revision
            self.assertEqual([r for r in fu.current(q) if r["id"] == fid][0]["status"], "closed")
            self.assertEqual([r["id"] for r in fu.current(q) if r["status"] == "open"], ["F-0002"])

    def test_close_needs_proof_or_decision_and_rejects_bare_done(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            fid = fu.add("x", "Codex", "2026-12-05 09:00", q=q, now=T0)
            for kw in ({}, {"proof": "done"}, {"proof": "  "}):
                with self.assertRaises(ValueError):
                    fu.close(fid, q=q, now=T0, **kw)
            self.assertEqual(fu.close(fid, decision="Rodney: not needed, decided 2026-12-05", q=q, now=T0), "decided")
            with self.assertRaises(ValueError):
                fu.close(fid, proof="again", q=q, now=T0)

    def test_guards_em_dash_secret_category_and_missing_owner(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            with self.assertRaises(ValueError):
                fu.add("a \u2014 b", "o", "2026-12-05 09:00", q=q)
            with self.assertRaises(ValueError):
                fu.add("key is test_" + "a1b2c3d4e5f6a7b8c9d0", "o", "2026-12-05 09:00", q=q)
            with self.assertRaises(ValueError):
                fu.add("x", "o", "2026-12-05 09:00", category="vibes", q=q)
            with self.assertRaises(ValueError):
                fu.add("x", "", "2026-12-05 09:00", q=q)

    def test_overdue_and_severity_rule(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            fu.add("plain item", "Codex", "2026-12-04 09:00", q=q, now=T0)                       # 24 h over at T0, no category
            fu.add("money item", "Chief of Staff", "2026-12-04 08:00", category="money", q=q, now=T0)  # 25 h over, category
            fu.add("money item fresh", "Chief of Staff", "2026-12-04 20:00", category="money", q=q, now=T0)  # 13 h over, category
            fu.add("future", "Codex", "2026-12-06 09:00", q=q, now=T0)
            od = {r["task"]: r for r in fu.overdue(q, T0)}
            self.assertEqual(set(od), {"plain item", "money item", "money item fresh"})
            self.assertFalse(od["plain item"]["severe"])
            self.assertTrue(od["money item"]["severe"])
            self.assertFalse(od["money item fresh"]["severe"])

    def test_health_sweep_hook_digest_and_severe_only_on_escalation_list(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            fu.add("routine promise", "Codex", "2026-12-03 09:00", q=q, now=T0)                   # 48 h over, no category
            fu.add("escalation promise", "Chief of Staff", "2026-12-03 09:00", category="outward", q=q, now=T0)
            items = hs.finalize_items(hs.check_followups({"queue": q, "now": T0}))
            sev = {i["title"].split(": ")[1].split(" (")[0]: i["severity"] for i in items}
            self.assertEqual(sev["routine promise"], "routine")
            self.assertEqual(sev["escalation promise"], "severe")
            self.assertEqual([i["category"] for i in items if i["severity"] == "severe"], ["outward"])

            class P:
                calls = []
                def __call__(self, ch, text, **kw):
                    self.calls.append(text); return 200
            p = P()
            hs.sweep(q, checks=["followups"], now=T0, poster=p)            # first run seeds silently
            r = hs.sweep(q, checks=["followups"], now=T0 + dt.timedelta(minutes=15), poster=p, dry_run=True)
            self.assertEqual(r["severe"], 1)
            self.assertEqual(r["routine"], 1)
            self.assertIn("followups", hs.ALL_CHECKS)

    def test_closed_item_not_overdue_and_clean_queue_quiet(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            fid = fu.add("x", "Codex", "2026-12-01 09:00", category="money", q=q, now=T0)
            fu.close(fid, proof="receipt id in state/x.json", q=q, now=T0)
            self.assertEqual(fu.overdue(q, T0), [])
            self.assertEqual(hs.check_followups({"queue": q, "now": T0}), [])

    def test_scan_finds_promise_phrases(self):
        self.assertTrue(fu.scan("I still need to pull the keys. Next I will add the card."))
        self.assertTrue(fu.scan("I'll ask when the first letter is ready"))
        self.assertEqual(fu.scan("All done, verified."), [])

    def test_cli_round_trip_and_exit_codes(self):
        with tempfile.TemporaryDirectory() as td:
            q = mkq(td)
            run = lambda *a: subprocess.run([sys.executable, str(TOOL), "--queue", str(q), *a], capture_output=True, text=True)
            self.assertEqual(run("add", "--task", "t", "--owner", "o", "--due", "2020-01-01 09:00").stdout.strip(), "F-0001")
            self.assertEqual(run("overdue").returncode, 1)
            self.assertEqual(run("close", "F-0001").returncode, 2)
            self.assertEqual(run("close", "F-0001", "--proof", "checked in state/x").returncode, 0)
            self.assertEqual(run("overdue").returncode, 0)
            self.assertIn("F-0001", run("list", "--all").stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)
