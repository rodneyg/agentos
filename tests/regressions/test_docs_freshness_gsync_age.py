"""Incident (Nov 22 2026): docs_freshness reported google-sync FAIL with 27 pending writes, oldest 9 min.
The Google outbox flushes once per 30 minutes, so 20+ fresh pending ops are normal and healthy. The
check counted ops instead of their age, so the nightly docs check failed and DOCS-STALE stayed raised
without any write being stuck. google-sync must FAIL on stuck writes (old ops, unrecovered failed flush,
header mismatch, ALERT-GSYNC) and PASS on a large fresh backlog."""
import datetime as dt
import json
import tempfile
from pathlib import Path

from _rt import Base, run
import docs_freshness as df

NOW = dt.datetime(2026, 11, 22, 7, 30, tzinfo=df.ET)


def make_queue(ages_min, state=None, flag=False):
    q = Path(tempfile.mkdtemp(prefix="gsync-age-"))
    (q / "dispatch").mkdir()
    rows = [{"id": f"op{i}", "key": f"k{i}", "kind": "sheet_values", "attempts": 0,
             "queued_at": NOW.timestamp() - m * 60} for i, m in enumerate(ages_min)]
    (q / "dispatch" / "google-outbox.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    (q / "dispatch" / "google-outbox-state.json").write_text(json.dumps(state or {}))
    if flag:
        (q / "ALERT-GSYNC.flag").write_text("x\n")
    return q


class GsyncAge(Base):
    def row(self, *a, **k):
        return df._google_sync_row(make_queue(*a, **k), NOW)

    def test_large_fresh_backlog_passes(self):
        self.assertEqual(self.row([9] * 27)["status"], "PASS")
        self.assertEqual(self.row([1] * 60 + [29])["status"], "PASS")

    def test_empty_outbox_passes(self):
        self.assertEqual(self.row([])["status"], "PASS")

    def test_stuck_old_op_fails(self):
        r = self.row([5, 46])
        self.assertEqual(r["status"], "FAIL")
        self.assertIn("oldest 46 min", r["detail"])

    def test_unrecovered_failed_flush_fails_after_15_minutes(self):
        self.assertEqual(self.row([5], state={"last_flush_error": "RuntimeError: x"})["status"], "PASS")
        self.assertEqual(self.row([16], state={"last_flush_error": "RuntimeError: x"})["status"], "FAIL")

    def test_header_mismatch_and_alert_flag_still_fail(self):
        self.assertEqual(self.row([1], state={"header_mismatch": "missing ID"})["status"], "FAIL")
        self.assertEqual(self.row([1], flag=True)["status"], "FAIL")


if __name__ == "__main__":
    run()
