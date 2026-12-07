#!/usr/bin/python3
"""Unit tests for the Nov 20 2026 fault-test fixes. stdlib unittest only.

Runs against the tools dir in FT_TOOLS (default ~/agent-queue/tools). Alerts are captured by
patching raise_alert, so nothing is ever sent.
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

TOOLS = Path(os.environ.get("FT_TOOLS", str(Path.home() / "agent-queue" / "tools"))).resolve()
sys.path.insert(0, str(Path.home() / "agent-queue" / "tools"))  # unchanged modules (raise_alert)
sys.path.insert(0, str(TOOLS))

import raise_alert  # noqa: E402
import lane_breaker  # noqa: E402
import heartbeat_check  # noqa: E402
import attempts  # noqa: E402
import task_ids  # noqa: E402

QUOTA = ("ERROR: You\u2019ve hit your usage limit. Visit https://chatgpt.com/settings/usage to purchase "
         "more credits or try again at Nov 25th, 2026 12:37 PM.\n")


class AlertSpy:
    def __init__(self):
        self.raised, self.cleared = [], []

    def __enter__(self):
        self._r, self._c = raise_alert.raise_alert, raise_alert.clear_alert
        raise_alert.raise_alert = lambda q, kind, reason, **kw: self.raised.append(kind)
        raise_alert.clear_alert = lambda q, kind, **kw: self.cleared.append(kind)
        return self

    def __exit__(self, *a):
        raise_alert.raise_alert, raise_alert.clear_alert = self._r, self._c


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aqft-unit-")
        self.q = Path(self.tmp.name) / "agent-queue"
        (self.q / "dispatch").mkdir(parents=True)

    def tearDown(self):
        self.tmp.cleanup()

    def job(self, name, log_name, text):
        d = Path(self.tmp.name) / name
        d.mkdir()
        (d / log_name).write_text(text)
        return d


class Classify(Base):
    def test_real_quota_line(self):
        d = self.job("T-100-a", "codex.log", "starting\n" + QUOTA)
        prov, kind, reset = lane_breaker.classify(d, "headless", "FAILED", 5)
        self.assertEqual((prov, kind), ("codex", "quota"))
        self.assertEqual(time.strftime("%Y-%m-%d %H:%M", time.localtime(reset)), "2026-11-25 12:37")

    def test_narrative_mention_is_not_quota(self):
        d = self.job("T-101-a", "codex.log", "The report says Codex users often hit your usage limit; we documented it.\n"
                     "> ERROR: You've hit your usage limit (quoted from LESSONS)\n")
        self.assertIsNone(lane_breaker.classify(d, "headless", "FAILED", 5))

    def test_outage_only_on_fast_exit(self):
        d = self.job("T-102-a", "codex.log", "ERROR: unexpected status 500 Internal Server Error\n")
        self.assertEqual(lane_breaker.classify(d, "headless", "FAILED", 20)[1], "outage")
        self.assertIsNone(lane_breaker.classify(d, "headless", "FAILED", 3000))
        self.assertIsNone(lane_breaker.classify(d, "headless", "SUCCESS", 20))

    def test_agy_missing(self):
        d = self.job("T-103-a", "gemini.log", "Antigravity CLI (agy) is not installed\n")
        self.assertEqual(lane_breaker.classify(d, "gemini", "FAILED", 5)[:2], ("agy", "outage"))


class Breaker(Base):
    def test_opens_once_probes_and_closes(self):
        with AlertSpy() as spy:
            t = 1_000_000.0
            for i in range(2):
                lane_breaker.record_failure(self.q, "codex", "outage", task=f"T-{i}", now=t + i)
            self.assertTrue(lane_breaker.allow(self.q, "codex", now=t + 3)[0])
            st = lane_breaker.record_failure(self.q, "codex", "outage", task="T-2", now=t + 3)
            self.assertEqual(st["state"], "open")
            lane_breaker.record_failure(self.q, "codex", "outage", task="T-3", now=t + 4)
            self.assertEqual(spy.raised, ["CODEX-DOWN"], "exactly one ALERT per incident")
            self.assertFalse(lane_breaker.allow(self.q, "codex", "T-4", now=t + 60)[0])
            later = t + 3 + lane_breaker.BASE_BACKOFF_SEC + 1
            self.assertTrue(lane_breaker.allow(self.q, "codex", "T-5", now=later)[0], "one probe after backoff")
            self.assertFalse(lane_breaker.allow(self.q, "codex", "T-6", now=later + 1)[0], "only one probe")
            st = lane_breaker.record_failure(self.q, "codex", "outage", task="T-5", now=later + 2)
            self.assertEqual(st["backoff"], 2 * lane_breaker.BASE_BACKOFF_SEC, "backoff doubles")
            self.assertEqual(spy.raised, ["CODEX-DOWN"], "a failed probe does not re-alert")
            lane_breaker.record_success(self.q, "codex", "T-7")
            self.assertTrue(lane_breaker.allow(self.q, "codex", "T-8")[0])
            self.assertEqual(spy.cleared, ["CODEX-DOWN"])

    def test_backoff_is_capped(self):
        with AlertSpy():
            t = 2_000_000.0
            lane_breaker.record_failure(self.q, "agy", "quota", now=t)
            for n in range(12):
                t += lane_breaker.MAX_BACKOFF_SEC + 10
                lane_breaker.allow(self.q, "agy", f"p{n}", now=t)
                st = lane_breaker.record_failure(self.q, "agy", "outage", task=f"p{n}", now=t + 1)
            self.assertLessEqual(st["backoff"], lane_breaker.MAX_BACKOFF_SEC)

    def test_other_provider_unaffected(self):
        with AlertSpy():
            lane_breaker.record_failure(self.q, "codex", "quota", reset_ts=time.time() + 3600)
            self.assertFalse(lane_breaker.allow(self.q, "codex")[0])
            self.assertTrue(lane_breaker.allow(self.q, "agy")[0])


class Heartbeat(Base):
    def events(self, rows):
        with (self.q / "events.log").open("a") as fh:
            for ts, label, ev in rows:
                fh.write(time.strftime("%Y-%m-%d %H:%M:%S ET", time.localtime(ts)) + f"\t{label}\t{ev}\tx\n")

    def test_one_alert_then_clear(self):
        (self.q / "dispatch" / "LAUNCHD_SPLIT").touch()
        (self.q / "DISPATCH_ON").touch()
        now = time.time()
        self.events([(now - 900, "dispatcher", "launchd-pass"), (now - 30, "watchdog", "pass"),
                     (now - 20, "guardian", "launchd-pass")])
        with AlertSpy() as spy:
            acts = heartbeat_check.check(self.q, "guardian", now=now, log=lambda s: None)
            self.assertEqual([a.split("\t")[:2] for a in acts], [["dispatcher", "heartbeat-alert"]])
            (self.q / "ALERT-DISPATCHER-DOWN.flag").touch()  # what raise_alert writes
            self.assertEqual(heartbeat_check.check(self.q, "guardian", now=now + 60, log=lambda s: None), [])
            self.events([(now + 100, "dispatcher", "launchd-pass")])
            acts = heartbeat_check.check(self.q, "guardian", now=now + 110, log=lambda s: None)
            self.assertEqual([a.split("\t")[1] for a in acts], ["heartbeat-clear"])
            self.assertEqual(spy.raised, ["DISPATCHER-DOWN"])

    def test_inactive_without_split(self):
        self.assertEqual(heartbeat_check.check(self.q, "guardian", log=lambda s: None), [])


class Retry(Base):
    def test_infra_fail_retries_non_repo(self):
        d = Path(self.tmp.name) / "T-200-x"
        d.mkdir()
        self.assertFalse(attempts.should_retry(d, {"stage": "RUN_FAILED", "key": "T-200"}))
        (d / "INFRA_FAIL").write_text("x")
        self.assertTrue(attempts.should_retry(d, {"stage": "RUN_FAILED", "key": "T-200"}))
        (d / "NO_RETRY").touch()
        self.assertFalse(attempts.should_retry(d, {"stage": "RUN_FAILED", "key": "T-200"}))


class AlertGate(unittest.TestCase):
    def test_new_system_kinds_are_not_gated_as_asks(self):
        import needs_rodney_guard
        for kind, reason in [("CODEX-DOWN", "codex outage: 3 fast runner failures in 10 min. New codex launches are held."),
                             ("GEMINI-DOWN", "agy usage limit on T-123."),
                             ("DISPATCHER-DOWN", "launchd job dispatcher is not completing passes (last pass: 6 min ago).")]:
            self.assertTrue(needs_rodney_guard.gate_alert(kind, reason, queue=Path("/nonexistent")).allowed, kind)


class TaskIds(unittest.TestCase):
    def test_floor_matches_dispatcher_contract(self):
        import re
        ids = task_ids.allocate_task_ids(3, used=set())
        self.assertTrue(all(re.fullmatch(r"[0-9]{3,}", str(i)) for i in ids), ids)
        self.assertEqual(task_ids.allocate_task_ids(1, used={500}), [501])


if __name__ == "__main__":
    print(f"tools: {TOOLS}")
    unittest.main(verbosity=1)
