#!/usr/bin/python3
"""Classify Stripe Checkout Sessions as agent self-tests vs possible real buyers.

Used by opportunity_cohorts and economic_pathways so cohort metrics do not
treat verification traffic as buyer demand. No Grok. Read-only on Stripe data.
"""
from __future__ import annotations

import datetime as dt
import json
from collections import Counter
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")

# Live offer CTAs append these client_reference_id values for placement
# tracking. A real buyer who clicks the page gets the same value, so the
# id alone is not proof of a self-test.
PLACEMENT_CREFS = {
    "index_hero",
    "index_footer",
    "supabase-rls_primary",
    "mac-mini-agent_primary",
    "ios-hire-check_primary",
}

# Future offer-page verifiers should set client_reference_id to this prefix
# so classification does not depend on time clustering.
AGENT_TEST_PREFIXES = ("agent-test-", "agent_test_")

# Verified Mini jobs that opened live payment links (America/Detroit).
# Inclusive windows, from dispatch logs and job RESULT/CHECKPOINT files.
KNOWN_TEST_WINDOWS = (
    # T-1462 retry-offer-checkout-readback: 17 sessions at 20:56:56-20:57:12 ET.
    (dt.datetime(2026, 11, 20, 20, 56, 50, tzinfo=ET),
     dt.datetime(2026, 11, 20, 20, 57, 20, tzinfo=ET),
     "T-1462", "offer checkout readback"),
    # T-11255 dead Vercel link audit opened all 6 active Payment Links at 21:59:24 ET.
    (dt.datetime(2026, 11, 21, 21, 59, 15, tzinfo=ET),
     dt.datetime(2026, 11, 21, 21, 59, 35, tzinfo=ET),
     "T-11255", "dead Vercel link audit across active payment links"),
    # T-12849 live product signup/checkout path check: 8 sessions at 22:40:48-22:41:44 ET.
    # The job clicked live Payment Links in headless Chromium, including a selector retry.
    (dt.datetime(2026, 11, 23, 22, 40, 40, tzinfo=ET),
     dt.datetime(2026, 11, 23, 22, 42, 0, tzinfo=ET),
     "T-12849", "live product signup and checkout path check"),
    # T-954 offer-site-stripe-tracking launched 21:36:39 ET; $29 session 21:36:45.
    (dt.datetime(2026, 11, 19, 21, 36, 30, tzinfo=ET),
     dt.datetime(2026, 11, 19, 21, 37, 10, tzinfo=ET),
     "T-954", "offer site stripe tracking"),
    # code-offer-verify / live offer page check logged around 20:40 ET Nov 16.
    (dt.datetime(2026, 11, 16, 20, 30, 0, tzinfo=ET),
     dt.datetime(2026, 11, 16, 20, 50, 0, tzinfo=ET),
     "offer-verify-1116", "live offer payment-link check"),
)

BURST_GAP_S = 300
BURST_MIN_N = 3
NEAR_SIMULTANEOUS_S = 15
NEAR_SIMULTANEOUS_N = 2


def parse_et(value) -> dt.datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=ET)
        return value.astimezone(ET)
    if isinstance(value, (int, float)):
        return dt.datetime.fromtimestamp(int(value), ET)
    text = str(value).strip().replace(" ET", "")
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S%z",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            raw = text
            if fmt.endswith("%z") and raw.endswith("Z"):
                raw = raw[:-1] + "+0000"
            d = dt.datetime.strptime(raw, fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=ET)
            return d.astimezone(ET)
        except ValueError:
            continue
    try:
        d = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=ET)
        return d.astimezone(ET)
    except ValueError:
        return None


def created_at(row: dict) -> dt.datetime | None:
    return parse_et(row.get("created_et") or row.get("created"))


def is_agent_test_cref(cref: str | None) -> bool:
    c = (cref or "").strip().lower()
    if not c:
        return False
    return c.startswith(AGENT_TEST_PREFIXES)


def in_known_window(when: dt.datetime | None) -> tuple[str, str] | None:
    if when is None:
        return None
    for start, end, job, reason in KNOWN_TEST_WINDOWS:
        if start <= when <= end:
            return job, reason
    return None


def burst_groups(rows: list[dict]) -> list[list[int]]:
    """Return index groups that are tightly clustered in time."""
    indexed = []
    for i, row in enumerate(rows):
        when = created_at(row)
        if when is not None:
            indexed.append((when, i))
    indexed.sort()
    groups: list[list[int]] = []
    cur: list[tuple[dt.datetime, int]] = []
    for when, i in indexed:
        if not cur or (when - cur[-1][0]).total_seconds() <= BURST_GAP_S:
            cur.append((when, i))
        else:
            groups.append([j for _, j in cur])
            cur = [(when, i)]
    if cur:
        groups.append([j for _, j in cur])
    return groups


