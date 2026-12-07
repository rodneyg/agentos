#!/usr/bin/python3
"""Economic pathway verdicts, five-level outcomes, and maturation (t1107u/t1108u).

Folds into tools/opportunity_cohorts.py and the nightly odds loop. Zero model
calls. Does not change job application behavior, send outreach, or spend money.
Future money is never reported as cash received.
"""
from __future__ import annotations

import collections
import datetime as dt
import json
from collections import Counter, defaultdict
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
import sys
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import funnels as fn
import opportunity_cohorts as oc

ET = oc.ET
PROOF_SHEET = oc.PROOF_SHEET
LEDGER_TAB = "Odds Ledger"
LEDGER_ROWS = 120
LEDGER_COLS = 10

# Highest economic level an opportunity has actually reached.
LEVELS = (
    "work_completed",            # we did the work (applied, sent, shipped)
    "opportunity_created",       # a qualified opportunity exists
    "externally_validated",      # an outside party responded or used it
    "economic_commitment",       # offer, signed agreement, or equivalent
    "money_earned",              # cash received (date earned is separate)
)

# External benchmarks are cited and never mixed with our observed windows.
BENCHMARKS = {
    "employment_first_response": {
        "range_days": (7, 21),
        "cite": "Industry HR reporting commonly places first employer responses in a 1 to 3 week range, with many applications never receiving a reply (LinkedIn Talent Blog and similar HR summaries). This is a benchmark, not our data.",
    },
    "employment_time_to_offer": {
        "range_days": (21, 56),
        "cite": "Time from application to offer is often reported in the 3 to 8 week range in HR surveys. Unproven in our data (0 offers).",
    },
    "consulting_first_reply": {
        "range_days": (3, 14),
        "cite": "Our own operating rule is 72 hours before an outreach send is 'mature' (funnels.MATURE_H). Market reply windows vary widely; 3 to 14 days is a cited working range, not a measurement.",
    },
    "checkout_in_session": {
        "range_days": (0, 1),
        "cite": "Checkout completion is an in-session decision (minutes to hours), not a multi-week maturation. Baymard Institute has long reported average checkout abandonment around 70% (https://baymard.com/lists/cart-abandonment-rate), implying a typical completion near 30% when sessions are genuine purchase attempts.",
    },
}

# Existing paid-offer experiments (drafts are held; do not send).
OFFERS = (
    {
        "id": "exp-agent-reliability-review",
        "pathway": "consulting:agent-reliability",
        "price": 2500,
        "unit": "one-week fixed review, half up front",
        "ticket": "T-10154",
        "status_line": "GO. 11 named companies, 4 warm paths. Willingness to pay untested.",
        "offer_url": "https://docs.google.com/document/d/EXAMPLE_DOC_ID_03/edit?usp=drivesdk",
        "drafts": "7 unsent drafts in the T-10154 task evidence (held for Rodney)",
        "cheapest_validation": "Send the existing warm-path drafts (Concurrence, Wind Stream, and investor introductions) after Rodney approves the exact text. Do not build a new page or Stripe link first.",
    },
    {
        "id": "exp-ada-shopify-docket",
        "pathway": "consulting:ada-accessibility",
        "price": 1500,
        "unit": "Shopify accessibility theme fix, up to 15 templates, half up front, 10 business days",
        "ticket": "T-10155",
        "status_line": "Qualified Shopify defendants and unsent $1,500 offer drafts exist. No outreach has been sent.",
        "offer_url": "https://docs.google.com/document/d/EXAMPLE_DOC_ID_04/edit?usp=drivesdk",
        "drafts": "3 unsent outreach drafts in the T-10155 task evidence (held for Rodney)",
        "cheapest_validation": "Send the 3 existing issue-led drafts after Rodney approves the exact text. The offer is already written. Do not mention lawsuits in the subject line.",
    },
    {
        "id": "exp-app-review-rescue",
        "pathway": "consulting:app-review-rescue",
        "price": 299,
        "unit": "App Store rejection fix and resubmit, half up front and half on approval, 48h diagnosis",
        "ticket": "T-10109",
        "status_line": "GO: 3 explicit paid hiring signals in 14 days. Drafts unsent. Hiring availability unconfirmed.",
        "offer_url": "https://docs.google.com/document/d/EXAMPLE_DOC_ID_05/edit",
        "drafts": "Unsent public-reply drafts in the T-10109 task evidence (held for Rodney; Reddit posts need reddit_guard)",
        "cheapest_validation": "For the 3 budgeted posts, have Rodney approve the diagnostic replies. Do not post or email until he approves. Prefer those 3 over a new Contra listing until one conversation exists.",
    },
)


def offer_source_name(row: dict) -> str:
    src = (row.get("source") or "").strip()
    role = (row.get("role") or "").lower()
    if src == "ada-docket" or "accessibility" in role:
        return "consulting:ada-accessibility"
    if "app review" in role or "forhire" in src.lower() or src in {
        "Apple Developer Forums", "Upwork", "Chrome extension directory",
        "Chrome extension launch site",
    }:
        return "consulting:app-review-rescue"
    if "reliability" in role:
        return "consulting:agent-reliability"
    return ""


