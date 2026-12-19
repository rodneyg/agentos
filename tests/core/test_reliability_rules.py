"""Reliability rules for the AgentOS dispatcher and the user notification path.

1. BLOCKED is not a terminal worker state. Escalation needs path_a, path_b and path_c,
   each executed and recorded.
2. A user-facing message needs a verified artifact token or it is bounced back to the queue.
3. Preflight checks binaries, exposed credits and memory. A high-RAM job preempts lower lanes
   atomically and requeues that work.
4. Only VERIFIED_DONE and NEEDS_HUMAN_KEY reach the user. Queued, retry and load-hold stay
   in dispatch/attempts.tsv.
"""
import json
import os
import unittest
from pathlib import Path
from unittest import mock

from _base import CoreCase
from core import dispatch, notify, util
from core.lanes import open_lanes
from core.notify import log_attempt, verify_artifact
from core.preflight import check_binaries, check_credits, check_memory, preflight
from core.ticketqueue import (
    TERMINAL,
    EscalationError,
    PreemptError,
    TicketQueue,
    validate_escalation,
)


def _blocked_runner(name, prompt, workdir, ticket, pack):
    Path(workdir, "RESULT.json").write_text(json.dumps({
        "status": "BLOCKED",
        "blocker": "missing tool",
        "summary": "could not finish",
    }))
    return {"runner": name}


def _ok_runner(name, prompt, workdir, ticket, pack):
    Path(workdir, "out.txt").write_text("ok")
    Path(workdir, "RESULT.json").write_text(json.dumps({
        "status": "SUCCESS",
        "summary": "finished the job",
        "proof": [{"type": "file", "path": "out.txt"}],
    }))
    return {"runner": name}


def _user_alerts(state_dir):
    folder = Path(state_dir) / "notifications" / "user"
    if not folder.exists():
        return []
    out = []
    for path in sorted(folder.glob("*.json")):
        out.append(json.loads(path.read_text()))
    return out


class NoBlockedTerminalTests(CoreCase):
    def test_blocked_is_not_a_terminal_state(self):
        self.assertNotIn("blocked", TERMINAL)
        q = TicketQueue(self.cfg.state_dir)
        t = q.create("stuck")
        q.transition(t["id"], "running", expect=("queued",))
        with self.assertRaises(ValueError) as caught:
            q.transition(t["id"], "blocked", expect=("running",))
        self.assertIn("BLOCKED cannot be a terminal", str(caught.exception))
        self.assertEqual(q.get(t["id"])["state"], "running")

    def test_escalation_without_three_fallbacks_is_rejected(self):
        q = TicketQueue(self.cfg.state_dir)
        t = q.create("stuck")
        q.transition(t["id"], "running", expect=("queued",))
        partial = [
            {"path": "path_a", "executed": True, "result": {"outcome": "failed"}},
            {"path": "path_b", "executed": True, "result": {"outcome": "failed"}},
        ]
        with self.assertRaises(EscalationError):
            q.transition(t["id"], "needs_human", expect=("running",), fallback_attempts=partial)
        self.assertEqual(q.get(t["id"])["state"], "running")
        marked_not_run = [
            {"path": "path_a", "executed": False, "result": {"outcome": "failed"}},
            {"path": "path_b", "executed": True, "result": {"outcome": "failed"}},
            {"path": "path_c", "executed": True, "result": {"outcome": "failed"}},
        ]
        with self.assertRaises(EscalationError):
            validate_escalation({"fallback_attempts": marked_not_run})

    def test_dispatcher_runs_three_fallbacks_before_escalation(self):
        calls = []

        def fail(name):
            def fn(ctx):
                calls.append(name)
                self.assertIn("workdir", ctx)
                return {"outcome": "failed", "detail": name}
            return fn

        q = TicketQueue(self.cfg.state_dir)
        t = q.create("stuck")
        paths = (("path_a", fail("path_a")), ("path_b", fail("path_b")), ("path_c", fail("path_c")))
        result = dispatch.run_once(self.cfg, self.pack, _blocked_runner, fallbacks=paths)
        self.assertEqual(calls, ["path_a", "path_b", "path_c"])
        self.assertEqual(result["state"], "needs_human")
        saved = q.get(t["id"])
        self.assertEqual(saved["state"], "needs_human")
        self.assertEqual([a["path"] for a in saved["fallback_attempts"]], ["path_a", "path_b", "path_c"])
        self.assertTrue(all(a["executed"] is True and "outcome" in a["result"] for a in saved["fallback_attempts"]))
        alerts = [item["alert"] for item in _user_alerts(self.cfg.state_dir)]
        self.assertEqual(alerts, ["NEEDS_HUMAN_KEY"])

    def test_default_fallback_functions_execute_on_a_blocked_result(self):
        seen = {"n": 0}

        def runner(name, prompt, workdir, ticket, pack):
            seen["n"] += 1
            return _blocked_runner(name, prompt, workdir, ticket, pack)

        q = TicketQueue(self.cfg.state_dir)
        t = q.create("stuck")
        result = dispatch.run_once(self.cfg, self.pack, runner)
        self.assertGreaterEqual(seen["n"], 2)  # first run, then path_b retries the runner
        self.assertEqual(result["state"], "needs_human")
        saved = q.get(t["id"])
        self.assertEqual([a["path"] for a in saved["fallback_attempts"]], ["path_a", "path_b", "path_c"])
        self.assertTrue(all(a["result"]["outcome"] == "failed" for a in saved["fallback_attempts"]))


