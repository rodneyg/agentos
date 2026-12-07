#!/usr/bin/python3
"""Nightly odds-improvement loop (t1107u/t1108u). No Grok.

Runs after the no-Grok endurance window. First allowed start is 2026-11-22
05:05 America/Detroit. Uses existing cohorts, economic_pathways, google_outbox,
and outcome_engine follow-ups. Does not change job application behavior.
Does not introduce a new orchestrator: one script, existing dispatcher hooks.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import economic_pathways as ep
import opportunity_cohorts as oc
import attempt_model as am
import checkout_classify as ccl

ET = oc.ET
FIRST_RUN = dt.datetime(2026, 11, 22, 5, 5, tzinfo=ET)
ENDURANCE_START = dt.time(22, 30)
ENDURANCE_END = dt.time(5, 0)
# Infrastructure recommendations cannot crowd out customer-facing work.
INFRA_SHARE_CAP = 0.33
PORTFOLIO_FLOOR = ("employment", "consulting", "products", "relationships")


def now_et(when=None):
    return oc.now_et(when)


def in_endurance_window(when: dt.datetime) -> bool:
    t = when.timetz().replace(tzinfo=None) if False else when.time()
    return t >= ENDURANCE_START or t < ENDURANCE_END


def allowed_to_run(when: dt.datetime, force: bool = False) -> tuple[bool, str]:
    if force:
        return True, "force"
    if when < FIRST_RUN:
        return False, f"first run is {FIRST_RUN.strftime('%Y-%m-%d %H:%M ET')}; now is {when.strftime('%Y-%m-%d %H:%M ET')}"
    if in_endurance_window(when):
        return False, "inside the 10:30 PM to 5:00 AM ET endurance window"
    return True, "ok"


def previous_summary(queue: Path) -> dict | None:
    path = Path(queue) / "funnels" / "opportunity-cohorts-summary.prev.json"
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def rotate_summary(queue: Path) -> None:
    cur = Path(queue) / "funnels" / "opportunity-cohorts-summary.json"
    prev = Path(queue) / "funnels" / "opportunity-cohorts-summary.prev.json"
    if cur.is_file():
        shutil.copyfile(cur, prev)


def verify_transitions(previous: dict | None, current: dict) -> dict:
    """Count actual stage/outcome changes, not merely that the workflow ran."""
    if not previous:
        return {"compared": False, "advanced": 0, "note": "no previous snapshot; first baseline written"}
    prev_opps = {r.get("pipeline") + ":" + r.get("cohort_week") + ":" + r.get("stage") + ":" + r.get("outcome"): r.get("count")
                 for r in previous.get("cohorts") or []}
    cur_opps = {r.get("pipeline") + ":" + r.get("cohort_week") + ":" + r.get("stage") + ":" + r.get("outcome"): r.get("count")
                for r in current.get("cohorts") or []}
    # A transition is a drop in an earlier cell and a rise in a later one; we
    # report net count changes by outcome as the observable signal.
    prev_tot = {t["pipeline"] + ":" + k: t.get(k, 0) for t in previous.get("totals") or []
                for k in ("failed", "converted", "advanced", "not_yet_matured", "unresolved_past_window")}
    cur_tot = {t["pipeline"] + ":" + k: t.get(k, 0) for t in current.get("totals") or []
               for k in ("failed", "converted", "advanced", "not_yet_matured", "unresolved_past_window")}
    deltas = {k: cur_tot.get(k, 0) - prev_tot.get(k, 0) for k in sorted(set(prev_tot) | set(cur_tot))}
    advanced = sum(v for k, v in deltas.items() if k.endswith(":advanced") or k.endswith(":converted"))
    return {"compared": True, "advanced_or_converted_net": advanced, "deltas": deltas,
            "note": "Net totals only. Individual opportunity identity is not stable across every source."}


def leverage_items(econ: dict, transitions: dict) -> list[dict]:
    """Rank authorized next actions. Apply tickets are never staged here."""
    items = []
    # Customer-facing first
    for d in econ.get("demand_validation") or []:
        items.append({
            "pipeline": "consulting" if d["pathway"].startswith("consulting") else "products",
            "title": d["id"],
            "action": d["cheapest_validation"],
            "needs_rodney": "Send" in d["cheapest_validation"] or "approve" in d["cheapest_validation"].lower(),
            "kind": "customer-facing",
            "upside": d.get("price") or 0,
            "independence": False if "Rodney" in d["cheapest_validation"] else True,
        })
    for v in econ.get("verdicts") or []:
        if v["pathway"] == "employment" and v["verdict"] == "functioning_with_delayed_results":
            items.append({
                "pipeline": "employment",
                "title": "keep-broad-apply",
                "action": "Do not narrow or stop applications. Screen-lane backlog is already paced by overnight top-up.",
                "needs_rodney": False,
                "kind": "customer-facing",
                "upside": 0,
                "independence": True,
            })
    # Measurement / conversion
    items.append({
        "pipeline": "products",
        "title": "checkout-nonconversion",
        "action": "Investigate Stripe session outcomes (abandoned vs expired vs paid) and price parity. No new features first.",
        "needs_rodney": False,
        "kind": "customer-facing",
        "upside": 0,
        "independence": True,
    })
    # Cap infrastructure share
    infra = [i for i in items if i["kind"] == "infrastructure"]
    face = [i for i in items if i["kind"] != "infrastructure"]
    cap = max(1, int(len(items) * INFRA_SHARE_CAP)) if items else 0
    chosen = face + infra[:cap]
    # Portfolio floor: at least a mention per pipeline
    have = {i["pipeline"] for i in chosen}
    for p in PORTFOLIO_FLOOR:
        if p not in have:
            chosen.append({
                "pipeline": p, "title": f"portfolio-floor-{p}",
                "action": f"Keep a {p} item in the portfolio; do not drop this path because short-term cash is zero.",
                "needs_rodney": False, "kind": "customer-facing", "upside": 0, "independence": True,
            })
    return chosen


def outcome_followups(queue: Path, when: dt.datetime) -> list[dict]:
    """Reuse outcome_engine follow-ups; do not stage apply tickets."""
    try:
        import outcome_engine as oe
        since = when.timestamp() - 36 * 3600
        raw = oe.plan_followups(Path(queue), now=when.timestamp(), since=since)
    except Exception as exc:
        return [{"error": type(exc).__name__ + ": " + str(exc)[:160]}]
    out = []
    for item in raw or []:
        title = (item.get("title") or item.get("slug") or "")
        if "apply" in title.lower() and "follow" not in title.lower():
            continue  # never stage application tickets from this loop
        out.append({"title": title, "lane": item.get("lane"), "key": item.get("key")})
    return out


def write_weights(queue: Path, econ: dict) -> Path:
    """Advisory weights for discovery/routing. Does not change apply behavior."""
    decisions = {r["process"]: r["decision"] for r in econ.get("learning_ledger") or []}
    weights = {
        "generated": econ.get("generated"),
        "note": "Advisory only. Job application volume, sources, lanes, priority, and role categories stay unchanged.",
        "apply_behavior": "unchanged",
        "campaign_decisions": decisions,
        "prefer": [r["id"] for r in econ.get("learning_ledger") or [] if r["decision"] == "repeat"],
        "change": [r["id"] for r in econ.get("learning_ledger") or [] if r["decision"] == "change"],
        "pending": [r["id"] for r in econ.get("learning_ledger") or [] if r["decision"] == "pending"],
        "infra_share_cap": INFRA_SHARE_CAP,
    }
    path = Path(queue) / "funnels" / "odds-weights.json"
    path.write_text(json.dumps(weights, indent=2) + "\n", encoding="utf-8")
    return path


def run(queue: Path, when: dt.datetime, enqueue=None, write: bool = True) -> dict:
    prev = previous_summary(queue)
    if write:
        # Rotate after we have captured prev; collect will overwrite current.
        pass
    result = oc.collect(queue, when)
    jobs, _, _ = oc.read_jobs(queue, when)
    if write:
        # Keep the previous summary for transition checks next time.
        rotate_summary(queue)
        oc.write_local(queue, result)
        oc.queue_sheet(queue, result, enqueue=enqueue)
    econ = ep.build(result, jobs)
    if write:
        ep.write_local(queue, econ)
        trans = verify_transitions(prev, json.loads((Path(queue) / "funnels" / "opportunity-cohorts-summary.json").read_text()) if (Path(queue) / "funnels" / "opportunity-cohorts-summary.json").is_file() else {"totals": oc.pipeline_totals(result["opps"]), "cohorts": oc.cohort_rows(result["opps"])})
    else:
        trans = verify_transitions(prev, {"totals": oc.pipeline_totals(result["opps"]), "cohorts": oc.cohort_rows(result["opps"])})
    leverage = leverage_items(econ, trans)
    followups = outcome_followups(queue, when)
    operational = {
        "cohort_opps": len(result["opps"]),
        "transitions": trans,
        "followups_seen": len(followups) if followups and "error" not in (followups[0] or {}) else followups,
        "leverage_n": len(leverage),
    }
    volume = ccl.volume_for_metrics(Path(queue), None)
    summary = {"totals": oc.pipeline_totals(result["opps"]), "generated": result.get("generated")}
    model = am.build(econ, summary, volume, generated=result.get("generated"))
    if write:
        ep.queue_ledger(queue, econ, operational=operational, enqueue=enqueue)
        write_weights(queue, econ)
        (Path(queue) / "funnels" / "odds-leverage.json").write_text(
            json.dumps({"generated": result["generated"], "transitions": trans, "leverage": leverage,
                        "followups": followups, "bottleneck": model.get("bottleneck")},
                       indent=2, default=str) + "\n",
            encoding="utf-8",
        )
        (Path(queue) / "funnels" / "attempt-model.json").write_text(
            json.dumps(model, indent=2, default=str) + "\n",
            encoding="utf-8",
        )
    return {"result": result, "econ": econ, "transitions": trans, "leverage": leverage,
            "followups": followups, "attempt_model": model}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--now", default="")
    ap.add_argument("--force", action="store_true", help="run even before 2026-11-22 05:05 ET (tests)")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    when = oc.parse_date(args.now) if args.now else now_et()
    if when and when.tzinfo is None:
        when = when.replace(tzinfo=ET)
    ok, reason = allowed_to_run(when, force=args.force)
    if not ok:
        print(f"odds_loop skip: {reason}")
        return 0
    out = run(Path(args.queue), when, write=not args.dry_run)
    cash = out["econ"]["cash_received"]
    print(f"odds_loop {out['result']['generated']} cash_paid_sessions={cash['paid_sessions_plus_charges']}")
    for t in oc.pipeline_totals(out["result"]["opps"]):
        print(f"{t['pipeline']}\tn={t['n']}\tfailed={t['failed']}\tconverted={t['converted']}\tadvanced={t['advanced']}")
    for v in out["econ"]["verdicts"]:
        if v["pathway"] in {"employment", "consulting:agent-reliability", "consulting:ada-accessibility",
                            "consulting:app-review-rescue", "products:checkout", "relationships"}:
            print(f"verdict {v['pathway']}\t{v['verdict']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