def pathway_of(opp: dict) -> str:
    if opp.get("pipeline") == "employment":
        return "employment"
    if opp.get("pipeline") == "relationships":
        return "relationships"
    if opp.get("pipeline") == "products":
        ev = opp.get("evidence") or {}
        name = (opp.get("name") or "").strip()
        if opp.get("key") == "product:checkout-sessions":
            return "products:checkout"
        return f"products:{name or opp.get('key')}"
    ev = opp.get("evidence") or {}
    src = ev.get("source") or ""
    # opportunities-seen classification rides in the name/key
    key = (opp.get("key") or "") + " " + (opp.get("name") or "")
    if "ada-docket" in key or "accessibility" in key.lower() or "Shopify accessibility" in key:
        return "consulting:ada-accessibility"
    if "App review" in key or "app review" in key.lower() or "consult-seen:Upwork" in key or "Apple Developer" in key:
        return "consulting:app-review-rescue"
    if "reliability" in key.lower():
        return "consulting:agent-reliability"
    return "consulting:other"


def economic_level(opp: dict) -> str:
    """Highest level actually reached. Money earned is only cash received."""
    if opp.get("converted") and opp.get("pipeline") == "products" and int(opp.get("converted_count") or 0) > 0:
        return "money_earned"
    # Employment offer is economic commitment, not cash. A paycheck would be money_earned.
    if opp.get("converted") and opp.get("pipeline") == "employment":
        return "economic_commitment"
    if opp.get("converted") and opp.get("pipeline") == "consulting":
        return "economic_commitment"
    if opp.get("converted") and opp.get("pipeline") == "relationships":
        # 'accepted' on opportunities-seen is a relationship commitment, not cash.
        return "economic_commitment"
    reached = opp.get("stages_reached") or []
    if opp.get("stage") in {"offer"} or "offer" in reached:
        return "economic_commitment"
    if any(s in reached or opp.get("stage") == s for s in (
        "recruiter_reply", "interview", "reply", "conversation", "visited", "checkout_started",
    )):
        return "externally_validated"
    # advanced_open is external only when someone else responded or used the thing.
    # A live distribution-log row is our work, not external validation.
    if opp.get("advanced_open") and opp.get("pipeline") != "products":
        return "externally_validated"
    if any(s in reached or opp.get("stage") == s for s in (
        "submitted", "confirmed", "outreach_sent", "published", "distributed", "prospect", "opportunity",
    )):
        # listed-only is not yet an opportunity we created in the market
        if opp.get("pipeline") == "employment" and "submitted" not in reached and "recruiter_reply" not in reached:
            if "held" in reached:
                return "work_completed"  # we drafted or attempted
            return "opportunity_created" if False else "work_completed"
        if opp.get("pipeline") == "consulting" and "outreach_sent" not in reached:
            return "opportunity_created"
        if "submitted" in reached or "outreach_sent" in reached or "published" in reached or "distributed" in reached:
            return "opportunity_created" if "submitted" in reached or "published" in reached or "outreach_sent" in reached else "work_completed"
        return "opportunity_created"
    if "held" in reached or "developed" in reached or "listed" in reached:
        return "work_completed"
    return "work_completed"


def five_level_table(opps: list[dict]) -> list[dict]:
    by = defaultdict(lambda: Counter())
    n = Counter()
    money = 0
    for o in opps:
        p = pathway_of(o)
        lvl = economic_level(o)
        units = int(o.get("unit_count") or 1)
        n[p] += units
        # Count this row at its highest level only, and also cumulatively
        # as "reached at least X" so money_earned implies all lower levels.
        order = LEVELS
        try:
            idx = order.index(lvl)
        except ValueError:
            idx = 0
        for reached in order[: idx + 1]:
            by[p][reached] += units
        if lvl == "money_earned":
            money += int(o.get("converted_count") or 0)
    rows = []
    for p in sorted(by, key=lambda x: (x.split(":")[0], x)):
        row = {"pathway": p, "n": n[p]}
        for lvl in LEVELS:
            row[lvl] = by[p].get(lvl, 0)
        row["money_earned_amount"] = 0  # cash is reported only from Stripe paid, see cash_received()
        rows.append(row)
    return rows


def cash_received(sources: dict) -> dict:
    """Actual cash. Date earned is the Stripe snapshot as_of, not the origin date."""
    info = (sources or {}).get("products") or {}
    paid = int(info.get("paid") or 0)
    stripe = info.get("stripe") or {}
    return {
        "amount": 0 if paid == 0 else None,  # snapshot gives counts, not dollars, when paid==0
        "paid_sessions_plus_charges": paid,
        "as_of": stripe.get("as_of"),
        "source": "Stripe connector snapshot (charges and paid checkout sessions)",
        "note": "0 paid sessions and 0 charges means $0 received in the snapshot window. "
                "Checkout clicks are not cash. Offers and contracts are not cash.",
    }