class ProofGateTests(CoreCase):
    def test_tokenless_message_is_bounced_not_sent(self):
        result = notify.notify(self.cfg.state_dir, "VERIFIED_DONE", "job finished", artifact=None)
        self.assertFalse(result["delivered"])
        self.assertTrue(result["bounced_ticket"])
        self.assertEqual(_user_alerts(self.cfg.state_dir), [])
        queued = TicketQueue(self.cfg.state_dir).by_state("queued")
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["kind"], "bounced_notification")
        self.assertIn("missing artifact", queued[0]["meta"]["reason"])

    def test_bad_tokens_bounce_and_good_tokens_verify(self):
        bounced = notify.notify(self.cfg.state_dir, "VERIFIED_DONE", "nope",
                                artifact={"type": "sha", "value": "not-a-sha"})
        self.assertFalse(bounced["delivered"])
        self.assertIn("sha", bounced["reason"])

        proof = self.cfg.state_dir / "proof.txt"
        proof.write_text("hello")
        wrong = notify.notify(self.cfg.state_dir, "VERIFIED_DONE", "size",
                              artifact={"type": "file", "path": str(proof), "size": 1})
        self.assertFalse(wrong["delivered"])
        self.assertIn("size", wrong["reason"])
        missing = notify.notify(self.cfg.state_dir, "VERIFIED_DONE", "gone",
                                artifact={"type": "file", "path": str(self.cfg.state_dir / "missing.txt"), "size": 3})
        self.assertFalse(missing["delivered"])

        self.assertFalse(verify_artifact({"type": "http", "status": 99})[0])
        self.assertFalse(verify_artifact({"type": "http", "status": True})[0])
        self.assertFalse(verify_artifact({"type": "gmail", "id": "short"})[0])
        self.assertFalse(verify_artifact({"type": "tests", "passed": -1})[0])
        self.assertFalse(verify_artifact({"type": "tests", "passed": "3"})[0])

        sha = notify.notify(self.cfg.state_dir, "VERIFIED_DONE", "sha",
                            artifact={"type": "sha", "value": "abc1234"})
        counts = notify.notify(self.cfg.state_dir, "VERIFIED_DONE", "tests",
                               artifact={"type": "tests", "passed": 3})
        http = notify.notify(self.cfg.state_dir, "VERIFIED_DONE", "http",
                             artifact={"type": "http", "status": 204})
        gmail = notify.notify(self.cfg.state_dir, "VERIFIED_DONE", "gmail",
                              artifact={"type": "gmail", "id": "18c5e8a1b2d3e4f5"})
        filed = notify.notify(self.cfg.state_dir, "VERIFIED_DONE", "file",
                              artifact={"type": "file", "path": str(proof), "size": proof.stat().st_size})
        for item in (sha, counts, http, gmail, filed):
            self.assertTrue(item["delivered"], item)
            self.assertTrue(Path(item["path"]).is_file())
        alerts = {item["alert"] for item in _user_alerts(self.cfg.state_dir)}
        self.assertEqual(alerts, {"VERIFIED_DONE"})


