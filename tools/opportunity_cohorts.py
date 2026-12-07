#!/usr/bin/python3
"""Opportunity cohorts by pipeline, creation week, stage, age, and outcome.

Reads the existing Mini sources (Jobs Sheet snapshot, sent-ledger, Gmail
snapshot, consulting-like outreach in the sent ledger, Stripe snapshot,
Vercel usage snapshots, Distribution Log, products.tsv, opportunities-seen)
and writes funnels/opportunity-cohorts.tsv plus a Proof Sheet
"Opportunity Cohorts" tab via tools/google_outbox.py.

Failed means an explicit rejection or close. Opportunities still inside the
observed response window, or past it with no observed outcome, are not
treated as failures. Window days come from our own time-to-response data
when we have it; a missing window is labeled, never invented as a success
rate or as an "odds" percentage.

Zero model calls. Does not change job application behavior.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import funnels as fn  # noqa: E402

ET = dt.timezone(dt.timedelta(hours=-5))
PROOF_SHEET = fn.PROOF_SHEET
TAB = "Opportunity Cohorts"
SUMMARY_ROWS = 120
SUMMARY_COLS = 10

PIPELINES = ("employment", "consulting", "products", "relationships")

# Employment stages in funnel order (terminal failed/closed are outcomes, not
# a required hop).
# Linear hops used for conversion. "held" is a side state, not a required hop.
EMP_HOPS = (
    ("listed", "submitted"),
    ("submitted", "confirmed"),
    ("submitted", "recruiter_reply"),
    ("recruiter_reply", "interview"),
    ("interview", "offer"),
)
CONS_HOPS = (
    ("prospect", "outreach_sent"),
    ("outreach_sent", "reply"),
    ("reply", "conversation"),
    ("conversation", "proposal"),
    ("proposal", "contract"),
)
PROD_HOPS = (
    ("developed", "published"),
    ("published", "distributed"),
    ("distributed", "visited"),
    ("checkout_started", "paid"),
)
REL_HOPS = (
    ("outreach_sent", "reply"),
    ("reply", "conversation"),
    ("conversation", "opportunity"),
)
HOPS = {
    "employment": EMP_HOPS,
    "consulting": CONS_HOPS,
    "products": PROD_HOPS,
    "relationships": REL_HOPS,
}

OUTCOMES = (
    "failed",                  # explicit rejection or close-as-failure
    "converted",               # offer, contract, or paid
    "advanced",                # reached a mid stage (reply, interview, ...) and still open
    "not_yet_matured",         # acted, no terminal outcome, age <= observed window
    "unresolved_past_window",  # acted, no terminal outcome, age > observed window (not a failure)
    "awaiting_our_action",     # listed, held, or prospect; we have not submitted or sent yet
    "not_pursued",             # skipped, blocked, or never submitted
    "open_no_window",          # acted and open, but this pipeline has no observed response times
)

APPLIED_RE = fn.APPLIED_RE
NOT_APPLIED_RE = fn.NOT_APPLIED_RE
INTERVIEW_RE = fn.INTERVIEW_RE
OFFER_RE = fn.OFFER_RE

YES_RE = re.compile(r"^(true|yes|y)$", re.I)
NO_RE = re.compile(r"^(false|no|n|0)$", re.I)
FAILED_RE = re.compile(r"reject|closed\s*-\s*ineligible|posting removed|closed\s*-\s*ineligible", re.I)
NOT_PURSUED_RE = re.compile(
    r"skipped|blocked|not submitted|drafted|staged|held|in review queue|submit by hand|"
    r"in progress|outside constraints|required intro video|duplicate|spam stop|"
    r"account required|verification",
    re.I,
)
HELD_RE = re.compile(
    r"drafted|held|staged|in review|submit by hand|in progress|blocked",
    re.I,
)
NO_CONFIRM_RE = re.compile(r"not submitted|no submission|no confirmation|none - not submitted", re.I)
CONFIRM_POS_RE = re.compile(r"true|confirmation|receipt|application submitted|https?://", re.I)

# Consulting outreach: value-first notes and paid-work offers, not job follow-ups.
CONSULT_SUBJ_RE = re.compile(
    r"code review|link preview|quick (timeout |mobile load |rendering |launch |share preview )?note|"
    r"one thing i noticed|quick share preview|app review rescue",
    re.I,
)
CONSULT_SOURCES = {
    "code-review-offer",
    "Upwork",
    "Reddit r/forhire",
    "Reddit r/forhire / Terac",
    "Terac public listing via r/forhire",
    "Terac public listings via r/forhire lead",
    "Reddit r/slavelabour",
    "Apple Developer Forums",
    "Chrome extension directory",
    "Chrome extension launch site",
    "ada-docket",
}
# Employment follow-up subjects (already represented as Jobs Sheet rows).
EMP_FOLLOWUP_RE = re.compile(
    r"following up on|checking in on|quick hello about|who is hiring|"
    r"\bapplication\b|senior |staff |principal |founding engineer|mobile application",
    re.I,
)
REL_SOURCES = {
    "investor-reconnect-1120",
    "recommendation-swap",
    "sponsor",
    "linkedin",
    "LinkedIn Messaging",
    "LinkedIn invitations",
    "LinkedIn notifications",
    "LinkedIn",
}

MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}


def now_et(when: dt.datetime | None = None) -> dt.datetime:
    return fn.now_et(when)


def parse_date(text: str, default_year: int | None = None) -> dt.datetime | None:
    """Parse Jobs Sheet and ledger dates, including 'Nov 15' and 'Nov 3'."""
    raw = (text or "").strip()
    if not raw:
        return None
    got = fn.parse_ts(raw)
    if got:
        return got
    # "Nov 15", "Nov 3", "November 15, 2026"
    m = re.match(r"^([A-Za-z]+)\s+(\d{1,2})(?:,?\s*(\d{4}))?$", raw)
    if m:
        mon = MONTHS.get(m.group(1)[:3].lower())
        if mon:
            year = int(m.group(3) or default_year or now_et().year)
            try:
                return dt.datetime(year, mon, int(m.group(2)), tzinfo=ET)
            except ValueError:
                return None
    # Bare date inside a longer note: 2026-11-19
    m = re.search(r"(20\d{2}-\d{2}-\d{2})", raw)
    if m:
        return fn.parse_ts(m.group(1))
    return None


def iso_week(when: dt.datetime | None) -> str:
    if when is None:
        return "unknown"
    return when.strftime("%G-W%V")


def age_days(created: dt.datetime | None, now: dt.datetime) -> int | None:
    if created is None:
        return None
    return max(0, int((now - created).total_seconds() // 86400))


def percentile(xs: list[float], p: float) -> float | None:
    if not xs:
        return None
    s = sorted(xs)
    if len(s) == 1:
        return float(s[0])
    k = (len(s) - 1) * (p / 100.0)
    f = int(math.floor(k))
    c = min(f + 1, len(s) - 1)
    if f == c:
        return float(s[f])
    return float(s[f] + (s[c] - s[f]) * (k - f))


def flag_yes(cell: str) -> bool | None:
    v = (cell or "").strip()
    if not v:
        return None
    if YES_RE.match(v):
        return True
    if NO_RE.match(v):
        return False
    return None


def _status_blob(row: dict) -> str:
    return f"{row.get('Status') or ''} {row.get('Stage') or ''}".strip()


def confirmation_positive(cell: str) -> bool:
    v = (cell or "").strip()
    if not v or NO_CONFIRM_RE.search(v):
        return False
    if YES_RE.match(v) or CONFIRM_POS_RE.search(v):
        return True
    return False


def is_submitted(row: dict) -> bool:
    """A row counts as a submitted application.

    Broader than funnels.py, which only treats Is application == 'TRUE' (plus
    a Status/Stage regex). The Jobs Sheet also uses 'Yes' (93 rows in the
    2026-11-20 snapshot, all with an Applied date, many with confirmations).
    That undercount is a measurement issue, not a change in how we apply.
    """
    blob = _status_blob(row)
    if NOT_APPLIED_RE.search(blob) and not APPLIED_RE.search(blob) and not FAILED_RE.search(blob):
        # Pure held/skipped/blocked with no submitted/rejected marker.
        if flag_yes(row.get("Is application", "")) is True and not NOT_APPLIED_RE.search(blob):
            return True
        if confirmation_positive(row.get("Confirmation", "")) and not NO_CONFIRM_RE.search(
            row.get("Confirmation", "")
        ):
            # Unusual, but a confirmation beats a blank status.
            if not NOT_APPLIED_RE.search(blob):
                return True
        return False
    if FAILED_RE.search(blob) or (APPLIED_RE.search(blob) and not NOT_APPLIED_RE.search(blob)):
        return True
    if flag_yes(row.get("Is application", "")) is True:
        return True
    if confirmation_positive(row.get("Confirmation", "")) and not NOT_APPLIED_RE.search(blob):
        return True
    return False


def is_held(row: dict) -> bool:
    blob = _status_blob(row)
    if is_submitted(row):
        return False
    return bool(HELD_RE.search(blob) or NOT_APPLIED_RE.search(blob))


def is_failed(row: dict) -> bool:
    blob = _status_blob(row)
    if re.search(r"closed\s*-\s*ineligible|posting removed", blob, re.I):
        return True
    if re.search(r"reject", blob, re.I):
        return True
    return False


def is_not_pursued(row: dict) -> bool:
    if is_submitted(row) or is_failed(row):
        return False
    blob = _status_blob(row)
    if re.search(r"\bskipped\b|\bclosed\b", blob, re.I) and not is_submitted(row):
        return True
    if NOT_APPLIED_RE.search(blob) and not is_held(row):
        return True
    return False


def recruiter_reply_positive(cell: str) -> bool:
    v = (cell or "").strip()
    if not v or NO_RE.match(v):
        return False
    if YES_RE.match(v):
        return True
    # Narrative: inbound LinkedIn or ongoing recruiter contact.
    if re.search(r"linkedin:|asked |invited |ongoing contact|replied ", v, re.I):
        return True
    return False


def reply_at(row: dict) -> dt.datetime | None:
    """Best available timestamp for a recruiter reply."""
    cell = (row.get("Recruiter reply") or "").strip()
    # Prefer an inbound date in the narrative (first YYYY-MM-DD).
    if cell and not YES_RE.match(cell) and not NO_RE.match(cell):
        # "2026-11-17 LinkedIn: asked ... / replied 2026-11-19" -> inbound 11-17
        first = re.search(r"(20\d{2}-\d{2}-\d{2})", cell)
        if first:
            return parse_date(first.group(1))
    return parse_date(row.get("Last update") or "")


def created_at_job(row: dict, default_year: int) -> dt.datetime | None:
    return (
        parse_date(row.get("Applied date") or "", default_year)
        or parse_date(row.get("Date") or "", default_year)
        or parse_date(row.get("Last update") or "", default_year)
    )


def load_inputs_json(queue: Path, name: str, now: dt.datetime) -> tuple[dict | None, dict]:
    """Load a funnel snapshot even if stale. Freshness is returned, not dropped."""
    path = fn.inputs_dir(queue) / name
    meta = {"name": name, "present": path.is_file(), "as_of": None, "age_h": None, "stale": None, "problem": ""}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        meta["problem"] = f"no snapshot funnels/inputs/{name}"
        return None, meta
    except ValueError:
        meta["problem"] = f"unreadable snapshot funnels/inputs/{name}"
        return None, meta
    as_of = parse_date(str(data.get("as_of") or ""))
    meta["as_of"] = data.get("as_of")
    if as_of:
        age_h = (now - as_of).total_seconds() / 3600
        meta["age_h"] = round(age_h, 1)
        meta["stale"] = age_h > fn.SNAPSHOT_MAX_H
        if meta["stale"]:
            meta["problem"] = f"stale snapshot {name} ({age_h:.0f} h old, max {fn.SNAPSHOT_MAX_H} h; still used for cohorts)"
    else:
        meta["problem"] = f"snapshot {name} has no as_of (still used if rows exist)"
    return data, meta


def read_jobs(queue: Path, now: dt.datetime) -> tuple[list[dict], str, dict]:
    meta, m = load_inputs_json(queue, "jobs.meta.json", now)
    path = fn.inputs_dir(queue) / "jobs.csv"
    freshness = dict(m)
    if not path.is_file():
        freshness["problem"] = freshness.get("problem") or "no Jobs snapshot"
        return [], f"Jobs Sheet {fn.JOBS_URL}", freshness
    with path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    as_of = (meta or {}).get("as_of") if meta else None
    src = f"Jobs Sheet {fn.JOBS_URL} (Jobs tab, snapshot {as_of or 'unspecified'})"
    return rows, src, freshness


def employment_opportunities(queue: Path, now: dt.datetime) -> tuple[list[dict], dict]:
    rows, source, freshness = read_jobs(queue, now)
    default_year = now.year
    opps = []
    notes = []
    yes_n = true_n = 0
    for r in rows:
        flag = (r.get("Is application") or "").strip()
        if flag == "Yes":
            yes_n += 1
        if flag == "TRUE":
            true_n += 1
        submitted = is_submitted(r)
        held = is_held(r)
        failed = is_failed(r)
        not_pursued = is_not_pursued(r) or (not submitted and not held and bool(_status_blob(r)) and NOT_PURSUED_RE.search(_status_blob(r)))
        confirmed = confirmation_positive(r.get("Confirmation", "")) and submitted
        interview = flag_yes(r.get("Interview process") or "") is True or bool(
            INTERVIEW_RE.search(_status_blob(r))
        )
        offer = bool(OFFER_RE.search(_status_blob(r)))
        # Interview or offer implies a reply happened even if the column is blank.
        reply = bool(recruiter_reply_positive(r.get("Recruiter reply") or "") or interview or offer)
        created = created_at_job(r, default_year)
        reached = ["listed"]
        if held:
            reached.append("held")
        if submitted:
            reached.append("submitted")
        if confirmed:
            reached.append("confirmed")
        if reply:
            reached.append("recruiter_reply")
        if interview:
            reached.append("interview")
        if offer:
            reached.append("offer")
        if offer:
            stage = "offer"
        elif interview:
            stage = "interview"
        elif reply:
            stage = "recruiter_reply"
        elif confirmed:
            stage = "confirmed"
        elif submitted:
            stage = "submitted"
        elif held:
            stage = "held"
        elif not_pursued:
            stage = "listed"
        else:
            stage = "listed"
        company = (r.get("Company") or "").strip()
        role = (r.get("Role") or "").strip()
        opps.append({
            "pipeline": "employment",
            "key": f"job:{(company or '?').lower()}|{(role or '?').lower()}|{r.get('URL') or ''}",
            "name": f"{company} / {role}".strip(" /"),
            "created_at": created,
            "cohort_week": iso_week(created),
            "stage": stage,
            "stages_reached": reached,
            "failed": failed,
            "converted": offer,
            "advanced_open": bool((reply or interview) and not failed and not offer),
            "not_pursued": bool(not_pursued and not submitted),
            "response_days": (
                age_days(created, reply_at(r)) if submitted and reply and created and reply_at(r) else None
            ),
            "age_days": age_days(created, now),
            "source": source,
            "evidence": {
                "status": r.get("Status") or "",
                "stage": r.get("Stage") or "",
                "applied_date": r.get("Applied date") or "",
                "is_application": r.get("Is application") or "",
                "confirmation": (r.get("Confirmation") or "")[:80],
                "recruiter_reply": (r.get("Recruiter reply") or "")[:80],
                "interview_process": r.get("Interview process") or "",
            },
        })
    if yes_n:
        notes.append(
            f"Jobs Sheet uses Is application='Yes' on {yes_n} rows and 'TRUE' on {true_n}; "
            "cohorts count both as applications. funnels.py currently counts only 'TRUE' plus Status/Stage."
        )
    info = {"source": source, "freshness": freshness, "rows": len(rows), "opps": len(opps), "notes": notes}
    return opps, info


def campaign_of(row: dict) -> str:
    return fn.campaign_of(row)


def is_consulting_send(row: dict) -> bool:
    camp = campaign_of(row)
    if camp == "code-review-offer":
        return True
    subj = row.get("subject") or row.get("subject_norm") or ""
    return bool(CONSULT_SUBJ_RE.search(subj))


def is_employment_followup(row: dict) -> bool:
    if is_consulting_send(row):
        return False
    camp = campaign_of(row)
    if camp in {"warm-hiring-hello", "hn-hiring"}:
        return True
    subj = row.get("subject") or row.get("subject_norm") or ""
    return bool(EMP_FOLLOWUP_RE.search(subj)) and camp not in {
        "investor-reconnect-1120", "recommendation-swap", "sponsor", "linkedin",
    }


def load_gmail_inbound(queue: Path, now: dt.datetime) -> tuple[set[str] | None, dict]:
    data, meta = load_inputs_json(queue, "gmail_threads.json", now)
    if not data:
        return None, meta
    return set(data.get("thread_ids") or []), meta


def _thread_id(row: dict) -> str:
    return (row.get("thread_id") or row.get("gmail_message_id") or row.get("to_norm") or "").strip()


def outreach_opportunities(
    queue: Path,
    now: dt.datetime,
    pipeline: str,
    predicate,
) -> tuple[list[dict], dict]:
    ledger = fn.read_tsv(Path(queue) / "sent-ledger.tsv")
    inbound, gmeta = load_gmail_inbound(queue, now)
    by_thread: dict[str, list[dict]] = defaultdict(list)
    for r in ledger:
        if (r.get("status") or "").lower() not in {"sent", ""}:
            continue
        if not predicate(r):
            continue
        tid = _thread_id(r)
        if not tid:
            continue
        by_thread[tid].append(r)
    opps = []
    for tid, rs in by_thread.items():
        rs_sorted = sorted(rs, key=lambda x: x.get("sent_at_et") or "")
        first = rs_sorted[0]
        created = parse_date(first.get("sent_at_et") or "")
        camp = campaign_of(first)
        replied = inbound is not None and tid in inbound
        conversation = replied and len(rs) >= 2
        reached = []
        if pipeline == "consulting":
            reached.append("prospect")
        reached.append("outreach_sent")
        if replied:
            reached.append("reply")
        if conversation:
            reached.append("conversation")
        # proposal/contract are never inferred.
        stage = "conversation" if conversation else ("reply" if replied else "outreach_sent")
        opps.append({
            "pipeline": pipeline,
            "key": f"{pipeline}:{tid}",
            "name": f"{camp} / {first.get('to') or first.get('to_norm') or tid}",
            "created_at": created,
            "cohort_week": iso_week(created),
            "stage": stage,
            "stages_reached": reached,
            "failed": False,  # no explicit close in the sent ledger
            "converted": False,
            "advanced_open": bool(replied and not conversation),
            "not_pursued": False,
            "response_days": None,  # reply timestamps are not in the Gmail snapshot, only thread ids
            "age_days": age_days(created, now),
            "source": "sent-ledger.tsv on the Mini"
            + ("" if inbound is not None else "; Gmail inbound snapshot missing"),
            "evidence": {
                "campaign": camp,
                "subject": (first.get("subject") or "")[:80],
                "sent_at": first.get("sent_at_et") or "",
                "replied": replied if inbound is not None else "unknown",
                "sends_in_thread": len(rs),
            },
        })
    info = {
        "ledger_rows": len(ledger),
        "threads": len(by_thread),
        "gmail": gmeta,
        "inbound_known": inbound is not None,
    }
    return opps, info


def consulting_from_ledger_and_seen(queue: Path, now: dt.datetime) -> tuple[list[dict], dict]:
    sent, sent_info = outreach_opportunities(queue, now, "consulting", is_consulting_send)
    # Opportunity ledger: buying signals and contract asks (prospects, maybe already staged).
    led = fn.read_tsv(Path(queue) / "funnels" / "opportunity-ledger.tsv")
    extra = []
    for r in led:
        kind = (r.get("kind") or "").strip()
        if kind not in {"buying", "pain"} and (r.get("source") or "") not in {"hn-contract"}:
            continue
        if kind == "pain" and (r.get("source") or "") not in {"hn-pain", "hn-contract"}:
            continue
        # pain is a prospect only when the engine already called it qualified or staged;
        # rejected pain is a search miss, not a consulting opportunity that failed commercially.
        state = (r.get("state") or "").strip()
        if kind == "pain" and state == "rejected":
            continue
        if kind == "buying" and state == "rejected":
            # Rejected by our filters, not by the buyer.
            continue
        created = parse_date(r.get("first_seen_et") or "")
        stage = "prospect"
        reached = ["prospect"]
        if (r.get("task") or "").strip():
            # Staged or tasked is still a prospect until outreach is sent.
            stage = "prospect"
        extra.append({
            "pipeline": "consulting",
            "key": f"consult-led:{r.get('fp') or r.get('url') or r.get('title')}",
            "name": (r.get("title") or r.get("url") or "consulting prospect")[:120],
            "created_at": created,
            "cohort_week": iso_week(created),
            "stage": stage,
            "stages_reached": reached,
            "failed": False,
            "converted": False,
            "advanced_open": False,
            "not_pursued": False,
            "response_days": None,
            "age_days": age_days(created, now),
            "source": "funnels/opportunity-ledger.tsv",
            "evidence": {"kind": kind, "state": state, "task": r.get("task") or "", "strategy": r.get("strategy") or ""},
        })
    # opportunities-seen consulting sources, minus ones already in sent threads by company.
    seen = fn.read_tsv(Path(queue) / "opportunities-seen.tsv")
    seen_n = 0
    for r in seen:
        src = (r.get("source") or "").strip()
        if src not in CONSULT_SOURCES and "forhire" not in src.lower() and "upwork" not in src.lower():
            continue
        action = (r.get("action") or "").strip()
        if action.startswith("exclude:") or action in {"skipped", "no-action"}:
            continue
        created = parse_date(r.get("first_seen_et") or r.get("date") or "")
        stage = "prospect"
        reached = ["prospect"]
        if action in {"sent"}:
            stage = "outreach_sent"
            reached = ["prospect", "outreach_sent"]
        extra.append({
            "pipeline": "consulting",
            "key": f"consult-seen:{src}|{r.get('company')}|{r.get('role')}|{r.get('link')}",
            "name": f"{r.get('company') or ''} / {r.get('role') or src}".strip(" /"),
            "created_at": created,
            "cohort_week": iso_week(created),
            "stage": stage,
            "stages_reached": reached,
            "failed": False,
            "converted": False,
            "advanced_open": False,
            "not_pursued": False,
            "response_days": None,
            "age_days": age_days(created, now),
            "source": "opportunities-seen.tsv",
            "evidence": {"action": action, "person": r.get("person") or "", "task": r.get("task") or ""},
        })
        seen_n += 1
    # Dedup by key
    by_key = {}
    for o in sent + extra:
        by_key[o["key"]] = o
    info = {**sent_info, "ledger_prospects": len(extra) - seen_n, "seen_prospects": seen_n, "deduped": len(by_key)}
    return list(by_key.values()), info


def product_opportunities(queue: Path, now: dt.datetime) -> tuple[list[dict], dict]:
    q = Path(queue)
    products = fn.read_tsv(q / "products.tsv")
    try:
        import distribution_log as dlog
        dist_rows = dlog.read_log(dlog.log_path_for(q)) if dlog.log_path_for(q).is_file() else []
    except Exception:
        dist_rows = fn.read_tsv(q / "distribution-log.tsv")
    stripe, smeta = load_inputs_json(q, "stripe.json", now)
    usage_files = list(fn.inputs_dir(q).glob("usage_*.json"))
    usage = {}
    usage_meta = []
    for p in usage_files:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        key = p.stem[len("usage_"):]
        usage[key] = data
        as_of = parse_date(str(data.get("as_of") or ""))
        usage_meta.append({"product": key, "as_of": data.get("as_of"), "visitors": data.get("visitors"),
                           "pageviews": data.get("pageviews")})

    def first_dist(product_name: str, aliases: list[str]) -> dt.datetime | None:
        names = {product_name.lower(), *[a.lower() for a in aliases if a]}
        dates = []
        for r in dist_rows:
            prod = (r.get("product") or "").strip().lower()
            if prod in names or any(n and n in prod for n in names if len(n) > 3):
                d = parse_date(r.get("date_et") or "")
                if d:
                    dates.append(d)
        return min(dates) if dates else None

    def dist_live_count(product_name: str, aliases: list[str]) -> int:
        names = {product_name.lower(), *[a.lower() for a in aliases if a]}
        n = 0
        for r in dist_rows:
            prod = (r.get("product") or "").strip().lower()
            if prod in names or any(n_ and n_ in prod for n_ in names if len(n_) > 3):
                if (r.get("status") or "").strip().lower() in {"live", "published", "complete", "completed", "verified"}:
                    n += 1
        return n

    # Stripe is account-level; we cannot attribute sessions to a product with
    # the snapshot we have, so checkout/paid live on a synthetic "checkout"
    # opportunity plus a note on each product.
    sessions = paid = 0
    if stripe:
        for acct in stripe.get("accounts") or []:
            sessions += int(acct.get("checkout_sessions") or 0)
            paid += int(acct.get("paid_sessions") or 0) + int(acct.get("charges") or 0)
    raw_sessions, raw_paid = sessions, paid
    checkout_vol = {
        "classified": False,
        "self_generated": 0,
        "possible_real": sessions,
        "raw_sessions": sessions,
        "metrics_sessions": sessions,
        "metrics_paid": paid,
        "note": "Counts are aggregate, not one row per session. 0 paid is an observed outcome, not a projection.",
    }
    try:
        import checkout_classify as ccl
        checkout_vol = ccl.volume_for_metrics(q, stripe)
        sessions = int(checkout_vol.get("metrics_sessions") or 0)
        paid = int(checkout_vol.get("metrics_paid") or 0)
        raw_sessions = int(checkout_vol.get("raw_sessions") or raw_sessions)
    except Exception:
        pass

    opps = []
    for r in products:
        key = (r.get("key") or "").strip()
        name = (r.get("name") or key).strip()
        kind = (r.get("kind") or "").strip().lower()
        if not key or kind == "historical":
            continue
        aliases = [a.strip() for a in (r.get("aliases") or "").split("|") if a.strip()]
        created = first_dist(name, aliases)
        u = usage.get(key) or usage.get(key.replace("-", "")) or {}
        visitors = u.get("visitors")
        reached = []
        if kind == "concept":
            reached.append("concept")
            stage = "concept"
        else:
            reached.append("developed")
            stage = "developed"
            if kind == "live" or (r.get("url") or "").startswith("http"):
                reached.append("published")
                stage = "published"
        if dist_live_count(name, aliases) > 0:
            reached.append("distributed")
            stage = "distributed"
        if isinstance(visitors, (int, float)) and visitors > 0:
            reached.append("visited")
            stage = "visited"
        # Per-product paid is unknown from the Stripe snapshot.
        opps.append({
            "pipeline": "products",
            "key": f"product:{key}",
            "name": name,
            "created_at": created,
            "cohort_week": iso_week(created),
            "stage": stage,
            "stages_reached": reached,
            "failed": False,
            "converted": False,
            "advanced_open": "visited" in reached or "distributed" in reached,
            "not_pursued": kind == "concept",
            "response_days": None,
            "age_days": age_days(created, now) if created else None,
            "source": "products.tsv, Distribution Log, funnels/inputs/usage_*.json",
            "evidence": {
                "kind": kind,
                "url": r.get("url") or "",
                "dist_live": dist_live_count(name, aliases),
                "visitors": visitors,
                "usage_as_of": u.get("as_of"),
            },
        })

    if stripe is not None or sessions or paid:
        created = parse_date((stripe or {}).get("window_start") or "") or parse_date((stripe or {}).get("as_of") or "")
        reached = ["checkout_started"] if sessions else []
        if paid:
            reached.append("paid")
        opps.append({
            "pipeline": "products",
            "key": "product:checkout-sessions",
            "name": (
                f"Stripe checkout sessions (possible_real={sessions}, self_generated="
                f"{int(checkout_vol.get('self_generated') or 0)}, window {(stripe or {}).get('window_start') or '?'})"
                if checkout_vol.get("classified")
                else f"Stripe checkout sessions (all live accounts, window {(stripe or {}).get('window_start') or '?'})"
            ),
            "created_at": created,
            "cohort_week": iso_week(created),
            "stage": "paid" if paid else ("checkout_started" if sessions else "published"),
            "stages_reached": reached,
            "failed": False,
            "converted": paid > 0,
            "advanced_open": sessions > 0 and paid == 0,
            "not_pursued": False,
            "response_days": None,
            "age_days": age_days(created, now) if created else None,
            "source": (stripe or {}).get("source") or "Stripe connector snapshot",
            "evidence": {
                "checkout_sessions": sessions,
                "checkout_sessions_raw": raw_sessions,
                "self_generated": checkout_vol.get("self_generated"),
                "possible_real": checkout_vol.get("possible_real"),
                "classified": checkout_vol.get("classified"),
                "paid_sessions_plus_charges": paid,
                "as_of": (stripe or {}).get("as_of"),
                "accounts": len((stripe or {}).get("accounts") or []),
                "note": checkout_vol.get("note") or "Counts are aggregate, not one row per session. 0 paid is an observed outcome, not a projection.",
            },
            # Represent volume so conversions can use session counts.
            "unit_count": sessions or 1,
            "converted_count": paid,
        })
    info = {
        "products": len(products),
        "dist_rows": len(dist_rows),
        "stripe": smeta,
        "usage": usage_meta,
        "checkout_sessions": sessions,
        "checkout_sessions_raw": raw_sessions,
        "checkout_self_generated": checkout_vol.get("self_generated"),
        "checkout_possible_real": checkout_vol.get("possible_real"),
        "checkout_classified": checkout_vol.get("classified"),
        "paid": paid,
    }
    return opps, info


def relationship_opportunities(queue: Path, now: dt.datetime) -> tuple[list[dict], dict]:
    def pred(row: dict) -> bool:
        if is_consulting_send(row) or is_employment_followup(row):
            return False
        camp = campaign_of(row)
        if camp in {"reply-in-thread"}:
            return False
        if camp in {"investor-reconnect-1120", "recommendation-swap", "sponsor", "linkedin"}:
            return True
        # Remaining other-outreach that is not a job follow-up or consult note.
        return camp == "other-outreach"

    sent, info = outreach_opportunities(queue, now, "relationships", pred)
    seen = fn.read_tsv(Path(queue) / "opportunities-seen.tsv")
    extra = []
    for r in seen:
        src = (r.get("source") or "").strip()
        if src not in REL_SOURCES and not src.lower().startswith("linkedin"):
            continue
        action = (r.get("action") or "").strip()
        if action.startswith("exclude:") or action in {"skipped", "no-action"}:
            continue
        created = parse_date(r.get("first_seen_et") or r.get("date") or "")
        reached = ["opportunity"] if action in {"needs-rodney", "accepted", "qualified", "recorded", "sent"} else ["outreach_sent"]
        stage = "opportunity" if "opportunity" in reached else "outreach_sent"
        extra.append({
            "pipeline": "relationships",
            "key": f"rel-seen:{src}|{r.get('company')}|{r.get('person')}|{r.get('link')}",
            "name": f"{r.get('person') or ''} / {r.get('company') or ''} / {r.get('role') or src}".strip(" /"),
            "created_at": created,
            "cohort_week": iso_week(created),
            "stage": stage,
            "stages_reached": reached,
            "failed": False,
            "converted": action == "accepted",
            "advanced_open": action in {"needs-rodney", "qualified", "recorded"},
            "not_pursued": False,
            "response_days": None,
            "age_days": age_days(created, now),
            "source": "opportunities-seen.tsv",
            "evidence": {"action": action, "task": r.get("task") or ""},
        })
    by_key = {}
    for o in sent + extra:
        by_key[o["key"]] = o
    info = {**info, "seen": len(extra), "deduped": len(by_key)}
    return list(by_key.values()), info


def response_window(opps: list[dict]) -> dict:
    """Observed time-to-response for a pipeline. Never invents a percentage."""
    days = [float(o["response_days"]) for o in opps if o.get("response_days") is not None]
    n = len(days)
    if n == 0:
        return {
            "n": 0,
            "median_days": None,
            "p90_days": None,
            "window_days": None,
            "rule": "no observed response times; open items are open_no_window, not failed and not assumed mature",
        }
    med = percentile(days, 50)
    p90 = percentile(days, 90)
    if n < 3:
        window = int(math.ceil(max(days)))
        rule = f"small sample (n={n}); window is ceil(max observed)={window}d, not a p90"
    else:
        window = max(1, int(math.ceil(p90 or 1)))
        rule = f"window is ceil(observed p90)={window}d from n={n} response times"
    return {
        "n": n,
        "median_days": None if med is None else round(med, 2),
        "p90_days": None if p90 is None else round(p90, 2),
        "window_days": window,
        "rule": rule,
        "observed_days": sorted(days),
    }


def has_been_actioned(opp: dict) -> bool:
    """Response-window logic applies only after we submitted or sent outreach.

    Inbound recruiter threads with no application are 'advanced', not submitted.
    Listed or held rows are awaiting our action, not delayed employer responses.
    """
    reached = opp.get("stages_reached") or []
    pipe = opp.get("pipeline")
    if pipe == "employment":
        return "submitted" in reached
    if pipe in {"consulting", "relationships"}:
        return "outreach_sent" in reached
    if pipe == "products":
        return "checkout_started" in reached
    return bool(reached)


def classify_outcome(opp: dict, window: dict) -> str:
    if opp.get("converted"):
        return "converted"
    if opp.get("failed"):
        return "failed"
    if opp.get("not_pursued"):
        return "not_pursued"
    if opp.get("advanced_open"):
        return "advanced"
    if not has_been_actioned(opp):
        return "awaiting_our_action"
    age = opp.get("age_days")
    w = window.get("window_days")
    if w is None or age is None:
        return "open_no_window" if w is None else "not_yet_matured"
    if age <= w:
        return "not_yet_matured"
    return "unresolved_past_window"


def apply_outcomes(opps: list[dict], windows: dict[str, dict]) -> None:
    for o in opps:
        w = windows.get(o["pipeline"], {"window_days": None})
        o["outcome"] = classify_outcome(o, w)
        o["window_days"] = w.get("window_days")


def collect(queue: Path, now: dt.datetime) -> dict:
    emp, emp_info = employment_opportunities(queue, now)
    cons, cons_info = consulting_from_ledger_and_seen(queue, now)
    prod, prod_info = product_opportunities(queue, now)
    rel, rel_info = relationship_opportunities(queue, now)
    opps = emp + cons + prod + rel
    windows = {
        "employment": response_window(emp),
        "consulting": response_window(cons),
        "products": response_window(prod),
        "relationships": response_window(rel),
    }
    apply_outcomes(opps, windows)
    return {
        "generated": now.strftime("%Y-%m-%d %H:%M ET"),
        "opps": opps,
        "windows": windows,
        "sources": {
            "employment": emp_info,
            "consulting": cons_info,
            "products": prod_info,
            "relationships": rel_info,
        },
    }


def _units(o: dict) -> int:
    return int(o.get("unit_count") or 1)


def cohort_rows(opps: list[dict]) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for o in opps:
        key = (o["pipeline"], o["cohort_week"], o["stage"], o["outcome"])
        g = groups.get(key)
        if not g:
            g = {
                "pipeline": o["pipeline"],
                "cohort_week": o["cohort_week"],
                "stage": o["stage"],
                "outcome": o["outcome"],
                "count": 0,
                "ages": [],
            }
            groups[key] = g
        g["count"] += _units(o)
        if o.get("age_days") is not None:
            g["ages"].extend([o["age_days"]] * _units(o))
    rows = []
    for g in groups.values():
        rows.append({
            "pipeline": g["pipeline"],
            "cohort_week": g["cohort_week"],
            "stage": g["stage"],
            "outcome": g["outcome"],
            "count": g["count"],
            "median_age_days": None if not g["ages"] else round(percentile(g["ages"], 50) or 0, 1),
        })
    rows.sort(key=lambda r: (PIPELINES.index(r["pipeline"]) if r["pipeline"] in PIPELINES else 9,
                             r["cohort_week"], r["stage"], r["outcome"]))
    return rows


def _reached(o: dict, stage: str) -> bool:
    return stage in (o.get("stages_reached") or []) or o.get("stage") == stage


def _hop_to_count(o: dict, dst: str) -> int:
    if dst == "paid" and o.get("converted_count") is not None:
        return int(o.get("converted_count") or 0)
    return _units(o) if _reached(o, dst) else 0


def stage_conversions(opps: list[dict], hops: dict | None = None) -> list[dict]:
    """Conversion for each configured hop, all rows and mature-only.

    Mature-only excludes not_yet_matured and open_no_window so early cohorts
    do not look like they failed a hop they have not had time to complete.
    Rates are counts over a denominator, never presented as a change in odds.
    """
    hops = hops or HOPS
    out = []
    by_p: dict[str, list[dict]] = defaultdict(list)
    for o in opps:
        by_p[o["pipeline"]].append(o)
    for pipeline, pairs in hops.items():
        rows = by_p.get(pipeline) or []
        for src, dst in pairs:
            for label, subset in (
                ("all", rows),
                ("mature_only", [o for o in rows if o.get("outcome") not in {"not_yet_matured", "open_no_window"}]),
            ):
                den = sum(_units(o) for o in subset if _reached(o, src))
                num = sum(_hop_to_count(o, dst) for o in subset if _reached(o, src))
                rate = None if den == 0 else round(100.0 * num / den, 1)
                out.append({
                    "pipeline": pipeline,
                    "from_stage": src,
                    "to_stage": dst,
                    "subset": label,
                    "reached_from": den,
                    "reached_to": num,
                    "rate_pct": rate,
                })
    return out


def pipeline_totals(opps: list[dict]) -> list[dict]:
    rows = []
    for p in PIPELINES:
        subset = [o for o in opps if o["pipeline"] == p]
        c = Counter()
        n = 0
        for o in subset:
            u = _units(o)
            n += u
            c[o["outcome"]] += u
        rows.append({"pipeline": p, "n": n, **{k: c.get(k, 0) for k in OUTCOMES}})
    return rows


def write_local(queue: Path, result: dict) -> dict:
    q = Path(queue)
    outdir = q / "funnels"
    outdir.mkdir(parents=True, exist_ok=True)
    detail = outdir / "opportunity-cohorts.tsv"
    fields = [
        "pipeline", "cohort_week", "name", "stage", "outcome", "age_days",
        "window_days", "response_days", "stages_reached", "source", "key",
    ]
    with detail.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", extrasaction="ignore")
        w.writeheader()
        for o in result["opps"]:
            row = {k: o.get(k, "") for k in fields}
            row["created_at"] = o["created_at"].strftime("%Y-%m-%d") if o.get("created_at") else ""
            row["stages_reached"] = ",".join(o.get("stages_reached") or [])
            w.writerow({k: "" if row.get(k) is None else row[k] for k in fields})
    cohorts = cohort_rows(result["opps"])
    conv = stage_conversions(result["opps"])
    totals = pipeline_totals(result["opps"])
    summary = {
        "generated": result["generated"],
        "windows": result["windows"],
        "totals": totals,
        "cohorts": cohorts,
        "conversions": conv,
        "sources": _jsonable(result["sources"]),
        "n_opps": len(result["opps"]),
    }
    (outdir / "opportunity-cohorts-summary.json").write_text(
        json.dumps(summary, indent=2, default=str) + "\n", encoding="utf-8"
    )
    return {"detail": str(detail), "summary": str(outdir / "opportunity-cohorts-summary.json")}


def _jsonable(obj):
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, dt.datetime):
        return obj.strftime("%Y-%m-%d %H:%M ET")
    return obj


def sheet_values(result: dict) -> list[list[str]]:
    when = result["generated"]
    vals: list[list[str]] = []

    def add(row: list) -> None:
        vals.append([str("" if c is None else c)[:300] for c in row] + [""] * (SUMMARY_COLS - len(row)))

    add([f"Opportunity Cohorts {when} (Grok-free). Failed is an explicit rejection or close. "
         "Not-yet-matured is inside the observed response window. Unresolved past window is not a failure. "
         "Rates are stage counts, not a change in financial-independence odds."])
    add(["Sources: Jobs Sheet snapshot, sent-ledger.tsv, Gmail inbound snapshot, "
         "funnels/opportunity-ledger.tsv, opportunities-seen.tsv, products.tsv, "
         "Distribution Log, Stripe snapshot, Vercel usage snapshots."])
    # Freshness
    add(["Pipeline", "Source freshness", "Notes", "", "", "", "", "", "", ""])
    for p, info in result["sources"].items():
        fresh = info.get("freshness") or info.get("gmail") or info.get("stripe") or {}
        if isinstance(fresh, dict):
            bit = (f"as_of={fresh.get('as_of') or '?'} age_h={fresh.get('age_h')} "
                   f"stale={fresh.get('stale')} {fresh.get('problem') or ''}".strip())
        else:
            bit = ""
        notes = info.get("notes") or []
        add([p, bit, " | ".join(notes) if isinstance(notes, list) else str(notes)])
    add([])
    add(["Observed response windows (from our data only)"])
    add(["Pipeline", "n observed", "median days", "p90 days", "window days used", "Rule"])
    for p in PIPELINES:
        w = result["windows"][p]
        add([p, w.get("n"), w.get("median_days"), w.get("p90_days"), w.get("window_days") or "none", w.get("rule")])
    add([])
    add(["Pipeline totals (each opportunity counted once, except Stripe checkout uses session counts)"])
    add(["Pipeline", "n", "failed", "converted", "advanced", "not_yet_matured",
         "unresolved_past_window", "awaiting_our_action", "not_pursued", "open_no_window"])
    for t in pipeline_totals(result["opps"]):
        add([t["pipeline"], t["n"], t["failed"], t["converted"], t["advanced"],
             t["not_yet_matured"], t["unresolved_past_window"], t["awaiting_our_action"],
             t["not_pursued"], t["open_no_window"]])
    add([])
    add(["Cohorts by creation week, current stage, and outcome"])
    add(["Pipeline", "Cohort week", "Stage", "Outcome", "Count", "Median age (days)"])
    for r in cohort_rows(result["opps"]):
        add([r["pipeline"], r["cohort_week"], r["stage"], r["outcome"], r["count"], r["median_age_days"]])
    add([])
    add(["Stage conversion. mature_only drops not_yet_matured and open_no_window. "
         "A blank rate means the denominator is 0."])
    add(["Pipeline", "From", "To", "Subset", "Reached from", "Reached to", "Rate pct"])
    for c in stage_conversions(result["opps"]):
        add([c["pipeline"], c["from_stage"], c["to_stage"], c["subset"],
             c["reached_from"], c["reached_to"], "" if c["rate_pct"] is None else c["rate_pct"]])
    add([])
    add(["Measurement notes"])
    add(["Do not read a conversion rate as a change in odds of financial independence."])
    add(["Employment 'Yes' and 'TRUE' in Is application both count as submitted here."])
    add(["Inbound recruiter threads with Is application FALSE are advanced, not submitted applications."])
    add(["Response windows apply only after we submit or send outreach. Listed and held rows are awaiting_our_action."])
    add(["Product checkout is aggregate (Stripe snapshot). Individual session dates are unknown."])
    add(["Consulting proposal and contract stages stay at 0 until a source records them."])
    # Pad / clear leftovers
    vals = [r[:SUMMARY_COLS] + [""] * (SUMMARY_COLS - len(r)) for r in vals][:SUMMARY_ROWS]
    while len(vals) < SUMMARY_ROWS:
        vals.append([""] * SUMMARY_COLS)
    return vals


def queue_sheet(queue: Path, result: dict, enqueue=None) -> dict:
    vals = sheet_values(result)
    op = {
        "kind": "sheet_values",
        "spreadsheet_id": PROOF_SHEET,
        "range": f"'{TAB}'!A1:{chr(ord('A') + SUMMARY_COLS - 1)}{SUMMARY_ROWS}",
        "values": vals,
        "key": "proof-sheet:opportunity-cohorts",
        "source": "opportunity_cohorts.py",
    }
    if enqueue is None:
        import google_outbox
        enqueue = google_outbox.enqueue
    enqueue(Path(queue), op)
    return op


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build opportunity cohorts and queue the Proof Sheet tab")
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--now", default="", help="ISO timestamp in ET, for tests")
    ap.add_argument("--write", action="store_true", help="write local TSV/JSON")
    ap.add_argument("--enqueue-sheet", action="store_true", help="queue Proof Sheet Opportunity Cohorts tab")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    now = parse_date(args.now) if args.now else now_et()
    if now and now.tzinfo is None:
        now = now.replace(tzinfo=ET)
    result = collect(Path(args.queue), now)
    totals = pipeline_totals(result["opps"])
    print(f"generated {result['generated']}")
    for t in totals:
        print(f"{t['pipeline']}\tn={t['n']}\tfailed={t['failed']}\tconverted={t['converted']}\t"
              f"advanced={t['advanced']}\tnot_yet_matured={t['not_yet_matured']}\t"
              f"unresolved_past_window={t['unresolved_past_window']}\t"
              f"awaiting_our_action={t['awaiting_our_action']}\t"
              f"not_pursued={t['not_pursued']}\topen_no_window={t['open_no_window']}")
    for p, w in result["windows"].items():
        print(f"window {p}\tn={w['n']}\tmedian={w['median_days']}\tp90={w['p90_days']}\t"
              f"window_days={w['window_days']}\t{w['rule']}")
    if args.dry_run:
        return 0
    if args.write or args.enqueue_sheet:
        paths = write_local(Path(args.queue), result)
        print(f"wrote {paths['detail']}")
        print(f"wrote {paths['summary']}")
    if args.enqueue_sheet:
        op = queue_sheet(Path(args.queue), result)
        print(f"queued {op['key']} range={op['range']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
