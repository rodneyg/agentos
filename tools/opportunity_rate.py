#!/usr/bin/env python3
"""Dollars of opportunity created per second (t2385u, t2386u, t2387u; Dec 6 2026).

One opportunity = one counterparty + offer, dated at its first real external action, with evidence:
Gmail Sent ids (sent-ledger.tsv), Jobs Sheet rows with a submitted status, X post URLs, calendar events.
Writes state/opportunity_rate.json and appends state/opportunity_rate_history.jsonl. Read-only on sources.

Headline = probability-weighted dollars per second. Jobs count as ONE slot (Rodney can take one job):
median live salary x P(at least one offer). Contracts and product sales stack, each weighted by close odds.
Close odds start from a benchmark prior and update from our own paid results (Beta prior, see LANES).
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import statistics
import sys
import time
from pathlib import Path
from zoneinfo import ZoneInfo

AQ = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
ST = AQ / "state"
OUT = ST / "opportunity_rate.json"
HIST = ST / "opportunity_rate_history.jsonl"
SEEN = ST / "opportunity_rate" / "first_seen.json"
CAL_SEED = ST / "opportunity_rate" / "calendar_calls.tsv"
WINS = ST / "opportunity_rate" / "wins.json"   # optional manual closes: {"contract": 0, "offer_email": 0, ...}
ET = ZoneInfo("America/Detroit")
WINDOWS = {"7d": 7 * 86400, "30d": 30 * 86400, "90d": 90 * 86400}
SEC_YR = 31_536_000
BENCH = [
    {"key": "b100m", "label": "$100M/yr ARR (about a $1B company)", "usd_per_sec": 100e6 / SEC_YR},
    {"key": "b1b", "label": "$1B/yr revenue", "usd_per_sec": 1e9 / SEC_YR},
    {"key": "goal", "label": "$1k/day goal", "usd_per_sec": 1000 / 86400},
    {"key": "g30k", "label": "$30k/month", "usd_per_sec": 30000 * 12 / SEC_YR},
]
CONTRACT_RATE = 110.0          # Rodney's stated contract rate in sent emails ($110/hr)
JOB_FLOOR = 150000.0           # Rodney's salary floor, used only when no range is posted (flagged estimate)
P_OFFER_GIVEN_INTERVIEW = 0.20  # benchmark: roughly 1 in 5 interview loops end in an offer
# lane: (prior mean, prior strength in pseudo-attempts). Posterior p = (prior_mean*n0 + wins) / (n0 + attempts)
LANES = {
    "offer_email": (0.01, 100),   # priced cold email ($149/$600/$1,500/$150)
    "x_reply": (0.005, 200),      # public X reply carrying a priced offer
    "contract": (0.05, 20),       # contract bids, RFP intros and proposals, rate pitches
}
FREE = {"gmail.com", "outlook.com", "yahoo.com", "hotmail.com", "icloud.com", "me.com", "aol.com", "proton.me", "protonmail.com"}


def now_et():
    return dt.datetime.now(ET)


def jload(p, d=None):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return d


def norm_co(s):
    s = (s or "").lower()
    s = re.sub(r"^(www\.|jobs\.|careers\.)", "", s)
    s = s.split("@")[-1]
    s = re.sub(r"\.(com|io|ai|co|app|org|net|dev|bio|fit|tech|inc)(\.[a-z]{2})?$", "", s)
    s = re.sub(r"\b(inc|llc|corp|corporation|technologies|labs|health|hq)\b", "", s)
    return re.sub(r"[^a-z0-9]", "", s)


def cp_from_email(addr):
    a = (addr or "").split(",")[0].strip().lower()
    dom = a.split("@")[-1]
    return a if dom in FREE else dom


def parse_et(s):
    s = (s or "").strip()
    for f in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(s[:len(dt.datetime(2000, 1, 1).strftime(f))], f).replace(tzinfo=ET)
        except Exception:
            pass
    m = re.match(r"([A-Z][a-z]{2})\s+(\d{1,2})$", s)
    if m:
        try:
            return dt.datetime.strptime("%s %s 2026" % (m.group(1), m.group(2)), "%b %d %Y").replace(tzinfo=ET)
        except Exception:
            pass
    return None


# ------------------------------------------------------------------ salary (same strict rule as home.py)
_RANGE = re.compile(r"\$\s?(\d{2,3}(?:,\d{3})?)\s?([kK])?\s?(?:-|\u2013|to)\s?\$?\s?(\d{2,3}(?:,\d{3})?)\s?([kK])?")
_SINGLE = re.compile(r"\$\s?(\d{3}),(\d{3})\b|\$\s?(\d{3})\s?[kK]\b")
_CTX = re.compile(r"posted|posting|listed|band|range|base|salary|comp|pay", re.I)


def _num(s, k):
    v = float(s.replace(",", ""))
    if k or v < 1000:
        v *= 1000
    return v


def posted_salary(text):
    t = text or ""
    for m in _RANGE.finditer(t):
        if not _CTX.search(t[max(0, m.start() - 70):m.start()]):
            continue
        if not (m.group(2) or m.group(4) or "," in m.group(0)):
            continue
        k = m.group(2) or m.group(4)
        lo, hi = _num(m.group(1), k), _num(m.group(3), m.group(4) or m.group(2))
        if lo > hi or lo < 40000 or hi > 1500000:
            continue
        return (lo + hi) / 2
    for m in _SINGLE.finditer(t):
        if not _CTX.search(t[max(0, m.start() - 70):m.start()]):
            continue
        v = float(m.group(1) + m.group(2)) if m.group(1) else float(m.group(3)) * 1000
        if 60000 <= v <= 900000:
            return v
    return None


# ------------------------------------------------------------------ collectors
def jobs_sheet():
    """Jobs Sheet rows with a submitted status. One per company+role."""
    vals = (jload(ST / "jobs-values-latest.json", {}) or {}).get("values") or []
    out, undated, seen = [], 0, set()
    if len(vals) < 2:
        return out, undated, "missing"
    h = vals[0]
    ix = {k: i for i, k in enumerate(h)}
    g = lambda r, k: (r[ix[k]] if k in ix and ix[k] < len(r) else "") or ""
    sub = re.compile(r"^(applied|submitted|confirm|application received|rejected|closed|interview|take-home|paused|offer)", re.I)
    for r in vals[1:]:
        status, stage, isapp = g(r, "Status"), g(r, "Stage"), g(r, "Is application")
        st_l = status.strip().lower()
        if re.match(r"(skip|held|blocked|discovered|ready|not submitted|skip-)", st_l):
            continue
        if not (sub.match(status.strip()) or isapp == "TRUE"):
            continue
        co, role = g(r, "Company").strip(), g(r, "Role").strip()
        key = (norm_co(co), role.lower())
        if not co or key in seen:
            continue
        seen.add(key)
        d = parse_et(g(r, "Applied date")) or parse_et(g(r, "Date")) or parse_et(g(r, "Last update"))
        if not d:
            undated += 1
            continue
        sx = "%s | %s | %s" % (status, stage, g(r, "Next step / owner / deadline"))
        if re.search(r"reject|closed|filled|withdr|declin", status + " " + stage, re.I):
            stg = "dead"
        elif re.search(r"offer", status, re.I):
            stg = "offer"
        elif re.search(r"take-home|final", sx, re.I):
            stg = "takehome"
        elif re.search(r"paused|on hold", status + " " + stage, re.I):
            stg = "recruiter"
        elif re.search(r"interview|phone screen", status + " " + stage, re.I):
            stg = "interview"
        else:
            stg = "applied"
        sal = posted_salary(g(r, "Notes") + " " + role)
        out.append({"lane": "job", "cat": "Job applications", "cp": co, "co": norm_co(co), "offer": role,
                    "created": d, "stage": stg, "value": sal or JOB_FLOOR, "est": sal is None,
                    "evidence": "Jobs Sheet row: %s / %s (%s)" % (co, role[:60], status[:40])})
    return out, undated, "ok"


def sent_ledger():
    """Gmail Sent rows (sent-ledger.tsv, status=sent) mapped to lanes and offers."""
    p = AQ / "sent-ledger.tsv"
    rows = []
    try:
        rows = [x for x in csv.DictReader(p.open(), delimiter="\t") if (x.get("status") or "") == "sent"]
    except Exception:
        return [], "missing"
    ver = jload(ST / "gmail-sent-verified.json", {}) or {}
    out = []
    for x in rows:
        task, subj, src = x.get("task") or "", x.get("subject") or "", x.get("source") or ""
        mid = x.get("gmail_message_id") or ""
        body = ((ver.get(mid) or {}).get("body_norm") or "") if isinstance(ver.get(mid), dict) else ""
        d = parse_et(x.get("sent_at_et"))
        if not d:
            continue
        to = x.get("to_norm") or x.get("to") or ""
        cp = cp_from_email(to)
        sl = subj.lower()
        o = None
        if task.startswith("AGENTOS-"):
            o = ("offer_email", "AgentOS $600 review (email)", 600, False)
        elif task.startswith("MINI-"):
            o = ("offer_email", "Mac Mini $149 setup (email)", 149, False)
        elif "sponsoring beat the odds" in sl:
            o = ("offer_email", "Podcast sponsorship $150", 150, False)
        elif sl.startswith("vouch +"):
            o = ("partner", "Vouch partnership (free product)", 0, False)
        elif task == "MON-1130-DOCOMOMO-PROPOSAL":
            o = ("contract", "RFP proposal (quoted $22,000)", 22000, False)
        elif task in ("MON-1130-TOP10", "T-20206"):
            o = ("contract", "Contract and RFP bids", CONTRACT_RATE * 40, True)
        elif task == "T-1393U-BUYERS":
            o = ("offer_email", "n8n workflow build $300", 300, False)
        elif task == "T-16977" or task == "T-17760" or task == "T-10154":
            o = ("offer_email", "Build help pitch (unpriced, est. $1,500)", 1500, True)
        elif re.match(r"T-1[0-3]\d{3}$", task) or task == "T-ABC-resend":
            if re.search(r"congrats|appreciate|glad to hear|cool, that", sl):
                o = None
            else:
                o = ("offer_email", "Accessibility fix $1,500", 1500, False)
        elif task.startswith("gmail-drafts-20261130") or task.startswith("T-99484"):
            if "contract work" in body or re.search(r"contract help|contract", sl):
                o = ("contract", "Contract rate pitch ($110/hr, est. 160 hrs)", CONTRACT_RATE * 160, True)
            else:
                o = ("job", "Recruiter / hiring conversation", None, True)
        elif src == "investor-reconnect-1120" or task in ("t819u", "T-1457", "T-10605") or task.startswith("SAFE-investor"):
            o = ("investor", "Investor conversation (no $ stated)", 0, False)
        elif task in ("COS-224-t1816u", "person-61-intro") or (not task and re.search(r"<>|intro to rodney|\brole\b|engineer|developer|interview|position|recruit|application|hiring", sl)):
            o = ("job", "Recruiter / hiring conversation", None, True)
        if not o:
            continue
        lane, offer, val, est = o
        cat = {"offer_email": offer.split(" (")[0] if "AgentOS" in offer or "Mac Mini" in offer else offer,
               "contract": "Contracts and RFP bids", "job": "Job conversations", "investor": "Investor conversations",
               "partner": "Partnerships"}[lane]
        if lane == "offer_email":
            cat = {"AgentOS": "AgentOS $600 review", "Mac Mini": "Mac Mini $149 setup"}.get(offer.split(" ")[0] if not offer.startswith("Mac") else "Mac Mini", offer.split(" (")[0])
        out.append({"lane": lane, "cat": cat, "cp": cp, "co": norm_co(cp), "offer": offer, "created": d,
                    "stage": "conversation" if lane == "job" else "sent", "value": val, "est": est,
                    "evidence": "Gmail Sent %s to %s: %s" % (mid or "(id n/a)", to[:60], subj[:70])})
    return out, "ok"


def x_replies():
    """X replies from @Rg2official carrying a priced offer (ll-xpost-1205 receipts + xpost.log + experiments log)."""
    base = ST / "ll-xpost-1205"
    lanes = {}
    try:
        for l in (base / "xqueue.tsv").read_text().splitlines():
            c = l.split("\t")
            if len(c) > 3 and c[0].isdigit():
                lanes[c[0]] = (c[1], c[3])
    except Exception:
        pass
    seen, out = {}, []

    def add(seq, handle, url, when):
        sid = re.search(r"status/(\d+)", url or "")
        if not sid:
            return
        lane = lanes.get(str(seq), ("agentos", handle))[0]
        val, cat = (149, "Mac Mini $149 setup") if lane.startswith("mac") or lane == "mini" else (600, "AgentOS $600 review")
        k = (handle.lower().lstrip("@"), cat)
        if k in seen:
            return
        seen[k] = 1
        out.append({"lane": "x_reply", "cat": cat, "cp": "@" + handle.lstrip("@"), "co": handle.lower().lstrip("@"),
                    "offer": cat + " (X reply)", "created": when, "stage": "sent", "value": val, "est": False,
                    "evidence": url})
    # xpost.log POSTED lines carry exact times
    try:
        for l in (base / "xpost.log").read_text(errors="replace").splitlines():
            c = l.split("\t")
            if len(c) >= 6 and c[1] == "POSTED":
                d = parse_et(c[0])
                u = re.search(r"https://x\.com/\S+", l)
                if d and u:
                    add(c[2], c[3], u.group(0), d)
    except Exception:
        pass
    # receipts list (Dec 5) for any seq not in the log; dated at the receipts file's posting day
    try:
        txt = (base / "RECEIPTS-20261205.md").read_text()
        d5 = dt.datetime(2026, 12, 5, 12, 0, tzinfo=ET)
        for m in re.finditer(r"seq (\d+)\t@(\S+)\t(https://x\.com/\S+)", txt):
            add(m.group(1), m.group(2), m.group(3), d5)
    except Exception:
        pass
    try:
        for x in csv.DictReader((ST / "experiments" / "LOG.tsv").open(), delimiter="\t"):
            if x.get("channel") == "x_reply" and x.get("proof"):
                d = parse_et(x.get("time_et"))
                if d:
                    add(x.get("seq") or "", (x.get("target") or "").lstrip("@"), x["proof"], d)
    except Exception:
        pass
    return out


def calendar_calls(first_seen):
    out = []
    try:
        rows = list(csv.DictReader(CAL_SEED.open(), delimiter="\t"))
    except Exception:
        rows = []
    # auto-add new call-like events from the Mini's calendar cache (next 2 weeks), dated when first seen
    raw = jload(ST / "calendar-fetch-last-raw.json", {}) or {}
    known = {r["title"].lower() for r in rows}
    for e in raw.get("events") or []:
        lab = e.get("label") or ""
        parts = [p.strip() for p in lab.split(",")]
        title = parts[1] if len(parts) > 1 else ""
        tn = re.sub(r"[^a-z0-9]", "", title.lower())
        if not title or title.lower() in known or any(tn and (k.startswith(tn) or tn.startswith(k)) for k in (re.sub(r"[^a-z0-9]", "", x) for x in known)):
            continue
        if re.search(r"gym|haircut|visit|detail|stories|podcast|pod\b|film|bills|pay |lab|hold|tentative|unavailable|reservation|founder chat|meetup", title, re.I):
            continue
        if re.search(r"interview|recruit", title, re.I):
            rows.append({"date_et": "", "title": title, "counterparty": title, "lane": "job", "stage": "interview", "note": "auto from calendar cache"})
        elif re.search(r"<>|//| / |call with|intro|\bx\b", title, re.I) and not re.search(r"catch-up|catch up", title, re.I):
            rows.append({"date_et": "", "title": title, "counterparty": title, "lane": "call", "stage": "call", "note": "auto from calendar cache"})
    n = now_et()
    for r in rows:
        key = "cal:" + r["title"].lower()
        d = parse_et(r.get("date_et"))
        if d is None or d > n:   # future booking: date it when we first saw it
            fs = first_seen.setdefault(key, n.isoformat())
            d = dt.datetime.fromisoformat(fs)
        lane = r["lane"]
        cp = r["counterparty"]
        if lane == "job":
            out.append({"lane": "job", "cat": "Job conversations", "cp": cp, "co": norm_co(cp), "offer": r["title"],
                        "created": d, "stage": r["stage"], "value": None, "est": True,
                        "evidence": "Google Calendar: %s (%s)" % (r["title"], r.get("note", ""))})
        else:
            cat = "Investor conversations" if lane == "investor" else "Booked calls (no $ stated)"
            out.append({"lane": lane, "cat": cat, "cp": cp, "co": norm_co(cp), "offer": r["title"], "created": d,
                        "stage": "call", "value": 0, "est": False,
                        "evidence": "Google Calendar: %s (%s)" % (r["title"], r.get("note", ""))})
    return out


def stripe_paid():
    s = jload(AQ / "funnels" / "inputs" / "stripe.json", {}) or {}
    accts = s.get("accounts") or []
    paid = sum((a.get("charges_amount_minor") or 0) for a in accts) / 100.0
    sessions = sum((a.get("checkout_sessions") or 0) for a in accts)
    ps = sum((a.get("paid_sessions") or 0) for a in accts)
    return {"paid_usd": paid, "paid_sessions": ps, "checkout_sessions": sessions, "as_of": s.get("as_of"),
            "window_start": s.get("window_start"), "source": "funnels/inputs/stripe.json (Stripe REST via econ_refresh.py)"}


# ------------------------------------------------------------------ merge + score
JOB_P_FIXED = {"recruiter": 0.05, "conversation": 0.05, "interview": P_OFFER_GIVEN_INTERVIEW, "takehome": 0.30, "offer": 0.6, "dead": 0.0}
STAGE_RANK = {"dead": -1, "applied": 0, "conversation": 1, "recruiter": 1, "interview": 2, "takehome": 3, "offer": 4}


def merge_jobs(items):
    """One opportunity per company. Earliest created; furthest stage; posted salary preferred over estimate."""
    by = {}
    for it in items:
        k = it["co"] or it["cp"].lower()
        # fuzzy: map conversation domains onto sheet companies sharing a prefix
        hit = None
        for kk in by:
            if k and kk and len(min(k, kk, key=len)) >= 4 and (k.startswith(kk) or kk.startswith(k)):
                hit = kk
                break
        k = hit or k
        cur = by.get(k)
        if not cur:
            by[k] = dict(it, n_actions=1, stages_seen={it["stage"]})
            continue
        cur["n_actions"] += 1
        cur["stages_seen"].add(it["stage"])
        if it["created"] < cur["created"]:
            cur["created"] = it["created"]
        if cur["stage"] == "dead" or it["stage"] == "dead":
            # a later rejection wins only if it came from the sheet (status of record)
            if it["stage"] == "dead" and it.get("evidence", "").startswith("Jobs Sheet"):
                cur["stage"] = "dead"
        elif STAGE_RANK.get(it["stage"], 0) > STAGE_RANK.get(cur["stage"], 0):
            cur["stage"] = it["stage"]
        if it.get("value") and not it.get("est") and (cur.get("est") or not cur.get("value")):
            cur["value"], cur["est"] = it["value"], False
    for v in by.values():
        if not v.get("value"):
            v["value"], v["est"] = JOB_FLOOR, True
    return list(by.values())


def dedupe(items):
    seen, out = {}, []
    for it in sorted(items, key=lambda x: x["created"]):
        k = (it["lane"] if it["lane"] != "x_reply" else "offer", it["cat"], it["co"] or it["cp"])
        if it["lane"] == "x_reply":
            k = ("x", it["cat"], it["co"])
        if k in seen:
            seen[k]["n_actions"] = seen[k].get("n_actions", 1) + 1
            continue
        it = dict(it, n_actions=1)
        seen[k] = it
        out.append(it)
    return out


def main():
    t0 = time.time()
    n = now_et()
    first_seen = jload(SEEN, {}) or {}
    sheet, undated, sheet_status = jobs_sheet()
    sent, sent_status = sent_ledger()
    xr = x_replies()
    cal = calendar_calls(first_seen)
    wins = jload(WINS, {}) or {}
    stripe = stripe_paid()

    job_items = merge_jobs([i for i in sheet + sent + cal if i["lane"] == "job"])
    other = dedupe([i for i in sent + xr + cal if i["lane"] != "job"])
    allops = job_items + other

    # ---- calibrated odds (all history)
    apps_all = [j for j in job_items]
    n_int = sum(1 for j in apps_all if STAGE_RANK.get(j["stage"], 0) >= 2 or "interview" in (j.get("evidence") or "").lower())
    n_int = max(n_int, sum(1 for j in apps_all if j["stage"] in ("interview", "takehome", "offer")))
    # interviews that ended in rejection still count as interviews reached
    n_int_reached = n_int + sum(1 for j in job_items if j["stage"] == "dead" and (j["stages_seen"] & {"interview", "takehome"}))
    p_int = (n_int_reached + 1) / (len(apps_all) + 2)
    # offer odds per interview loop: benchmark 20% (strength 10), updated by loops that ended (rejected after interview) or offers
    loops_lost = sum(1 for j in job_items if j["stage"] == "dead" and (j["stages_seen"] & {"interview", "takehome"}))
    offers = sum(1 for j in job_items if j["stage"] == "offer")
    p_oi = (P_OFFER_GIVEN_INTERVIEW * 10 + offers) / (10 + loops_lost + offers)
    JOB_P_FIXED["interview"] = p_oi
    JOB_P_FIXED["takehome"] = min(0.9, p_oi * 1.5)
    p_app = p_int * p_oi
    lane_p = {}
    paid_wins = int(stripe.get("paid_sessions") or 0)
    for lane, (m, n0) in LANES.items():
        att = sum(1 for o in other if o["lane"] == lane)
        w = float(wins.get(lane, paid_wins if lane == "offer_email" else 0))
        lane_p[lane] = {"p": (m * n0 + w) / (n0 + att), "prior": m, "prior_strength": n0, "attempts_all_time": att, "wins": w}

    def p_of(o):
        if o["lane"] == "job":
            age_d = (n - o["created"]).total_seconds() / 86400
            if o["stage"] == "applied":
                p = p_app
            elif o["stage"] == "conversation":
                p = 2 * p_app      # cold note to a recruiter or hiring manager
            else:
                p = JOB_P_FIXED.get(o["stage"], 0.05)
            if o["stage"] in ("applied", "conversation") and age_d > 30:
                p *= 0.25          # no reply after 30 days: most employers answer inside 2 to 4 weeks
            elif o["stage"] in ("recruiter", "interview", "takehome") and age_d > 21:
                p *= 0.5           # stale loop with no newer stage on record
            return p
        if o["lane"] in lane_p:
            return lane_p[o["lane"]]["p"]
        return 0.0

    def slot(items):
        live = [o for o in items if o["stage"] != "dead"]
        if not live:
            return 0.0, 0.0, 0.0
        pn = 1.0
        for o in live:
            pn *= (1 - p_of(o))
        med = statistics.median([o["value"] for o in live])
        return med * (1 - pn), med, 1 - pn

    ev_now, med_now, pany_now = slot(job_items)

    res = {}
    for wk, secs in WINDOWS.items():
        start = n - dt.timedelta(seconds=secs)
        ops = [o for o in allops if start <= o["created"] <= n]
        jobs_w = [o for o in ops if o["lane"] == "job"]
        live = [o for o in jobs_w if o["stage"] != "dead"]
        stack = [o for o in ops if o["lane"] != "job"]
        # jobs, single slot. Chosen: marginal = slot EV now minus slot EV without this window's job work.
        before = [o for o in job_items if o["created"] < start]
        ev_before, _, _ = slot(before)
        ev_win, med_win, pany_win = slot(jobs_w)
        live = [o for o in jobs_w if o["stage"] != "dead"]
        vals_all = [o["value"] for o in jobs_w]
        best_live = max([o["value"] for o in live if not o["est"]] or [o["value"] for o in live] or [0.0])
        jobs_alt = {
            "A_sum_all_salaries": sum(vals_all),
            "B_sum_salary_x_odds": sum(o["value"] * p_of(o) for o in live),
            "C_window_slot_median_x_p_any_offer": ev_win,
            "D_window_slot_best_posted_x_p_any_offer": best_live * pany_win,
            "E_marginal_slot_gain_CHOSEN": max(0.0, ev_now - ev_before),
        }
        job_raw = (statistics.median(vals_all) if vals_all else 0.0) if not before else max(0.0, med_now - 0) * (1 if jobs_w else 0)
        job_raw = statistics.median(vals_all) if vals_all else 0.0
        job_w = jobs_alt["E_marginal_slot_gain_CHOSEN"]
        p_any = pany_win
        med_live = med_win
        # stacking lanes
        cats = {}
        for o in stack:
            c = cats.setdefault(o["cat"], {"count": 0, "raw_usd": 0.0, "weighted_usd": 0.0, "estimated_count": 0})
            c["count"] += 1
            c["raw_usd"] += o["value"] or 0
            c["weighted_usd"] += (o["value"] or 0) * p_of(o)
            c["estimated_count"] += 1 if o["est"] else 0
        jc = {"count": len(jobs_w), "live": len(live), "raw_usd": job_raw, "weighted_usd": job_w,
              "estimated_count": sum(1 for o in jobs_w if o["est"]),
              "by_stage": {s: sum(1 for o in jobs_w if o["stage"] == s) for s in ("applied", "conversation", "recruiter", "interview", "takehome", "offer", "dead")},
              "median_live_salary": med_live, "p_at_least_one_offer": p_any,
              "note": "one slot: gain in (median live salary x P(at least one offer)) from this window's job work", "slot_ev_now": ev_now, "slot_ev_before_window": ev_before, "p_any_offer_all_live": pany_now}
        raw = job_raw + sum(c["raw_usd"] for c in cats.values())
        wtd = job_w + sum(c["weighted_usd"] for c in cats.values())
        paid_w = stripe["paid_usd"] if stripe.get("paid_usd") else 0.0
        res[wk] = {
            "window_seconds": secs, "start_et": start.isoformat(timespec="minutes"),
            "count": len(ops), "count_jobs": len(jobs_w), "count_stacking": len(stack),
            "weighted_usd": round(wtd, 2), "raw_usd": round(raw, 2),
            "weighted_usd_per_sec": wtd / secs, "raw_usd_per_sec": raw / secs,
            "weighted_usd_per_day": wtd / secs * 86400, "raw_usd_per_day": raw / secs * 86400,
            "pct_of_100m_arr_pace": 100 * (wtd / secs) / BENCH[0]["usd_per_sec"],
            "raw_pct_of_100m_arr_pace": 100 * (raw / secs) / BENCH[0]["usd_per_sec"],
            "realized_revenue_usd": paid_w, "realized_usd_per_sec": paid_w / secs,
            "jobs": jc, "jobs_method_alternatives_usd": {k: round(v, 2) for k, v in jobs_alt.items()},
            "categories": {k: {kk: (round(vv, 2) if isinstance(vv, float) else vv) for kk, vv in v.items()} for k, v in sorted(cats.items(), key=lambda kv: -kv[1]["weighted_usd"])},
        }
    out = {
        "metric": "Dollars of opportunity created per second",
        "headline": "weighted",
        "headline_why": "Weighted counts each opportunity at its realistic odds of turning into money, so sending more cold pitches cannot inflate it the way face value can.",
        "built_at": n.isoformat(timespec="seconds"), "build_seconds": round(time.time() - t0, 2),
        "windows": res, "benchmarks": BENCH,
        "odds": {"job_p_interview_per_application": p_int, "job_p_offer_per_application": p_app,
                 "job_p_fixed": JOB_P_FIXED, "lanes": lane_p,
                 "job_counts_all_time": {"companies": len(job_items), "interview_reached": n_int_reached, "interview_loops_lost": loops_lost, "offers": offers}, "job_p_offer_given_interview": p_oi},
        "realized_revenue": stripe,
        "gaps": {"jobs_sheet_rows_undated": undated, "jobs_sheet": sheet_status, "sent_ledger": sent_status,
                 "sent_ledger_mtime": dt.datetime.fromtimestamp((AQ / "sent-ledger.tsv").stat().st_mtime, ET).isoformat(timespec="minutes") if (AQ / "sent-ledger.tsv").exists() else None,
                 "jobs_sheet_mtime": dt.datetime.fromtimestamp((ST / "jobs-values-latest.json").stat().st_mtime, ET).isoformat(timespec="minutes") if (ST / "jobs-values-latest.json").exists() else None,
                 "excluded": ["Stripe checkout sessions (no buyer identity; all unpaid; mostly automated bursts)",
                              "X replies before Dec 5 (no per-reply receipt file)", "LinkedIn messages (no sent ledger)"]},
        "definition": "One opportunity = one counterparty + offer, dated at its first external action with evidence (Gmail Sent id, Jobs Sheet submitted row, X post URL, calendar event). Jobs are one slot.",
    }
    # top opportunities by weighted value (for drilldown)
    top = sorted(allops, key=lambda o: -((o["value"] or 0) * p_of(o)))[:25]
    out["top_weighted"] = [{"cat": o["cat"], "cp": o["cp"], "offer": o["offer"][:80], "created_et": o["created"].isoformat(timespec="minutes"),
                            "stage": o["stage"], "value": o["value"], "estimated": o["est"], "p": round(p_of(o), 5),
                            "evidence": (o.get("evidence") or "")[:160]} for o in top]
    ST.joinpath("opportunity_rate").mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(out, indent=1, default=str))
    tmp.replace(OUT)
    SEEN.write_text(json.dumps(first_seen, indent=1))
    # full ledger for audit
    led = ST / "opportunity_rate" / "ledger.tsv"
    with led.open("w") as f:
        f.write("created_et\tlane\tcategory\tcounterparty\toffer\tstage\tvalue\testimated\tp\tevidence\n")
        for o in sorted(allops, key=lambda o: o["created"]):
            f.write("\t".join(str(x).replace("\t", " ") for x in (o["created"].isoformat(timespec="minutes"), o["lane"], o["cat"], o["cp"], o["offer"][:90], o["stage"], o["value"], o["est"], round(p_of(o), 5), o.get("evidence", "")[:200])) + "\n")
    with HIST.open("a") as f:
        f.write(json.dumps({"at": out["built_at"], **{k: {"w_ps": v["weighted_usd_per_sec"], "r_ps": v["raw_usd_per_sec"], "n": v["count"], "w": v["weighted_usd"], "r": v["raw_usd"]} for k, v in res.items()}}) + "\n")
    if "-q" not in sys.argv:
        for k, v in res.items():
            print("%s  weighted $%.5f/s ($%.0f/day)  raw $%.4f/s ($%.0f/day)  n=%d  %.4f%% of $100M ARR pace" % (
                k, v["weighted_usd_per_sec"], v["weighted_usd_per_day"], v["raw_usd_per_sec"], v["raw_usd_per_day"], v["count"], v["pct_of_100m_arr_pace"]))


if __name__ == "__main__":
    main()
