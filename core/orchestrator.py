"""Orchestrator registry and handoff snapshot.

The orchestrator is whichever model or bot decides what goes in the queue and approves routing.
Core keeps it swappable: agentos.json lists candidates and one active_orchestrator, and
write_handoff() renders a plain-markdown snapshot any of them can read to pick up the system.

agentos.json:
  "orchestrators": {"codex": {"kind": "cli", "cmd": ["codex", "exec", "{prompt}"]},
                    "claude": {"kind": "cli", "cmd": ["claude", "-p", "{prompt}"]},
                    "human": {"kind": "manual"}},
  "active_orchestrator": "human"
"""
from __future__ import annotations

from pathlib import Path

from . import util
from .approvals import ApprovalLedger
from .breaker import Breaker
from .lanes import resource_hold
from .ticketqueue import STATES, TicketQueue

DEFAULT_REGISTRY = {"human": {"kind": "manual", "note": "a person runs ./agentos by hand"}}


def registry(cfg) -> dict:
    return dict(cfg.raw.get("orchestrators") or DEFAULT_REGISTRY)


def active(cfg) -> str:
    reg = registry(cfg)
    name = cfg.raw.get("active_orchestrator") or next(iter(reg))
    if name not in reg:
        raise ValueError("active_orchestrator %r is not in the registry" % name)
    return name


def snapshot(cfg, pack) -> dict:
    q = TicketQueue(cfg.state_dir)
    tickets = q.all()
    counts = {s: sum(1 for t in tickets if t["state"] == s) for s in STATES}
    br = Breaker(cfg.state_dir)
    lanes = sorted(set(pack.lanes) | {t["lane"] for t in tickets} | {"default"})
    return {
        "generated": util.iso(),
        "pack": pack.name,
        "active_orchestrator": active(cfg),
        "orchestrators": sorted(registry(cfg)),
        "counts": counts,
        "open": [{"id": t["id"], "title": t["title"], "lane": t["lane"], "state": t["state"]}
                 for t in tickets if t["state"] in ("queued", "running", "awaiting_approval")],
        "pending_approvals": [{"id": r["id"], "ticket": r["ticket"], "to": r["item"].get("to"),
                               "subject": r["item"].get("subject"), "blocked": r["block_reasons"]}
                              for r in ApprovalLedger(cfg.state_dir).pending()],
        "breakers": {l: br.state(l)["state"] for l in lanes},
        "resource_hold": resource_hold(cfg.raw.get("resource_hold", {})),
        "rules": pack.data.get("handoff_rules", []),
        "deadlines": pack.data.get("deadlines", []),
    }


def render(s: dict) -> str:
    L = ["# AgentOS handoff", "",
         "Generated %s. Pack `%s`. Active orchestrator `%s` (registry: %s)." % (
             s["generated"], s["pack"], s["active_orchestrator"], ", ".join(s["orchestrators"])), "",
         "## Queue", ""]
    L += ["- %s: %d" % (k, v) for k, v in s["counts"].items()]
    L += ["", "## Open tickets", ""]
    L += ["- %s [%s, %s] %s" % (t["id"], t["lane"], t["state"], t["title"]) for t in s["open"]] or ["- none"]
    L += ["", "## Waiting on a human approval", ""]
    L += ["- %s for %s: %s%s" % (a["id"], a["to"], a["subject"],
                                 " (BLOCKED: %s)" % "; ".join(a["blocked"]) if a["blocked"] else "")
          for a in s["pending_approvals"]] or ["- none"]
    L += ["", "## Health", "", "- resource hold: %s" % (s["resource_hold"] or "none")]
    L += ["- breaker %s: %s" % (k, v) for k, v in s["breakers"].items()]
    if s["deadlines"]:
        L += ["", "## Deadlines", ""] + ["- %s" % d for d in s["deadlines"]]
    L += ["", "## Rules every orchestrator follows", "",
          "- Never send, post, buy or delete without a fresh approval id from the ledger.",
          "- Done means proof. A ticket without verified proof is not done.",
          "- Respect lane caps, the breaker and the resource hold.",
          "- BLOCKED is not a terminal state. Human escalation requires path_a, path_b and path_c, each executed and recorded.",
          "- User alerts are only VERIFIED_DONE and NEEDS_HUMAN_KEY, and each needs a verified artifact."]
    L += ["- %s" % r for r in s["rules"]]
    return "\n".join(L) + "\n"


def write_handoff(cfg, pack) -> Path:
    out = cfg.state_dir / "handoff.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(snapshot(cfg, pack)))
    return out
