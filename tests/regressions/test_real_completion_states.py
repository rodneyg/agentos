"""Incident COS-42 (Nov 22 2026): T-11971 (Instinct apply handoff) wrote "STATUS: SUCCESS / Agent busy.
Zero roles sent" and verify_gate gave it PASS (generic work type, format checks only). Rodney: PASS only
with evidence the intended outcome happened; distinguish COMPLETED, BLOCKED (genuine only), DEFERRED,
FAILED, AWAITING_EXTERNAL. Also: before BLOCKED, run the pre-BLOCKED check (tools/blocker_check.py); a
self-imposed reason (agent busy, AI quota, preferred profile, routing, one tool failure) is DEFERRED.
"""
import json
from _rt import Base, run
import verify_gate as vg
import blocker_check as bc
import attempts


def folder(root, name, result, extra=None):
    d = root / name
    d.mkdir(parents=True)
    (d / "RESULT.md").write_text(result)
    for k, v in (extra or {}).items():
        (d / k).parent.mkdir(parents=True, exist_ok=True)
        (d / k).write_text(v)
    return d


T11971 = ("STATUS: SUCCESS\nAgent busy. Zero roles sent and zero applications submitted by this task. T-11764 remains open.\n\n"
          "## How we verified\n1. Thread read. Evidence: thread-360.json.\n")


class RealCompletion(Base):
    def test_t11971_agent_busy_is_deferred_not_pass(self):
        d = folder(self.home, "T-11971-handoff-instinct-apply-1122-1235", T11971,
                   {"batch.json": json.dumps({"task": "T-11971", "status": "agent busy", "roles": []}),
                    "evidence/report.tsv": "a\tb\n1\t2\n"})
        final, g = vg.final_verdict("SUCCESS", "PASS", d, network=False)
        self.assertEqual(final, "DEFERRED", g)
        self.assertEqual(g["completion_state"], "DEFERRED")
        self.assertEqual(attempts.stage_for("SUCCESS", final), "DEFERRED")

    def test_busy_batch_json_without_words_is_deferred(self):
        d = folder(self.home, "T-1-handoff-dots-apply-x", "STATUS: SUCCESS\nChecked the thread and the ledger; see batch.json for details.\n",
                   {"batch.json": json.dumps({"status": "agent busy", "roles": []})})
        self.assertEqual(vg.assess(d, network=False)["verdict"], "DEFERRED")

    def test_handoff_that_sent_is_awaiting_external(self):
        self.assertEqual(vg.completion_state("PASS", self.home / "T-2-handoff-instinct-apply-x"), "AWAITING_EXTERNAL")
        self.assertEqual(vg.completion_state("PASS", self.home / "T-3-vouch-fix"), "COMPLETED")
        self.assertEqual(vg.completion_state("FAIL", self.home / "T-3-vouch-fix"), "FAILED")

    def test_self_imposed_blocked_becomes_deferred_with_check(self):
        d = folder(self.home, "T-4-patreon-count", "STATUS: BLOCKED\nThe isolated browser profile is not signed in to Patreon.\n")
        final, g = vg.final_verdict("BLOCKED", "PASS", d, network=False)
        self.assertEqual(final, "DEFERRED")
        chk = json.loads((d / "BLOCKER_CHECK.json").read_text())
        for k in ("a_why_preferred_failed", "b_cause", "c_alternatives", "d_other_runner", "e_permanent_fix"):
            self.assertIn(k, chk)
        self.assertEqual(chk["b_cause"], "own-config")
        self.assertTrue(chk["c_alternatives"])

    def test_genuine_blocks_stay_blocked(self):
        for i, why in enumerate(["Greenhouse shows a reCAPTCHA on submit.", "Google asks for a 2FA verification code.",
                                 "Needs Rodney's approval before purchase."]):
            d = folder(self.home, f"T-5{i}-x", f"STATUS: BLOCKED\n{why}\n")
            self.assertEqual(vg.final_verdict("BLOCKED", "PASS", d, network=False)[0], "BLOCKED", why)

    def test_classifier(self):
        self.assertEqual(bc.classify("Codex usage limit until Nov 28")[0], "self-imposed")
        self.assertEqual(bc.classify("Instinct busy on LinkedIn sweep")[1], "agent-busy")
        self.assertEqual(bc.classify("hCaptcha challenge")[0], "genuine")

    def test_real_receipt_work_still_passes(self):
        d = folder(self.home, "T-6-generic-docs", "STATUS: SUCCESS\nUpdated the README section on setup and pushed the change to main.\n")
        self.assertEqual(vg.assess(d, network=False)["verdict"], "PASS")


if __name__ == "__main__":
    run()
