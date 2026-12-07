#!/usr/bin/python3
"""Effective-attempt accounting and required-volume model (t1109u/t1111u).

No Grok. Does not change job application rules. Distinguishes investigations
from distinct economic attempts. Labels measured rates versus assumed priors.
"""
from __future__ import annotations

import datetime as dt
import json
import math
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")

HORIZONS = (7, 14, 28)
TARGETS = (0.80, 0.95)
# Daily cold-email cap per inbox (deliverability), not a conversion rate.
DELIVERABILITY_CAP = 25

# Assumed priors for a significant financial result (paid agreement or cash).
# These are not measured in our data. Sensitivity bands are included.
PRIORS = {
    "consulting": {
        "rate": 0.005,
        "low": 0.002,
        "high": 0.02,
        "lag_days": 14,
        "lag_low": 7,
        "lag_high": 21,
        "attempt": "delivered outreach to a distinct company and offer",
        "basis": "assumed",
    },
    "products": {
        # In-session completion given a genuine buyer checkout, not page views.
        "rate": 0.30,
        "low": 0.10,
        "high": 0.50,
        "lag_days": 0,
        "lag_low": 0,
        "lag_high": 1,
        "attempt": "possible-real checkout session (self-tests excluded)",
        "basis": "assumed, Baymard-inspired in-session completion near 30%",
    },
    "podcast_sponsorships": {
        "rate": 0.01,
        "low": 0.003,
        "high": 0.03,
        "lag_days": 21,
        "lag_low": 14,
        "lag_high": 28,
        "attempt": "delivered sponsor or Patreon ask to a distinct buyer",
        "basis": "assumed",
    },
    "partnerships": {
        "rate": 0.01,
        "low": 0.003,
        "high": 0.03,
        "lag_days": 21,
        "lag_low": 14,
        "lag_high": 28,
        "attempt": "delivered partnership ask to a distinct counterpart",
        "basis": "assumed",
    },
    "freelance": {
        "rate": 0.02,
        "low": 0.005,
        "high": 0.05,
        "lag_days": 10,
        "lag_low": 5,
        "lag_high": 21,
        "attempt": "delivered bid or proposal on a distinct listing",
        "basis": "assumed",
    },
    "employment": {
        # Observed offer rate is 0/3 interviews and 0/457 applications, too
        # small and too early to estimate. Lag is typically longer than 28 days.
        "rate": None,
        "low": None,
        "high": None,
        "lag_days": 42,
        "lag_low": 28,
        "lag_high": 90,
        "attempt": "submitted application (rules unchanged; safety net only)",
        "basis": "lag assumed from typical hiring; offer rate not estimated (0 observed, sample still maturing)",
    },
    "relationships": {
        "rate": None,
        "low": None,
        "high": None,
        "lag_days": 30,
        "lag_low": 14,
        "lag_high": 90,
        "attempt": "delivered message to a distinct person",
        "basis": "reply rate is measured; cash conversion is not (0 cash)",
    },
}

FUNNEL_STAGES = (
    "qualified",
    "delivered",
    "replies",
    "conversations",
    "proposals",
    "agreements",
    "payments",
)


def attempts_for(rate: float, target: float) -> int | None:
    """Smallest n such that 1-(1-r)^n >= target, for independent attempts."""
    if rate is None or rate <= 0 or rate >= 1 or target <= 0 or target >= 1:
        return None
    return int(math.ceil(math.log(1.0 - target) / math.log(1.0 - rate)))


def productive_days(horizon_days: int, lag_days: int) -> int:
    return max(0, int(horizon_days) - int(lag_days))


def daily_required(n: int | None, horizon_days: int, lag_days: int) -> int | None:
    """Attempts per day so n can mature inside the horizon.

    An attempt made on day 10 with a 21-day cycle cannot count toward 14 days.
    If lag >= horizon, this pathway cannot contribute to that horizon.
    """
    if n is None:
        return None
    days = productive_days(horizon_days, lag_days)
    if days <= 0:
        return None
    return int(math.ceil(n / days))