def silence_rule(window: dict, pipeline: str) -> dict:
    """When silence becomes meaningful negative evidence. Never a recorded failure."""
    n = int((window or {}).get("n") or 0)
    p90 = (window or {}).get("p90_days")
    observed_window = (window or {}).get("window_days")
    bench = {
        "employment": BENCHMARKS["employment_first_response"],
        "consulting": BENCHMARKS["consulting_first_reply"],
        "relationships": BENCHMARKS["consulting_first_reply"],
        "products": BENCHMARKS["checkout_in_session"],
    }[pipeline if pipeline in ("employment", "consulting", "relationships", "products") else "consulting"]
    if pipeline == "products":
        return {
            "meaningful_silence_days": 1,
            "treat_as_failure": False,
            "rule": "Checkout completion is in-session. Sessions still unpaid days later are meaningful negative evidence for payment conversion, not delayed maturation. Still not recorded as a 'failed' opportunity unless Stripe records an explicit failure.",
            "basis": "external_benchmark",
            "cite": bench["cite"],
            "sample": "n/a (no per-session timestamps in the snapshot)",
        }
    if n >= 3 and observed_window is not None:
        days = int(max(observed_window * 2, bench["range_days"][0]))
        return {
            "meaningful_silence_days": days,
            "treat_as_failure": False,
            "rule": f"After {days} days with no response (2x observed p90 window of {observed_window}d, n={n}), silence is meaningful negative evidence. The opportunity stays unresolved_past_window, not failed, because late replies still occur.",
            "basis": "our_data_plus_floor",
            "cite": bench["cite"],
            "sample": f"n={n}, observed p90={p90}",
        }
    return {
        "meaningful_silence_days": bench["range_days"][1],
        "treat_as_failure": False,
        "rule": f"Too few observed response times (n={n}) to set a data-based silence cutoff. External benchmark upper bound is {bench['range_days'][1]} days. Until then, open items stay open_no_window or not_yet_matured, never failed.",
        "basis": "external_benchmark_only",
        "cite": bench["cite"],
        "sample": f"n={n}",
    }


def process_stages() -> dict[str, list[str]]:
    return {
        "employment": [
            "discover qualified roles", "submit application", "confirm receipt",
            "recruiter reply or follow-up", "screen", "interviews", "offer",
            "accept", "start", "first paycheck",
        ],
        "consulting:agent-reliability": [
            "demand discovery", "qualify prospect", "outreach", "reply",
            "discovery call", "proposal", "agreement", "payment", "delivery",
        ],
        "consulting:ada-accessibility": [
            "demand discovery", "qualify prospect", "outreach", "reply",
            "discovery call", "proposal", "agreement", "payment", "delivery",
        ],
        "consulting:app-review-rescue": [
            "demand discovery", "qualify prospect", "outreach", "reply",
            "discovery call", "proposal", "agreement", "payment", "delivery",
        ],
        "consulting:other": [
            "demand discovery", "qualify prospect", "outreach", "reply",
            "discovery call", "proposal", "agreement", "payment", "delivery",
        ],
        "products": [
            "develop", "publish", "distribute", "visitor discovery",
            "activation", "retention", "checkout", "payment", "recurring",
        ],
        "relationships": [
            "identify contact", "outreach", "reply", "conversation",
            "opportunity", "economic commitment",
        ],
    }


def _stage_status(name: str, exists: bool, executed: bool, evidence: str, missing: str = "") -> dict:
    return {
        "stage": name,
        "exists": exists,
        "executed": executed,
        "external_evidence": evidence,
        "missing_or_unreliable": missing,
    }


