"""Incident class (t1397u, Nov 25 2026 20:36 ET): after the 20:30 resume the 8:36 PM readiness check
reported 7 jobs failed 2 to 5 minutes in. Process state was right (the runners had exited), but every
one exited on the Codex usage limit; outcomes.tsv stamped them MISSING/FAIL. Guard: finish() appends
a DEFERRED_QUOTA/DEFERRED row when codex_quota detects the limit, and post_resume_readiness counts a
latest DEFERRED verdict as deferred, never failed.
"""
import datetime as dt
import types
from pathlib import Path
from zoneinfo import ZoneInfo
from _rt import Base, dispatch_harness
import post_resume_readiness as prr


class QuotaExitNotFail(Base):
    def test_finish_appends_deferred_row_on_quota(self):
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        mod.verify_gate = None
        mod.lane_breaker = None
        mod.task_attempts = None
        mod.codex_quota = types.SimpleNamespace(record_from_dir=lambda q, d: (True, "2026-11-30 05:53"),
                                                probe_finished_clean=lambda q, k: False)
        d = self.home / "T-9001-x"
        d.mkdir()
        real["finish"]("T-9001", d, "2026-11-25T20:31:23-05:00", d / "RESULT.md", "none", 0, "FAIL",
                       "Runner exited without RESULT.md.")
        rows = [l.split("\t") for l in mod.OUTCOMES.read_text().splitlines() if l.startswith("T-9001\t")]
        self.assertEqual(rows[0][6], "FAIL")
        self.assertEqual(rows[-1][3], "DEFERRED_QUOTA")
        self.assertEqual(rows[-1][6], "DEFERRED")

    def test_finish_without_quota_keeps_single_row(self):
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        mod.verify_gate = None
        mod.lane_breaker = None
        mod.task_attempts = None
        mod.codex_quota = types.SimpleNamespace(record_from_dir=lambda q, d: (False, ""),
                                                probe_finished_clean=lambda q, k: False)
        d = self.home / "T-9002-x"
        d.mkdir()
        real["finish"]("T-9002", d, "2026-11-25T20:31:23-05:00", d / "RESULT.md", "none", 0, "FAIL", "x")
        rows = [l for l in mod.OUTCOMES.read_text().splitlines() if l.startswith("T-9002\t")]
        self.assertEqual(len(rows), 1)

    def test_readiness_counts_deferred_not_fail(self):
        q = self.queue
        (q / "dispatch").mkdir(exist_ok=True)
        folder = self.home / "T-9003-x"
        folder.mkdir()
        (q / "dispatch" / "launched.tsv").write_text(f"T-9003\t{folder}\t2026-11-25T20:31:23-05:00\n")
        (q / "dispatch" / "outcomes.tsv").write_text(
            "T-9003\t2026-11-25T20:31:23-05:00\t2026-11-25T20:36:30-05:00\tMISSING\tnone\t0\tFAIL\n"
            "T-9003\t2026-11-25T20:31:23-05:00\t2026-11-25T20:36:30-05:00\tDEFERRED_QUOTA\tnone\t0\tDEFERRED\n")
        resume = dt.datetime(2026, 11, 25, 20, 30, tzinfo=ZoneInfo("America/Detroit"))
        r = prr.check_jobs_and_evidence(q, resume, 1, 0)
        self.assertEqual(r["fail_count"], 0)
        self.assertEqual(r["deferred_count"], 1)
