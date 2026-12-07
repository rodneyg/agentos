"""Incident: Nov 20-21 overnight totals disagreed (404 verified and 14 failed vs
279 of 381 after 12:13 AM) because reports used different windows and mixed
event counts with unique task ids, and counted BLOCKED as PASS in some places.
Fix: tools/ledger.py is the canonical ledger, deduped by task id, with named terms.
"""
from datetime import datetime, timedelta, timezone
from _rt import Base, run
import ledger

ET = timezone(timedelta(hours=-5))


class LedgerTerms(Base):
    def _write(self, attempts=None, outcomes=None):
        d = self.queue / "dispatch"
        d.mkdir(parents=True, exist_ok=True)
        if attempts is not None:
            (d / "attempts.tsv").write_text(attempts, encoding="utf-8")
        if outcomes is not None:
            (d / "outcomes.tsv").write_text(outcomes, encoding="utf-8")

    def test_dedupes_retry_and_separates_blocked_from_verified(self):
        header = "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded\n"
        rows = header
        # verified first try
        rows += "T-1\tT-1\t1\theadless\t2026-11-21T00:20:00-05:00\t2026-11-21T00:25:00-05:00\tRUN_OK\tscript\tPASS\tVERIFIED\t\tf\tx\n"
        # failed then recovered
        rows += "T-2\tT-2\t1\theadless\t2026-11-21T00:20:00-05:00\t2026-11-21T00:26:00-05:00\tRUN_OK\tscript\tFAIL\tVERIFY_FAILED\tbad\tf\tx\n"
        rows += "T-2\tT-2.a2\t2\theadless\t2026-11-21T00:27:00-05:00\t2026-11-21T00:30:00-05:00\tRUN_OK\tscript\tPASS\tVERIFIED\t\tf\tx\n"
        # blocked (PASS verdict, not verified)
        rows += "T-3\tT-3\t1\theadless\t2026-11-21T00:20:00-05:00\t2026-11-21T00:28:00-05:00\tBLOCKED\tscript\tPASS\tBLOCKED\thold\tf\tx\n"
        # still failed
        rows += "T-4\tT-4\t1\theadless\t2026-11-21T00:20:00-05:00\t2026-11-21T00:29:00-05:00\tRUN_FAILED\tscript\tFAIL\tRUN_FAILED\tdie\tf\tx\n"
        self._write(attempts=rows)
        start = datetime(2026, 11, 21, 0, 13, tzinfo=ET)
        end = datetime(2026, 11, 21, 4, 45, tzinfo=ET)
        s = ledger.summarize(self.queue, start, end)
        self.assertEqual(s["attempts"], 5)
        self.assertEqual(s["retries"], 1)
        self.assertEqual(s["completed_jobs"], 5)
        self.assertEqual(s["completed_jobs_unique"], 4)
        self.assertEqual(s["independently_verified"], 2)
        self.assertEqual(sorted(s["independently_verified_ids"]), ["T-1", "T-2"])
        self.assertEqual(s["failed"], 1)
        self.assertEqual(s["failed_events"], 2)
        self.assertEqual(s["blocked"], 1)
        self.assertEqual(s["recovered"], 1)
        self.assertEqual(s["verify_pass_events"], 3)  # T-1, T-2.a2, T-3

    def test_window_excludes_outside_rows(self):
        header = "task_id\tkey\tattempt\tlane\tstarted\tfinished\trun_result\tverify_method\tverify_result\tstage\tcause\tfolder\trecorded\n"
        rows = header
        rows += "T-9\tT-9\t1\theadless\t2026-11-20T21:00:00-05:00\t2026-11-20T21:10:00-05:00\tRUN_OK\tscript\tPASS\tVERIFIED\t\tf\tx\n"
        rows += "T-10\tT-10\t1\theadless\t2026-11-21T00:20:00-05:00\t2026-11-21T00:25:00-05:00\tRUN_OK\tscript\tPASS\tVERIFIED\t\tf\tx\n"
        self._write(attempts=rows)
        start = datetime(2026, 11, 21, 0, 13, tzinfo=ET)
        end = datetime(2026, 11, 21, 4, 45, tzinfo=ET)
        s = ledger.summarize(self.queue, start, end)
        self.assertEqual(s["independently_verified"], 1)
        self.assertEqual(s["independently_verified_ids"], ["T-10"])


if __name__ == "__main__":
    run()