def employment_verdict(opps: list[dict], sources: dict, windows: dict) -> dict:
    emp = [o for o in opps if o.get("pipeline") == "employment"]
    totals = {t["pipeline"]: t for t in oc.pipeline_totals(emp)}["employment"] if emp else {}
    submitted = sum(1 for o in emp if "submitted" in (o.get("stages_reached") or []))
    confirmed = sum(1 for o in emp if "confirmed" in (o.get("stages_reached") or []))
    replies = sum(1 for o in emp if "recruiter_reply" in (o.get("stages_reached") or []))
    interviews = sum(1 for o in emp if "interview" in (o.get("stages_reached") or []))
    offers = sum(1 for o in emp if "offer" in (o.get("stages_reached") or []) or o.get("converted"))
    stages = [
        _stage_status("discover qualified roles", True, True, "Jobs Sheet snapshot plus discovery ledger", ""),
        _stage_status("submit application", True, submitted > 0, f"{submitted} submitted rows in the Jobs Sheet snapshot", ""),
        _stage_status("confirm receipt", True, confirmed > 0,
                      f"{confirmed} of {submitted} submitted have a recorded confirmation",
                      "Confirmation is recorded on about half of submitted rows; this may be a logging gap rather than a failed submit."),
        _stage_status("recruiter reply or follow-up", True, replies > 0,
                      f"{replies} recruiter-reply flags (includes some inbound LinkedIn threads)",
                      "Follow-up drafts exist in needs-rodney and sent-ledger; further sends need Rodney approval."),
        _stage_status("screen / interviews", True, interviews > 0,
                      f"{interviews} interviews recorded (Company-02, Company-08 Health, Company-11). Active-interview companies are Rodney-only.",
                      "Interview conversion to offer is untested (0 offers)."),
        _stage_status("offer", True, False, "0 offers in the Jobs Sheet snapshot", "Offer conversion and negotiation have not executed."),
        _stage_status("accept / start / first paycheck", False, False, "no offers, so these stages have no observations", "Missing until an offer exists. Not a present-cash claim."),
    ]
    # Verdict: functioning with delayed results, unless evidence shows the mechanisms are absent.
    nym = totals.get("not_yet_matured", 0)
    unresolved = totals.get("unresolved_past_window", 0)
    failed = totals.get("failed", 0)
    verdict = "functioning_with_delayed_results"
    why = (
        f"{submitted} applications submitted, {replies} replies, {interviews} interviews, {offers} offers, "
        f"{failed} explicit rejections, {nym} still inside the observed 7-day first-response window, "
        f"{unresolved} past that window with no outcome (not failures). "
        "The apply-and-wait mechanism is operating. Offer and paycheck stages are unproven, not disproven. "
        "63 preflighted screen-lane applications are waiting on the screen cap; that is a throughput constraint, "
        "not evidence the process is ineffective. Do not narrow or stop applications."
    )
    return {
        "pathway": "employment",
        "verdict": verdict,
        "why": why,
        "stages": stages,
        "execution_failures_vs_maturation": (
            "Held drafts (Bolder Apps, Stratirus) and blocked ATS submits are execution or policy holds, "
            "not delayed employer responses. Recent submitted applications with no reply are maturation."
        ),
    }


def consulting_verdict(opps: list[dict], pathway: str, offer: dict | None) -> dict:
    rows = [o for o in opps if pathway_of(o) == pathway]
    sent = sum(1 for o in rows if "outreach_sent" in (o.get("stages_reached") or []))
    replies = sum(1 for o in rows if "reply" in (o.get("stages_reached") or []))
    n = len(rows)
    offer_exists = bool(offer)
    drafts_exist = bool(offer and offer.get("drafts"))
    stages = [
        _stage_status("demand discovery", True, n > 0, f"{n} qualified or contacted prospects in Mini records", ""),
        _stage_status("qualify prospect", True, n > 0, offer.get("status_line") if offer else f"{n} rows", ""),
        _stage_status("outreach", drafts_exist, sent > 0,
                      f"{sent} sends recorded in this pathway" if sent else "drafts exist and are unsent",
                      "Outreach is the missing executed step. Drafts are held for Rodney; nothing has been sent."),
        _stage_status("reply", True, replies > 0, f"{replies} recorded replies" if replies else "no replies, and no sends in this offer path",
                      "Cannot judge reply quality until outreach executes."),
        _stage_status("discovery call", False, False, "none recorded", "Missing."),
        _stage_status("proposal", offer_exists, False,
                      offer.get("offer_url") if offer else "no offer document",
                      "Offer text exists for the named experiments; it has not been delivered to a prospect."),
        _stage_status("agreement", False, False, "none recorded", "Missing."),
        _stage_status("payment", True, False, "Stripe snapshot paid_sessions=0, charges=0",
                      "No cash received. Do not report expected fees as cash."),
        _stage_status("delivery", False, False, "no paid engagement", "Missing until an agreement exists."),
    ]
    if sent == 0:
        verdict = "incomplete"
        why = (
            f"Demand discovery and an offer exist ({n} prospects). Outreach has not executed in this pathway "
            f"({sent} sends). Later stages cannot be judged yet. This is a missing link, not a failed market test."
        )
    elif replies == 0:
        verdict = "incomplete"
        why = f"{sent} outreach sends and 0 recorded replies. Either maturation (no response-time data) or a measurement gap in the Gmail snapshot. Not yet evidence the offer is ineffective."
    else:
        verdict = "functioning_with_delayed_results"
        why = f"{sent} sends, {replies} replies, no agreement or payment yet."
    return {
        "pathway": pathway,
        "verdict": verdict,
        "why": why,
        "stages": stages,
        "offer": offer,
        "execution_failures_vs_maturation": "Unsent drafts are an execution hold (permission), not delayed buyer response.",
    }


