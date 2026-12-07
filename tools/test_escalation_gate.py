#!/usr/bin/env python3
"""Tests for tools/escalation_gate.py and its wiring (needs_rodney_guard, slack_post, slack_rate, send_text, attempts,
self_recovery, refresh_waiting_on_rodney). Throwaway queue; nothing reaches Rodney."""
import json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
os.environ["AQ_ESCALATION_GATE"] = "1"
os.environ["AQ_SLACK_NOTIFY"] = "0"
import escalation_gate as eg  # noqa: E402
import needs_rodney_guard as nrg  # noqa: E402

STEP = "App Store Connect review submissions page shows the Apple ID sign-in wall in both Chromes"
ASK = "Approve the Apple ID 2FA prompt on your phone so I can read the rejection reason."


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.q = Path(self.tmp.name)
        (self.q / "state").mkdir()
        (self.q / "dispatch").mkdir()
        self.log = self.q / "state" / "ev.log"
        self.log.write_text("chrome: 403 signed out of App Store Connect\n")
        self._old = os.environ.get("SLACK_OUTBOX_DIR")
        os.environ["SLACK_OUTBOX_DIR"] = str(self.q / "state")

    def tearDown(self):
        if self._old is None:
            os.environ.pop("SLACK_OUTBOX_DIR", None)
        else:
            os.environ["SLACK_OUTBOX_DIR"] = self._old
        self.tmp.cleanup()

    def fb(self, tools=("codex", "regular_chrome", "lastpass", "connectors", "grok_bot_box_browser"), result="failed", ev=None):
        return [{"tool": t, "result": result, "evidence": str(self.log) if ev is None else ev} for t in tools]


