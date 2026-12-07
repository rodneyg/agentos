#!/usr/bin/env python3
"""Tests for tools/reroute_guard.py."""
from __future__ import annotations

import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import reroute_guard as rg

ET = ZoneInfo("America/Detroit")


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


class RerouteGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.queue = Path(self.tmp.name) / "agent-queue"
        (self.queue / "ready").mkdir(parents=True)
        (self.queue / "state" / "self_recovery").mkdir(parents=True)
        os.environ["AQ_QUEUE"] = str(self.queue)
        os.environ["AGENT_QUEUE"] = str(self.queue)
        self.now = datetime(2026, 12, 4, 20, 37, tzinfo=ET)

    def tearDown(self):
        self.tmp.cleanup()

    def ticket(self, name: str) -> Path:
        d = self.queue / "ready" / name
        d.mkdir()
        return d

    def test_three_yields_flagged(self):
        d = self.ticket("T-yields")
        write(d / "YIELD_COUNT", "3\n")
        for i, n in enumerate((1, 2, 3), start=0):
            name = "YIELD.md" if i == 2 else ("YIELD.prev.md" if i == 0 else "YIELD.prev.md.1")
            write(
                d / name,
                "yielded at 2026-12-04 17:0%d:00\nreason=user_input\nyield_count=%d\n"
                "resume=next_idle_window\ndo_not_fail=1\n" % (i + 1, n),
            )
        rec = rg.consider_ticket(d, queue=self.queue, now=self.now)
        self.assertIsNotNone(rec)
        self.assertIn("yields", rec["reason"])
        self.assertTrue((d / "REROUTE.md").is_file())
        self.assertEqual(rec["suggested_route"], "box_browser")
        self.assertEqual(rec["status"], "pending")

    def test_host_unavailable_flagged(self):
        d = self.ticket("T-host")
        write(
            d / "CHECKPOINT.md",
            "CUA inventory: browser access host unavailable and no browsers listed.\n",
        )
        rec = rg.consider_ticket(d, queue=self.queue, now=self.now)
        self.assertIsNotNone(rec)
        self.assertEqual(rec["reason"], "host_unavailable")
        self.assertTrue((d / "REROUTE.md").is_file())

    def test_healthy_not_flagged(self):
        d = self.ticket("T-healthy")
        write(d / "TASK.md", "Do the work.\n")
        write(d / "YIELD_COUNT", "0\n")
        rec = rg.consider_ticket(d, queue=self.queue, now=self.now)
        self.assertIsNone(rec)
        self.assertFalse((d / "REROUTE.md").is_file())

    def test_scan_flags_stalled_only(self):
        y = self.ticket("T-yields")
        write(y / "YIELD_COUNT", "3\n")
        write(
            y / "YIELD.md",
            "yielded at 2026-12-04 17:05:00\nresume=next_idle_window\ndo_not_fail=1\n",
        )
        h = self.ticket("T-host")
        write(h / "ATTEMPTS.md", "Regular Chrome: host unavailable, no browsers listed.\n")
        ok = self.ticket("T-healthy")
        write(ok / "TASK.md", "fine\n")
        flagged = rg.scan(queue=self.queue, now=self.now)
        names = {Path(r["ticket"]).name for r in flagged}
        self.assertEqual(names, {"T-yields", "T-host"})
        self.assertTrue((y / "REROUTE.md").is_file())
        self.assertTrue((h / "REROUTE.md").is_file())
        self.assertFalse((ok / "REROUTE.md").is_file())

    def test_idempotent(self):
        d = self.ticket("T-host")
        write(d / "CHECKPOINT.md", "browser host unavailable\n")
        first = rg.scan(queue=self.queue, now=self.now)
        second = rg.scan(queue=self.queue, now=self.now)
        self.assertEqual(len(first), 1)
        self.assertEqual(len(second), 1)
        rows = (self.queue / "state" / "reroute_queue.tsv").read_text(encoding="utf-8").splitlines()
        data = [ln for ln in rows if ln.strip() and not ln.startswith("ticket\t")]
        self.assertEqual(len(data), 1)

    def test_success_skipped(self):
        d = self.ticket("T-done")
        write(d / "YIELD_COUNT", "2\n")
        write(d / "RESULT.md", "STATUS: SUCCESS\nfinished.\n")
        self.assertIsNone(rg.consider_ticket(d, queue=self.queue, now=self.now))

    def test_idle_wait_flagged(self):
        d = self.ticket("T-idle")
        start = self.now - timedelta(minutes=31)
        write(d / ".idle_wait_since", str(int(start.timestamp())) + "\n")
        rec = rg.consider_ticket(d, queue=self.queue, now=self.now)
        self.assertIsNotNone(rec)
        self.assertIn("idle_wait", rec["reason"])


if __name__ == "__main__":
    unittest.main()