class PreflightPreemptTests(CoreCase):
    def test_binary_permissions_and_exposed_credits(self):
        self.assertTrue(any("missing" in r for r in check_binaries(["agentos-missing-bin-xyz"])))
        tool_dir = self.tmp / "bin"
        tool_dir.mkdir()
        tool = tool_dir / "agentos-nofile-tool"
        tool.write_text("#!/bin/sh\necho hi\n")
        os.chmod(tool, 0o644)
        old = os.environ.get("PATH", "")
        os.environ["PATH"] = str(tool_dir) + os.pathsep + old
        try:
            reasons = check_binaries(["agentos-nofile-tool"])
        finally:
            os.environ["PATH"] = old
        self.assertTrue(any("not executable" in r for r in reasons), reasons)
        os.chmod(tool, 0o755)
        os.environ["PATH"] = str(tool_dir) + os.pathsep + old
        try:
            self.assertEqual(check_binaries(["agentos-nofile-tool"]), [])
        finally:
            os.environ["PATH"] = old

        self.assertEqual(check_credits("silentprov", 1), [])
        os.environ["AGENTOS_CREDIT_OPENAI"] = "0.25"
        try:
            low = check_credits("openai", 1)
            self.assertTrue(low and "under" in low[0])
            os.environ["AGENTOS_CREDIT_OPENAI"] = "5"
            self.assertEqual(check_credits("openai", 1), [])
        finally:
            os.environ.pop("AGENTOS_CREDIT_OPENAI", None)

        os.environ["AGENTOS_FAKE_RAM_MB"] = "100"
        self.assertTrue(any(r.startswith("ram ") for r in check_memory(4096)))
        os.environ["AGENTOS_FAKE_SWAP_TOTAL_MB"] = "512"
        os.environ["AGENTOS_FAKE_SWAP_FREE_MB"] = "10"
        try:
            self.assertTrue(any(r.startswith("swap ") for r in check_memory(64, 128)))
        finally:
            os.environ.pop("AGENTOS_FAKE_SWAP_TOTAL_MB", None)
            os.environ.pop("AGENTOS_FAKE_SWAP_FREE_MB", None)

        ticket = {"lane": "default", "meta": {"tools": ["agentos-missing-bin-xyz"], "provider": "silentprov"}}
        report = preflight(ticket, {})
        self.assertFalse(report["ok"])
        self.assertFalse(report["memory_only"])

    def test_preflight_failure_does_not_run_the_job_or_alert_the_user(self):
        called = {"n": 0}

        def runner(*args, **kwargs):
            called["n"] += 1
            return {}

        TicketQueue(self.cfg.state_dir).create("needs git", meta={"tools": ["agentos-missing-bin-xyz"]})
        result = dispatch.run_once(self.cfg, self.pack, runner)
        self.assertEqual(result["action"], "preflight_failed")
        self.assertEqual(called["n"], 0)
        self.assertEqual(_user_alerts(self.cfg.state_dir), [])
        text = (self.cfg.state_dir / "dispatch" / "attempts.tsv").read_text()
        self.assertIn("preflight", text)

    def test_high_ram_preemption_requeues_lower_work_and_runs(self):
        os.environ["AGENTOS_FAKE_LOAD"] = "30"
        os.environ["AGENTOS_FAKE_RAM_MB"] = "100"
        self.cfg.raw["lanes"] = {
            "background": {"cap": 2, "priority": 1},
            "heavy": {"cap": 1, "priority": 10, "high_ram": True},
        }
        q = TicketQueue(self.cfg.state_dir)
        low = q.create("background job", lane="background")
        q.claim_next({"background"})
        high = q.create("heavy job", lane="heavy", meta={"high_ram": True, "ram_mb": 4096})
        result = dispatch.run_once(self.cfg, self.pack, _ok_runner)
        self.assertEqual(result["action"], "ran")
        self.assertEqual(result["preempted"], [low["id"]])
        requeued = q.get(low["id"])
        self.assertEqual(requeued["state"], "queued")
        self.assertEqual(requeued["attempts"], 1)
        self.assertIn("preempted for heavy", requeued["history"][-1]["reason"])
        self.assertEqual(q.get(high["id"])["state"], "done")
        alerts = [item["alert"] for item in _user_alerts(self.cfg.state_dir)]
        self.assertEqual(alerts, ["VERIFIED_DONE"])
        self.assertNotIn("load_hold", alerts)

    def test_high_ram_defers_when_nothing_can_be_preempted(self):
        os.environ["AGENTOS_FAKE_LOAD"] = "30"
        os.environ["AGENTOS_FAKE_RAM_MB"] = "100"
        self.cfg.raw["lanes"] = {"heavy": {"cap": 1, "priority": 10, "high_ram": True}}
        q = TicketQueue(self.cfg.state_dir)
        high = q.create("heavy job", lane="heavy", meta={"high_ram": True, "ram_mb": 4096})
        result = dispatch.run_once(self.cfg, self.pack, _ok_runner)
        self.assertEqual(result["action"], "hold")
        self.assertEqual(q.get(high["id"])["state"], "queued")
        self.assertEqual(q.get(high["id"])["attempts"], 0)
        self.assertEqual(_user_alerts(self.cfg.state_dir), [])
        self.assertIn("load_hold", (self.cfg.state_dir / "dispatch" / "attempts.tsv").read_text())

    def test_preemption_rolls_back_instead_of_stopping_halfway(self):
        q = TicketQueue(self.cfg.state_dir)
        first = q.create("a", lane="background")
        second = q.create("b", lane="background")
        self.assertIsNotNone(q.claim_next({"background"}))
        self.assertIsNotNone(q.claim_next({"background"}))
        real = util.write_json
        calls = {"n": 0}

        def flaky(path, data):
            calls["n"] += 1
            if calls["n"] == 2:
                raise OSError("injected write failure")
            real(path, data)

        lanes = {"background": {"priority": 1}, "heavy": {"priority": 10}}
        with mock.patch("core.ticketqueue.util.write_json", flaky):
            with self.assertRaises(PreemptError):
                q.preempt_lanes(lanes, "heavy")
        self.assertEqual(q.get(first["id"])["state"], "running")
        self.assertEqual(q.get(second["id"])["state"], "running")
        holds = self.cfg.state_dir / "lane_holds"
        paused = list(holds.glob("*.paused")) if holds.exists() else []
        self.assertEqual(paused, [])

    def test_preempt_leaves_higher_priority_work_running(self):
        q = TicketQueue(self.cfg.state_dir)
        low = q.create("low", lane="background")
        peer = q.create("peer", lane="critical")
        self.assertEqual(q.claim_next({"background"})["id"], low["id"])
        self.assertEqual(q.claim_next({"critical"})["id"], peer["id"])
        lanes = {
            "background": {"priority": 1},
            "critical": {"priority": 50},
            "heavy": {"priority": 10},
        }
        out = q.preempt_lanes(lanes, "heavy")
        self.assertEqual(out["requeued"], [low["id"]])
        self.assertEqual(q.get(low["id"])["state"], "queued")
        self.assertEqual(q.get(low["id"])["attempts"], 1)
        self.assertEqual(q.get(peer["id"])["state"], "running")
        self.assertTrue((self.cfg.state_dir / "lane_holds" / "background.paused").is_file())
        paused = {"background"}
        self.assertNotIn("background", open_lanes(lanes, [q.get(peer["id"])], 4, paused=paused))


