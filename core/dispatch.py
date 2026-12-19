"""One dispatch pass: gate, claim, run, verify, stage outbound for approval, record the outcome."""
from __future__ import annotations

import json
from pathlib import Path

from . import util, verify
from .approvals import ApprovalLedger
from .breaker import Breaker
from .fallbacks import execute_fallbacks
from .lanes import (
    clear_lane_pauses,
    hold_is_load_or_swap,
    open_lanes,
    paused_lane_names,
    resource_hold,
)
from .notify import log_attempt, notify
from .pack import Pack
from .preflight import is_high_ram, memory_short, preflight
from .ticketqueue import EscalationError, PreemptError, TicketQueue, validate_escalation

CONTRACT = """You are running one ticket for AgentOS. Work only inside the current folder.
When finished, write RESULT.json in the current folder with this shape:
{"status": "SUCCESS" | "BLOCKED" | "FAILED", "summary": "one paragraph",
 "proof": [{"type": "file", "path": "<relative path you wrote>"}],
 "outbound": [{"channel": "<channel>", "to": "<recipient>", "subject": "...", "body": "..."}],
 "blocker": "<why, only if BLOCKED>"}
Never send, post, buy or delete anything yourself. Anything meant to leave this machine goes in
"outbound" and waits for a human approval. SUCCESS needs proof. If you cannot finish, say BLOCKED.
BLOCKED is not a terminal state: three fallbacks run, and a human is asked only after all three are recorded.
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


def _artifact_from_proof(workdir: Path, result: dict | None) -> dict | None:
    for item in (result or {}).get("proof") or []:
        if (item or {}).get("type") != "file":
            continue
        path = (workdir / str(item.get("path", ""))).resolve()
        if path.is_file():
            return {"type": "file", "path": str(path), "size": path.stat().st_size}
    return None


def _stage_outbound(cfg, pack: Pack, ticket_id: str, result: dict | None) -> list[dict]:
    staged = []
    ledger = ApprovalLedger(cfg.state_dir)
    for item in (result or {}).get("outbound") or []:
        rec = ledger.stage(ticket_id, item, pack.check_outbound(item))
        staged.append({"id": rec["id"], "blocked": rec["block_reasons"]})
    return staged


def run_once(cfg, pack: Pack, runner_fn=None, fallbacks=None) -> dict:
    """Returns a dict describing what happened. runner_fn(name, prompt, workdir, ticket, pack) is injectable.

    fallbacks is an optional list of (name, fn) pairs. The default is path_a, path_b, path_c.
    """
    from . import runners
    runner_fn = runner_fn or (lambda n, p, w, t, pk: runners.run(n, p, w, t, pk, cfg.raw.get("runners")))
    q = TicketQueue(cfg.state_dir)
    br = Breaker(cfg.state_dir)
    hold_cfg = dict(cfg.raw.get("resource_hold", {}))
    lanes_cfg = dict(cfg.raw.get("lanes") or {})
    lanes_cfg.update(pack.lanes)

    def release_pauses():
        if not any(is_high_ram(t, lanes_cfg) for t in q.by_state("running")):
            clear_lane_pauses(cfg.state_dir)

    def allowed_now():
        running = q.by_state("running")
        paused = paused_lane_names(cfg.state_dir)
        free = open_lanes(lanes_cfg, running, hold_cfg.get("max_running_total"), paused=paused)
        allowed, skipped = set(), {}
        for lane in free:
            ok, why = br.allow(lane)
            if ok:
                allowed.add(lane)
            else:
                skipped[lane] = why
        return allowed, skipped

    release_pauses()
    hold = resource_hold(hold_cfg)
    allowed, skipped = allowed_now()
    candidate = q.peek_next(allowed)
    preempted_ids: list[str] = []
    memory_freed = False
    can_preempt = hold is None or hold_is_load_or_swap(hold)
    if (candidate and is_high_ram(candidate, lanes_cfg) and can_preempt
            and (memory_short(candidate, lanes_cfg) or hold_is_load_or_swap(hold))):
        try:
            pre = q.preempt_lanes(lanes_cfg, candidate["lane"])
        except PreemptError:
            pre = {"requeued": []}
        preempted_ids = list(pre.get("requeued") or [])
        if preempted_ids:
            memory_freed = True
            if hold_is_load_or_swap(hold):
                hold = None
            allowed, skipped = allowed_now()
    if hold:
        log_attempt(cfg.state_dir, (candidate or {}).get("id", ""), "load_hold", hold)
        release_pauses()
        return {"action": "hold", "reason": hold, "preempted": preempted_ids}

    t = q.claim_next(allowed)
    if not t:
        release_pauses()
        return {"action": "idle", "skipped_lanes": skipped, "preempted": preempted_ids}

    pf = preflight(t, lanes_cfg, skip_memory=memory_freed)
    if not pf["ok"]:
        reason = "; ".join(pf["reasons"])
        if pf.get("memory_only"):
            q.requeue(t["id"], reason=reason)
            log_attempt(cfg.state_dir, t["id"], "load_hold", reason)
            release_pauses()
            return {"action": "hold", "reason": reason, "preempted": preempted_ids}
        q.transition(t["id"], "failed", expect=("running",), reason="preflight: " + reason)
        log_attempt(cfg.state_dir, t["id"], "preflight", reason)
        br.record(t["lane"], "failed")
        release_pauses()
        row = {"at": util.iso(), "ticket": t["id"], "lane": t["lane"], "verdict": "FAIL",
               "state": "failed", "reasons": pf["reasons"], "preempted": preempted_ids}
        util.append_jsonl(cfg.state_dir / "outcomes.jsonl", row)
        return {"action": "preflight_failed", **row}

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
    assessed = verify.assess(workdir)
    if info.get("error"):
        assessed["reasons"] = ["runner error: %s" % info["error"]] + assessed["reasons"]
    fallback_attempts = []
    if assessed["verdict"] == verify.BLOCKED:
        ctx = {
            "workdir": workdir,
            "ticket": t,
            "runner_fn": runner_fn,
            "runner_name": runner_name,
            "prompt": prompt,
            "pack": pack,
        }
        fallback_attempts = execute_fallbacks(ctx, fallbacks)
        for rec in fallback_attempts:
            log_attempt(cfg.state_dir, t["id"], "retry",
                        "%s %s" % (rec["path"], rec["result"].get("outcome")))
        if any(rec["result"].get("outcome") == "success" for rec in fallback_attempts):
            assessed = verify.assess(workdir)
            if info.get("error"):
                assessed["reasons"] = ["runner error: %s" % info["error"]] + assessed["reasons"]
    verdict = assessed["verdict"]
    staged = []
    if verdict == verify.PASS:
        staged = _stage_outbound(cfg, pack, t["id"], assessed["result"])
        new = "awaiting_approval" if staged else "done"
        br.record(t["lane"], "verified")
        saved = q.transition(t["id"], new, expect=("running",), verdict=verdict,
                             reason="; ".join(assessed["reasons"]), workdir=str(workdir),
                             outbound=[s["id"] for s in staged], fallback_attempts=fallback_attempts)
        artifact = _artifact_from_proof(workdir, assessed["result"])
        note = notify(cfg.state_dir, "VERIFIED_DONE", (assessed["result"] or {}).get("summary") or "verified",
                      artifact=artifact, ticket=saved)
    elif verdict == verify.BLOCKED:
        br.record(t["lane"], "neutral")
        try:
            validate_escalation({"fallback_attempts": fallback_attempts})
            can_escalate = True
        except EscalationError:
            can_escalate = False
        if can_escalate:
            new = "needs_human"
            saved = q.transition(t["id"], new, expect=("running",), verdict=verdict,
                                 reason="; ".join(assessed["reasons"]), workdir=str(workdir),
                                 fallback_attempts=fallback_attempts)
            record = workdir / "fallback_attempts.json"
            record.write_text(json.dumps(fallback_attempts, indent=2, sort_keys=True) + "\n")
            artifact = {"type": "file", "path": str(record), "size": record.stat().st_size}
            note = notify(cfg.state_dir, "NEEDS_HUMAN_KEY",
                          "; ".join(assessed["reasons"]) or "needs a human",
                          artifact=artifact, ticket=saved)
        else:
            new = "failed"
            saved = q.transition(t["id"], new, expect=("running",), verdict=verdict,
                                 reason="escalation rejected: three fallback attempts were not recorded",
                                 workdir=str(workdir), fallback_attempts=fallback_attempts)
            log_attempt(cfg.state_dir, t["id"], "retry", "escalation rejected")
            note = None
    elif verdict == verify.EMPTY:
        new = "failed"
        br.record(t["lane"], "neutral")
        saved = q.transition(t["id"], new, expect=("running",), verdict=verdict,
                             reason="; ".join(assessed["reasons"]), workdir=str(workdir))
        log_attempt(cfg.state_dir, t["id"], "failed", "; ".join(assessed["reasons"]) or "empty")
        note = None
    else:
        new = "failed"
        br.record(t["lane"], "failed")
        saved = q.transition(t["id"], new, expect=("running",), verdict=verdict,
                             reason="; ".join(assessed["reasons"]), workdir=str(workdir))
        log_attempt(cfg.state_dir, t["id"], "failed", "; ".join(assessed["reasons"]) or "failed")
        note = None
    release_pauses()
    row = {"at": util.iso(), "ticket": t["id"], "lane": t["lane"], "runner": info.get("runner"),
           "verdict": verdict, "state": new, "reasons": assessed["reasons"], "outbound": staged,
           "preempted": preempted_ids}
    util.append_jsonl(cfg.state_dir / "outcomes.jsonl", row)
    return {"action": "ran", **row, "runner_info": info, "notify": note, "ticket_state": saved["state"]}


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
