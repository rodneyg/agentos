#!/usr/bin/env python3
"""Tests for tools/slack_alerts_watch.py."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import slack_alerts_watch as watch
import slack_rate

import datetime as dt
try:
    from zoneinfo import ZoneInfo
    _ET = ZoneInfo("America/Detroit")
except Exception:
    _ET = dt.timezone(dt.timedelta(hours=-5))

def _slot(hour, day=26, month=11, year=2026):
    return dt.datetime(year, month, day, hour, 0, tzinfo=_ET)


def _write_jsonl(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


class AlertsWatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name)
        (self.queue / "state").mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def _pm(self, rows):
        _write_jsonl(self.queue / "state" / "postmortems.jsonl", rows)

    def test_first_run_seeds_silently(self):
        self._pm([
            {"id": "PM-001", "status": "open", "symptom": "disk low", "fix": ""},
            {"id": "PM-002", "status": "resolved", "symptom": "ci failed", "fix": "restack"},
        ])
        (self.queue / "ALERT-GSYNC.flag").write_text("1\tnow\tGoogle writes are not landing\n", encoding="utf-8")
        (self.queue / "ESCALATIONS.md").write_text(
            "2026-11-25 18:00 ET | watchdog | ALERT-GSYNC | Google writes are not landing | ALERT-GSYNC.flag written\n"
            "2026-11-25 18:02 ET | watchdog | ALERT-GSYNC | Google writes are not landing again | ALERT-GSYNC.flag written\n",
            encoding="utf-8",
        )
        with mock.patch("slack_alerts_watch.slack_post.post") as posted:
            result = watch.run(self.queue)
        posted.assert_not_called()
        self.assertEqual(result["sent"], 0)
        state = watch.load_state(watch.state_path(self.queue))
        self.assertTrue(state["seeded"])
        self.assertEqual(state["postmortems"]["PM-001"], "open")
        self.assertEqual(state["alerts"]["ALERT-GSYNC"], "open")

    def test_restart_does_not_repost(self):
        self._pm([{"id": "PM-001", "status": "open", "symptom": "disk low", "fix": ""}])
        (self.queue / "ALERT-GSYNC.flag").write_text("1\tnow\tGoogle writes are not landing\n", encoding="utf-8")
        watch.run(self.queue)
        with mock.patch("slack_alerts_watch.slack_post.post") as posted:
            result = watch.run(self.queue)
        posted.assert_not_called()
        self.assertEqual(result["sent"], 0)

    def test_posts_new_and_status_change_only(self):
        self._pm([{"id": "PM-001", "status": "open", "symptom": "disk low", "fix": ""}])
        watch.run(self.queue)
        self._pm([
            {"id": "PM-001", "status": "resolved", "symptom": "disk low", "fix": "deleted caches"},
            {"id": "PM-002", "status": "open", "symptom": "queue stall", "fix": ""},
        ])
        with mock.patch("slack_alerts_watch.slack_post.post", return_value=200) as posted:
            held = watch.run(self.queue, now=_slot(7))
        self.assertEqual(held["sent"], 0)
        posted.assert_not_called()
        with mock.patch("slack_alerts_watch.slack_post.post", return_value=200) as posted:
            result = watch.run(self.queue, now=_slot(18))
        self.assertEqual(result["sent"], 1)
        texts = [c.args[1] for c in posted.call_args_list]
        channels = {c.args[0] for c in posted.call_args_list}
        self.assertEqual(channels, {"alerts"})
        self.assertEqual(len(texts), 1)
        self.assertIn("*Alerts ", texts[0])
        self.assertIn("disk low", texts[0])
        self.assertIn("queue stall", texts[0])
        self.assertNotIn("PM-001", texts[0])
        self.assertLessEqual(len(texts[0].splitlines()), 6)

    def test_alert_open_and_clear_deduped_by_type_and_status(self):
        esc = self.queue / "ESCALATIONS.md"
        esc.write_text(
            "2026-11-25 18:00 ET | watchdog | ALERT-GSYNC | Google writes are not landing | ALERT-GSYNC.flag written\n",
            encoding="utf-8",
        )
        (self.queue / "ALERT-GSYNC.flag").write_text("1\tnow\tGoogle writes are not landing\n", encoding="utf-8")
        watch.run(self.queue)
        # Repeat lines must not post.
        esc.write_text(
            esc.read_text(encoding="utf-8")
            + "2026-11-25 18:02 ET | watchdog | ALERT-GSYNC | Google writes are not landing, 22 pending | ALERT-GSYNC.flag written\n"
            + "2026-11-25 18:04 ET | watchdog | ALERT-GSYNC | Google writes are not landing, 15 pending | ALERT-GSYNC.flag written\n",
            encoding="utf-8",
        )
        with mock.patch("slack_alerts_watch.slack_post.post") as posted:
            watch.run(self.queue, now=_slot(7))
        posted.assert_not_called()
        # New type opens, still held until the evening slot.
        (self.queue / "ALERT-IDLE.flag").write_text("1\tnow\theadless live stayed under the floor\n", encoding="utf-8")
        with mock.patch("slack_alerts_watch.slack_post.post", return_value=200) as posted:
            result = watch.run(self.queue, now=_slot(7))
        self.assertEqual(result["sent"], 0)
        posted.assert_not_called()
        # Evening digest includes the new Idle alert. GSYNC was already seeded.
        with mock.patch("slack_alerts_watch.slack_post.post", return_value=200) as posted:
            result = watch.run(self.queue, now=_slot(18))
        self.assertEqual(result["sent"], 1)
        self.assertIn("Idle", posted.call_args[0][1])
        self.assertIn("*Alerts ", posted.call_args[0][1])
        self.assertNotIn("ALERT-IDLE", posted.call_args[0][1])
        # Clear GSYNC after the evening digest: waits for the next morning.
        (self.queue / "ALERT-GSYNC.flag").rename(self.queue / "ALERT-GSYNC.flag.cleared")
        with mock.patch("slack_alerts_watch.slack_post.post", return_value=200) as posted:
            result = watch.run(self.queue, now=_slot(19))
        self.assertEqual(result["sent"], 0)
        with mock.patch("slack_alerts_watch.slack_post.post", return_value=200) as posted:
            result = watch.run(self.queue, now=_slot(8, day=27))
        self.assertEqual(result["sent"], 1)
        self.assertIn("Google sync", posted.call_args[0][1])
        self.assertIn("Cleared", posted.call_args[0][1])

    def test_dry_run_does_not_write_state_or_post(self):
        self._pm([{"id": "PM-001", "status": "open", "symptom": "disk low", "fix": ""}])
        with mock.patch("slack_alerts_watch.slack_post.post") as posted:
            result = watch.run(self.queue, dry_run=True)
        posted.assert_not_called()
        self.assertFalse(watch.state_path(self.queue).exists())
        self.assertTrue(result["would_seed"])


if __name__ == "__main__":
    unittest.main()