def required_table(prior: dict) -> list[dict]:
    rows = []
    rate = prior.get("rate")
    lag = int(prior.get("lag_days") or 0)
    for horizon in HORIZONS:
        for target in TARGETS:
            n = attempts_for(rate, target) if rate else None
            daily = daily_required(n, horizon, lag) if n else None
            rows.append({
                "horizon_days": horizon,
                "target": target,
                "attempts_needed": n,
                "lag_days": lag,
                "productive_days": productive_days(horizon, lag),
                "daily_required": daily,
                "cannot_contribute": daily is None,
                "rate_used": rate,
                "rate_basis": prior.get("basis"),
            })
    return rows


def _norm(value: str) -> str:
    return " ".join((value or "").strip().lower().split())


def effective_key(pathway: str, row: dict) -> str:
    """Collapse overlapping attempts: same company plus same offer, or same person."""
    company = _norm(row.get("company") or row.get("name") or row.get("to_norm") or row.get("key") or "")
    offer = _norm(row.get("offer") or row.get("pathway") or pathway)
    person = _norm(row.get("person") or row.get("to_norm") or "")
    return f"{pathway}|{company}|{person}|{offer}"


def dedupe_attempts(pathway: str, rows: list[dict]) -> list[dict]:
    seen = {}
    out = []
    for row in rows:
        key = effective_key(pathway, row)
        if key in seen:
            continue
        seen[key] = True
        out.append(row)
    return out


def _load_json(path: Path) -> dict | list | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _bounce(row: dict) -> bool:
    return (row.get("status") or "").strip().lower() in {"bounced", "bounce", "failed"}


def funnel_from_counts(counts: dict, notes: dict | None = None) -> dict:
    stages = {}
    for name in FUNNEL_STAGES:
        stages[name] = {
            "count": int(counts.get(name) or 0),
            "note": (notes or {}).get(name, ""),
        }
    return {"stages": stages, "counts": {k: int(counts.get(k) or 0) for k in FUNNEL_STAGES}}


def build_funnels(econ: dict | None, summary: dict | None, volume: dict | None,
                  sent_rows: list[dict] | None = None) -> dict:
    """One funnel per pathway. Bounces are not delivered."""
    totals = {t["pipeline"]: t for t in (summary or {}).get("totals") or []}
    emp = totals.get("employment") or {}
    sent_rows = sent_rows or []
    consulting_sent = [r for r in sent_rows if "consult" in (r.get("source") or "").lower()
                       or "consult" in (r.get("task") or "").lower()
                       or (r.get("offer") or "")]
    # Until consulting sends are tagged, delivered consulting is 0 if none match.
    # Do not treat investor reconnect or job-apply mail as consulting attempts.
    rel_sent = [r for r in sent_rows if not _bounce(r) and r not in consulting_sent]
    bounced = [r for r in sent_rows if _bounce(r)]

    verdicts = {v["pathway"]: v for v in (econ or {}).get("verdicts") or []}
    levels = {r["pathway"]: r for r in (econ or {}).get("five_levels") or []}

    def lvl(path, key, default=0):
        row = levels.get(path) or {}
        return int(row.get(key) or default)

    possible_real = int((volume or {}).get("possible_real") or 0)
    paid = int((volume or {}).get("metrics_paid") or 0)

    funnels = {
        "employment": funnel_from_counts({
            "qualified": emp.get("n") or 0,
            "delivered": max(0, int(emp.get("n") or 0) - int(emp.get("awaiting_our_action") or 0) - int(emp.get("not_pursued") or 0)),
            "replies": emp.get("advanced") or 0,
            "conversations": 0,  # interviews are inside advanced; filled by econ if present
            "proposals": 0,
            "agreements": emp.get("converted") or 0,
            "payments": 0,
        }, {"delivered": "Submitted or otherwise actioned applications (n minus awaiting and not pursued). Application behavior is unchanged.",
            "payments": "No first paycheck recorded. Tracked separately from independent income."}),
        "consulting": funnel_from_counts({
            "qualified": sum(lvl(p, "work_completed") or lvl(p, "opportunity_created")
                             for p in levels if str(p).startswith("consulting")),
            "delivered": len(dedupe_attempts("consulting", [r for r in consulting_sent if not _bounce(r)])),
            "replies": 0,
            "conversations": 0,
            "proposals": 0,
            "agreements": 0,
            "payments": 0,
        }, {"delivered": "Only sent, non-bounced outreach to a distinct company and offer counts.",
            "qualified": "Prospects and drafted offers. Drafts are not attempts."}),
        "products": funnel_from_counts({
            "qualified": 0,
            "delivered": possible_real,
            "replies": 0,
            "conversations": 0,
            "proposals": 0,
            "agreements": 0,
            "payments": paid,
        }, {"delivered": "Possible-real checkout sessions only. Agent self-tests are excluded.",
            "payments": "Stripe paid sessions and charges, actual only."}),
        "podcast_sponsorships": funnel_from_counts({}, {"qualified": "No delivered sponsor asks in the current ledgers."}),
        "partnerships": funnel_from_counts({}, {"qualified": "No delivered partnership asks in the current ledgers."}),
        "freelance": funnel_from_counts({}, {"qualified": "Platform bids are recorded only when delivered on the platform."}),
        "relationships": funnel_from_counts({
            "qualified": (totals.get("relationships") or {}).get("n") or 0,
            "delivered": max(0, int((totals.get("relationships") or {}).get("n") or 0)
                             - int((totals.get("relationships") or {}).get("awaiting_our_action") or 0)
                             - int((totals.get("relationships") or {}).get("not_pursued") or 0)
                             - int((totals.get("relationships") or {}).get("open_no_window") or 0)),
            "replies": (totals.get("relationships") or {}).get("advanced") or 0,
            "conversations": (totals.get("relationships") or {}).get("advanced") or 0,
            "proposals": 0,
            "agreements": (totals.get("relationships") or {}).get("converted") or 0,
            "payments": 0,
        }, {"payments": "Accepted conversations are not cash.",
            "delivered": "Actioned relationship outreach, excluding awaiting and not pursued."}),
    }
    # Interviews from economic sources if present
    src = (econ or {}).get("sources") or {}
    emp_src = src.get("employment") or {}
    # leave conversations as 0 unless we have an explicit interview count in totals
    return {
        "stages": list(FUNNEL_STAGES),
        "pathways": funnels,
        "bounces_excluded": len(bounced),
        "note": "Investigations are not listed here. Bounces do not count as delivered.",
    }


