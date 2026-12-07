"""Incident: 5 AM Nov 21 2026 GSYNC stall.

Exact header 'Done at (ET)' was missing from Agent Task Board Tasks row 1
(the live header was the short name 'Done at'). Writers queued 'Done at (ET)',
flushes failed, and about 36 Board/doc ops sat pending for hours.

Fix: canonical header is 'Done at (ET)'. Normalize short 'Done at' to that
name, never rewrite 'Done at (ET)' back to the short name, and tell the
flush prompt that both labels are the same column.
"""
from _rt import Base, run
import google_outbox as go

BOARD = "EXAMPLE_DOC_ID_08"


class DoneAtHeader(Base):
    def test_canonical_done_at_et_is_not_rewritten(self):
        op = go.normalize_op({
            "kind": "sheet_update_by_key", "spreadsheet_id": BOARD,
            "tab": "Tasks", "field": "Done at (ET)",
        })
        self.assertEqual(op["field"], "Done at (ET)")

    def test_short_done_at_maps_to_canonical(self):
        op = go.normalize_op({
            "kind": "sheet_update_by_key", "spreadsheet_id": BOARD,
            "tab": "Tasks", "field": "Done at",
        })
        self.assertEqual(op["field"], "Done at (ET)")
        self.assertIn("Done at (ET)", go.BOARD_TASKS_HEADERS)
        self.assertNotIn("Done at", go.BOARD_TASKS_HEADERS)

    def test_flush_prompt_treats_both_labels_as_one_column(self):
        prompt = go.build_prompt([{
            "id": "abc", "kind": "sheet_update_by_key", "spreadsheet_id": BOARD,
            "tab": "Tasks", "key_header": "ID", "row_key": "T-1",
            "field": "Done at (ET)", "value": "2026-11-21 00:00 ET",
        }])
        self.assertIn("Done at (ET)", prompt)
        self.assertIn("same column", prompt)


if __name__ == "__main__":
    run()
