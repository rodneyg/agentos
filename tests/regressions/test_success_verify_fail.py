"""Incident class: a runner wrote STATUS: SUCCESS but VERIFY failed, and the task was reported done
(Rodney t813u/t815u, Nov 20 10:52 AM ET attempt lifecycle).
Guard: finish() records verdict FAIL with the claimed status, and the attempt is requeued (not done).
"""
from _rt import Base, dispatch_harness, make_task, run


class SuccessButVerifyFails(Base):
    def test_success_claim_with_failing_verify_is_fail(self):
        mod, events, launched, real = dispatch_harness(self.queue, self.home)
        folder = make_task(self.home, "T-6401", "claims-success", result="STATUS: SUCCESS\nAll done.\n")
        (folder / "VERIFY.sh").write_text("#!/bin/bash\necho missing proof\nexit 1\n")
        mod.append(mod.LEDGER, ["T-6401", str(folder), mod.stamp(), "1"])
        real["verify"](mod.rows(mod.LEDGER), 0)
        row = [r for r in mod.rows(mod.OUTCOMES) if r and r[0] == "T-6401"]
        self.assertEqual(len(row), 1)
        self.assertEqual(row[0][3], "SUCCESS")
        self.assertEqual(row[0][-1], "FAIL", "verdict must follow VERIFY, not the runner's claim")
        self.assertIn("VERDICT: FAIL", (mod.CLAIMED / "T-6401" / "verified.md").read_text())
        self.assertTrue(any(e[1] == "dispatch-attempt-stage" and "VERIFIED" not in e[2].split()[:1] for e in events))


if __name__ == "__main__":
    run()