def product_verdict(opps: list[dict], sources: dict) -> list[dict]:
    info = (sources or {}).get("products") or {}
    paid = int(info.get("paid") or 0)
    sessions = int(info.get("checkout_sessions") or 0)
    usage = {u.get("product"): u for u in (info.get("usage") or [])}
    out = []
    by_name = {}
    for o in opps:
        if o.get("pipeline") != "products":
            continue
        by_name[pathway_of(o)] = o
    # Individual live products plus checkout
    for path, o in sorted(by_name.items()):
        ev = o.get("evidence") or {}
        reached = o.get("stages_reached") or []
        visitors = ev.get("visitors")
        usage_present = ev.get("usage_as_of") or (path.split(":")[-1].lower().replace(" ", "") in usage)
        stages = [
            _stage_status("develop / publish", True, "published" in reached or "developed" in reached,
                          ev.get("url") or ev.get("kind") or "", ""),
            _stage_status("distribute", True, "distributed" in reached,
                          f"{ev.get('dist_live') or 0} live distribution-log actions",
                          "" if "distributed" in reached else "Published but no live distribution row."),
            _stage_status("visitor discovery", bool(usage_present or visitors is not None),
                          isinstance(visitors, (int, float)) and visitors > 0,
                          f"visitors={visitors} as_of={ev.get('usage_as_of')}" if visitors is not None else "no usage snapshot",
                          "Missing Vercel analytics snapshot is unknown traffic, not proof of zero visitors." if visitors is None else ""),
            _stage_status("activation / retention", False, False, "no retention metric in Mini snapshots",
                          "Unreliable or missing. SafeDose has 1 visitor and 6 pageviews in 7 days: too small to call retention."),
            _stage_status("checkout / payment", sessions > 0, paid > 0,
                          f"Stripe: {sessions} checkout sessions, {paid} paid (aggregate, not always product-attributed)",
                          "0 paid is observed, not projected. Checkout is in-session, so this is a conversion gap, not delayed maturation."),
        ]
        if path == "products:checkout":
            classified = bool(ev.get("classified") or info.get("checkout_classified"))
            self_n = int(ev.get("self_generated") or info.get("checkout_self_generated") or 0)
            raw = int(ev.get("checkout_sessions_raw") or info.get("checkout_sessions_raw") or sessions)
            possible = int(ev.get("possible_real") or info.get("checkout_possible_real") or sessions)
            verdict = "ineffective" if sessions and paid == 0 else ("functioning_with_delayed_results" if paid else "incomplete")
            why = (
                f"{sessions} checkout sessions and {paid} paid in the Stripe snapshot (window starts "
                f"{ev.get('as_of') or 'unknown'}). Payment conversion has executed as a process (the links work enough to start checkout) "
                "and has produced $0 received. Because checkout completes in-session, this is not a delayed-result story. "
                "Competing explanations: price or parity confusion, test or accidental clicks, or genuine no-buy intent. "
                "Session-level reasons are not in the snapshot. Prefer conversion investigation over new features."
            )
            if paid == 0 and sessions:
                verdict = "ineffective"
            if classified and paid == 0 and self_n and possible <= 5:
                verdict = "incomplete"
                why = (
                    f"{self_n} of {raw} checkout sessions were classified as agent self-tests and excluded "
                    f"from buyer-funnel counts. {possible} isolated sessions remain possible_real, {paid} paid. "
                    "A live buyer-path check showed the $299, $99 and $149 links load, match the advertised page price, "
                    "and work on a mobile viewport, with superseded $375 deposit links correctly inactive. "
                    "The binding gap is near-zero real buyer traffic, not a broken or mismatched checkout. "
                    "This is incomplete demand, not delayed maturation, and not evidence that checkout fails."
                )
        else:
            if "published" not in reached and "developed" not in reached:
                verdict, why = "incomplete", "Not published."
            elif visitors is None and "distributed" in reached:
                verdict, why = "incomplete", "Distributed, but visitor data is missing, so demand is unknown, not zero."
            elif isinstance(visitors, (int, float)) and visitors > 0 and paid == 0:
                verdict, why = "incomplete", f"{visitors} visitors recorded and no attributed payment. Conversion, not feature work, is the next gap. Sample is small."
            elif "distributed" not in reached:
                verdict, why = "incomplete", "Published without live distribution evidence."
            else:
                verdict, why = "incomplete", "Path exists through distribution; payment unproven."
        out.append({
            "pathway": path,
            "verdict": verdict,
            "why": why,
            "stages": stages,
            "execution_failures_vs_maturation": "Unpaid checkout sessions are conversion outcomes, not maturation delays. Missing analytics is a measurement gap.",
        })
    return out


def relationship_verdict(opps: list[dict]) -> dict:
    rel = [o for o in opps if o.get("pipeline") == "relationships"]
    sent = sum(1 for o in rel if "outreach_sent" in (o.get("stages_reached") or []))
    replies = sum(1 for o in rel if "reply" in (o.get("stages_reached") or []))
    conv = sum(1 for o in rel if "conversation" in (o.get("stages_reached") or []))
    committed = sum(1 for o in rel if o.get("converted"))
    stages = [
        _stage_status("outreach", True, sent > 0, f"{sent} threads sent", ""),
        _stage_status("reply", True, replies > 0, f"{replies} inbound-thread matches in the Gmail snapshot",
                      "Gmail snapshot has no reply timestamps, so response times are unknown."),
        _stage_status("conversation", True, conv > 0, f"{conv} threads with a follow-up after a reply", ""),
        _stage_status("opportunity / commitment", True, committed > 0,
                      f"{committed} opportunities-seen rows marked accepted",
                      "Accepted is not cash received."),
    ]
    verdict = "functioning_with_delayed_results" if sent and replies else ("incomplete" if sent else "incomplete")
    why = (
        f"{sent} relationship outreach threads, {replies} replies, {conv} conversations, {committed} accepted. "
        "Replies exist, so the outreach mechanism has some external evidence. No cash is attributed to this path. "
        "Most recent sends have no observed response times (open_no_window), which is a measurement limit, not a failure."
    )
    return {"pathway": "relationships", "verdict": verdict, "why": why, "stages": stages,
            "execution_failures_vs_maturation": "Unsent investor or referral drafts in needs-rodney are permission holds."}


