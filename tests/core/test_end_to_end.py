import json
import os
import subprocess
import sys
import unittest

from _base import ROOT, CoreCase
from core import config, dispatch, orchestrator, routines
from core.approvals import ApprovalLedger
from core.provider_breaker import ProviderBreaker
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
        for i in range(4):
            q.create("t%d" % i, lane="default")
        noop = lambda *a, **k: {"runner": "noop"}  # writes no RESULT.json: FAIL
        for _ in range(3):
            self.assertEqual(dispatch.run_once(self.cfg, self.pack, noop)["verdict"], "FAIL")
        r = dispatch.run_once(self.cfg, self.pack, noop)
        self.assertEqual(r["action"], "idle")
        self.assertIn("default", r["skipped_lanes"])

    def test_provider_log_outage_holds_runner_lanes(self):
        q = TicketQueue(self.cfg.state_dir)
        for i in range(4):
            q.create("outage-%d" % i, lane="default")

        def outage(*args):
            workdir = args[2]
            (workdir / "runner.log").write_text("ERROR: unexpected status 503 Service Unavailable\n")
            return {"runner": "codex", "returncode": 1}

        for _ in range(3):
            self.assertEqual(dispatch.run_once(self.cfg, self.pack, outage)["verdict"], "FAIL")
        # The provider breaker itself must be open, not only the outcome breaker.
        state = ProviderBreaker(self.cfg.state_dir).state("codex")
        self.assertEqual(state.get("state"), "open")
        self.assertEqual(state.get("reason"), "outage")
        result = dispatch.run_once(self.cfg, self.pack, outage)
        self.assertEqual(result["action"], "idle")
        self.assertIn("default", result["skipped_lanes"])
        self.assertIn("open until", result["skipped_lanes"]["default"])

    def test_provider_quota_log_holds_lane_after_one_run(self):
        q = TicketQueue(self.cfg.state_dir)
        for i in range(2):
            q.create("quota-%d" % i, lane="default")
        os.environ["AGENTOS_RUNNER"] = "codex"
        self.cfg = config.load(self.tmp)

        def quota(*args):
            (args[2] / "runner.log").write_text("ERROR: You've hit your usage limit. Try again later.\n")
            return {"runner": "codex", "returncode": 1}

        dispatch.run_once(self.cfg, self.pack, quota)
        result = dispatch.run_once(self.cfg, self.pack, quota)
        self.assertEqual(result["action"], "idle")
        self.assertTrue(result["skipped_lanes"]["default"].startswith("provider codex open until"))

    def test_ordinary_task_failures_leave_provider_closed(self):
        q = TicketQueue(self.cfg.state_dir)
        for i in range(3):
            q.create("task-fail-%d" % i, lane="default")

        def task_fail(*args):
            (args[2] / "runner.log").write_text("Traceback (most recent call last):\nValueError: bad input\n")
            return {"runner": "claude", "returncode": 1}

        for _ in range(3):
            dispatch.run_once(self.cfg, self.pack, task_fail)
        self.assertNotEqual(ProviderBreaker(self.cfg.state_dir).state("claude").get("state"), "open")

    def test_success_closes_provider_breaker(self):
        TicketQueue(self.cfg.state_dir).create("ok", lane="default")
        pbr = ProviderBreaker(self.cfg.state_dir)
        pbr.record_failure("claude")

        def ok(*args):
            (args[2] / "runner.log").write_text("done\n")
            return {"runner": "claude", "returncode": 0}

        dispatch.run_once(self.cfg, self.pack, ok)
        self.assertEqual(pbr.state("claude")["state"], "closed")
        self.assertEqual(pbr.state("claude")["failures"], [])

    def test_runner_crash_is_a_failed_outcome(self):
        TicketQueue(self.cfg.state_dir).create("x")
        def boom(*a, **k):
            raise RuntimeError("codex not found on PATH")
        r = dispatch.run_once(self.cfg, self.pack, boom)
        self.assertEqual((r["verdict"], r["state"]), ("FAIL", "failed"))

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
