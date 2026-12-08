"""One dispatch pass: gate, claim, run, verify, stage outbound for approval, record the outcome."""
from __future__ import annotations

import json
import time
from pathlib import Path

from . import util, verify
from .approvals import ApprovalLedger
from .breaker import Breaker
from .provider_breaker import ProviderBreaker, classify as classify_provider_failure
from .lanes import open_lanes, resource_hold
from .pack import Pack
from .ticketqueue import TicketQueue

CONTRACT = """You are running one ticket for AgentOS. Work only inside the current folder.
When finished, write RESULT.json in the current folder with this shape:
{"status": "SUCCESS" | "BLOCKED" | "FAILED", "summary": "one paragraph",
 "proof": [{"type": "file", "path": "<relative path you wrote>"}],
 "outbound": [{"channel": "<channel>", "to": "<recipient>", "subject": "...", "body": "..."}],
 "blocker": "<why, only if BLOCKED>"}
Never send, post, buy or delete anything yourself. Anything meant to leave this machine goes in
"outbound" and waits for a human approval. SUCCESS needs proof. If you cannot finish, say BLOCKED.
"""


def build_prompt(ticket: dict, pack: Pack) -> str:
    parts = [CONTRACT]
    pb = pack.playbook(ticket.get("playbook", ""))
    if pb:
        parts.append("Playbook:\n" + pb)
    parts.append("Ticket %s: %s\n%s" % (ticket["id"], ticket["title"], ticket.get("prompt", "")))
    if ticket.get("meta"):
        parts.append("Ticket data (JSON): " + json.dumps(ticket["meta"], sort_keys=True))
    return "\n\n".join(parts)


PROVIDERS = ("codex", "claude")


def _lane_runner(cfg, lanes_cfg: dict, lane: str) -> str:
    """Same rule the run step uses: a concrete cfg.runner wins, else the lane's runner, else cfg.runner."""
    lane_runner = (lanes_cfg.get(lane) or {}).get("runner")
    return cfg.runner if cfg.runner not in ("", "auto") or not lane_runner else lane_runner


def _provider(name: str) -> str:
    """Map a runner name (possibly "auto") to the provider the outage breaker tracks, or ""."""
    from . import runners
    name = (name or "").lower()
    if name == "auto":
        try:
            name = runners.resolve("auto")
        except RuntimeError:
            return ""
    return name if name in PROVIDERS else ""


def run_once(cfg, pack: Pack, runner_fn=None) -> dict:
    """Returns a dict describing what happened. runner_fn(name, prompt, workdir, ticket, pack) is injectable."""
    from . import runners
    runner_fn = runner_fn or (lambda n, p, w, t, pk: runners.run(n, p, w, t, pk, cfg.raw.get("runners")))
    q = TicketQueue(cfg.state_dir)
    br = Breaker(cfg.state_dir)
    pbr = ProviderBreaker(cfg.state_dir)
    hold_cfg = dict(cfg.raw.get("resource_hold", {}))
    lanes_cfg = dict(cfg.raw.get("lanes") or {})
    lanes_cfg.update(pack.lanes)
    hold = resource_hold(hold_cfg)
    if hold:
        return {"action": "hold", "reason": hold}
    running = q.by_state("running")
    free = open_lanes(lanes_cfg, running, hold_cfg.get("max_running_total"))
    allowed = set()
    skipped = {}
    for lane in free:
        ok, why = br.allow(lane)
        if ok:
            provider = _provider(_lane_runner(cfg, lanes_cfg, lane))
            if provider:
                ok, why = pbr.allow(provider)
                if not ok:
                    why = "provider %s %s" % (provider, why)
        if ok:
            allowed.add(lane)
        else:
            skipped[lane] = why
    t = q.claim_next(allowed)
    if not t:
        return {"action": "idle", "skipped_lanes": skipped}
    workdir = cfg.state_dir / "work" / t["id"]
    workdir.mkdir(parents=True, exist_ok=True)
    runner_name = _lane_runner(cfg, lanes_cfg, t["lane"])
    prompt = build_prompt(t, pack)
    (workdir / "PROMPT.md").write_text(prompt)
    started = time.monotonic()
    try:
        info = runner_fn(runner_name, prompt, workdir, t, pack)
    except Exception as e:  # runner missing or crashed: a failed outcome, not a crash of the loop
        info = {"runner": runner_name, "error": str(e)}
    run_seconds = time.monotonic() - started
    a = verify.assess(workdir)
    # The runner reports the name it actually resolved ("auto" becomes codex or claude).
    provider = _provider(info.get("runner") or runner_name)
    if provider and not info.get("error"):
        kind = classify_provider_failure(workdir / "runner.log", provider, info.get("returncode", 0),
                                         run_seconds)
        if kind:
            pbr.record_failure(provider, kind)
        elif info.get("returncode", 0) == 0:
            pbr.record_success(provider)
    if info.get("error"):
        a["reasons"] = ["runner error: %s" % info["error"]] + a["reasons"]
    v = a["verdict"]
    staged = []
    if v == verify.PASS:
        ledger = ApprovalLedger(cfg.state_dir)
        for item in (a["result"] or {}).get("outbound") or []:
            rec = ledger.stage(t["id"], item, pack.check_outbound(item))
            staged.append({"id": rec["id"], "blocked": rec["block_reasons"]})
        new = "awaiting_approval" if staged else "done"
        br.record(t["lane"], "verified")
    elif v == verify.BLOCKED:
        new = "blocked"
        br.record(t["lane"], "neutral")
    elif v == verify.EMPTY:
        new = "failed"
        br.record(t["lane"], "neutral")
    else:
        new = "failed"
        br.record(t["lane"], "failed")
    q.transition(t["id"], new, expect=("running",), verdict=v, reason="; ".join(a["reasons"]),
                 workdir=str(workdir), outbound=[s["id"] for s in staged])
    row = {"at": util.iso(), "ticket": t["id"], "lane": t["lane"], "runner": info.get("runner"),
           "verdict": v, "state": new, "reasons": a["reasons"], "outbound": staged}
    util.append_jsonl(cfg.state_dir / "outcomes.jsonl", row)
    return {"action": "ran", **row, "runner_info": info}


def settle_ticket(cfg, ticket_id: str) -> str | None:
    """Mark an awaiting_approval ticket done once every outbound item is sent or rejected."""
    q = TicketQueue(cfg.state_dir)
    ledger = ApprovalLedger(cfg.state_dir)
    t = q.get(ticket_id)
    if t["state"] != "awaiting_approval":
        return None
    sts = [ledger.status(i) for i in t.get("outbound", [])]
    if sts and all(s in ("sent", "rejected") for s in sts):
        q.transition(ticket_id, "done", expect=("awaiting_approval",), reason="outbound settled: %s" % ",".join(sts))
        return "done"
    return None
