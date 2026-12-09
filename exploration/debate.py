"""Three isolated, injectable perspectives. No model or live chat dependency."""
from __future__ import annotations
from dataclasses import dataclass

ROLES=("builder", "strategist", "critic")
CONSTRAINTS=("financial", "legal", "technical", "reputation")

@dataclass
class DebateResult:
    passed: bool
    roles: dict
    reasons: list[str]


def run_debate(signal: dict, *, builder, strategist, critic) -> DebateResult:
    """Each provider receives a copy, and role outputs are not shared as mutable objects."""
    import copy
    proof=signal.get("proof")
    roles={}
    b=builder(copy.deepcopy(signal)); roles["builder"]=b
    if not isinstance(b,dict) or not b.get("artifact") or not proof:
        return DebateResult(False,roles,["builder needs a concrete artifact and verified signal proof"])
    s=strategist(copy.deepcopy(signal),copy.deepcopy(b)); roles["strategist"]=s
    if not isinstance(s,dict) or any(type(s.get(k)) is not int or s[k] not in (1,2,3) for k in ("value","effort","delay")):
        return DebateResult(False,roles,["strategist scores must be 1 to 3"])
    c=critic(copy.deepcopy(signal),copy.deepcopy(b),copy.deepcopy(s)); roles["critic"]=c
    if not isinstance(c,dict): return DebateResult(False,roles,["critic output is invalid"])
    reasons=[]
    if not c.get("proof_verified"): reasons.append("critic did not verify proof")
    if not c.get("no_core_conflict"): reasons.append("critic found or did not rule out a core lane conflict")
    checks=c.get("constraints",{})
    if not isinstance(checks,dict):
        return DebateResult(False,roles,["critic constraints are invalid"])
    for check in CONSTRAINTS:
        if checks.get(check) is not True: reasons.append("critic constraint not cleared: "+check)
    return DebateResult(not reasons,roles,reasons)