def all_verdicts(result: dict) -> list[dict]:
    opps = result["opps"]
    sources = result.get("sources") or {}
    offers = {o["pathway"]: o for o in OFFERS}
    out = [employment_verdict(opps, sources, result.get("windows") or {})]
    for path in ("consulting:agent-reliability", "consulting:ada-accessibility",
                 "consulting:app-review-rescue", "consulting:other"):
        out.append(consulting_verdict(opps, path, offers.get(path)))
    out.extend(product_verdict(opps, sources))
    out.append(relationship_verdict(opps))
    return out


def leading_indicators(opps: list[dict], jobs: list[dict] | None = None) -> list[dict]:
    """Test simple associations in our data. Say when the sample is too small."""
    rows = []
    emp = [o for o in opps if o.get("pipeline") == "employment" and "submitted" in (o.get("stages_reached") or [])]
    # confirmation -> reply
    def rate(subset, pred):
        n = len(subset)
        k = sum(1 for o in subset if pred(o))
        return n, k, (None if n < 10 else round(100.0 * k / n, 1))

    conf = [o for o in emp if "confirmed" in (o.get("stages_reached") or [])]
    unconf = [o for o in emp if "confirmed" not in (o.get("stages_reached") or [])]
    for label, subset in (("submitted with confirmation", conf), ("submitted without confirmation", unconf)):
        n, k, r = rate(subset, lambda o: "recruiter_reply" in (o.get("stages_reached") or []))
        rows.append({
            "indicator": "confirmation_recorded",
            "slice": label,
            "n": n,
            "downstream": "recruiter_reply",
            "hits": k,
            "rate_pct": r,
            "note": "too small to treat as a rule" if n < 10 else "descriptive only; not a causal claim",
        })
    # reply -> interview
    replied = [o for o in emp if "recruiter_reply" in (o.get("stages_reached") or [])]
    n, k, r = rate(replied, lambda o: "interview" in (o.get("stages_reached") or []))
    rows.append({
        "indicator": "recruiter_reply",
        "slice": "all employment replies",
        "n": n, "downstream": "interview", "hits": k, "rate_pct": r,
        "note": "too small to treat as a rule" if n < 10 else "descriptive only",
    })
    # relationship outreach -> reply
    rel = [o for o in opps if o.get("pipeline") == "relationships" and "outreach_sent" in (o.get("stages_reached") or [])]
    n, k, r = rate(rel, lambda o: "reply" in (o.get("stages_reached") or []))
    rows.append({
        "indicator": "relationship_outreach_sent",
        "slice": "all relationship threads",
        "n": n, "downstream": "reply", "hits": k, "rate_pct": r,
        "note": "Gmail snapshot may miss some replies; n is usable but the series is short",
    })
    # product visitors -> paid: sample is essentially 1 product with usage
    rows.append({
        "indicator": "product_visitors",
        "slice": "products with a usage snapshot",
        "n": sum(1 for o in opps if o.get("pipeline") == "products" and (o.get("evidence") or {}).get("visitors") is not None),
        "downstream": "paid",
        "hits": 0,
        "rate_pct": None,
        "note": "too small (SafeDose is the only usage snapshot: 1 visitor, 0 paid). Missing snapshots are unknown, not zero.",
    })
    return rows


def strongest_process(opps: list[dict], jobs: list[dict] | None) -> list[dict]:
    """Sources and threads with evidence, labeled early vs established."""
    rows = []
    # Employment by ATS source among submitted, replies, interviews
    if jobs:
        buckets = defaultdict(lambda: Counter())
        for r in jobs:
            if not oc.is_submitted(r):
                continue
            src = fn.job_source(r.get("URL") or "")
            buckets[src]["submitted"] += 1
            if oc.recruiter_reply_positive(r.get("Recruiter reply") or "") or oc.flag_yes(r.get("Interview process") or "") is True:
                buckets[src]["replies"] += 1
            blob = f"{r.get('Status') or ''} {r.get('Stage') or ''}"
            if oc.flag_yes(r.get("Interview process") or "") is True or oc.INTERVIEW_RE.search(blob):
                buckets[src]["interviews"] += 1
        for src, c in sorted(buckets.items(), key=lambda kv: (-kv[1]["replies"], -kv[1]["interviews"], -kv[1]["submitted"])):
            n = c["submitted"]
            label = "established" if c["replies"] >= 10 else "early_signal"
            rows.append({
                "kind": "employment_source",
                "name": src,
                "submitted": n,
                "replies": c["replies"],
                "interviews": c["interviews"],
                "label": label,
                "note": "Inbound LinkedIn threads are not an ATS source. Active-interview companies stay Rodney-only.",
            })
    # Recruiter threads that are still progressing (advanced, not failed)
    for o in opps:
        if o.get("pipeline") == "employment" and o.get("outcome") == "advanced":
            rows.append({
                "kind": "employment_thread",
                "name": o.get("name"),
                "stage": o.get("stage"),
                "label": "early_signal",
                "note": "Open reply or interview. Recruiter replies go to Rodney. Excluded companies stay Rodney-only.",
            })
    # Consulting demand
    for offer in OFFERS:
        rows.append({
            "kind": "consulting_demand",
            "name": offer["pathway"],
            "label": "early_signal",
            "note": offer["status_line"] + " Drafts are unsent, so this is demand-signal evidence, not conversion evidence.",
        })
    # Products with visitors
    for o in opps:
        if o.get("pipeline") == "products":
            vis = (o.get("evidence") or {}).get("visitors")
            if isinstance(vis, (int, float)) and vis > 0:
                rows.append({
                    "kind": "product_traffic",
                    "name": o.get("name"),
                    "label": "early_signal",
                    "note": f"visitors={vis} in the latest usage snapshot. Not repeat-use evidence.",
                })
    return rows


