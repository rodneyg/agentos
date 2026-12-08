import datetime as dt
import json
from pathlib import Path

from _base import CoreCase
from core.provider_breaker import ProviderBreaker, classify_log
from core import dispatch
from core.ticketqueue import TicketQueue

FIXTURES = Path(__file__).parent / "fixtures" / "provider-outages"


class ProviderBreakerTests(CoreCase):
    def test_replays_provider_outage_samples_and_ignores_mentions(self):
        for name in ("codex-5xx.json", "connection-reset.json"):
            text = json.loads((FIXTURES / name).read_text())["log"]
            self.assertEqual(classify_log(text, run_seconds=20), "outage", name)
        ordinary = json.loads((FIXTURES / "ordinary-mention.json").read_text())["log"]
        self.assertIsNone(classify_log(ordinary, run_seconds=20))
        self.assertIsNone(classify_log(json.loads((FIXTURES / "codex-5xx.json").read_text())["log"], run_seconds=181))

    def test_opens_after_three_provider_errors_and_allows_one_probe(self):
        breaker = ProviderBreaker(self.cfg.state_dir)
        start = dt.datetime(2026, 1, 1, 9, 0).astimezone()
        sample = json.loads((FIXTURES / "codex-5xx.json").read_text())["log"]
        for offset in range(3):
            now = start + dt.timedelta(seconds=offset)
            self.assertTrue(breaker.allow("codex", now)[0])
            breaker.record_log("codex", sample, run_seconds=20, now=now)
        self.assertEqual(breaker.state("codex")["state"], "open")
        self.assertFalse(breaker.allow("codex", start + dt.timedelta(minutes=1))[0])
        probe_at = start + dt.timedelta(minutes=6)
        self.assertEqual(breaker.allow("codex", probe_at), (True, "half_open probe"))
        self.assertFalse(breaker.allow("codex", probe_at)[0])
        breaker.record_success("codex", probe_at)
        self.assertEqual(breaker.state("codex")["state"], "closed")

    def test_dispatch_holds_lanes_sharing_an_outage_provider(self):
        self.cfg.runner = "codex"
        lanes = {"one": {"cap": 1}, "two": {"cap": 1}, "three": {"cap": 1}}
        self.cfg.raw["lanes"] = lanes
        queue = TicketQueue(self.cfg.state_dir)
        tickets = [queue.create("sample", lane=lane) for lane in lanes]
        sample = json.loads((FIXTURES / "codex-5xx.json").read_text())["log"]

        def failing_runner(_name, _prompt, workdir, _ticket, _pack):
            (workdir / "runner.log").write_text(sample)
            return {"runner": "codex", "returncode": 1, "duration_seconds": 20}

        for _ in range(3):
            result = dispatch.run_once(self.cfg, self.pack, failing_runner)
            self.assertEqual(result["action"], "ran")

        idle = dispatch.run_once(self.cfg, self.pack, failing_runner)
        self.assertEqual(idle["action"], "idle")
        self.assertTrue(set(lanes).issubset(idle["skipped_lanes"]))
        self.assertTrue(all("provider codex" in reason for reason in idle["skipped_lanes"].values()))
        self.assertEqual(len(tickets), 3)

    def test_malformed_provider_state_is_recovered(self):
        breaker = ProviderBreaker(self.cfg.state_dir)
        path = breaker._path("codex")
        path.write_text(json.dumps({"state": "open", "failures": {"bad": "shape"},
                                   "retry_after": "not a timestamp"}))
        self.assertTrue(breaker.allow("codex")[0])
        sample = json.loads((FIXTURES / "codex-5xx.json").read_text())["log"]
        self.assertEqual(breaker.record_log("codex", sample).get("state"), "closed")