class EvaluateTest(Base):
    def test_missing_failing_step_rejected(self):
        for step in ("", "blocked", "needs Rodney", "stuck"):
            self.assertEqual(eg.evaluate({"failing_step": step, "fallbacks_tried": self.fb()}, self.q).reason, "failing_step_missing")

    def test_no_fallbacks_rejected_and_lists_missing(self):
        v = eg.evaluate({"failing_step": STEP}, self.q)
        self.assertFalse(v.allowed)
        self.assertEqual(v.reason, "fallbacks_unproven")
        for t in ("codex", "regular_chrome", "lastpass", "grok_bot_box_browser"):
            self.assertIn(t, v.missing)

    def test_all_fallbacks_with_evidence_allowed(self):
        self.assertTrue(eg.evaluate({"failing_step": STEP, "fallbacks_tried": self.fb()}, self.q).allowed)

    def test_partial_fallbacks_rejected(self):
        v = eg.evaluate({"failing_step": STEP, "fallbacks_tried": self.fb(("codex", "connectors"))}, self.q)
        self.assertFalse(v.allowed)
        self.assertEqual(sorted(v.missing), ["grok_bot_box_browser", "lastpass", "regular_chrome"])

    def test_evidence_must_exist_or_be_url_or_error(self):
        for ev in ("/nonexistent/path.log", "it did not work", ""):
            v = eg.evaluate({"failing_step": STEP, "fallbacks_tried": self.fb(ev=ev)}, self.q)
            self.assertFalse(v.allowed, ev)
        self.assertTrue(eg.evaluate({"failing_step": STEP, "fallbacks_tried": self.fb(ev="https://example.com/run/123")}, self.q).allowed)
        self.assertTrue(eg.evaluate({"failing_step": STEP, "fallbacks_tried": self.fb(ev="HTTP 403 Forbidden from appstoreconnect.apple.com")}, self.q).allowed)

    def test_not_viable_needs_reason_and_codex_needs_outage(self):
        fb = self.fb(("regular_chrome", "lastpass", "connectors", "grok_bot_box_browser")) + [{"tool": "codex", "result": "not_viable", "evidence": "Codex works fine"}]
        self.assertFalse(eg.evaluate({"failing_step": STEP, "fallbacks_tried": fb}, self.q).allowed)
        fb[-1]["evidence"] = "Codex usage limit reached until 3 PM, quota alert open"
        self.assertTrue(eg.evaluate({"failing_step": STEP, "fallbacks_tried": fb}, self.q).allowed)
        fb2 = self.fb(("codex", "regular_chrome", "lastpass", "connectors")) + [{"tool": "grok_bot_box_browser", "result": "not_viable", "evidence": "x"}]
        self.assertFalse(eg.evaluate({"failing_step": STEP, "fallbacks_tried": fb2}, self.q).allowed)

    def test_non_web_step_needs_codex_and_two_tools(self):
        step = "Linear bulk import script exits with a duplicate key error at row 731"
        self.assertEqual(eg.required_tools(step), ["codex", "connectors"])
        self.assertFalse(eg.evaluate({"failing_step": step, "fallbacks_tried": self.fb(("codex",))}, self.q).allowed)
        self.assertTrue(eg.evaluate({"failing_step": step, "fallbacks_tried": self.fb(("codex", "connectors"))}, self.q).allowed)

    def test_human_only_with_reason_allowed(self):
        for kind in ("2fa_device", "deletion", "legal_identity"):
            v = eg.evaluate({"failing_step": STEP, "human_only": {"kind": kind, "reason": "Apple ID 2FA code goes to his phone only"}}, self.q)
            self.assertTrue(v.allowed, kind)
            self.assertEqual(v.human_only, kind)

    def test_human_only_needs_reason_valid_kind_and_spend_amount(self):
        self.assertFalse(eg.evaluate({"failing_step": STEP, "human_only": {"kind": "2fa_device", "reason": "no"}}, self.q).allowed)
        self.assertFalse(eg.evaluate({"failing_step": STEP, "human_only": {"kind": "just_because", "reason": "long enough reason here"}}, self.q).allowed)
        self.assertFalse(eg.evaluate({"failing_step": STEP, "human_only": {"kind": "spend_over_25", "reason": "buying a thing now", "amount": 20}}, self.q).allowed)
        self.assertTrue(eg.evaluate({"failing_step": STEP, "human_only": {"kind": "spend_over_25", "reason": "annual plan purchase needs his card", "amount": 99}}, self.q).allowed)

    def test_ledger_entries_count(self):
        for e in self.fb():
            eg.record_fallback(self.q, "T-77", e["tool"], e["result"], e["evidence"])
        self.assertTrue(eg.evaluate({"failing_step": STEP}, self.q, task="T-77").allowed)

    def test_reroute_cap_lets_one_through_unproven(self):
        for _ in range(eg.REROUTE_CAP):
            self.assertFalse(eg.decide({"failing_step": STEP}, self.q, task="T-5").allowed)
        v = eg.decide({"failing_step": STEP}, self.q, task="T-5")
        self.assertTrue(v.allowed and v.unproven)