def learning_ledger(result: dict, verdicts: list[dict]) -> list[dict]:
    """One row per experiment, cohort family, or campaign. Pending if immature."""
    rows = []
    windows = result.get("windows") or {}
    totals = {t["pipeline"]: t for t in oc.pipeline_totals(result["opps"])}
    # Employment cohorts as a process experiment
    emp = totals.get("employment") or {}
    rows.append({
        "id": "employment-broad-apply",
        "process": "employment",
        "attempt": f"{emp.get('n')} sheet rows, submitted plus inbound",
        "conditions": "Broad applications, no category narrowing, Nov 2026. Observed first-response window 7d from n=4.",
        "outcome_vs_expectation": (
            f"Actual: {emp.get('failed')} explicit rejections, {emp.get('advanced')} open replies/interviews, "
            f"0 offers, 0 cash. {emp.get('not_yet_matured')} still inside the window. "
            "Expectation was never 'offers this week'; treating delayed replies as failure would be the error."
        ),
        "decision": "repeat",
        "pending": emp.get("not_yet_matured", 0) + emp.get("unresolved_past_window", 0),
        "note": "Standing rule: do not stop or narrow applications.",
    })
    for offer in OFFERS:
        rows.append({
            "id": offer["id"],
            "process": offer["pathway"],
            "attempt": f"Buyer-evidence ticket {offer['ticket']} at ${offer['price']}",
            "conditions": offer["unit"],
            "outcome_vs_expectation": offer["status_line"] + " Outreach has not been sent, so conversion is untested, not failed.",
            "decision": "pending",
            "pending": True,
            "note": offer["cheapest_validation"],
        })
    rows.append({
        "id": "stripe-checkout-nov",
        "process": "products:checkout",
        "attempt": f"{(result.get('sources') or {}).get('products', {}).get('checkout_sessions', 0)} checkout sessions",
        "conditions": "Live payment links ($29 to $375) in the Nov 1+ Stripe window",
        "outcome_vs_expectation": "0 paid sessions and 0 charges. After session classification, most recorded sessions are agent self-tests, so this is not evidence of a ~0% genuine checkout conversion. Session-level intent for any isolated leftovers is still unknown.",
        "decision": "change",
        "pending": False,
        "note": "Investigate nonconversion and price/parity. Do not treat this as a reason to add features. Do not report expected sales as cash.",
    })
    rel = totals.get("relationships") or {}
    rows.append({
        "id": "relationship-outreach",
        "process": "relationships",
        "attempt": f"{rel.get('n')} threads and seen opportunities",
        "conditions": "Investor reconnect, recommendation swap, sponsor, and other non-job outreach",
        "outcome_vs_expectation": f"{rel.get('advanced')} advanced, {rel.get('converted')} accepted (not cash). Most sends lack response timestamps.",
        "decision": "repeat",
        "pending": rel.get("open_no_window", 0),
        "note": "Unsent drafts stay held for Rodney.",
    })
    return rows


def demand_validation() -> list[dict]:
    """YC-style cheapest validation, products and consulting only. Drafts held."""
    rows = list(OFFERS)
    rows.append({
        "id": "products-checkout-nonconversion",
        "pathway": "products:checkout",
        "price": None,
        "unit": "existing live payment links",
        "ticket": "Stripe snapshot",
        "status_line": "52 sessions, 0 paid (as of the 2026-11-20 9:40 PM ET snapshot).",
        "offer_url": "",
        "drafts": "none to send",
        "cheapest_validation": "Pull session-level Stripe reasons (paid vs expired vs abandoned) and compare advertised prices to live payment-link amounts. Fix conversion or messaging before any new feature work. No spend and no new links without Rodney.",
    })
    return rows


