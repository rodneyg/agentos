#!/usr/bin/env python3
"""Economic funnels from real sources. Zero AI calls.

Rodney (Nov 20 2026, t1099u): judge the system by economic progress, not task
volume. This traces discovery and execution to outcomes:

  jobs:          applications -> recruiter replies -> interviews -> offers
                 (by role category and by source/ATS)
  revenue:       experiments -> interested buyers -> customers -> payments
  distribution:  distribution actions -> visitors -> installs -> active users
  product:       verified product tasks -> merged PRs -> actual usage
  relationships: outreach sent -> replies -> conversations -> opportunities

Rules:
  * Every number names its source. A number we cannot read is None and is
    shown as "unknown", never 0.
  * Snapshots of sources the Mini cannot read itself (Jobs Sheet, Gmail,
    Stripe) live in funnels/inputs/ with an as_of stamp. Older than
    SNAPSHOT_MAX_H hours means the stage is reported "unknown (stale ...)".
  * Writes funnels/funnels-YYYY-MM-DD.tsv, dispatch/funnels.json and
    dispatch/funnel-weights.json (read by pipeline_ahead to size hunts), and
    the Proof Sheet "Funnels" and "Utilization (useful)" tabs when a Google
    token is available. Without a token the sheet write is reported as
    SKIPPED with the reason, never as success, and the rows wait in
    dispatch/funnels-sheet-pending.json for whoever has Sheets access.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import subprocess
import sys
import urllib.request
from urllib.error import HTTPError
from collections import Counter, defaultdict
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

ET = dt.timezone(dt.timedelta(hours=-5))
PROOF_SHEET = "11KE5RspPIfF3yYsS9uAqFtDMhq0aaPMWtg2GN5qi1GQ"
JOBS_SHEET = "EXAMPLE_DOC_ID_01"
DIST_SHEET = "18ssZMKlLvHPJ1_ao1IvEwHx3-RZCVRxe3VzBWpluQN0"
JOBS_URL = f"https://docs.google.com/spreadsheets/d/{JOBS_SHEET}/edit"
DIST_URL = f"https://docs.google.com/spreadsheets/d/{DIST_SHEET}/edit"
SNAPSHOT_MAX_H = 12  # t1140u: the Mini refreshes every 3 h (tools/econ_refresh.py); older means the refresh is broken
WINDOW_DAYS = 7
UNKNOWN = "unknown"
STREAMS = ("jobs", "revenue", "distribution", "product", "opportunity")

# Experiment fairness (Rodney): several tries and angles before a channel is scrapped.
FAIR_MIN_TRIES = 8
FAIR_MIN_ANGLES = 2
MATURE_H = 72          # outreach younger than this has not had a fair chance to get a reply
WEIGHT_MIN = 0.5
WEIGHT_MAX = 2.0


def now_et(when: dt.datetime | None = None) -> dt.datetime:
    if when is None:
        return dt.datetime.now(tz=ET)
    return when if when.tzinfo else when.replace(tzinfo=ET)


def stamp(when: dt.datetime | None = None) -> str:
    return now_et(when).strftime("%Y-%m-%d %H:%M ET")


def parse_ts(text: str) -> dt.datetime | None:
    text = (text or "").strip().replace(" ET", "")
    if not text:
        return None
    for fmt in (None, "%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            d = dt.datetime.fromisoformat(text) if fmt is None else dt.datetime.strptime(text, fmt)
            return d if d.tzinfo else d.replace(tzinfo=ET)
        except ValueError:
            continue
    return None


class M:
    """One measured value with its source. value None means unknown."""

    __slots__ = ("value", "source", "note")

    def __init__(self, value, source: str, note: str = ""):
        self.value = value
        self.source = source
        self.note = note

    def show(self) -> str:
        if self.value is None:
            return UNKNOWN
        if isinstance(self.value, float):
            return f"{self.value:.2f}"
        return str(self.value)

    def to_dict(self) -> dict:
        return {"value": self.value, "source": self.source, "note": self.note}


def unknown(source: str, note: str) -> M:
    return M(None, source, note)


def rate(num: M, den: M) -> str:
    if num.value is None or den.value is None:
        return UNKNOWN
    if not den.value:
        return "n/a (0 upstream)"
    return f"{100.0 * float(num.value) / float(den.value):.1f}%"


# ---------------------------------------------------------------------------
# Snapshot inputs (sources only Grok/Codex connectors can read)
# ---------------------------------------------------------------------------
def inputs_dir(queue: Path) -> Path:
    return Path(queue) / "funnels" / "inputs"


def load_snapshot(queue: Path, name: str, now: dt.datetime) -> tuple[dict | None, str]:
    """Return (data, problem). problem is '' when fresh."""
    path = inputs_dir(queue) / name
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except OSError:
        return None, f"no snapshot funnels/inputs/{name}"
    except ValueError:
        return None, f"unreadable snapshot funnels/inputs/{name}"
    as_of = parse_ts(str(data.get("as_of") or ""))
    if not as_of:
        return None, f"snapshot {name} has no as_of"
    age_h = (now - as_of).total_seconds() / 3600
    if age_h > SNAPSHOT_MAX_H:
        return None, f"stale snapshot {name} ({age_h:.0f} h old, max {SNAPSHOT_MAX_H} h)"
    return data, ""


# ---------------------------------------------------------------------------
# Jobs funnel
# ---------------------------------------------------------------------------
APPLIED_RE = re.compile(
    r"^(submitted|application received|confirmation received|applied|rejected|interviewing|"
    r"tech assessment|screen|offer|recruiter reply)", re.I)
NOT_APPLIED_RE = re.compile(r"skipped|blocked|not submitted|drafted|staged|held|in review queue|submit by hand|in progress", re.I)
INTERVIEW_RE = re.compile(r"interview|screen scheduled|assessment|onsite|phone screen", re.I)
OFFER_RE = re.compile(r"\boffer\b", re.I)
SKIP_STATUS_RE = re.compile(r"\s*SKIP(PED)?\b", re.I)


def interview_blob(status: str, stage: str) -> str:
    """Status and stage text that may signal an interview. A skip code such as SKIP-PAY/DEGREE/ONSITE
    records why a role was passed over, so its words (ONSITE) are not interview evidence."""
    return " ".join(v for v in (status, stage) if v and not SKIP_STATUS_RE.match(v))


def _truthy(cell: str) -> bool:
    c = (cell or "").strip()
    if not c or c.upper() in {"FALSE", "NO", "N", "0"}:
        return False
    return True


def role_category(role: str) -> str:
    r = (role or "").lower()
    if re.search(r"mobile|\bios\b|android|swift|react native", r):
        return "mobile"
    if re.search(r"\bai\b|machine learning|\bml\b|forward deployed|genai|llm|agentic|cortex|applied ai", r):
        return "ai"
    return "general"


def job_source(url: str) -> str:
    u = (url or "").lower()
    for key, label in (
        ("greenhouse", "greenhouse"), ("ashbyhq", "ashby"), ("lever.co", "lever"),
        ("myworkday", "workday"), ("workday", "workday"), ("linkedin", "linkedin"),
        ("wellfound", "wellfound"), ("workatastartup", "yc"), ("ycombinator", "yc"),
        ("rippling", "rippling"), ("breezy", "breezy"), ("news.ycombinator", "hn"),
    ):
        if key in u:
            return label
    return "other" if u.startswith("http") else "none"


def read_jobs_rows(queue: Path, now: dt.datetime) -> tuple[list[dict] | None, str, str]:
    """(rows, source, problem). Prefers the full snapshot; falls back to the newest export."""
    meta, problem = load_snapshot(queue, "jobs.meta.json", now)
    path = inputs_dir(queue) / "jobs.csv"
    if meta and path.is_file():
        with path.open(encoding="utf-8", newline="") as fh:
            rows = list(csv.DictReader(fh))
        return rows, f"Jobs Sheet {JOBS_URL} (Jobs tab, snapshot {meta.get('as_of')})", ""
    return None, f"Jobs Sheet {JOBS_URL}", problem or "no Jobs snapshot"


def jobs_funnel(queue: Path, now: dt.datetime) -> dict:
    rows, source, problem = read_jobs_rows(queue, now)
    out = {"name": "jobs", "segments": {}}
    if rows is None:
        u = lambda: unknown(source, problem)  # noqa: E731
        out["segments"]["all"] = {"applications": u(), "recruiter_replies": u(), "interviews": u(), "offers": u()}
        return out
    unsupported_urls: set[str] = set()
    excluded_interviews = 0
    try:  # interview flags with no inbound evidence (a receipt is not an interview); needs fresh Gmail
        import econ_refresh as _er
        _audit = _er.stage_audit(Path(queue), now)
        if _audit.get("checked"):
            unsupported_urls = {u["url"] for u in _audit.get("unsupported") or [] if u.get("url")}
    except Exception:  # noqa: BLE001 - audit trouble never blocks the funnel
        pass
    seg = defaultdict(lambda: Counter())
    for r in rows:
        status = (r.get("Status") or "").strip()
        stage = (r.get("Stage") or "").strip()
        is_app = (r.get("Is application", "") or "").strip().upper() in {"TRUE", "YES", "Y"}
        applied = is_app or (
            (APPLIED_RE.search(status) or APPLIED_RE.search(stage))
            and not NOT_APPLIED_RE.search(status)
        )
        if not applied:
            continue
        reply = (r.get("Recruiter reply") or "").strip().upper() == "TRUE" or bool(
            re.match(r"\d{4}-\d{2}-\d{2}", (r.get("Recruiter reply") or "").strip()))
        interview = (r.get("Interview process") or "").strip().upper() == "TRUE" or bool(
            INTERVIEW_RE.search(interview_blob(status, stage)))
        if interview and (r.get("URL") or "") in unsupported_urls:
            interview = False  # flagged without any inbound evidence; listed in funnels/data-health.json
            excluded_interviews += 1
        offer = bool(OFFER_RE.search(status) or OFFER_RE.search(stage))
        reply = reply or interview or offer
        rejected = "reject" in (status + " " + stage).lower()
        keys = ["all", f"role:{role_category(r.get('Role', ''))}", f"source:{job_source(r.get('URL', ''))}"]
        for k in keys:
            c = seg[k]
            c["applications"] += 1
            c["recruiter_replies"] += int(reply)
            c["interviews"] += int(interview)
            c["offers"] += int(offer)
            c["rejections"] += int(rejected)
    for k in sorted(seg, key=lambda x: (x != "all", x)):
        c = seg[k]
        out["segments"][k] = {
            stage_name: M(c[stage_name], source,
                          ("Recruiter reply / Interview process columns, Stage and Status"
                           + (f"; {excluded_interviews} interview flag(s) excluded for no inbound evidence (funnels/data-health.json)"
                              if stage_name == "interviews" and excluded_interviews else ""))
                          if stage_name != "applications"
                          else "Is application TRUE/Yes or a submitted Status/Stage")
            for stage_name in ("applications", "recruiter_replies", "interviews", "offers", "rejections")
        }
    return out


# ---------------------------------------------------------------------------
# Revenue funnel
# ---------------------------------------------------------------------------
def read_tsv(path: Path) -> list[dict]:
    try:
        with path.open(encoding="utf-8", newline="", errors="replace") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []


REVENUE_PRODUCTS = re.compile(r"service offers|revenue|income|inbox fix|offer|owned revenue|code review|rls review|n8n", re.I)


def revenue_funnel(queue: Path, now: dt.datetime) -> dict:
    q = Path(queue)
    dist = read_tsv(q / "distribution-log.tsv")
    exps = read_tsv(q / "experiments.tsv")
    offer_rows = [r for r in dist if REVENUE_PRODUCTS.search(r.get("product", "")) or r.get("action_type") == "offer"]
    live_offers = [r for r in offer_rows if r.get("status") == "live"]
    angles = {(r.get("product", ""), r.get("channel", "")) for r in live_offers}
    exp_rev = [e for e in exps if re.search(r"\$|pay|buyer|revenue|offer|checkout|price", " ".join(e.values()), re.I)]
    seg = {}
    seg["all"] = {
        "experiments": M(len(exp_rev) + len(angles), f"experiments.tsv ({len(exp_rev)} revenue rows) + Distribution Log {DIST_URL} ({len(angles)} live offer product/channel pairs)"),
    }
    leads, problem = load_snapshot(q, "revenue_leads.json", now)
    if leads:
        seg["all"]["interested_buyers"] = M(int(leads.get("interested_buyers") or 0), leads.get("source", "funnels/inputs/revenue_leads.json"))
    else:
        seg["all"]["interested_buyers"] = unknown(
            "no buyer-reply ledger", "No source records buyer replies or inquiries yet; checkout opens below include our own link checks. " + problem)
    stripe, sproblem = load_snapshot(q, "stripe.json", now)
    if stripe:
        accts = stripe.get("accounts") or []
        src = stripe.get("source", "Stripe connector snapshot") + f" as of {stripe.get('as_of')}"
        raw_sessions = sum(int(a.get("checkout_sessions") or 0) for a in accts)
        try:
            import checkout_classify as cc
            vol = cc.volume_for_metrics(q, stripe)
        except Exception:
            vol = {"classified": False, "metrics_sessions": raw_sessions}
        if vol.get("classified"):
            seg["all"]["checkout_opened"] = M(int(vol["metrics_sessions"]), src, vol.get("note", ""))
        else:
            seg["all"]["checkout_opened"] = M(raw_sessions, src,
                                              "includes agent link checks; not buyer evidence")
        seg["all"]["customers"] = M(sum(int(a.get("customers_paid") or 0) for a in accts), src)
        seg["all"]["payments"] = M(sum(int(a.get("charges") or 0) for a in accts), src)
        seg["all"]["payments_usd"] = M(round(sum(int(a.get("charges_amount_minor") or 0) for a in accts) / 100.0, 2), src)
    else:
        state = q / "revenue" / "offer-receipts-1120" / "state.json"
        try:
            st = json.loads(state.read_text(encoding="utf-8"))
            src = f"revenue/offer-receipts-1120/state.json (check_offer_receipts.py, last check {st.get('last_check_at')})"
            seg["all"]["checkout_opened"] = unknown(src, "session counts not tracked there")
            seg["all"]["customers"] = M(
                sum(int(v.get("paid_count") or 0) for v in (st.get("by_link") or {}).values()), src, "two Nov 20 offers only")
            seg["all"]["payments"] = seg["all"]["customers"]
            seg["all"]["payments_usd"] = M(round(sum(int(v.get("amount_total") or 0) for v in (st.get("by_link") or {}).values()) / 100.0, 2), src)
        except (OSError, ValueError):
            for k in ("checkout_opened", "customers", "payments", "payments_usd"):
                seg["all"][k] = unknown("Stripe", sproblem or "no Stripe source")
    # Per channel live offers (attempt counts for fairness)
    by_channel = Counter(r.get("channel", "") or "unspecified" for r in live_offers)
    for ch, n in by_channel.most_common(8):
        seg[f"channel:{ch}"] = {"experiments": M(n, f"Distribution Log {DIST_URL}, live offer rows")}
    return {"name": "revenue", "segments": seg}


# ---------------------------------------------------------------------------
# Distribution and usage
# ---------------------------------------------------------------------------
VOUCH_PAUSE_REASON = "vercel-paused"


def vouch_pause_flag_set(queue: Path, fetch=None) -> bool:
    """R5 Nov 23 2026: the flag alone kept Vouch stats resting after the sites came back (HTTP 200).
    For the live queue (or when a fetch is injected) re-check the site via products_registry.vercel_paused(),
    which self-clears the flag on HTTP 200. Other queues (test fixtures) keep the plain file check."""
    flag = Path(queue) / "state" / "VERCEL_PAUSED.flag"
    if not flag.is_file():
        return False
    live = Path(queue).resolve() == (Path.home() / "agent-queue").resolve()
    if not live and fetch is None:
        return True
    import products_registry
    return products_registry.vercel_paused(flag=flag, fetch=fetch)


def vouch_stats(queue: Path, fetch=None) -> tuple[dict | None, str]:
    """Live Vouch admin stats (same endpoint as tools/vouch_stats.sh). Token never logged."""
    if vouch_pause_flag_set(queue):
        return None, VOUCH_PAUSE_REASON
    if fetch is not None:
        return fetch()
    token_file = Path.home() / ".config" / "vouch" / "stats_token"
    try:
        token = token_file.read_text(encoding="utf-8").strip()
    except OSError:
        return None, "Vouch stats token missing"
    if not token:
        return None, "Vouch stats token empty"
    req = urllib.request.Request(
        "https://vouch.exampleowner.com/api/admin/stats",
        headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.load(resp), ""
    except HTTPError as exc:
        with exc:
            if exc.code == 402 or (exc.headers or {}).get("X-Vercel-Error") == "DEPLOYMENT_DISABLED":
                return None, VOUCH_PAUSE_REASON
            try:
                if b"DEPLOYMENT_DISABLED" in exc.read(8192):
                    return None, VOUCH_PAUSE_REASON
            except OSError:
                pass
        return None, f"Vouch stats API error {type(exc).__name__}"
    except Exception as exc:  # noqa: BLE001
        return None, f"Vouch stats API error {type(exc).__name__}"


PRODUCT_ALIASES = {
    "vouch": ("vouch",),
    "safedose": ("safedose", "safe dose", "safe-dose"),
    "screenhawk": ("screenhawk",),
    "phantom": ("phantom",),
    "templetoss": ("templetoss", "temple toss", "temple-toss"),
    "seenclearly": ("seenclearly",),
    "reddit-analytics": ("reddit post time", "reddit-analytics", "redditanalytics"),
    "beat-the-odds": ("beat the odds", "beat-the-odds"),
}


def product_of(text: str) -> str:
    t = (text or "").lower()
    for key, names in PRODUCT_ALIASES.items():
        if any(n in t for n in names):
            return key
    return ""


def _usage_snapshot(queue: Path, key: str, now: dt.datetime) -> dict | None:
    data, _ = load_snapshot(queue, f"usage_{key}.json", now)
    return data


def distribution_funnel(queue: Path, now: dt.datetime, vouch=None) -> dict:
    q = Path(queue)
    dist = read_tsv(q / "distribution-log.tsv")
    vs, vproblem = vouch if vouch is not None else vouch_stats(q)
    seg = {}
    per = defaultdict(Counter)
    for r in dist:
        key = product_of(r.get("product", "") + " " + r.get("notes", "")[:80]) or ""
        if not key:
            continue
        per[key][r.get("status", "")] += 1
    vsrc = "Vouch admin stats API https://vouch.exampleowner.com/api/admin/stats (7 days)"
    for key in sorted(per, key=lambda k: -sum(per[k].values())):
        c = per[key]
        row = {
            "actions_live": M(c["live"], f"Distribution Log {DIST_URL}", f"blocked {c['blocked']}, queued {c['queued']}, rejected {c['rejected']}"),
        }
        snap = _usage_snapshot(q, key, now)
        if key == "vouch" and vs:
            ev = vs.get("events") or {}
            row["visitors"] = M(int((ev.get("site_visit_landing") or {}).get("last7Days") or 0), vsrc, "landing visits")
            row["installs"] = M(int((ev.get("extension_installed") or {}).get("last7Days") or 0), vsrc)
            row["active_users"] = M(int((ev.get("extension_active_daily") or {}).get("last7Days") or 0), vsrc,
                                    f"extension active-day pings; unique 7-day browsers incl. site visitors = {(vs.get('unique') or {}).get('wau')}")
        elif snap:
            src = snap.get("source", f"funnels/inputs/usage_{key}.json") + f" as of {snap.get('as_of')}"
            row["visitors"] = M(snap.get("visitors"), src) if snap.get("visitors") is not None else unknown(src, "not in snapshot")
            row["installs"] = M(snap.get("installs"), src) if snap.get("installs") is not None else unknown(src, "not in snapshot")
            row["active_users"] = M(snap.get("active_users"), src) if snap.get("active_users") is not None else unknown(src, "not in snapshot")
        else:
            why = vproblem if key == "vouch" else "no analytics source wired on the Mini"
            for k in ("visitors", "installs", "active_users"):
                row[k] = unknown("analytics", why)
        seg[key] = row
    return {"name": "distribution", "segments": seg}


def _outcomes(queue: Path, now: dt.datetime, days: int = WINDOW_DAYS) -> list[tuple]:
    q = Path(queue)
    folders = {}
    for line in (q / "dispatch" / "launched.tsv").read_text(encoding="utf-8", errors="replace").splitlines() if (q / "dispatch" / "launched.tsv").is_file() else []:
        cols = line.split("\t")
        if len(cols) >= 2:
            folders[cols[0]] = cols[1]
    cut = now - dt.timedelta(days=days)
    rows = []
    path = q / "dispatch" / "outcomes.tsv"
    if not path.is_file():
        return rows
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        c = line.split("\t")
        if len(c) < 7:
            continue
        start, end = parse_ts(c[1]), parse_ts(c[2])
        if not end or end < cut:
            continue
        rows.append((c[0], start, end, c[3], c[4], c[-1].strip(), folders.get(c[0], "")))
    return rows


def gh_merged_prs(repo: str, since: dt.date, runner=None) -> tuple[int | None, str]:
    args = ["gh", "pr", "list", "-R", repo, "--state", "merged", "--search", f"merged:>={since.isoformat()}",
            "--limit", "200", "--json", "number"]
    try:
        if runner:
            out = runner(args)
        else:
            env = dict(os.environ)
            env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:" + env.get("PATH", "")
            proc = subprocess.run(args, capture_output=True, text=True, timeout=40, env=env)
            if proc.returncode != 0:
                return None, f"gh error: {(proc.stderr or '').strip()[:80]}"
            out = proc.stdout
        return len(json.loads(out or "[]")), ""
    except Exception as exc:  # noqa: BLE001
        return None, f"gh error {type(exc).__name__}"


PRODUCT_REPOS = {
    "safedose": "rodneyg/SafeDose", "vouch": "rodneyg/vouch", "screenhawk": "rodneyg/ScreenHawk",
    "phantom": "rodneyg/Phantom", "templetoss": "rodneyg/TempleToss", "seenclearly": "rodneyg/SeenClearly",
    "reddit-analytics": "rodneyg/reddit-analytics",
}


def product_funnel(queue: Path, now: dt.datetime, vouch=None, gh_runner=None) -> dict:
    q = Path(queue)
    outs = _outcomes(q, now)
    per = defaultdict(Counter)
    for tid, _s, _e, status, _v, vres, folder in outs:
        key = product_of(Path(folder).name if folder else "")
        if not key:
            continue
        per[key]["tasks"] += 1
        per[key]["verified"] += int(status == "SUCCESS" and vres == "PASS")
    vs, vproblem = vouch if vouch is not None else vouch_stats(q)
    since = (now - dt.timedelta(days=WINDOW_DAYS)).date()
    seg = {}
    src_out = f"dispatch/outcomes.tsv + launched.tsv on the Mini ({WINDOW_DAYS} days, VERIFY PASS)"
    for key, repo in PRODUCT_REPOS.items():
        c = per.get(key, Counter())
        merged, gerr = gh_merged_prs(repo, since, runner=gh_runner)
        row = {
            "verified_tasks": M(c["verified"], src_out, f"{c['tasks']} finished"),
            "merged_prs": M(merged, f"GitHub {repo} (gh pr list merged since {since})") if merged is not None
            else unknown(f"GitHub {repo}", gerr),
        }
        if key == "vouch" and vs:
            ev = vs.get("events") or {}
            row["actual_usage"] = M(int((ev.get("extension_active_daily") or {}).get("last7Days") or 0),
                                    "Vouch admin stats API (extension active-day pings, 7 days)",
                                    f"real totals: {(vs.get('totals') or {}).get('commentsSigned')} comments signed, "
                                    f"{(vs.get('totals') or {}).get('vouchesCreated')} vouches")
        else:
            snap = _usage_snapshot(q, key, now)
            if snap and snap.get("active_users") is not None:
                row["actual_usage"] = M(snap["active_users"], snap.get("source", f"usage_{key}.json"))
            else:
                row["actual_usage"] = unknown("analytics", vproblem if key == "vouch" else "no usage source wired on the Mini")
        seg[key] = row
    return {"name": "product", "segments": seg}


# ---------------------------------------------------------------------------
# Relationships
# ---------------------------------------------------------------------------
def campaign_of(row: dict) -> str:
    src = (row.get("source") or "").strip()
    subj = (row.get("subject") or row.get("subject_norm") or "").lower()
    if src and src not in {"gmail-sent-backfill", "gmail-sent"}:
        return src
    if "recommendation swap" in subj:
        return "recommendation-swap"
    if subj.startswith("quick hello about"):
        return "warm-hiring-hello"
    if "who is hiring" in subj or "(hn" in subj:
        return "hn-hiring"
    if "code review" in subj or "review" in subj:
        return "code-review-offer"
    if "sponsor" in subj:
        return "sponsor"
    if subj.startswith("re:"):
        return "reply-in-thread"
    return "other-outreach"


def relationships_funnel(queue: Path, now: dt.datetime) -> dict:
    q = Path(queue)
    ledger = read_tsv(q / "sent-ledger.tsv")
    gm, problem = load_snapshot(q, "gmail_threads.json", now)
    inbound = set(gm.get("thread_ids") or []) if gm else None
    gsrc = (gm.get("source", "Gmail snapshot") + f" as of {gm.get('as_of')}") if gm else "Gmail"
    by_thread = defaultdict(list)
    for r in ledger:
        if (r.get("status") or "").lower() not in {"sent", ""}:
            continue
        by_thread[r.get("thread_id") or r.get("gmail_message_id") or r.get("to_norm")].append(r)
    camp_threads = defaultdict(set)
    first_sent = {}
    for tid, rs in by_thread.items():
        first = sorted(rs, key=lambda x: x.get("sent_at_et", ""))[0]
        camp_threads[campaign_of(first)].add(tid)
        first_sent[tid] = parse_ts(first.get("sent_at_et", ""))
    mature_cut = now - dt.timedelta(hours=MATURE_H)
    opps = read_tsv(q / "opportunities-seen.tsv")
    seg = {}
    total_sent = total_rep = total_conv = 0
    for camp, tids in sorted(camp_threads.items(), key=lambda kv: -len(kv[1])):
        sent = len(tids)
        if camp == "linkedin":
            seg[f"campaign:{camp}"] = {
                "outreach_sent": M(sent, "sent-ledger.tsv on the Mini"),
                "replies": unknown("LinkedIn", "LinkedIn replies are not in Gmail; read by Instinct"),
            }
            continue
        if inbound is None:
            rep = conv = None
        else:
            rep_t = {t for t in tids if t in inbound}
            rep = len(rep_t)
            conv = sum(1 for t in rep_t if len(by_thread[t]) >= 2)
        if camp != "reply-in-thread":  # our answers to inbound mail are not outreach
            total_sent += sent
            total_rep += rep or 0
            total_conv += conv or 0
        mature = {t for t in tids if first_sent.get(t) and first_sent[t] <= mature_cut}
        seg_extra = {
            "mature_sent": M(len(mature), f"sent at least {MATURE_H} h ago"),
            "mature_replies": M(len({t for t in mature if inbound is not None and t in inbound}) if inbound is not None else None,
                                gsrc),
        }
        seg[f"campaign:{camp}"] = {
            **seg_extra,
            "outreach_sent": M(sent, "sent-ledger.tsv on the Mini (distinct threads)"),
            "replies": M(rep, gsrc, "thread has a non-bounce inbound message in Primary") if rep is not None else unknown(gsrc, problem),
            "conversations": M(conv, "sent-ledger.tsv follow-up in a replied thread") if conv is not None else unknown(gsrc, problem),
        }
    opp_n = sum(1 for o in opps if (o.get("action") or "") not in {"ignored", "skip"})
    seg_all = {
        "outreach_sent": M(total_sent, "sent-ledger.tsv on the Mini (distinct threads)",
                           "new outreach only; our replies inside inbound threads and LinkedIn excluded"),
        "replies": M(total_rep, gsrc) if inbound is not None else unknown(gsrc, problem),
        "conversations": M(total_conv, "sent-ledger.tsv follow-up in a replied thread") if inbound is not None else unknown(gsrc, problem),
        "opportunities": M(opp_n, "opportunities-seen.tsv on the Mini (LinkedIn and inbox opportunities, all sources)",
                           "not attributable to one outreach campaign"),
    }
    return {"name": "relationships", "segments": {"all": seg_all, **seg}}


# ---------------------------------------------------------------------------
# Useful utilization
# ---------------------------------------------------------------------------
NOT_USEFUL_RE = re.compile(r"smoke|selftest|self-test|drill|fixture|probe|heartbeat|noop|dry-run", re.I)
LANE_CAP_FILES = {"cloud": "CLOUD_CAP", "gemini": "GEMINI_CAP", "browser-parallel": "BP_CAP"}


def lane_caps(queue: Path) -> dict:
    q = Path(queue)
    caps = {"headless": 8, "cloud": 6, "gemini": 3, "browser-parallel": 3, "screen": 1}
    for lane, name in LANE_CAP_FILES.items():
        try:
            caps[lane] = int((q / name).read_text().split()[0])
        except (OSError, ValueError, IndexError):
            pass
    try:
        for line in (q / "dispatch" / "measured-cap.txt").read_text().splitlines():
            if line.startswith("HEADLESS_CAP="):
                caps["headless"] = int(line.split("=", 1)[1])
    except (OSError, ValueError):
        pass
    return caps


def useful_utilization(queue: Path, now: dt.datetime, hours: float = 24.0) -> dict:
    """Verified-useful task minutes / available capacity minutes, per lane, last `hours`."""
    q = Path(queue)
    start = now - dt.timedelta(hours=hours)
    caps = lane_caps(q)
    useful = Counter()
    busy = Counter()
    seen = set()
    path = q / "dispatch" / "attempts.tsv"
    rows = read_tsv(path)
    for r in rows:
        s, e = parse_ts(r.get("started", "")), parse_ts(r.get("finished", ""))
        lane = (r.get("lane") or "").strip()
        if not s or not e or e <= start or lane not in caps:
            continue
        key = (r.get("task_id"), r.get("attempt"))
        if key in seen:
            continue
        seen.add(key)
        mins = max(0.0, (min(e, now) - max(s, start)).total_seconds() / 60)
        busy[lane] += mins
        if (r.get("verify_result") or "").strip() == "PASS" and not NOT_USEFUL_RE.search(r.get("folder", "")):
            useful[lane] += mins
    window = hours * 60
    lanes = {}
    tot_u = tot_c = 0.0
    for lane, cap in caps.items():
        cap_min = cap * window
        lanes[lane] = {
            "cap": cap, "capacity_min": round(cap_min), "busy_min": round(busy[lane]),
            "useful_min": round(useful[lane]),
            "useful_pct": round(100 * useful[lane] / cap_min, 1) if cap_min else None,
        }
        tot_u += useful[lane]
        tot_c += cap_min
    ext = {}
    sent = read_tsv_noheader(q / "handoffs" / "sent.tsv")
    for agent in ("instinct", "dots"):
        n = sum(1 for c in sent if len(c) > 2 and c[2] == agent and (parse_ts(c[0]) or start) >= start)
        ext[agent] = {"handoffs": n, "useful_min": None, "capacity_min": None,
                      "note": "minutes and capacity unknown: Instinct and Dots report results by iMessage, not timed runs"}
    return {
        "window_h": hours, "since": stamp(start), "until": stamp(now), "lanes": lanes, "external": ext,
        "useful_min": round(tot_u), "capacity_min": round(tot_c),
        "useful_pct": round(100 * tot_u / tot_c, 1) if tot_c else None,
        "source": "dispatch/attempts.tsv (verify_result PASS, smoke/drill excluded) / lane caps (CLOUD_CAP, GEMINI_CAP, BP_CAP, dispatch/measured-cap.txt)",
    }


def read_tsv_noheader(path: Path) -> list[list[str]]:
    try:
        return [l.split("\t") for l in path.read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()]
    except OSError:
        return []


# ---------------------------------------------------------------------------
# Conversion -> prioritization weights
# ---------------------------------------------------------------------------
INTERNAL_CHANNELS = {"distribution", "google docs", "google sheets", "google sheets report", "unspecified", "",
                     "linear", "ops"}
NOT_SHIPPED_RE = re.compile(r"nothing posted|staged for rodney|left them unsent|unsent|not posted|0 submissions|"
                            r"no public listing|review acknowledgment only|draft only|\(draft|unposted|draft saved|"
                            r"\bresearch\b|prospects|outreach targets|needs rodney|queued for|draft notes", re.I)


def channel_verdicts(queue: Path) -> list[dict]:
    """Per distribution/revenue channel: tries, angles, outcomes, verdict (fairness rule)."""
    dist = read_tsv(Path(queue) / "distribution-log.tsv")
    per = defaultdict(lambda: {"tries": 0, "angles": set(), "outcomes": 0, "unknown": 0})
    pos = re.compile(r"\b([1-9]\d*)\s+(repl|install|signup|user|sale|paid|lead|click|upvote|star)", re.I)
    for r in dist:
        if r.get("status") not in {"live", "rejected", "removed"}:
            continue
        ch = (r.get("channel") or "unspecified").strip()
        if ch.lower() in INTERNAL_CHANNELS:
            continue  # internal records (docs, reports), not an audience
        if NOT_SHIPPED_RE.search((r.get("result_metrics") or "") + " " + (r.get("notes") or "")):
            continue  # staged or drafted but never posted: not a fair try
        d = per[ch]
        d["tries"] += 1
        d["angles"].add((r.get("product") or "").strip().lower())
        metrics = r.get("result_metrics") or ""
        if pos.search(metrics) or re.search(r"\bmerged\b", metrics, re.I):
            d["outcomes"] += 1
        elif not metrics.strip() or "none yet" in metrics.lower():
            d["unknown"] += 1
    out = []
    for ch, d in per.items():
        tries, angles = d["tries"], len(d["angles"])
        if d["outcomes"]:
            verdict = "more"
        elif tries >= FAIR_MIN_TRIES and angles >= FAIR_MIN_ANGLES and d["unknown"] < tries / 2:
            verdict = "less"
        else:
            verdict = "keep-testing"
        out.append({"channel": ch, "tries": tries, "angles": angles, "outcomes": d["outcomes"],
                    "unmeasured": d["unknown"], "verdict": verdict})
    out.sort(key=lambda x: (-x["outcomes"], -x["tries"]))
    return out


def _yield(num: M, den: M) -> float | None:
    if num.value is None or den.value is None or not den.value:
        return None
    return float(num.value) / float(den.value)


def _seg_rate(seg: dict, num: str, den: str) -> tuple[float | None, int]:
    n, d = seg.get(num), seg.get(den)
    if not n or not d or n.value is None or d.value is None or not d.value:
        return None, int((d.value if d else 0) or 0)
    return float(n.value) / float(d.value), int(d.value)


def build_guidance(funnels: dict, verdicts: list[dict]) -> dict:
    """Plain do-more / do-less lines per stream, injected into hunt tickets."""
    g = {s: [] for s in STREAMS}
    jobs = (funnels.get("jobs") or {}).get("segments", {})
    overall, _ = _seg_rate(jobs.get("all", {}), "recruiter_replies", "applications")
    if overall is not None:
        more, less = [], []
        for k, seg in jobs.items():
            if k == "all":
                continue
            r, n = _seg_rate(seg, "recruiter_replies", "applications")
            if r is None:
                continue
            if n >= 15 and r >= 1.5 * overall and r > 0:
                more.append(f"{k} ({r*100:.1f}% replies on {n})")
            elif n >= 30 and r <= 0.5 * overall:
                less.append(f"{k} ({r*100:.1f}% on {n})")
        if more:
            g["jobs"].append("Do more: " + "; ".join(more))
        if less:
            g["jobs"].append("Do less: " + "; ".join(less))
    rel = (funnels.get("relationships") or {}).get("segments", {})
    more, less = [], []
    for k, seg in rel.items():
        if not k.startswith("campaign:") or k == "campaign:reply-in-thread":
            continue
        r, n = _seg_rate(seg, "replies", "outreach_sent")
        if r is None:
            continue
        mr, mn = _seg_rate(seg, "mature_replies", "mature_sent")
        if n >= 5 and r >= 0.10:
            more.append(f"{k[9:]} ({r*100:.0f}% replies on {n})")
        elif mr == 0 and mn >= FAIR_MIN_TRIES:
            less.append(f"{k[9:]} (0 of {mn} sent {MATURE_H}+ h ago)")
    if more:
        g["opportunity"].append("Relationships, do more: " + "; ".join(more))
    if less:
        g["opportunity"].append("Relationships, do less (fair trial done): " + "; ".join(less))
    ch_more = [v["channel"] for v in verdicts if v["verdict"] == "more"][:6]
    ch_less = [v["channel"] for v in verdicts if v["verdict"] == "less"][:6]
    if ch_more:
        g["distribution"].append("Channels with measured outcomes: " + ", ".join(ch_more))
    if ch_less:
        g["distribution"].append(f"Channels at 0 outcomes after >= {FAIR_MIN_TRIES} tries and >= {FAIR_MIN_ANGLES} angles: " + ", ".join(ch_less))
    dist = (funnels.get("distribution") or {}).get("segments", {})
    measured = [k for k, v in dist.items() if (v.get("installs") or M(None, "")).value]
    if measured:
        g["distribution"].append("Only measured installs: " + ", ".join(measured) + ". Favor those products.")
    rev = (funnels.get("revenue") or {}).get("segments", {}).get("all") or {}
    if (rev.get("payments") or M(None, "")).value == 0:
        g["revenue"].append(
            "0 payments so far: start from buyer evidence (a public post with a budget or an explicit ask to hire), "
            "not from new offer pages or listings.")
    prod = (funnels.get("product") or {}).get("segments", {})
    blind = [k for k, v in prod.items() if (v.get("verified_tasks") or M(0, "")).value and (v.get("actual_usage") or M(None, "")).value is None]
    used = [k for k, v in prod.items() if ((v.get("actual_usage") or M(None, "")).value or 0) > 0]
    if used:
        g["product"].append("Products with measured usage first: " + ", ".join(used))
    if blind:
        g["product"].append("No usage measurement yet (wire analytics before more feature work): " + ", ".join(blind))
    return g


def compute_weights(funnels: dict, verdicts: list[dict]) -> dict:
    """Stream multipliers for pipeline_ahead. 1.0 is neutral; unknown stays neutral.

    A stream with measured downstream outcomes gets more slots; a stream whose
    funnel is fully measured with enough tries and zero outcomes gets fewer,
    never below WEIGHT_MIN (fairness: keep a floor so new angles still run).
    """
    w = {s: 1.0 for s in STREAMS}
    why = {s: "neutral (no measured downstream signal yet)" for s in STREAMS}
    jobs = (funnels.get("jobs") or {}).get("segments", {}).get("all") or {}
    if jobs:
        y = _yield(jobs.get("recruiter_replies", M(None, "")), jobs.get("applications", M(None, "")))
        apps = jobs.get("applications", M(None, "")).value or 0
        if y is not None and apps >= 20:
            # 1% reply rate -> 1.0; 3% -> 1.5; 5%+ -> 2.0; below 0.5% after 20+ apps -> 0.75
            w["jobs"] = max(0.75, min(WEIGHT_MAX, 1.0 + (y - 0.01) * 25)) if y >= 0.005 else 0.75
            why["jobs"] = f"reply rate {y*100:.1f}% on {apps} applications"
    rev = (funnels.get("revenue") or {}).get("segments", {}).get("all") or {}
    pay = rev.get("payments", M(None, "")).value
    exps = rev.get("experiments", M(None, "")).value or 0
    if pay:
        w["revenue"] = WEIGHT_MAX
        why["revenue"] = f"{pay} payments"
    elif pay == 0 and exps >= FAIR_MIN_TRIES:
        # Revenue has the highest value per success; keep at neutral but steer angles, not volume.
        w["revenue"] = 1.0
        why["revenue"] = f"0 payments after {exps} experiments: keep slots, change angle (buyer-evidence first)"
    dist = (funnels.get("distribution") or {}).get("segments", {})
    active = sum(int(v.get("active_users", M(None, "")).value or 0) for v in dist.values())
    installs = sum(int(v.get("installs", M(None, "")).value or 0) for v in dist.values())
    if installs or active:
        w["distribution"] = min(WEIGHT_MAX, 1.0 + 0.02 * installs)
        why["distribution"] = f"{installs} installs, {active} weekly active (measured products only)"
    prod = (funnels.get("product") or {}).get("segments", {})
    used = [k for k, v in prod.items() if (v.get("actual_usage", M(None, "")).value or 0) > 0]
    verified = sum(int(v.get("verified_tasks", M(0, "")).value or 0) for v in prod.values())
    if verified and not used:
        w["product"] = 0.75
        why["product"] = f"{verified} verified product tasks in 7 days but no product with measured usage"
    elif used:
        w["product"] = 1.0
        why["product"] = f"usage measured on {', '.join(used)}; favor those products"
    guidance = build_guidance(funnels, verdicts)
    return {
        "weights": {k: round(v, 2) for k, v in w.items()},
        "why": why,
        "guidance": guidance,
        "channels": {
            "more": [v["channel"] for v in verdicts if v["verdict"] == "more"][:8],
            "less": [v["channel"] for v in verdicts if v["verdict"] == "less"][:8],
            "keep_testing": [v["channel"] for v in verdicts if v["verdict"] == "keep-testing"][:8],
        },
    }


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------
STAGES = {
    "jobs": ("applications", "recruiter_replies", "interviews", "offers", "rejections"),
    "revenue": ("experiments", "interested_buyers", "checkout_opened", "customers", "payments", "payments_usd"),
    "distribution": ("actions_live", "visitors", "installs", "active_users"),
    "product": ("verified_tasks", "merged_prs", "actual_usage"),
    "relationships": ("outreach_sent", "replies", "conversations", "opportunities"),
}


NO_CONV = {
    ("revenue", "experiments"), ("revenue", "interested_buyers"), ("revenue", "checkout_opened"),
    ("revenue", "payments_usd"), ("jobs", "rejections"), ("distribution", "visitors"),
    ("product", "merged_prs"), ("product", "actual_usage"), ("relationships", "opportunities"),
    ("distribution", "active_users"),
}


def rows_for(funnels: dict) -> list[list[str]]:
    rows = [["Funnel", "Segment", "Stage", "Value", "Conversion from previous stage", "Source", "Note"]]
    for name in STAGES:
        f = funnels.get(name) or {}
        for segname, seg in (f.get("segments") or {}).items():
            prev = None
            for st in STAGES[name]:
                m = seg.get(st)
                if m is None:
                    continue
                conv = rate(m, prev) if prev is not None and (name, st) not in NO_CONV else ""
                rows.append([name, segname, st, m.show(), conv, m.source, m.note])
                if st not in {"rejections", "payments_usd", "checkout_opened"}:
                    prev = m
    return rows


def compute_all(queue: Path, now: dt.datetime | None = None, vouch=None, gh_runner=None) -> dict:
    now = now_et(now)
    q = Path(queue)
    vs = vouch if vouch is not None else vouch_stats(q)
    funnels = {
        "jobs": jobs_funnel(q, now),
        "revenue": revenue_funnel(q, now),
        "distribution": distribution_funnel(q, now, vouch=vs),
        "product": product_funnel(q, now, vouch=vs, gh_runner=gh_runner),
        "relationships": relationships_funnel(q, now),
    }
    verdicts = channel_verdicts(q)
    weights = compute_weights(funnels, verdicts)
    weights = apply_advance_first(q, now, weights)
    util = useful_utilization(q, now)
    return {"generated": stamp(now), "funnels": funnels, "verdicts": verdicts, "weights": weights,
            "utilization": util}


def apply_advance_first(q: Path, now: dt.datetime, weights: dict) -> dict:
    """Real opportunities that need a next step come before new internal tasks (t1140u part 4).

    Reads dispatch/advance-first.json and funnels/data-health.json (both written by tools/econ_refresh.py).
    Raises the opportunity stream weight with the number of live items awaiting action, tells hunts to advance
    those first, and says out loud when the data under the weights is stale or a sync failed."""
    w = weights.get("weights") or {}
    guid = weights.setdefault("guidance", {s: [] for s in STREAMS})
    af = None
    try:
        af = json.loads((Path(q) / "dispatch" / "advance-first.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    n_live = 0
    if af and af.get("fresh"):
        items = af.get("awaiting_action") or []
        n_live = sum(1 for i in items if i.get("tier", 9) <= 1)
        if n_live:
            w["opportunity"] = round(min(WEIGHT_MAX, max(w.get("opportunity", 1.0), 1.0 + 0.1 * n_live)), 2)
            weights.setdefault("why", {})["opportunity"] = (
                f"{n_live} live reply/interview thread(s) await a next step: advance them before new hunts")
            names = ", ".join(sorted({(i.get("from") or "")[:24] for i in items if i.get("tier", 9) <= 1})[:5])
            guid.setdefault("opportunity", []).insert(0, f"Advance first (drafts for Rodney only where recruiter or hiring): {names}")
    weights["advance_first_live"] = n_live
    weights["internal_task_share_cap"] = 0.2 if n_live else 0.33
    try:
        health = json.loads((Path(q) / "funnels" / "data-health.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        health = None
    weights["data_health"] = ("unknown (no audit yet)" if health is None else
                              "ok" if health.get("ok") else
                              "; ".join(f"{p['kind']}:{p['source']}" for p in health.get("problems") or [])[:300])
    if health and not health.get("ok"):
        guid.setdefault("jobs", []).insert(0, "DATA PROBLEM: " + weights["data_health"] + " (see funnels/data-health.json)")
    return weights


def _jsonable(obj):
    if isinstance(obj, M):
        return obj.to_dict()
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, set):
        return sorted(obj)
    return obj


def util_rows(util: dict) -> list[list]:
    rows = [["Lane", "Cap", "Capacity min", "Busy min", "Verified-useful min", "Useful %", "Window", "Source"]]
    for lane, d in util["lanes"].items():
        rows.append([lane, d["cap"], d["capacity_min"], d["busy_min"], d["useful_min"],
                     d["useful_pct"] if d["useful_pct"] is not None else UNKNOWN,
                     f"{util['since']} to {util['until']}", util["source"]])
    for agent, d in util["external"].items():
        rows.append([agent, UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN, UNKNOWN,
                     f"{util['since']} to {util['until']}", f"handoffs/sent.tsv: {d['handoffs']} handoffs. {d['note']}"])
    rows.append(["ALL Mini lanes", "", util["capacity_min"], "", util["useful_min"],
                 util["useful_pct"] if util["useful_pct"] is not None else UNKNOWN,
                 f"{util['since']} to {util['until']}", "Instinct and Dots excluded (unknown minutes)"])
    return rows


SHORT = (
    (re.compile(r"Jobs Sheet https://\S+ \(Jobs tab, snapshot ([^)]+)\)"), "Jobs Sheet (snapshot \\1)", "Jobs Sheet", JOBS_URL),
    (re.compile(r"Distribution Log https://\S+"), "Distribution Log", "Distribution Log", DIST_URL),
    (re.compile(r"Gmail search \(Grok Gmail connector\): .*? as of (\S+)"), "Gmail snapshot (\\1)", "Gmail snapshot",
     "Primary inbox, last 30 days, bounces excluded (funnels/inputs/gmail_threads.json)"),
)


def shorten_sources(rows: list[list[str]]) -> tuple[list[list[str]], list[list[str]]]:
    """Short source names in the sheet, with one legend row per source that holds the full link."""
    used = {}
    out = [rows[0]]
    for row in rows[1:]:
        row = list(row)
        for rx, repl, name, link in SHORT:
            if rx.search(row[5] or ""):
                row[5] = rx.sub(repl, row[5])
                used[name] = link
        out.append(row)
    legend = [["Sources", name, link] for name, link in used.items()]
    return legend, out


def _ditto(rows: list[list]) -> list[list]:
    """Blank a Source or Note cell that repeats the row above in the same funnel (keeps the tab readable)."""
    out, prev = [], None
    for r in rows:
        r = list(r)
        if prev is not None and len(r) >= 7 and len(prev) >= 7 and r[0] == prev[0] and r[0] != "Funnel":
            cur = list(r)
            for i in (5, 6):
                if r[i] == "" and prev[i] != "":
                    r[i] = "(none)"
            if r[5] == prev[5]:
                r[5] = ""
            if r[6] == prev[6]:
                r[6] = ""
            prev = cur
        else:
            prev = list(r)
        out.append(r)
    return out


def sheet_payload(result: dict) -> dict:
    head = [["Funnels (zero-AI, tools/funnels.py)", f"Generated {result['generated']}",
             "unknown = no readable source, never 0"]]
    w = result["weights"]
    weights_rows = [[], ["Prioritization weights (dispatch/funnel-weights.json, read by pipeline_ahead.py)"],
                    ["Stream", "Weight", "Why"]]
    for s in STREAMS:
        weights_rows.append([s, w["weights"][s], w["why"][s]])
    weights_rows.append(["channels: do more", ", ".join(w["channels"]["more"]) or "none yet", "placements or measured responses in the Distribution Log"])
    weights_rows.append(["channels: do less", ", ".join(w["channels"]["less"]) or "none yet",
                         f"0 outcomes after >= {FAIR_MIN_TRIES} tries and >= {FAIR_MIN_ANGLES} angles"])
    weights_rows.append([])
    weights_rows.append(["Guidance injected into hunt tickets (pipeline_ahead.py)"])
    for s in STREAMS:
        for line in w.get("guidance", {}).get(s, []):
            weights_rows.append([s, "", line])
    legend, short_rows = shorten_sources(rows_for(result["funnels"]))
    funnels_tab = head + legend + [["Blank Source or Note", "same as the row above in that funnel"]] + [[]] \
        + _ditto(short_rows) + weights_rows
    return {"Funnels": funnels_tab, "Utilization (useful)": util_rows(result["utilization"])}


def write_local(queue: Path, result: dict, dry_run: bool = False) -> dict:
    q = Path(queue)
    day = result["generated"][:10]
    paths = {
        "tsv": q / "funnels" / f"funnels-{day}.tsv",
        "json": q / "dispatch" / "funnels.json",
        "weights": q / "dispatch" / "funnel-weights.json",
        "pending": q / "dispatch" / "funnels-sheet-pending.json",
    }
    if dry_run:
        return {k: str(v) for k, v in paths.items()}
    paths["tsv"].parent.mkdir(parents=True, exist_ok=True)
    with paths["tsv"].open("w", encoding="utf-8", newline="") as fh:
        wr = csv.writer(fh, delimiter="\t")
        for row in rows_for(result["funnels"]):
            wr.writerow(row)
    paths["json"].write_text(json.dumps(_jsonable(result), indent=1) + "\n", encoding="utf-8")
    weights = dict(result["weights"])
    weights["generated"] = result["generated"]
    paths["weights"].write_text(json.dumps(weights, indent=1) + "\n", encoding="utf-8")
    paths["pending"].write_text(json.dumps({"generated": result["generated"], "sheet": PROOF_SHEET,
                                            "tabs": sheet_payload(result)}, indent=1) + "\n", encoding="utf-8")
    return {k: str(v) for k, v in paths.items()}


def _sheets_call(method: str, url: str, token: str, body: dict | None, urlopen_fn=None) -> dict:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json"})
    opener = urlopen_fn or urllib.request.urlopen
    with opener(req, timeout=30) as resp:
        return json.load(resp)


def publish_sheet(queue: Path, payload: dict, token: str | None = None, urlopen_fn=None) -> dict:
    """Write the tabs. Returns {status: OK|SKIPPED|ERROR, detail}. Never claims OK without a write."""
    if token is None:
        try:
            import docs_freshness
            token = docs_freshness.google_token(Path(queue))
        except Exception:  # noqa: BLE001
            token = ""
    if not token:
        return {"status": "SKIPPED", "detail": "no Google token on the Mini; rows wait in dispatch/funnels-sheet-pending.json"}
    base = f"https://sheets.googleapis.com/v4/spreadsheets/{PROOF_SHEET}"
    try:
        meta = _sheets_call("GET", base + "?fields=sheets.properties.title", token, None, urlopen_fn)
        have = {s["properties"]["title"] for s in meta.get("sheets", [])}
        adds = [{"addSheet": {"properties": {"title": t}}} for t in payload if t not in have]
        if adds:
            _sheets_call("POST", base + ":batchUpdate", token, {"requests": adds}, urlopen_fn)
        updated = []
        for tab, values in payload.items():
            rng = urllib.request.quote(f"'{tab}'!A1:H400", safe="")
            _sheets_call("POST", f"{base}/values/{rng}:clear", token, {}, urlopen_fn)
            norm = [[("" if c is None else c) for c in row] for row in values]
            res = _sheets_call("PUT", f"{base}/values/{urllib.request.quote(f'{tab}!A1', safe='')}?valueInputOption=RAW",
                               token, {"values": norm}, urlopen_fn)
            updated.append(res.get("updatedRange") or tab)
        return {"status": "OK", "detail": ", ".join(updated)}
    except Exception as exc:  # noqa: BLE001
        return {"status": "ERROR", "detail": f"{type(exc).__name__}: {str(exc)[:120]}"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-sheet", action="store_true")
    ap.add_argument("--print", action="store_true", help="print the funnel rows")
    args = ap.parse_args(argv)
    q = Path(args.queue).expanduser()
    result = compute_all(q)
    paths = write_local(q, result, dry_run=args.dry_run)
    if args.print:
        for row in rows_for(result["funnels"]):
            print("\t".join(str(c) for c in row))
    u = result["utilization"]
    print(f"funnels: generated {result['generated']} weights={result['weights']['weights']} "
          f"useful_utilization={u['useful_pct']}% ({u['useful_min']}/{u['capacity_min']} min, {u['window_h']} h)")
    print(f"local: {paths.get('tsv')} {paths.get('weights')}")
    if args.dry_run or args.no_sheet:
        print("sheet: not attempted (--dry-run/--no-sheet)")
        return 0
    res = publish_sheet(q, sheet_payload(result))
    print(f"sheet: {res['status']} {res['detail']}")
    try:
        with (q / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp()}\twatchdog\tfunnels\tsheet={res['status']} useful={u['useful_pct']}%\n")
    except OSError:
        pass
    return 0 if res["status"] in {"OK", "SKIPPED"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
