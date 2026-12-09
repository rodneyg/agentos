"""Fail-closed adapters for core approval and outbound safety gates."""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path

REQUIRED_GATES=("link_registry_34", "thread_cooldown_72h", "silent_cold_lead_bump_max_1", "no_generic_inboxes")
GENERIC_LOCALPARTS={"support","info","help","contact","hello","sales","admin","team"}

@dataclass
class GateSet:
    checks: dict
    def check(self, item):
        missing=[name for name in REQUIRED_GATES if name not in self.checks]
        if missing: return ["missing safety gate: "+", ".join(missing)]
        out=[]
        for name in REQUIRED_GATES:
            try: passed=bool(self.checks[name](item))
            except Exception: passed=False
            if not passed: out.append("safety gate failed: "+name)
        addr=str(item.get("to", ""))
        if "@" in addr and addr.split("@",1)[0].lower().split("+",1)[0] in GENERIC_LOCALPARTS:
            out.append("generic support inbox is prohibited")
        return out


def stage_draft(approval_ledger, gates: GateSet, ticket_id, item):
    reasons=gates.check(item)
    if reasons: raise ValueError("draft blocked by safety gates: "+"; ".join(reasons))
    return approval_ledger.stage(ticket_id, item)

def stage_bet(approval_ledger, gates: GateSet, ticket_id, bet, debate_result):
    """Stage a bet only after all debate roles and shared safety gates pass."""
    if not getattr(debate_result, "passed", False):
        raise ValueError("bet did not pass the three-role debate")
    item=dict(bet)
    item["status"]="draft"
    return stage_draft(approval_ledger, gates, ticket_id, item)
