"""One dispatch pass: gate, claim, run, verify, stage outbound for approval, record the outcome."""
from __future__ import annotations

import json
from pathlib import Path

from . import util, verify
from .approvals import ApprovalLedger
from .breaker import Breaker
from .outage_breaker import ProviderOutageBreaker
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


def run_once(cfg, pack: Pack, runner_fn=None) -> dict:
    """Returns a dict describing what happened. runner_fn(name, prompt, workdir, ticket, pack) is injectable."""
    from . import runners
    runner_fn = runner_fn or (lambda n, p, w, t, pk: runners.run(n, p, w, t, pk, cfg.raw.get("runners")))
    q = TicketQueue(cfg.state_dir)
    br = Breaker(cfg.state_dir)
    outage_br = ProviderOutageBreaker(cfg.state_dir)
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
    provider_for_lane = {}
    for lane in free:
        lane_cfg = lanes_cfg.get(lane) or {}
        provider = lane_cfg.get("runner") or cfg.runner
        if provider == "auto":
            try:
                provider = runners.resolve("auto")
            except RuntimeError:
                provider = "auto"
        provider_for_lane[lane] = provider
        ok, why = br.allow(lane)
        if ok:
            ok, why = outage_br.allow(provider)
        if ok:
            allowed.add(lane)
        else:
            skipped[lane] = why
    t = q.claim_next(allowed)
    if not t:
        return {"action": "idle", "skipped_lanes": skipped}
    workdir = cfg.state_dir / "work" / t["id"]
    workdir.mkdir(parents=True, exist_ok=True)
    lane_runner = (lanes_cfg.get(t["lane"]) or {}).get("runner")
    runner_name = cfg.runner if cfg.runner not in ("", "auto") or not lane_runner else lane_runner
    prompt = build_prompt(t, pack)
    (workdir / "PROMPT.md").write_text(prompt)
    try:
        info = runner_fn(runner_name, prompt, workdir, t, pack)
    except Exception as e:  # runner missing or crashed: a failed outcome, not a crash of the loop
        info = {"runner": runner_name, "error": str(e)}
    a = verify.assess(workdir)
    if info.get("error"):
        a["reasons"] = ["runner error: %s" % info["error"]] + a["reasons"]
    v = a["verdict"]
    staged = []
    provider = provider_for_lane.get(t["lane"], runner_name)
    runner_log = workdir / "runner.log"
    try:
        outage_text = runner_log.read_text(errors="replace")
    except OSError:
        outage_text = ""
    outage_br.record_log(provider, outage_text, info.get("returncode"))
    if v == verify.PASS:
        outage_br.record_verified(provider)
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