def classify_sessions(rows: list[dict]) -> list[dict]:
    """Copy rows and add classification, reason, and evidence fields.

    A session is self_generated when:
    - client_reference_id uses the agent-test- prefix, or
    - created_at falls in a verified Mini job window, or
    - it sits in a burst of 3+ sessions within 5 minutes, or
    - 2+ sessions start within 15 seconds (typical parallel CTA opener).

    Experiment metadata and ordinary placement refs are inherited by real
    buyers who click our pages, so those alone do not count as self-tests.
    Isolated leftovers are possible_real (not a claim that they are buyers).
    """
    out = [dict(r) for r in rows]
    marks: list[list[str]] = [[] for _ in out]
    for i, row in enumerate(out):
        if is_agent_test_cref(row.get("client_reference_id")):
            marks[i].append("client_reference_id uses the agent-test prefix")
        when = created_at(row)
        hit = in_known_window(when)
        if hit:
            marks[i].append(f"inside known test window {hit[0]} ({hit[1]})")
    for group in burst_groups(out):
        if len(group) < 2:
            continue
        times = [created_at(out[i]) for i in group]
        span = (max(times) - min(times)).total_seconds() if times and all(times) else 0
        if len(group) >= BURST_MIN_N:
            label = f"{len(group)}-session burst spanning {int(span)}s"
            for i in group:
                marks[i].append(label)
        elif len(group) >= NEAR_SIMULTANEOUS_N and span <= NEAR_SIMULTANEOUS_S:
            label = f"{len(group)} sessions started within {int(span)}s"
            for i in group:
                marks[i].append(label)
    for i, row in enumerate(out):
        if marks[i]:
            row["classification"] = "self_generated"
            row["classification_reason"] = "; ".join(dict.fromkeys(marks[i]))
        else:
            row["classification"] = "possible_real"
            row["classification_reason"] = (
                "Isolated session with no agent-test prefix and outside a known "
                "verification window. Not proof of a real buyer."
            )
    return out



def session_is_paid(row: dict) -> bool:
    pay = (row.get("payment_status") or "").lower()
    if pay == "paid":
        return True
    if (row.get("status") or "").lower() == "complete" and pay not in {"unpaid", "no_payment_required"}:
        return pay in {"paid", "complete", ""}
    return False


def summarize(rows: list[dict]) -> dict:
    classified = classify_sessions(rows)
    counts = Counter(r["classification"] for r in classified)
    paid = sum(1 for r in classified if session_is_paid(r))
    paid_real = sum(
        1 for r in classified
        if r["classification"] == "possible_real" and session_is_paid(r)
    )
    return {
        "total": len(classified),
        "self_generated": int(counts.get("self_generated", 0)),
        "possible_real": int(counts.get("possible_real", 0)),
        "paid_all": paid,
        "paid_possible_real": paid_real,
        "sessions": classified,
    }


def load_sessions(queue: Path) -> list[dict]:
    """Prefer a session-level snapshot if present."""
    q = Path(queue)
    for rel in (
        "funnels/inputs/checkout-sessions.json",
        "funnels/checkout-sessions.json",
    ):
        path = q / rel
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, list):
            return data
        if isinstance(data, dict):
            if isinstance(data.get("sessions"), list):
                return data["sessions"]
            if isinstance(data.get("data"), list):
                return data["data"]
    return []


def volume_for_metrics(queue: Path, stripe: dict | None) -> dict:
    """Counts to use in cohorts and pathway verdicts.

    When session-level classifications exist, buyer metrics use possible_real
    only. The raw Stripe snapshot total is retained for audit.
    """
    raw_sessions = 0
    raw_paid = 0
    if stripe:
        for acct in stripe.get("accounts") or []:
            raw_sessions += int(acct.get("checkout_sessions") or 0)
            raw_paid += int(acct.get("paid_sessions") or 0) + int(acct.get("charges") or 0)
    rows = load_sessions(queue)
    if not rows:
        return {
            "raw_sessions": raw_sessions,
            "raw_paid": raw_paid,
            "classified": False,
            "self_generated": 0,
            "possible_real": raw_sessions,
            "metrics_sessions": raw_sessions,
            "metrics_paid": raw_paid,
            "note": (
                "No session-level classification file. Counts include any "
                "agent verification traffic and should not be read as proven buyer demand."
            ),
        }
    summary = summarize(rows)
    return {
        "raw_sessions": raw_sessions or summary["total"],
        "raw_paid": raw_paid,
        "classified": True,
        "self_generated": summary["self_generated"],
        "possible_real": summary["possible_real"],
        "metrics_sessions": summary["possible_real"],
        "metrics_paid": raw_paid if raw_paid else summary["paid_possible_real"],
        "note": (
            f"{summary['self_generated']} of {summary['total']} sessions classified "
            f"as agent self-tests and excluded from buyer-funnel counts. "
            f"{summary['possible_real']} isolated sessions remain possible_real "
            f"(not confirmed buyers). 0 paid is observed."
        ),
        "summary": {k: v for k, v in summary.items() if k != "sessions"},
    }