def build(result: dict, jobs: list[dict] | None = None) -> dict:
    verdicts = all_verdicts(result)
    cash = cash_received(result.get("sources") or {})
    levels = five_level_table(result["opps"])
    # Overwrite money_earned from cash, never from projections
    for row in levels:
        row["money_earned_amount"] = 0
    silence = {p: silence_rule(result.get("windows", {}).get(p, {}), p) for p in ("employment", "consulting", "products", "relationships")}
    return {
        "generated": result.get("generated"),
        "cash_received": cash,
        "five_levels": levels,
        "silence_rules": silence,
        "verdicts": verdicts,
        "leading_indicators": leading_indicators(result["opps"], jobs),
        "strongest_process": strongest_process(result["opps"], jobs),
        "learning_ledger": learning_ledger(result, verdicts),
        "demand_validation": demand_validation(),
        "benchmarks": BENCHMARKS,
    }


def ledger_values(econ: dict, cohort_totals: list[dict] | None = None,
                  operational: dict | None = None) -> list[list[str]]:
    vals: list[list[str]] = []

    def add(row: list) -> None:
        vals.append([str("" if c is None else c)[:300] for c in row] + [""] * (LEDGER_COLS - len(row)))

    add([f"Odds Ledger {econ.get('generated')} (Grok-free). Economic results are separate from operational output. "
         "Future money is never reported as cash. Failed means an explicit close, not silence."])
    cash = econ["cash_received"]
    add(["CASH RECEIVED (actual)", f"paid_sessions_plus_charges={cash['paid_sessions_plus_charges']}",
         f"as_of={cash.get('as_of')}", cash["note"]])
    add([])
    add(["Five economic levels (highest reached is counted in every lower level). money_earned is cash only."])
    add(["Pathway", "n", "work_completed", "opportunity_created", "externally_validated",
         "economic_commitment", "money_earned (count)", "cash amount"])
    for r in econ["five_levels"]:
        add([r["pathway"], r["n"], r["work_completed"], r["opportunity_created"],
             r["externally_validated"], r["economic_commitment"], r["money_earned"], 0])
    add([])
    add(["Process verdicts: functioning_with_delayed_results, incomplete, or ineffective"])
    add(["Pathway", "Verdict", "Why"])
    for v in econ["verdicts"]:
        add([v["pathway"], v["verdict"], v["why"]])
    add([])
    add(["Silence rules (meaningful negative evidence, never a recorded failure)"])
    add(["Pipeline", "Days", "Basis", "Rule"])
    for p, s in econ["silence_rules"].items():
        add([p, s["meaningful_silence_days"], s["basis"], s["rule"]])
    add([])
    add(["Leading indicators (descriptive; 'too small' when n<10)"])
    add(["Indicator", "Slice", "n", "Downstream", "Hits", "Rate pct", "Note"])
    for r in econ["leading_indicators"]:
        add([r["indicator"], r["slice"], r["n"], r["downstream"], r["hits"], r["rate_pct"], r["note"]])
    add([])
    add(["Strongest-process signals (early_signal vs established)"])
    add(["Kind", "Name", "Label", "Detail"])
    for r in econ["strongest_process"][:40]:
        detail = r.get("note") or ""
        if "submitted" in r:
            detail = f"submitted={r['submitted']} replies={r['replies']} interviews={r['interviews']}. " + detail
        add([r.get("kind"), r.get("name"), r.get("label"), detail])
    add([])
    add(["Economic learning ledger"])
    add(["ID", "Process", "Decision", "Pending", "Outcome vs expectation"])
    for r in econ["learning_ledger"]:
        add([r["id"], r["process"], r["decision"], r["pending"], r["outcome_vs_expectation"]])
    add([])
    add(["Demand validation (products and consulting only). Drafts held. No sends."])
    add(["ID", "Price", "Cheapest next validation"])
    for r in econ["demand_validation"]:
        add([r["id"], r.get("price"), r["cheapest_validation"]])
    add([])
    if operational:
        add(["Operational output (not cash)"])
        for k, v in operational.items():
            add([k, v])
    add(["Do not read any rate here as a change in odds of financial independence."])
    vals = [r[:LEDGER_COLS] + [""] * (LEDGER_COLS - len(r)) for r in vals][:LEDGER_ROWS]
    while len(vals) < LEDGER_ROWS:
        vals.append([""] * LEDGER_COLS)
    return vals


def write_local(queue: Path, econ: dict) -> Path:
    path = Path(queue) / "funnels" / "economic-pathways.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(econ, indent=2, default=str) + "\n", encoding="utf-8")
    return path


def queue_ledger(queue: Path, econ: dict, operational: dict | None = None, enqueue=None) -> dict:
    vals = ledger_values(econ, operational=operational)
    op = {
        "kind": "sheet_values",
        "spreadsheet_id": PROOF_SHEET,
        "range": f"'{LEDGER_TAB}'!A1:{chr(ord('A') + LEDGER_COLS - 1)}{LEDGER_ROWS}",
        "values": vals,
        "key": "proof-sheet:odds-ledger",
        "source": "economic_pathways.py",
    }
    if enqueue is None:
        import google_outbox
        enqueue = google_outbox.enqueue
    enqueue(Path(queue), op)
    return op
