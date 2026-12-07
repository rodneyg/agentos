#!/usr/bin/python3
"""Concise economic section for the existing morning brief (t1107u/t1108u).

Answers the five nightly questions plus a short process/maturation briefing.
Reads funnels/economic-pathways.json and opportunity-cohorts-summary.json.
Does not invent odds percentages or report future money as cash.
"""
from __future__ import annotations

import json
from pathlib import Path

import attempt_model as am


def _load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def format_brief(queue: Path) -> str:
    q = Path(queue)
    econ = _load(q / "funnels" / "economic-pathways.json")
    summary = _load(q / "funnels" / "opportunity-cohorts-summary.json")
    leverage = _load(q / "funnels" / "odds-leverage.json")
    audit = _load(q / "funnels" / "assumption-audit.json")
    attempts = _load(q / "funnels" / "attempt-model.json")
    if not econ or not summary:
        return "Odds brief: no cohort snapshot yet (first full run is 2026-11-22 5:05 AM ET)."
    cash = econ.get("cash_received") or {}
    totals = {t["pipeline"]: t for t in summary.get("totals") or []}
    emp = totals.get("employment") or {}
    verdicts = {v["pathway"]: v for v in econ.get("verdicts") or []}
    lines = []
    lines.append("Economic position")
    cash_line = (
        f"Cash received (actual): {cash.get('paid_sessions_plus_charges', 0)} paid Stripe sessions/charges "
        f"as of {cash.get('as_of') or 'unknown'}. $0 is $0, not a projection."
    )
    lines.append(cash_line)
    # 1
    trans = (leverage or {}).get("transitions") or {}
    if trans.get("compared"):
        overnight = f"Verified stage changes vs prior snapshot: net advanced/converted={trans.get('advanced_or_converted_net')}. " + trans.get("note", "")
    else:
        overnight = (
            f"Baseline written {summary.get('generated')}. Employment: {emp.get('not_yet_matured', 0)} applications still inside the observed first-response window, "
            f"{emp.get('unresolved_past_window', 0)} past it with no outcome (not failures), {emp.get('advanced', 0)} open replies/interviews, {emp.get('failed', 0)} explicit rejections, 0 offers."
        )
    lines.append("1. What happened that makes FI more likely: " + overnight)
    # 2
    compounding = (
        "Cohort tracking, process verdicts, the Odds Ledger, and (from 2026-11-22 5:05 AM ET) the no-Grok nightly loop "
        "will refresh without a new instruction. Job application rules stay unchanged."
    )
    lines.append("2. What keeps compounding without instructions: " + compounding)
    # 3
    missed = []
    if emp.get("advanced"):
        missed.append(f"{emp.get('advanced')} employment threads already at reply/interview")
    for d in econ.get("demand_validation") or []:
        if str(d.get("id", "")).startswith("exp-"):
            missed.append(d["id"] + " drafts still held")
    lines.append("3. Opportunities discovered or advanced we might otherwise miss: " + ("; ".join(missed) or "none tagged this cycle"))
    # 4
    learn = []
    for r in econ.get("learning_ledger") or []:
        learn.append(f"{r['id']}: {r['decision']}")
    lines.append("4. Where to concentrate: " + "; ".join(learn[:6]))
    # 5
    blockers = []
    for v in econ.get("verdicts") or []:
        if v["verdict"] in {"incomplete", "ineffective"} and v["pathway"] in {
            "consulting:agent-reliability", "consulting:ada-accessibility",
            "consulting:app-review-rescue", "products:checkout",
        }:
            blockers.append(f"{v['pathway']}={v['verdict']}")
    doing = "Consulting drafts are authorized to send, but only with a verified recipient and a compliant path. Checkout 0/52 was mostly agent self-tests; live $299 parity still holds. Screen applies stay paced by the existing overnight top-up."
    lines.append("5. What limits faster improvement, and what the system is doing: " + "; ".join(blockers) + ". " + doing)
    # Process briefing
    working = [f"{k} ({v['verdict']})" for k, v in verdicts.items() if v.get("verdict") == "functioning_with_delayed_results" and k in {"employment", "relationships"}]
    maturing = f"Employment not_yet_matured={emp.get('not_yet_matured', 0)}, unresolved_past_window={emp.get('unresolved_past_window', 0)} (still not failures)."
    lines.append("Processes working: " + (", ".join(working) or "none labeled functioning") + ".")
    lines.append("Maturing: " + maturing)
    lines.append("Needs attention: 0 delivered consulting attempts with verified recipients, and 0 paid Stripe sessions after excluding self-tests.")
    if attempts:
        lines.extend(am.format_brief_section(attempts))
    if audit and audit.get("flags"):
        contradicted = [f["assumption"] for f in audit["flags"] if f["verdict"] == "contradicted"]
        if contradicted:
            lines.append("Assumption audit flags: " + "; ".join(contradicted[:3]))
    return "\n".join(lines)


if __name__ == "__main__":
    import sys
    queue = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "agent-queue"
    print(format_brief(queue))
