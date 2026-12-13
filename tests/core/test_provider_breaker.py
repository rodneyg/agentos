import datetime as dt
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _base import CoreCase
from core import dispatch
from core.ticketqueue import TicketQueue
from core.provider_breaker import ProviderBreaker, classify, classify_text


class ProviderBreakerTests(CoreCase):
    def test_replays_runner_log_samples(self):
        samples = [
            ("ERROR: unexpected status 503", "codex", 8, "outage"),
            ("ERROR: stream error: connection reset", "codex", 15, "outage"),
            ("ERROR: You've hit your usage limit. Try again later", "codex", 5, "quota"),
            ("The report mentions a 429 and a prior usage limit", "codex", 5, None),
            ("AGY_ERROR: provider unavailable", "agy", 10, "outage"),
            ("ERROR: unexpected status 503", "codex", 240, None),
        ]
        for text, provider, seconds, expected in samples:
            with self.subTest(text=text):
                self.assertEqual(classify_text(text, provider, seconds), expected)

    def test_reads_only_runner_log_and_ignores_success(self):
        with tempfile.TemporaryDirectory() as raw:
            folder = Path(raw)
            (folder / "codex.log").write_text("ERROR: unexpected status 502\n")
            self.assertEqual(classify(folder, "headless", "FAILED", 2), "outage")
            self.assertIsNone(classify(folder, "headless", "SUCCESS", 2))
            self.assertIsNone(classify(folder, "claude", "FAILED", 2))

    def test_dispatch_uses_elapsed_time_for_slow_provider_failure(self):
        self.pack.lanes["headless"] = {"cap": 1}
        ticket = TicketQueue(self.cfg.state_dir).create("slow provider failure", lane="headless")

        def slow_failure(_name, _prompt, workdir, _ticket, _pack):
            (workdir / "codex.log").write_text("ERROR: unexpected status 503\n")
            (workdir / "RESULT.json").write_text('{"status":"FAILED","summary":"slow failure","proof":[]}')
            return {"runner": "codex", "returncode": 1}

        with patch("core.dispatch.time.monotonic", side_effect=(0.0, 240.0)):
            result = dispatch.run_once(self.cfg, self.pack, slow_failure)

        self.assertEqual(result["ticket"], ticket["id"])
        self.assertEqual(result["verdict"], "FAIL")
        self.assertEqual(ProviderBreaker(self.cfg.state_dir).state("codex"), {})

    def test_threshold_open_single_probe_and_recovery(self):
        br = ProviderBreaker(self.cfg.state_dir)
        now = dt.datetime(2026, 12, 9, 10, 0).astimezone()
        for _ in range(3):
            br.record("codex", "outage", now)
        self.assertFalse(br.allow("codex", now=now)[0])
        later = now + dt.timedelta(minutes=6)
        self.assertEqual(br.allow("codex", "probe-1", later), (True, "half_open probe"))
        self.assertFalse(br.allow("codex", "probe-2", later)[0])
        br.success("codex", later)
        self.assertEqual(br.state("codex")["state"], "closed")


if __name__ == "__main__":
    unittest.main()
