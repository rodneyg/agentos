import datetime as dt
import json
import unittest

from _base import CoreCase
from core.provider_breaker import ProviderBreaker, classify_log
from core.dispatch import run_once
from core.ticketqueue import TicketQueue


SAMPLE_LOGS = (
    "ERROR: unexpected status 503 Service Unavailable\n",
    "ERROR: stream error: connection reset by peer\n",
    "AGY_ERROR: upstream unavailable\n",
)


class ProviderBreakerTests(CoreCase):
    def test_replays_sample_provider_logs(self):
        for sample in SAMPLE_LOGS:
            with self.subTest(sample=sample):
                self.assertEqual(classify_log(sample), "outage")
        self.assertIsNone(classify_log("The report mentions an ERROR: unexpected status 503\n"))
        self.assertIsNone(classify_log("> ERROR: stream error (quoted example)\n"))
        self.assertIsNone(classify_log(SAMPLE_LOGS[0], outcome="success"))

    def test_repeated_outage_logs_hold_shared_provider_and_probe_once(self):
        breaker = ProviderBreaker(self.cfg.state_dir, base_cooldown=60, max_cooldown=300)
        start = dt.datetime(2026, 12, 11, 6, 0).astimezone()
        for index, sample in enumerate(SAMPLE_LOGS):
            self.assertEqual(classify_log(sample), "outage")
            breaker.record_failure("codex", classify_log(sample), start + dt.timedelta(seconds=index))
        self.assertEqual(breaker.state("codex")["state"], "open")
        self.assertEqual(breaker.allow("codex", start + dt.timedelta(seconds=10)),
                         (False, "open until " + breaker.state("codex")["retry_after"]))
        after_cooldown = start + dt.timedelta(seconds=65)
        self.assertEqual(breaker.allow("codex", after_cooldown), (True, "half_open probe"))
        self.assertEqual(breaker.allow("codex", after_cooldown + dt.timedelta(seconds=1)),
                         (False, "half_open probe already running"))
        breaker.record_success("codex", after_cooldown + dt.timedelta(seconds=2))
        self.assertEqual(breaker.state("codex")["state"], "closed")
        self.assertEqual(breaker.allow("codex", after_cooldown + dt.timedelta(seconds=3)), (True, "closed"))

    def test_other_provider_and_disabled_switch(self):
        breaker = ProviderBreaker(self.cfg.state_dir, base_cooldown=1, max_cooldown=1)
        now = dt.datetime.now().astimezone()
        for i in range(3):
            breaker.record_failure("codex", "outage", now + dt.timedelta(seconds=i))
        self.assertTrue(breaker.allow("claude", now)[0])
        (breaker.dir / "DISABLED").touch()
        self.assertEqual(breaker.allow("codex", now), (True, "provider breaker disabled"))

    def test_dispatch_holds_open_provider_then_probes_only_when_work_is_queued(self):
        self.cfg.runner = "auto"
        self.pack.data["lanes"]["default"]["runner"] = "codex"
        breaker = ProviderBreaker(self.cfg.state_dir)
        now = dt.datetime.now().astimezone()
        before_cooldown = now - dt.timedelta(seconds=400)
        for i in range(3):
            breaker.record_failure("codex", "outage", before_cooldown + dt.timedelta(seconds=i))
        queue = TicketQueue(self.cfg.state_dir)
        idle = run_once(self.cfg, self.pack, runner_fn=lambda *args: self.fail("idle pass launched work"))
        self.assertEqual(idle["action"], "idle")
        self.assertEqual(breaker.state("codex")["state"], "open")

        queue.create("queued codex work")

        def successful_probe(name, prompt, workdir, ticket, pack):
            self.assertEqual(name, "codex")
            (workdir / "proof.txt").write_text("probe completed")
            (workdir / "RESULT.json").write_text(json.dumps({
                "status": "SUCCESS", "summary": "probe completed",
                "proof": [{"type": "file", "path": "proof.txt"}],
            }))
            return {"runner": "codex", "returncode": 0}

        result = run_once(self.cfg, self.pack, runner_fn=successful_probe)
        self.assertEqual(result["action"], "ran")
        self.assertEqual(result["verdict"], "PASS")
        self.assertEqual(breaker.state("codex")["state"], "closed")


if __name__ == "__main__":
    unittest.main()
