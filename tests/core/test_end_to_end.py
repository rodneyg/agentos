import json
import os
import subprocess
import sys
import unittest

from _base import ROOT, CoreCase
from core import dispatch, orchestrator, routines
from core.approvals import ApprovalLedger
from core.ticketqueue import TicketQueue


class EndToEndTests(CoreCase):
    def test_digest_ticket_runs_to_done_through_gate(self):
        t = routines.new_from_template(self.cfg, self.pack, "github-digest")
        r = dispatch.run_once(self.cfg, self.pack)
        self.assertEqual(r["verdict"], "PASS")
        self.assertEqual(r["state"], "awaiting_approval")
        led = ApprovalLedger(self.cfg.state_dir)
        [item] = led.pending()
        self.assertEqual(list((self.cfg.state_dir / "outbox").glob("*")) if (self.cfg.state_dir / "outbox").exists() else [], [])
        aid = led.approve(item["id"], "tester")
        led.send(item["id"], aid, self.pack)
        dispatch.settle_ticket(self.cfg, t["id"])
        self.assertEqual(TicketQueue(self.cfg.state_dir).get(t["id"])["state"], "done")
        self.assertEqual(len(list((self.cfg.state_dir / "outbox").glob("*.eml"))), 1)

    def test_resource_hold_prevents_launch(self):
        routines.new_from_template(self.cfg, self.pack, "github-digest")
        os.environ["AGENTOS_FAKE_PRESSURE"] = "critical"
        self.assertEqual(dispatch.run_once(self.cfg, self.pack)["action"], "hold")

    def test_failed_runs_open_breaker(self):
        q = TicketQueue(self.cfg.state_dir)
        self.cfg.raw["lanes"] = {"default": {"cap": 4}}
        self.cfg.raw["lanes"] = {"default": {"cap": 4}}
        for i in range(4):
            q.create("t%d" % i, lane="default")
        noop = lambda *a, **k: {"runner": "noop"}  # writes no RESULT.json: FAIL
        for _ in range(3):
            self.assertEqual(dispatch.run_once(self.cfg, self.pack, noop)["verdict"], "FAIL")
        r = dispatch.run_once(self.cfg, self.pack, noop)
        self.assertEqual(r["action"], "idle")
        self.assertIn("default", r["skipped_lanes"])

    def test_runner_crash_is_a_failed_outcome(self):
        TicketQueue(self.cfg.state_dir).create("x")
        def boom(*a, **k):
            raise RuntimeError("codex not found on PATH")
        r = dispatch.run_once(self.cfg, self.pack, boom)
        self.assertEqual((r["verdict"], r["state"]), ("FAIL", "failed"))

    def test_provider_outage_log_replay_opens_breaker(self):
        q = TicketQueue(self.cfg.state_dir)
        self.cfg.raw["lanes"] = {"default": {"cap": 4}}
        for i in range(4):
            q.create("provider-%d" % i, lane="default")

        def outage(*args, **kwargs):
            workdir = args[2]
            (workdir / "runner.log").write_text("ERROR: unexpected status 503 from provider\n")
            return {"runner": "codex", "returncode": 1}

        for _ in range(2):
            result = dispatch.run_once(self.cfg, self.pack, outage)
            self.assertEqual(result["action"], "ran")
            self.assertEqual(result["verdict"], "FAIL")
        result = dispatch.run_once(self.cfg, self.pack, outage)
        state = dispatch.Breaker(self.cfg.state_dir).state("default")
        self.assertEqual(state["state"], "open")
        self.assertEqual(result["action"], "idle")
        self.assertIn("default", result["skipped_lanes"])

    def test_routines_due_once_per_interval(self):
        self.assertEqual(len(routines.tick(self.cfg, self.pack)), 1)
        self.assertEqual(len(routines.tick(self.cfg, self.pack)), 0)

    def test_handoff_snapshot(self):
        routines.new_from_template(self.cfg, self.pack, "github-digest")
        p = orchestrator.write_handoff(self.cfg, self.pack)
        text = p.read_text()
        self.assertIn("Active orchestrator `human`", text)
        self.assertIn("Summarize my GitHub notifications", text)
        self.assertNotIn("\u2014", text)

    def test_cli_quickstart_in_clean_root(self):
        env = dict(os.environ, AGENTOS_ROOT=str(self.tmp))
        cli = [sys.executable, str(ROOT / "agentos")]
        run = lambda *a: subprocess.run(cli + list(a), env=env, capture_output=True, text=True, check=True).stdout
        run("init", "--runner", "mock")
        tid = run("new", "--template", "github-digest").strip()
        out = json.loads(run("run", "--once"))
        self.assertEqual(out["verdict"], "PASS")
        item = out["outbound"][0]["id"]
        aid = run("approve", item, "--by", "tester").strip()
        sent = json.loads(run("send", item, aid))
        self.assertTrue(sent["proof"]["path"].endswith(".eml"))
        self.assertIn('"state": "done"', run("show", tid))


if __name__ == "__main__":
    unittest.main()
