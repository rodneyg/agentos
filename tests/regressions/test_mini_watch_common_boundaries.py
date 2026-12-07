"""mini_watch_common.py had no tests. Six watch tools (health_sweep, apply_stager, daily_pr_refresh,
bets_scoreboard, agent_task_monitor, meeting_pause_sync) append to events.log through log_event, and
readers split that file on tabs. A detail string with a tab or newline in it would add columns or a
broken extra row, and a wrong queue_root would write to the real queue. These cover those boundary
paths offline against a temp queue folder."""
import datetime as dt
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS))
import mini_watch_common as mwc

FIXED = dt.datetime(2026, 12, 7, 9, 5, 3, tzinfo=mwc.ET)


class MiniWatchCommonBoundaries(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="mini-watch-")
        self.q = Path(self._tmp.name)
        patcher = mock.patch.object(mwc, "now_et", return_value=FIXED)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self._tmp.cleanup)

    def lines(self):
        return (self.q / "events.log").read_text(encoding="utf-8").splitlines()

    def test_tabs_and_newlines_in_detail_stay_one_four_column_row(self):
        line = mwc.log_event(self.q, "watch", "stall", "a\tb\nc\r\n  d   e ")
        self.assertEqual(line, "2026-12-07 09:05:03 ET\twatch\tstall\ta b c d e\n")
        rows = self.lines()
        self.assertEqual(len(rows), 1)
        self.assertEqual(len(rows[0].split("\t")), 4)

    def test_dry_run_suffixes_event_only(self):
        line = mwc.log_event(self.q, "watch", "stall", "x", dry_run=True)
        self.assertEqual(line.split("\t")[2], "stall-dry-run")
        self.assertEqual(line.split("\t")[3], "x\n")

    def test_empty_and_non_string_detail(self):
        mwc.log_event(self.q, "watch", "tick", "")
        mwc.log_event(self.q, "watch", "tick", 42)
        self.assertEqual([r.split("\t")[3] for r in self.lines()], ["", "42"])

    def test_appends_without_truncating_existing_log(self):
        (self.q / "events.log").write_text("old\trow\tkept\tyes\n", encoding="utf-8")
        mwc.log_event(self.q, "watch", "tick", "new")
        rows = self.lines()
        self.assertEqual(rows[0], "old\trow\tkept\tyes")
        self.assertEqual(len(rows), 2)

    def test_missing_queue_folder_raises_instead_of_creating_it(self):
        missing = self.q / "nope"
        with self.assertRaises(FileNotFoundError):
            mwc.log_event(missing, "watch", "tick", "x")
        self.assertFalse(missing.exists())

    def test_queue_root_env_override_and_empty_fallback(self):
        with mock.patch.dict(os.environ, {"AGENT_QUEUE": str(self.q)}):
            self.assertEqual(mwc.queue_root(), self.q)
        with mock.patch.dict(os.environ, {"AGENT_QUEUE": ""}):
            self.assertEqual(mwc.queue_root(), Path.home() / "agent-queue")
        env = {k: v for k, v in os.environ.items() if k != "AGENT_QUEUE"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(mwc.queue_root(), Path.home() / "agent-queue")


if __name__ == "__main__":
    unittest.main()
