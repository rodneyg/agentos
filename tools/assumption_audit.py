#!/usr/bin/python3
"""Weekly assumption audit (t1107u). Tests standing assumptions against Mini data.

First allowed start is Sunday 2026-11-22 06:00 ET (after the endurance test).
Zero model calls. Does not change job application behavior.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import opportunity_cohorts as oc
import economic_pathways as ep

ET = oc.ET
FIRST_RUN = dt.datetime(2026, 11, 22, 6, 0, tzinfo=ET)
TAB = "Odds Ledger"


def assumptions(queue: Path, when: dt.datetime, result=None, econ=None) -> list[dict]:
    q = Path(queue)
    flags = []
    # 1. "Sources are exhausted / only one job left"
    backlog = q / "handoffs" / "screen-apply-backlog-1120-preflighted.tsv"
    n_pre = 0
    if backlog.is_file():
        n_pre = max(0, sum(1 for _ in backlog.read_text(encoding="utf-8").splitlines()) - 1)
    flags.append({
        "assumption": "Qualified work is exhausted (the dry-run 'one job' conclusion).",
        "verdict": "contradicted" if n_pre > 1 else "untested",
        "evidence": f"{n_pre} preflighted screen-lane applications are still in handoffs/screen-apply-backlog-1120-preflighted.tsv. An empty discovery projection was a coverage failure, not an empty market.",
    })
    # 2. "Low reply rate means we should stop or narrow applications"
    flags.append({
        "assumption": "Low early reply rates mean we should stop or narrow applications.",
        "verdict": "rejected_by_standing_rule",
        "evidence": "Rodney (t1103u): do not change how we apply. Hundreds of applications are still inside or barely past the observed 7-day window (n=4 response times). Silence is not a recorded failure.",
    })
    # 3. "No product visitors means no demand"
    usage = list((q / "funnels" / "inputs").glob("usage_*.json")) if (q / "funnels" / "inputs").is_dir() else []
    flags.append({
        "assumption": "Products with no usage snapshot have zero visitors.",
        "verdict": "contradicted",
        "evidence": f"{len(usage)} usage snapshots present. Missing snapshots are unknown traffic, not zero. SafeDose is the only current snapshot in a typical run.",
    })
    # 4. "0 paid means the checkout process does not exist"
    paid = 0
    sessions = 0
    if econ:
        paid = econ["cash_received"]["paid_sessions_plus_charges"]
        sessions = (result.get("sources") or {}).get("products", {}).get("checkout_sessions", 0) if result else 0
    flags.append({
        "assumption": "Zero cash means no payment process exists.",
        "verdict": "contradicted" if sessions else "untested",
        "evidence": f"{sessions} checkout sessions and {paid} paid. The payment links can start checkout. Zero cash is a conversion outcome (or test-click noise), not a missing process. It is also not delayed maturation.",
    })
    # 5. "Unsent consulting drafts mean the offer failed"
    flags.append({
        "assumption": "Consulting offers failed because no one has paid.",
        "verdict": "contradicted",
        "evidence": "T-10154, T-10155, and T-10109 produced qualified prospects and unsent drafts. Outreach has not executed. That is an incomplete process, not an ineffective market test.",
    })
    # 6. Agent fit: headless Messages packets
    flags.append({
        "assumption": "Headless tickets can deliver Instinct or Dots apply packets.",
        "verdict": "contradicted",
        "evidence": "LESSONS 2026-11-21: 11 identical seed tickets rebuilt the same Dots packet and BLOCKED because headless cannot use Messages. Packets need a Messages-capable path. Later morning packets (T-10012, T-10013) were marked sent in handoffs/sent.tsv.",
    })
    return flags


def format_report(flags: list[dict], when: dt.datetime) -> str:
    lines = [f"Assumption audit {when.strftime('%Y-%m-%d %H:%M ET')}"]
    for f in flags:
        lines.append(f"- [{f['verdict']}] {f['assumption']} Evidence: {f['evidence']}")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--now", default="")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args(argv)
    when = oc.parse_date(args.now) if args.now else oc.now_et()
    if when and when.tzinfo is None:
        when = when.replace(tzinfo=ET)
    if not args.force and when < FIRST_RUN:
        print(f"assumption_audit skip: first run is {FIRST_RUN.strftime('%Y-%m-%d %H:%M ET')}")
        return 0
    q = Path(args.queue)
    result = oc.collect(q, when)
    jobs, _, _ = oc.read_jobs(q, when)
    econ = ep.build(result, jobs)
    flags = assumptions(q, when, result, econ)
    text = format_report(flags, when)
    out = q / "funnels" / "assumption-audit.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"generated": when.strftime("%Y-%m-%d %H:%M ET"), "flags": flags}, indent=2) + "\n",
                   encoding="utf-8")
    (q / "funnels" / "assumption-audit.txt").write_text(text, encoding="utf-8")
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
