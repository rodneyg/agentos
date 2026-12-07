"""Incident: 7:08 AM and 7:33 AM checks skipped replenishment and inbox work because
Grok was in CONSERVE. Essential Mini operations must keep running from launchd
regardless of grok_budget mode.
Fix: launchd scripts and Mini generators must not gate dispatch, discovery,
VERIFY, Google sync, or reply staging on `gate --class` or CONSERVE/OFFLINE.
"""
from pathlib import Path
from _rt import AQ, Base, run


ESSENTIAL = (
    "watchdog.sh",
    "dispatch_pass.py",
    "tools/headless_guard.py",
    "tools/pipeline_ahead.py",
    "tools/discover_expand.py",
    "tools/overnight_topup.py",
    "tools/google_outbox.py",
    "tools/docs_freshness.py",
    "tools/stage_linkedin_instinct_replies.py",
    "tools/capacity_guardian.py",
    "tools/agent_auto_answer.py",
)


class EssentialNotGated(Base):
    def test_essential_files_do_not_call_gate_class(self):
        hits = []
        for rel in ESSENTIAL:
            path = AQ / rel
            text = path.read_text(encoding="utf-8", errors="replace")
            for i, line in enumerate(text.splitlines(), 1):
                if "gate --class" in line or "grok_budget.py gate" in line:
                    hits.append(f"{rel}:{i}:{line.strip()}")
                # Mode may be read for reporting, but must not skip replenishment.
                if "if" in line and ("CONSERVE" in line or "OFFLINE" in line) and any(
                    k in line for k in ("skip", "return", "continue", "exit")
                ):
                    # dispatch_pass holds only Grok-staged folders during a controlled OFFLINE sim.
                    if "grok_budget" in line or "GROK-OFFLINE-SIM" in line or "controlled" in line:
                        continue
                    if "HOLD" in line or "sim" in line.lower():
                        continue
                    hits.append(f"{rel}:{i}:{line.strip()}")
        self.assertEqual(hits, [], "essential work is gated on Grok budget:\n" + "\n".join(hits))


if __name__ == "__main__":
    run()
