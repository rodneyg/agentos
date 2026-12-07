#!/usr/bin/env python3
"""Tests for the 10-minute Spotlight CPU alert."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import spotlight_guard  # noqa: E402


class SpotlightGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.queue = Path(self.tmp.name)
        self.alerts = []
        self.clears = []

    def _raise(self, queue, reason):
        self.alerts.append((queue, reason))

    def _clear(self, queue):
        self.clears.append(queue)

    def test_no_alert_on_first_high_sample(self):
        result = spotlight_guard.check(
            self.queue,
            now=1_000.0,
            cpu=192.0,
            raise_fn=self._raise,
            clear_fn=self._clear,
        )
        self.assertTrue(result["high"])
        self.assertFalse(result["alerted"])
        self.assertEqual(self.alerts, [])

    def test_alerts_after_ten_minutes_high(self):
        spotlight_guard.check(
            self.queue,
            now=1_000.0,
            cpu=150.0,
            raise_fn=self._raise,
            clear_fn=self._clear,
        )
        result = spotlight_guard.check(
            self.queue,
            now=1_000.0 + 10 * 60,
            cpu=180.0,
            raise_fn=self._raise,
            clear_fn=self._clear,
        )
        self.assertTrue(result["alerted"])
        self.assertEqual(len(self.alerts), 1)
        self.assertIn("180%", self.alerts[0][1])
        self.assertIn("10+", self.alerts[0][1])

    def test_does_not_alert_before_ten_minutes(self):
        spotlight_guard.check(
            self.queue, now=1_000.0, cpu=160.0, raise_fn=self._raise, clear_fn=self._clear
        )
        result = spotlight_guard.check(
            self.queue,
            now=1_000.0 + 9 * 60,
            cpu=160.0,
            raise_fn=self._raise,
            clear_fn=self._clear,
        )
        self.assertFalse(result["alerted"])
        self.assertEqual(self.alerts, [])

    def test_clears_state_when_cpu_drops(self):
        spotlight_guard.check(
            self.queue, now=1_000.0, cpu=160.0, raise_fn=self._raise, clear_fn=self._clear
        )
        result = spotlight_guard.check(
            self.queue, now=1_100.0, cpu=20.0, raise_fn=self._raise, clear_fn=self._clear
        )
        self.assertTrue(result["cleared"])
        self.assertEqual(self.clears, [self.queue])
        # a later 10-minute window must start fresh, not use the old first_high
        spotlight_guard.check(
            self.queue, now=2_000.0, cpu=160.0, raise_fn=self._raise, clear_fn=self._clear
        )
        later = spotlight_guard.check(
            self.queue,
            now=2_000.0 + 9 * 60,
            cpu=160.0,
            raise_fn=self._raise,
            clear_fn=self._clear,
        )
        self.assertFalse(later["alerted"])


if __name__ == "__main__":
    unittest.main()
