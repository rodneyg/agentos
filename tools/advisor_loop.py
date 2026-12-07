#!/usr/bin/env python3
"""Advisor Loop (Rodney, voice, Dec 4 2026 7:37 PM ET): twice-daily recursive self-improvement session.

Chief of Staff shares the day's outcomes, failures, learning-log entries, delegation stats and open questions with
the strongest available advisor model, runs a short back-and-forth (default 3 turns), decides adopted / rejected /
deferred per suggestion with reasoning, turns adoptions into real tickets and logs everything.
Backends are a ranked, swappable list in config/advisor.json (docs/components/ADVISOR_LOOP.md).

  advisor_loop.py run --slot nightly|morning [--brief FILE] [--no-tickets] [--dry-run]
                      [--force-unavailable NAME[,NAME]] [--force-handoff] [--turns N]
  advisor_loop.py probe [--force-unavailable NAME[,NAME]] [--no-ping]   selection + one short real call (fallback test)
  advisor_loop.py status | validate-config

Kill switch: state/advisor/ADVISOR_OFF. Testing flag: state/advisor/FORCE_UNAVAILABLE_<name> or env
ADVISOR_FORCE_UNAVAILABLE. CLI and API backends are not screen intrusive; GUI backends skip during MEETING_SCREEN_HOLD.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from advisor import core  # noqa: E402
from advisor.providers import ProviderError  # noqa: E402


def _forced(a: argparse.Namespace) -> list[str]:
    return [x.strip() for x in (a.force_unavailable or "").split(",") if x.strip()]


def wait_for_pause(p: core.Paths, cfg: dict[str, Any], session: str) -> bool:
    if not cfg["session"].get("respect_global_pause", True):
        return True
    deadline = time.time() + 60 * int(cfg["session"].get("pause_wait_max_min", 60))
    while (p.q / "PAUSED").exists():
        if time.time() > deadline:
            core.log_event(p, session, "deferred", "-", "", "paused", "PAUSED still present after wait; session skipped")
            return False
        time.sleep(300)
    return True


def write_session_md(p: core.Paths, ts: str, slot: str, meta: dict[str, Any], transcript: list[dict[str, Any]],
                     sugs: list[dict[str, Any]], decisions: list[dict[str, Any]], events: list[dict[str, Any]],
                     decider_text: str) -> Path:
    by = {s.get("id"): s for s in sugs}
    out = [f"# Advisor Loop session {ts} ({slot})", "",
           f"- When: {meta['at']}", f"- Conversation: {meta['conversation_id']}",
           f"- Advisor backend: {meta.get('backend')} model {meta.get('model')}",
           f"- Decider backend: {meta.get('decider_backend')} model {meta.get('decider_model')}",
           f"- Handoff: {meta.get('handoff') or 'none'}", f"- Delegation row: {meta.get('did')}  Learning row: {meta.get('lid')}",
           f"- Text normalized: em and en dashes replaced with commas.", "", "## Provider events", ""]
    out += [f"- {e['at']} {e['event']} {e['backend']} {e['model']} {e['kind']} {e['detail']}" for e in events]
    out += ["", "## Decisions", "", "| id | suggestion | decision | reasoning | ticket |", "|---|---|---|---|---|"]
    for d in decisions:
        s = by.get(d.get("id"), {})
        out.append(f"| {d.get('id')} | {core.nodash(s.get('title',''))[:90]} | {d.get('decision')} | "
                   f"{core.nodash(d.get('reasoning','')).replace('|','/')[:400]} | {d.get('ticket','')} {d.get('did','')} |")
    out += ["", "## Transcript (full prompts and responses)", ""]
    for i, m in enumerate(transcript):
        out += [f"### {i+1}. {m['role']}" + (f" ({m.get('backend')} {m.get('model')})" if m.get("backend") else ""), "",
                core.nodash(m["content"]), ""]
    out += ["## Decider reply", "", core.nodash(decider_text), ""]
    path = p.sessions / f"{ts}.md"
    path.write_text("\n".join(out))
    return path


def cmd_run(a) -> int:
    q = core.queue_root(a.queue)
    p = core.Paths(q)
    cfg = core.load_config(p)
    ts = core.stamp()
    session = f"ADV-{ts}"
    if not cfg.get("enabled", True) or p.off.exists():
        core.log_event(p, session, "disabled", "-", "", "", "config disabled or ADVISOR_OFF present")
        print("advisor loop disabled"); return 0
    lockf = p.lock.open("w")
    try:
        fcntl.flock(lockf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("another advisor session is running"); return 0
    if not wait_for_pause(p, cfg, session):
        return 0
    if a.turns:
        cfg["session"]["turns"] = a.turns
    st = core.load_state(p)
    brief = Path(a.brief).read_text() if a.brief else ""
    events: list = []
    sel = core.Selector(p, cfg, session, _forced(a), events)
    prov = sel.pick()
    if prov is None:
        core.log_event(p, session, "failed", "-", "", "unavailable", "no backend available")
        print("no advisor backend available"); return 2
    did = "" if a.dry_run else core.deleg_add(q, f"Advisor Loop {a.slot} session {session}", f"Advisor Loop: {prov.name} {prov.model}",
                                              f"state/advisor/sessions/{ts}.md (in progress)", task_type="advisor-session")
    context = core.build_context(p, cfg, a.slot, brief, st)
    first = core.turn1(context, a.slot)
    handoff = core.maybe_handoff(p, cfg, st, sel, prov, int(len(first) / float(cfg["handoff"].get("chars_per_token", 4))),
                                 session, force=a.force_handoff)
    if not st.get("messages"):
        st["conversation_id"] = "C-" + ts
        st["messages"] = [{"role": "system", "content": core.SYSTEM}]
    msgs = list(st["messages"])
    transcript = []
    sugs: list[dict[str, Any]] = []
    assessment, used_model = "", ""
    try:
        for i in range(int(cfg["session"].get("turns", 3))):
            content = first if i == 0 else core.followup(sugs, int(cfg["session"].get("followup_top_n", 2)), i - 1)
            msgs.append({"role": "user", "content": content})
            transcript.append({"role": "user", "content": content})
            prov, r = sel.converse(prov, msgs)
            used_model = r.model
            msgs.append({"role": "assistant", "content": r.text})
            transcript.append({"role": "assistant", "content": r.text, "backend": prov.name, "model": r.model})
            asmt, s2 = core.parse_suggestions(r.text)
            if s2:
                sugs, assessment = s2, asmt or assessment
    except ProviderError as e:
        core.log_event(p, session, "failed", prov.name if prov else "-", "", e.kind, e.detail)
        core.deleg_update(q, did, "failed", reason=f"no backend answered: {e.kind}")
        st["messages"] = msgs[:-1] if msgs and msgs[-1]["role"] == "user" else msgs
        core.save_state(p, st)
        print("session failed:", e); return 3
    # decision step, preferring an independent backend
    dsel = core.Selector(p, cfg, session, _forced(a), events, role="decider")
    dprov = dsel.pick(exclude=(prov.name,), ping=False) if cfg.get("decider", {}).get("prefer_independent_backend", True) else None
    dprov = dprov or dsel.pick(ping=False)
    dtext, decisions, dmodel = "", [], ""
    if sugs and dprov:
        prompt = core.DECIDER_PROMPT.format(max_adopt=cfg.get("decider", {}).get("max_adopted_per_session", 3),
                                            inventory=core.inventory(q),
                                            recent="\n".join(f"- {x.get('title')}" for x in st.get("adopted", [])[-20:]) or "(none)",
                                            suggestions=json.dumps(sugs, indent=1))
        try:
            dprov, dr = dsel.converse(dprov, [{"role": "system", "content": "You make careful, conservative operating decisions. No em dashes."},
                                              {"role": "user", "content": prompt}])
            dtext, dmodel = dr.text, dr.model
            decisions = core.parse_decisions(dr.text)
        except ProviderError as e:
            dtext = f"(decider failed: {e.kind})"
    decisions = core.apply_policy(decisions, sugs, cfg, st)
    by = {s.get("id"): s for s in sugs}
    for d in decisions:
        s = by.get(d.get("id"), {})
        if d.get("decision") == "adopted" and not a.no_tickets:
            t = core.create_ticket(q, d, s, cfg, session, a.dry_run)
            d.update({k: v for k, v in t.items() if k in ("ticket", "did", "folder", "error")})
            st.setdefault("adopted", []).append({"at": core.et(), "session": session, "id": d.get("id"),
                                                  "title": d.get("ticket_title") or s.get("title"), "ticket": t.get("ticket"), "did": t.get("did"),
                                                  "proof_required": True})
        elif d.get("decision") == "deferred":
            st.setdefault("deferred", []).append({"at": core.et(), "session": session, "id": d.get("id"),
                                                   "title": s.get("title"), "reasoning": d.get("reasoning", "")[:300]})
    st["messages"] = msgs
    st.setdefault("sessions", []).append(f"{core.et()} {session} {a.slot} {prov.name} {used_model}")
    counts = {k: sum(1 for d in decisions if d.get("decision") == k) for k in ("adopted", "rejected", "deferred")}
    fallbacks = [e for e in events if e["event"] in ("skip", "fallback")]
    meta = {"at": core.et(), "conversation_id": st["conversation_id"], "backend": prov.name, "model": used_model,
            "decider_backend": dprov.name if dprov else "-", "decider_model": dmodel, "handoff": handoff, "did": did}
    lid = ""
    if not a.dry_run:
        top = "; ".join(f"{s.get('id')} {s.get('title')}" for s in sugs[:5])
        decided = "; ".join(f"{d.get('id')} {d.get('decision')}" + (f" ({d.get('ticket')})" if d.get("ticket") else "") for d in decisions)
        lid = core.learning_record(p, {
            "title": f"Advisor Loop {a.slot} session {session}: {prov.name} {used_model}",
            "area": "advisor-loop", "delegation_id": did, "keywords": "advisor,self-improvement,critique",
            "patterns": "advisor-session",
            "root_cause": f"Not an incident. Scheduled external critique. Provider chosen by rank rule: {prov.name} ({used_model}); "
                          f"skips and fallbacks this session: {len(fallbacks)}" + (f" ({'; '.join(e['backend'] + ' ' + e['kind'] for e in fallbacks)})" if fallbacks else ""),
            "why_not_caught": f"Blind spots the advisor raised: {top}"[:600],
            "fix": f"Decisions: {decided}"[:600], "confidence": "medium",
            "verify_status": "pending", "evidence": f"state/advisor/sessions/{ts}.md", "written_by": "Advisor Loop"})
        for fallback_event in fallbacks:
            if fallback_event["event"] == "fallback" or "forced" not in fallback_event["detail"]:
                core.learning_record(p, {
                    "title": f"Advisor backend fallback: {fallback_event['backend']} skipped ({fallback_event['kind']})", "area": "advisor-loop",
                    "delegation_id": did, "keywords": "advisor,fallback," + fallback_event["backend"], "patterns": "provider-fallback",
                    "root_cause": fallback_event["detail"], "why_not_caught": "Detected at selection or call time by the rank rule.",
                    "fix": f"Fell through to {prov.name} per config/advisor.json rank order.", "confidence": "high",
                    "verify_status": "passed", "verify_check": f"session {session} completed",
                    "verify_result": f"answered by {prov.name} {used_model}", "written_by": "Advisor Loop"})
        meta["lid"] = lid
    path = write_session_md(p, ts, a.slot, meta, transcript, sugs, decisions, events, dtext)
    if not a.dry_run:
        core.deleg_update(q, did, "success" if sugs else "partial", evidence=f"state/advisor/sessions/{ts}.md",
                          reason="" if sugs else "advisor reply had no parseable suggestions",
                          learned=f"{len(sugs)} suggestions; adopted {counts['adopted']}, rejected {counts['rejected']}, deferred {counts['deferred']}")
    st["last_run"] = {"at": core.et(), "session": session, "slot": a.slot, "backend": prov.name, "model": used_model,
                      "suggestions": len(sugs), **counts, "file": str(path.relative_to(q)), "lid": lid, "did": did}
    core.save_state(p, st)
    print(json.dumps(st["last_run"], indent=1))
    if not a.dry_run:
        # Adopted recs must have a ticket, a run and proof; this raises ALERT-ADVISOR-RECS when one does not.
        try:
            import advisor_rec_check as _rc
            _res = _rc.run(q, alert=True)
            print("rec check: %d adopted, %d failing" % (_res["total"], _res["failing"]))
        except Exception as e:  # noqa: BLE001 - never turns a finished session into a failure
            print("rec check unavailable: %s" % type(e).__name__)
    return 0 if sugs else 4


def cmd_probe(a) -> int:
    q = core.queue_root(a.queue)
    p = core.Paths(q)
    cfg = core.load_config(p)
    session = f"PROBE-{core.stamp()}"
    events: list = []
    sel = core.Selector(p, cfg, session, _forced(a), events, role="probe")
    prov = sel.pick(ping=not a.no_ping)
    if not prov:
        print(json.dumps({"selected": None, "events": events}, indent=1)); return 2
    prov, r = sel.converse(prov, [{"role": "user", "content": "Advisor Loop selection probe. Reply with one short sentence naming your model."}])
    res = {"session": session, "selected": prov.name, "model": r.model, "reply": r.text[:200], "events": events}
    if _forced(a) and not a.no_log:
        res["lid"] = core.learning_record(p, {
            "title": f"Advisor forced-fallback test: {','.join(_forced(a))} marked unavailable", "area": "advisor-loop",
            "keywords": "advisor,fallback,test", "patterns": "provider-fallback",
            "root_cause": f"Deliberate test: {','.join(_forced(a))} forced unavailable to prove fall-through.",
            "why_not_caught": "Not a failure; proves the selection rule before relying on it.",
            "fix": "Selection rule in config/advisor.json falls through by rank.", "confidence": "high",
            "verify_status": "passed", "verify_check": "probe call answered by next ranked backend",
            "verify_result": f"answered by {prov.name} {r.model}", "written_by": "Advisor Loop", "no_link": True})
    print(json.dumps(res, indent=1))
    return 0


def cmd_status(a) -> int:
    p = core.Paths(core.queue_root(a.queue))
    st = core.load_state(p)
    print(json.dumps({"conversation_id": st.get("conversation_id"), "est_tokens": core.est_tokens(st.get("messages", []), core.load_config(p)),
                      "sessions": st.get("sessions", [])[-5:], "handoffs": st.get("handoffs", [])[-3:],
                      "last_run": st.get("last_run"), "off": p.off.exists()}, indent=1))
    return 0


def cmd_validate(a) -> int:
    p = core.Paths(core.queue_root(a.queue))
    probs = core.validate_config(json.loads(p.config.read_text()))
    print("ok" if not probs else "\n".join(probs))
    return 1 if probs else 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--slot", choices=["nightly", "morning", "adhoc"], default="adhoc")
    r.add_argument("--brief"); r.add_argument("--turns", type=int)
    r.add_argument("--no-tickets", action="store_true"); r.add_argument("--dry-run", action="store_true")
    r.add_argument("--force-unavailable"); r.add_argument("--force-handoff", action="store_true")
    pr = sub.add_parser("probe")
    pr.add_argument("--force-unavailable"); pr.add_argument("--no-ping", action="store_true"); pr.add_argument("--no-log", action="store_true")
    sub.add_parser("status"); sub.add_parser("validate-config")
    a = ap.parse_args(argv)
    return {"run": cmd_run, "probe": cmd_probe, "status": cmd_status, "validate-config": cmd_validate}[a.cmd](a)


if __name__ == "__main__":
    sys.exit(main())