class UserAlertTests(CoreCase):
    def test_retry_queued_and_load_hold_never_reach_the_user(self):
        for state in ("queued", "retry", "load_hold", "load-hold"):
            result = notify.notify(self.cfg.state_dir, state, "internal %s" % state, ticket="T-local")
            self.assertFalse(result["delivered"])
            self.assertIsNone(result["user_path"])
        text = (self.cfg.state_dir / "dispatch" / "attempts.tsv").read_text()
        for state in ("queued", "retry", "load_hold"):
            self.assertIn("\t%s\t" % state, text)
        self.assertFalse((self.cfg.state_dir / "notifications" / "user").exists())

    def test_needs_human_key_requires_rule_one(self):
        with self.assertRaises(EscalationError):
            notify.notify(self.cfg.state_dir, "NEEDS_HUMAN_KEY", "need a key",
                          artifact={"type": "http", "status": 401}, ticket={"id": "T-1"})
        self.assertEqual(_user_alerts(self.cfg.state_dir), [])
        self.assertEqual(TicketQueue(self.cfg.state_dir).all(), [])

        attempts = [
            {"path": "path_a", "executed": True, "result": {"outcome": "failed"}},
            {"path": "path_b", "executed": True, "result": {"outcome": "failed"}},
            {"path": "path_c", "executed": True, "result": {"outcome": "failed"}},
        ]
        missing = notify.notify(self.cfg.state_dir, "NEEDS_HUMAN_KEY", "need a key",
                                artifact=None, ticket={"id": "T-1", "fallback_attempts": attempts})
        self.assertFalse(missing["delivered"])
        self.assertTrue(missing["bounced_ticket"])
        delivered = notify.notify(
            self.cfg.state_dir, "NEEDS_HUMAN_KEY", "need a key",
            artifact={"type": "http", "status": 401},
            ticket={"id": "T-1", "fallback_attempts": attempts},
        )
        self.assertTrue(delivered["delivered"])
        self.assertEqual(_user_alerts(self.cfg.state_dir)[0]["alert"], "NEEDS_HUMAN_KEY")

    def test_resource_hold_is_logged_and_not_sent(self):
        os.environ["AGENTOS_FAKE_PRESSURE"] = "critical"
        TicketQueue(self.cfg.state_dir).create("ordinary")
        result = dispatch.run_once(self.cfg, self.pack)
        self.assertEqual(result["action"], "hold")
        self.assertEqual(_user_alerts(self.cfg.state_dir), [])
        text = (self.cfg.state_dir / "dispatch" / "attempts.tsv").read_text()
        self.assertIn("load_hold", text)
        log_attempt(self.cfg.state_dir, "T-z", "retry", "again")
        self.assertIn("retry", (self.cfg.state_dir / "dispatch" / "attempts.tsv").read_text())
        self.assertEqual(_user_alerts(self.cfg.state_dir), [])


if __name__ == "__main__":
    unittest.main()