class WiringTest(Base):
    def test_append_ask_blocks_bad_allows_good_and_reroutes(self):
        t = self.q / "ready" / "T-9001-x"; t.mkdir(parents=True)
        (t / "LANE").write_text("headless\n"); (t / "TASK.md").write_text("# read Apple's reason\n")
        bad = nrg.append_ask(ASK, context="https://appstoreconnect.apple.com/login", task="T-9001", agent="t", queue=self.q)
        self.assertEqual(bad["status"], "gate_rejected")
        self.assertFalse(bad["wrote"])
        self.assertFalse((self.q / "needs-rodney.tsv").exists())
        self.assertEqual(bad["reroute"]["mode"], "handoff")
        self.assertTrue((t / "ESCALATION_REROUTE.md").exists())
        self.assertTrue((t / "HANDOFF.json").exists())
        good = nrg.append_ask(ASK,
                              context="https://appstoreconnect.apple.com/login", task="T-9002", agent="t", queue=self.q,
                              escalation={"failing_step": STEP, "fallbacks_tried": self.fb()})
        self.assertTrue(good["wrote"], good)

    def test_gate_alert_rejects_ask_without_proof(self):
        d = nrg.gate_alert("AGENT-QUESTION", ASK + " https://appstoreconnect.apple.com/login", queue=self.q)
        self.assertFalse(d.allowed)

    def test_slack_post_blocks_handback_text_not_system_text(self):
        import slack_post
        with self.assertRaises(slack_post.SlackPostError) as cm:
            slack_post.post("needs-rodney", "Please sign in to App Store Connect for me.", env_path=self.q / "none.env", _flush=False)
        self.assertIn("escalation-gate", str(cm.exception))
        # system status text is not a handback: it gets past the gate (and then fails on the missing webhook, not the gate)
        with self.assertRaises(slack_post.SlackPostError) as cm2:
            slack_post.post("needs-rodney", "Health sweep: 3 lanes idle, backup ok.", env_path=self.q / "none.env", _flush=False)
        self.assertNotIn("escalation-gate", str(cm2.exception))

    def test_slack_rate_enqueue_drops_uncleared_handback(self):
        import slack_rate
        n = slack_rate.enqueue_items(self.q, "needs-rodney", [
            {"id": "a", "kind": "text", "text": "You need to approve the new Apple agreement in App Store Connect."},
            {"id": "b", "kind": "text", "text": "Health sweep: backup ok."}])
        self.assertEqual(n, 1)

    def test_send_text_refuses_handback_to_rodney(self):
        r = subprocess.run([sys.executable, str(TOOLS / "send_text.py"), "--to", "rodney", "--dry-run", "--message",
                            "Please sign in to App Store Connect when you can."], capture_output=True, text=True,
                           env={**os.environ, "AGENT_QUEUE": str(self.q)})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("escalation gate", r.stdout + r.stderr)

    def test_imsg_send_refuses_handback_text(self):
        f = self.q / "m.txt"; f.write_text("Please approve the Apple ID prompt on your phone.")
        r = subprocess.run([sys.executable, str(TOOLS / "escalation_gate.py"), "--queue", str(self.q), "text-check", "--body-file", str(f)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stdout)
        f.write_text("ALERT DEAD: dispatcher stopped 12 minutes ago.")
        r = subprocess.run([sys.executable, str(TOOLS / "escalation_gate.py"), "--queue", str(self.q), "text-check", "--body-file", str(f)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_attempts_needs_attention_reroutes_without_proof(self):
        import attempts
        d = self.q / "running" / "T-9003-fail"; d.mkdir(parents=True)
        (d / "LANE").write_text("headless\n"); (d / "TASK.md").write_text("# do thing\n")
        entry = {"attempt": 3, "stage": "RUN_FAILED", "cause": "run ended BLOCKED", "lane": "headless", "verify_log": "attempt-3/verify.log"}
        called = {}
        orig = attempts.requeue
        attempts.requeue = lambda q, directory, e: called.setdefault("requeued", True)
        try:
            out = attempts.needs_attention(self.q, d, entry)
        finally:
            attempts.requeue = orig
        self.assertEqual(out, "REQUEUED")
        self.assertTrue(called.get("requeued"))
        self.assertFalse((d / "NEEDS_ATTENTION").exists())
        self.assertTrue((d / "ESCALATION_REROUTE.md").exists())

    def test_attempts_needs_attention_passes_with_attached_proof(self):
        import attempts
        d = self.q / "running" / "T-9004-ok"; d.mkdir(parents=True)
        (d / "LANE").write_text("headless\n")
        proof = {"failing_step": "Linear import exits with a duplicate key error at row 731 in the import log",
                 "fallbacks_tried": self.fb(("codex", "connectors"))}
        (d / "ESCALATION.json").write_text(json.dumps(proof))
        entry = {"attempt": 3, "stage": "RUN_FAILED", "cause": "dup key", "lane": "headless", "verify_log": "x"}
        self.assertEqual(attempts.needs_attention(self.q, d, entry), "NEEDS_ATTENTION")
        self.assertTrue((d / "NEEDS_ATTENTION").exists())

    def test_waiting_list_hides_item_without_proof(self):
        ok, why = eg.waiting_item_ok(self.q, {"id": "new-1", "rodney_must_do": "Sign in to App Store Connect", "source": "mini-tab"})
        self.assertFalse(ok)
        ok, _ = eg.waiting_item_ok(self.q, {"id": "new-2", "rodney_must_do": "Sign in", "failing_step": STEP, "fallbacks_tried": self.fb()})
        self.assertTrue(ok)
        ok, _ = eg.waiting_item_ok(self.q, {"id": "m", "manual": True})
        self.assertTrue(ok)


if __name__ == "__main__":
    unittest.main(verbosity=1)
