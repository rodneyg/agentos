import json
import sys
import tempfile
import time
from pathlib import Path

Q = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(Q / "tools"))
import google_outbox as go


def test_new_mini_task_ids_are_allowed_but_arbitrary_ids_defer():
    tid = "T-99484123229959212179549120"
    assert go.board_id_flush_allowed(tid, set(), set())
    assert not go.board_id_flush_allowed("T-990000000000000000000001", set(), set())


def test_policy_deferred_ops_are_reported_separately_from_alert_count():
    with tempfile.TemporaryDirectory() as d:
        q = Path(d)
        (q / go.LIVE_IDS_TXT_REL).parent.mkdir(parents=True)
        (q / go.LIVE_IDS_TXT_REL).write_text("T-1\n")
        deferred = {"kind": "sheet_update_by_key", "spreadsheet_id": go.BOARD_ID,
                    "tab": "Tasks", "row_key": "T-990000000000000000000001", "field": "Status"}
        failed = {"kind": "sheet_update_by_key", "spreadsheet_id": "other",
                  "tab": "Jobs", "row_key": "J-1", "field": "Status", "attempts": 3}
        counted, held = go.alert_pending_rows(q, [deferred, failed])
        assert counted == [failed]
        assert held == 1
        bulk = {"kind": "sheet_bulk_update_by_key", "spreadsheet_id": go.BOARD_ID,
                "tab": "Tasks", "rows": [["T-1", "Done"], ["T-990000000000000000000001", "Done"]]}
        count, held = go.alert_pending_rows(q, [bulk])
        assert count == [bulk] and held == 1


def test_deferred_only_queue_does_not_raise_gsync_alert():
    with tempfile.TemporaryDirectory() as d:
        q = Path(d)
        (q / go.LIVE_IDS_TXT_REL).parent.mkdir(parents=True)
        (q / go.LIVE_IDS_TXT_REL).write_text("T-1\n")
        (q / go.OUTBOX_REL).parent.mkdir(parents=True)
        op = {"id": "held", "kind": "sheet_update_by_key", "spreadsheet_id": go.BOARD_ID,
              "tab": "Tasks", "row_key": "T-990000000000000000000001", "field": "Status",
              "queued_at": time.time() - 10000, "attempts": 3}
        go._write_jsonl(q / go.OUTBOX_REL, [op])
        alerts = []
        result = go.check_alerts(q, alert_fn=lambda *args: alerts.append(args))
        assert not alerts
        assert result == {"alert": False, "pending": 0, "policy_deferred": 1}


def test_task_id_reader_keeps_prior_snapshot_until_valid_csv():
    src = (Q / "tools" / "sheets_read_task_ids.mjs").read_text()
    assert "if (!ids.length) throw new Error" in src
    assert "renameSync(tmp, out)" in src
    assert "timeoutMs: 360000" in src


def test_board_id_refresh_keeps_old_file_and_logs_staleness():
    src = (Q / "tools" / "board_steps_20261128.py").read_text()
    assert "timeout=420" in src
    assert "board-id-snapshot-stale" in src
    assert "refresh_error" in src


if __name__ == "__main__":
    for _name, _fn in sorted(globals().items()):
        if _name.startswith("test_"):
            _fn()
            print(f"PASS {_name}")
