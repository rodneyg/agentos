"""CA-d6d9731b0a: macOS privacy denies chat.db to the launchd Python that runs the completeness audit, while
WatchdogRunner reads it. The probe then uses the last successful permitted read in fda-audit.log, with its real age."""
from __future__ import annotations
import datetime as dt
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import source_freshness as sf  # noqa: E402

NOW = dt.datetime(2026, 12, 1, 14, 0, tzinfo=ZoneInfo("America/Detroit")).timestamp()


class ImessageDenied(unittest.TestCase):
    def row(self, audit_rows, error="authorization denied"):
        with tempfile.TemporaryDirectory() as tmp:
            q = Path(tmp)
            (q / "fda-audit.log").write_text("".join(
                f"{dt.datetime.fromtimestamp(NOW - h * 3600, sf.ET):%Y-%m-%d %H:%M:%S} ET\t{who}\tread-only\t{msg}\n"
                for h, who, msg in audit_rows))
            with mock.patch.object(sf.sqlite3, "connect", side_effect=sqlite3.DatabaseError(error)):
                rows = sf.check(q, NOW, recover_stale=False)
        return {r["source"]: r for r in rows}["imessage"]

    def test_recent_permitted_read_is_fresh_with_its_real_age(self):
        r = self.row([(0.5, "imsg-read.sh", "mode=last-inbound status=ok"),
                      (0.1, "imsg_read.py", "handle=Dots error=db-denied (OperationalError)")])
        self.assertEqual((r["status"], r["age_h"], r["finding"]), ("fresh", 0.5, False))
        self.assertIn("denied", r["detail"])

    def test_old_permitted_read_is_stale(self):
        r = self.row([(30, "imsg-read.sh", "status=ok")])
        self.assertEqual((r["status"], r["finding"]), ("stale", True))

    def test_no_usable_read_still_fails(self):
        for rows in ([], [(0.1, "imsg-read.sh", "error=db-denied")], [(-1, "imsg-read.sh", "status=ok")],
                     [(0.1, "other.sh", "status=ok")]):
            r = self.row(rows)
            self.assertEqual((r["status"], r["finding"]), ("failed", True))

    def test_other_errors_do_not_use_the_audit_log(self):
        for err in ("unable to open database file", "database disk image is malformed"):
            self.assertEqual(self.row([(0.1, "imsg-read.sh", "status=ok")], err)["status"], "failed")


if __name__ == "__main__":
    unittest.main()
