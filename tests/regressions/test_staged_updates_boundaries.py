"""staged_updates.py had no tests. It turns task-folder pending-*.tsv files into the
rows the Board flush writes, so a parse slip silently drops or reorders a Status/Done/Result.
These cover its error and boundary paths with temp files only."""
import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[2] / "tools"
sys.path.insert(0, str(TOOLS))
import staged_updates

HEADER = "task_id\tsheet\ttab\trow_or_key\tfield\tvalue\trecorded_at_et\n"


class StagedUpdatesBoundaries(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="staged-updates-")
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, folder, name, text):
        d = self.root / folder
        d.mkdir(exist_ok=True)
        p = d / name
        p.write_text(text, encoding="utf-8")
        return p

    def run_main(self, *patterns):
        out, err = io.StringIO(), io.StringIO()
        argv = sys.argv
        sys.argv = ["staged_updates.py", *patterns]
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                staged_updates.main()
        finally:
            sys.argv = argv
        rows = [line.split("\t") for line in out.getvalue().splitlines()]
        return rows, err.getvalue()

    def test_canonical_header_rows_parse_with_no_errors(self):
        p = self.write("T-100-x", "pending-board-update.tsv", HEADER +
                       "T-100\tboard\tTasks\tT-100\tStatus\tDone\t2026-12-07 01:30:00\n"
                       "T-100\tboard\tTasks\tT-100\tDone at\t2026-12-07 01:30\t2026-12-07 01:30:00\n")
        rows, errors = staged_updates.parse(p)
        self.assertEqual(errors, [])
        self.assertEqual([r[0][4] for r in rows], ["Status", "Done at (ET)"])
        self.assertEqual(rows[0][0][:3], ["T-100", "board", "Tasks"])

    def test_column_count_mismatch_is_reported_not_parsed(self):
        p = self.write("T-101-x", "pending-board-update.tsv", HEADER +
                       "T-101\tboard\tTasks\tT-101\tStatus\tDone\n")
        rows, errors = staged_updates.parse(p)
        self.assertEqual(rows, [])
        self.assertEqual(errors, ["line 2: column count mismatch"])

    def test_empty_value_is_an_error(self):
        p = self.write("T-102-x", "pending-board-update.tsv", HEADER +
                       "T-102\tboard\tTasks\tT-102\tResult\t\t2026-12-07 01:30:00\n")
        rows, errors = staged_updates.parse(p)
        self.assertEqual(rows, [])
        self.assertIn("line 2: missing task, field, or value", errors)

    def test_blank_only_file_is_empty_file(self):
        p = self.write("T-103-x", "pending-board-update.tsv", "\n\t\t\n")
        self.assertEqual(staged_updates.parse(p), ([], ["empty file"]))

    def test_missing_task_id_falls_back_to_folder_owner(self):
        p = self.write("T-104-bank-job", "pending-board-update.tsv", HEADER +
                       "\tboard\tTasks\t\tStatus\tIn progress\t2026-12-07 01:00:00\n")
        rows, errors = staged_updates.parse(p)
        self.assertEqual(errors, [])
        self.assertEqual(rows[0][0][0], "T-104")
        self.assertEqual(rows[0][0][3], "T-104")

    def test_status_then_done_collapses_to_done(self):
        p = self.write("T-105-x", "pending-board-update.tsv", HEADER +
                       "T-105\tboard\tTasks\tT-105\tStatus\tIn progress then Done\t2026-12-07 01:00:00\n")
        rows, _ = staged_updates.parse(p)
        self.assertEqual(rows[0][0][5], "Done")

    def test_known_t759_board_id_slip_is_corrected_only_in_range(self):
        line = "T-759\tboard\tTasks\tT-759\tStatus\tDone\t2026-11-20 10:00:00\n"
        inside, _ = staged_updates.parse(self.write("T-800-x", "pending-board-update.tsv", HEADER + line))
        outside, _ = staged_updates.parse(self.write("T-810-x", "pending-board-update.tsv", HEADER + line))
        self.assertEqual(inside[0][0][0], "T-800")
        self.assertEqual(inside[0][0][3], "T-800")
        self.assertEqual(outside[0][0][0], "T-759")

    def test_undated_row_sorts_before_dated_rows_in_same_file(self):
        p = self.write("T-106-x", "pending-board-update.tsv", HEADER +
                       "T-106\tboard\tTasks\tT-106\tStatus\tDone\t2026-12-07 01:00:00\n"
                       "T-106\tboard\tTasks\tT-106\tStatus\tIn progress\t\n")
        rows, _ = staged_updates.parse(p)
        dated, undated = rows[0][1], rows[1][1]
        self.assertLess(undated, dated)
        out, _ = self.run_main(str(p))
        self.assertEqual(out[1][5], "Done")

    def test_latest_timestamp_wins_per_task_and_field_across_files(self):
        a = self.write("T-107-a", "pending-board-update.tsv", HEADER +
                       "T-107\tboard\tTasks\tT-107\tStatus\tDone\t2026-12-07 02:00:00\n")
        b = self.write("T-107-b", "pending-board-update.tsv", HEADER +
                       "T-107\tboard\tTasks\tT-107\tstatus\tIn progress\t2026-12-07 01:00:00\n")
        out, err = self.run_main(str(a), str(b))
        self.assertEqual(out[0], staged_updates.COLUMNS)
        self.assertEqual(len(out), 2)  # field match is case-insensitive, one row survives
        self.assertEqual(out[1][5], "Done")
        self.assertIn("2 files scanned; 0 files not fully parsed", err)

    def test_bad_file_is_reported_and_good_rows_still_emitted(self):
        good = self.write("T-108-a", "pending-board-update.tsv", HEADER +
                          "T-108\tboard\tTasks\tT-108\tResult\tPR 1\t2026-12-07 01:00:00\n")
        bad = self.write("T-109-a", "pending-board-update.tsv", HEADER + "T-109\tboard\n")
        out, err = self.run_main(str(good), str(bad))
        self.assertEqual([r[0] for r in out[1:]], ["T-108"])
        self.assertIn("column count mismatch", err)
        self.assertIn("2 files scanned; 1 files not fully parsed", err)

    def test_et_suffix_timestamp_parses_and_garbage_uses_fallback(self):
        self.assertEqual(staged_updates.timestamp("2026-12-07 01:00 ET", 0.0),
                         staged_updates.timestamp("2026-12-07 01:00", 0.0))
        self.assertEqual(staged_updates.timestamp("not a date", 42.0), 42.0)
        self.assertEqual(staged_updates.timestamp("   ", 7.0), 7.0)


if __name__ == "__main__":
    unittest.main()