def actual_attempts(funnels: dict) -> dict:
    out = {}
    for path, data in (funnels.get("pathways") or {}).items():
        counts = data.get("counts") or {}
        out[path] = int(counts.get("delivered") or 0)
    return out


def investigations_note(econ: dict | None) -> str:
    return (
        "Investigations (buyer-evidence tickets, checkout classification, audits) "
        "are productive tasks and are reported separately from distinct economic attempts."
    )


def bottleneck(funnels: dict, volume: dict | None, econ: dict | None) -> dict:
    """Single biggest conversion bottleneck from evidence, not a default to send more."""
    paths = funnels.get("pathways") or {}
    cons = (paths.get("consulting") or {}).get("counts") or {}
    prod = (paths.get("products") or {}).get("counts") or {}
    self_n = int((volume or {}).get("self_generated") or 0)
    raw = int((volume or {}).get("raw_sessions") or 0)
    possible = int((volume or {}).get("possible_real") or 0)
    classified = bool((volume or {}).get("classified"))

    # After classification, unpaid self-tests are not a broken checkout.
    if classified and self_n and possible <= 5 and int(prod.get("payments") or 0) == 0:
        return {
            "id": "near-zero-real-buyer-traffic",
            "pathway": "products",
            "summary": (
                f"{self_n} of {raw or self_n + possible} checkout sessions were agent self-tests. "
                f"{possible} isolated sessions remain possible_real, 0 paid. "
                "The live $299, $99 and $149 buyer paths load and match the page price, "
                "including on a mobile viewport, so the binding product gap is traffic, not a broken checkout."
            ),
            "fix": (
                "Keep self-tests out of cohort metrics (installed). "
                "Route real buyers via authorized, personalized outreach and distribution. "
                "Do not treat the 0-of-52 figure as checkout failure."
            ),
            "do_not": "Do not default to more unverified mail or new Stripe products.",
        }
    if int(cons.get("qualified") or 0) > 0 and int(cons.get("delivered") or 0) == 0:
        return {
            "id": "consulting-not-delivered",
            "pathway": "consulting",
            "summary": (
                "Consulting offers and drafts exist, but 0 distinct delivered attempts "
                "are in the sent ledger. Several drafts are X, Upwork, or forum replies, "
                "or email copy without a verified recipient address."
            ),
            "fix": (
                "Deliver only personalized messages with a verified address or an existing "
                "logged channel, after suppression and sent-ledger checks. "
                "Finding a real contact path is the conversion fix, not inventing recipients."
            ),
            "do_not": "Do not send generic blasts or guessed addresses.",
        }
    return {
        "id": "observe",
        "pathway": "",
        "summary": "No single blocker scored above the current evidence threshold.",
        "fix": "Keep feeding existing pathways and update rates as outcomes arrive.",
        "do_not": "",
    }


def build(econ: dict | None = None, summary: dict | None = None,
          volume: dict | None = None, sent_rows: list[dict] | None = None,
          generated: str | None = None) -> dict:
    funnels = build_funnels(econ, summary, volume, sent_rows)
    actual = actual_attempts(funnels)
    pathways = {}
    for name, prior in PRIORS.items():
        table = required_table(prior)
        today = int(actual.get(name) or 0)
        # For a 7/14/28 view, compare today's delivered count to daily_required
        # at the base prior. Employment daily required stays informational only.
        daily_vs = []
        for row in table:
            daily_vs.append({
                **row,
                "actual_delivered": today,
                "shortfall": None if row["daily_required"] is None else max(0, row["daily_required"] - today),
                "apply_behavior": "unchanged" if name == "employment" else "targets_inform_staging_of_real_attempts",
            })
        pathways[name] = {
            "prior": {k: prior[k] for k in prior},
            "actual_delivered": today,
            "required": daily_vs,
        }
    neck = bottleneck(funnels, volume, econ)
    return {
        "generated": generated or "",
        "significant_result": "paid agreement or cash received, not tasks or unsent drafts",
        "deliverability_cap_per_inbox": DELIVERABILITY_CAP,
        "horizons_days": list(HORIZONS),
        "target_probabilities": list(TARGETS),
        "funnels": funnels,
        "pathways": pathways,
        "investigations": investigations_note(econ),
        "bottleneck": neck,
        "volume": volume or {},
        "employment_apply_behavior": "unchanged",
        "note": (
            "Required daily attempts use labeled assumed rates unless a measured "
            "pathway rate has a large enough sample. Sensitivity uses the prior low/high band. "
            "A 1% or 0.5% figure in the table is an assumption, not an observed conversion rate."
        ),
    }


def format_brief_section(model: dict) -> list[str]:
    """Short lines for the morning brief. No invented measured rates."""
    def pick(req, horizon, target):
        for r in req or []:
            if r["horizon_days"] == horizon and abs(r["target"] - target) < 1e-9:
                return r
        return {}

    def fmt(row):
        if not row:
            return "n/a"
        if row.get("cannot_contribute"):
            return "cannot mature in this horizon (lag)"
        if row.get("rate_used") is None:
            return "no measured rate yet"
        basis = "assumed" if "assumed" in (row.get("rate_basis") or "") else "modeled"
        return f"{row['daily_required']}/day ({basis} r={row['rate_used']})"

    parts = []
    for name in ("consulting", "products", "freelance", "podcast_sponsorships", "employment"):
        pth = (model.get("pathways") or {}).get(name) or {}
        req = pth.get("required") or []
        parts.append(
            f"{name} delivered {pth.get('actual_delivered', 0)}, "
            f"14d 80% {fmt(pick(req, 14, 0.80))}, 28d 95% {fmt(pick(req, 28, 0.95))}"
        )
    neck = model.get("bottleneck") or {}
    lines = [
        "Attempts (employment apply rules unchanged): " + "; ".join(parts) + ".",
        "Bottleneck: " + (neck.get("summary") or "none"),
        "Today's fix: " + (neck.get("fix") or "none"),
        (model.get("investigations") or "") + " " + (model.get("note") or ""),
    ]
    return [ln.strip() for ln in lines if ln.strip()]
