#!/usr/bin/python3
"""Mini-side economic data refresh and integrity audit (t1140u part 4). No Grok, no model calls.

Why: the funnels, cohorts and odds loop only read funnels/inputs/*, and only Grok connectors wrote those
files. Nov 22 at 5:05 AM the odds loop rebuilt everything from snapshots that were about 31 hours old
and nothing said so. This tool makes the Mini refresh its own sources on a schedule and refuse to hide
staleness.

Sources and how each is read (no cookie reads, no credential minting, no desktop use):
  jobs        Jobs Sheet Jobs tab as CSV through the isolated signed-in agent-parallel profile
              (tools/econ_fetch_google.mjs -> bp_browser.withProfileTab, one background tab).
  gmail       inbound threads (same query as the old snapshot) and Sent threads, per day, same profile.
  stripe      Stripe REST with a key the Mini already holds: STRIPE_API_KEY / STRIPE_SECRET_KEY (and
              STRIPE_API_KEY_2) in the environment, or chmod 600 files ~/agent-queue/.stripe-api-key
              and .stripe-api-key-2. Keys are never printed or logged. No key = a recorded failed sync.

Integrity audit (writes funnels/data-health.json, raises ALERT flags):
  stale        a snapshot older than its threshold (FRESH_MAX_H) is flagged, never silently used.
  failed sync  the last attempt failed or the source never succeeded.
  wrong stage  Jobs rows flagged interview with no inbound evidence (receipts are not interviews).
  receipts     ledger sends with no Gmail Sent record; applications without a confirmation receipt.

Run: econ_refresh.py [--sources jobs,gmail,stripe] [--check] [--no-recompute] [--dry-run]
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

ET = dt.timezone(dt.timedelta(hours=-5))
JOBS_SHEET_ID = "EXAMPLE_DOC_ID_01"
JOBS_TAB = "Jobs"
JOBS_COLUMNS = ["Company", "Role", "URL", "Status", "Date", "Stage", "Last update", "Next step / owner / deadline",
                "Applied date", "Is application", "Confirmation", "Recruiter reply", "Interview process"]
JOBS_REQUIRED = ["Company", "Role", "URL", "Status", "Is application", "Confirmation"]
GMAIL_WINDOW_DAYS = 30
GMAIL_ALWAYS_REFETCH_DAYS = 3
GMAIL_BATCH = 8
INBOUND_FILTER = ("-from:me -from:mailer-daemon -from:postmaster -category:promotions -category:social "
                  "-category:updates -category:forums")
STRIPE_WINDOW_START = "2026-11-01"
# Age beyond which a source is flagged stale. The refresh runs every 3 hours, so 8 hours means two misses.
FRESH_MAX_H = {"jobs": 8.0, "gmail": 8.0, "gmail_sent": 8.0, "stripe": 12.0}
SOURCES = ("jobs", "gmail", "stripe")
RECEIPT_RE = re.compile(
    r"application (was )?(received|submitted)|thank(s| you) for (applying|your (application|interest))|"
    r"we('| ha)ve received your|received your application|your application (to|for|with)|"
    r"application confirmation|successfully (applied|submitted)|you applied", re.I)
GMAIL_ID_RE = re.compile(r"^[0-9a-f]{12,20}$")
INTERVIEW_FLAG_RE = re.compile(r"interview|phone screen|technical screen|onsite|on-site|hiring manager", re.I)
CLOSED_RE = re.compile(r"reject|declin|withdr|closed|not selected|no longer|unfortunately", re.I)


def now_et(when=None) -> dt.datetime:
    if when is None:
        return dt.datetime.now(ET)
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone(ET)


def stamp(when: dt.datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%S%z")[:-2] + ":" + when.strftime("%z")[-2:]


def parse_stamp(text: str) -> dt.datetime | None:
    try:
        d = dt.datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None
    return d if d.tzinfo else d.replace(tzinfo=ET)


def inputs_dir(q: Path) -> Path:
    d = Path(q) / "funnels" / "inputs"
    d.mkdir(parents=True, exist_ok=True)
    return d


def atomic_write(path: Path, text: str, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def read_json(path: Path, default=None):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


# ---------------------------------------------------------------------------
# State: per-source last attempt, last success, failure streak
# ---------------------------------------------------------------------------
def state_path(q: Path) -> Path:
    return inputs_dir(q) / "refresh-state.json"


def load_state(q: Path) -> dict:
    return read_json(state_path(q), {}) or {}


def record(q: Path, source: str, ok: bool, now: dt.datetime, detail: str = "", extra: dict | None = None) -> dict:
    st = load_state(q)
    s = st.get(source) or {}
    s["last_attempt_at"] = stamp(now)
    if ok:
        s["last_ok_at"] = stamp(now)
        s["consecutive_failures"] = 0
        s["last_error"] = ""
    else:
        s["consecutive_failures"] = int(s.get("consecutive_failures") or 0) + 1
        s["last_error"] = detail[:200]
    if detail and ok:
        s["last_detail"] = detail[:200]
    for k, v in (extra or {}).items():
        s[k] = v
    st[source] = s
    atomic_write(state_path(q), json.dumps(st, indent=1) + "\n")
    return s


# ---------------------------------------------------------------------------
# Browser fetch (injectable for tests)
# ---------------------------------------------------------------------------
def node_fetch(q: Path, request: dict, timeout: int = 420) -> dict:
    with tempfile.TemporaryDirectory(prefix="econ-fetch-") as td:
        req = Path(td) / "req.json"
        out = Path(td) / "out.json"
        if request.get("kind") == "jobs":
            request = dict(request, csv_out=str(Path(td) / "jobs-raw.csv"))
        req.write_text(json.dumps(request), encoding="utf-8")
        try:
            subprocess.run(["/usr/bin/env", "node", str(TOOLS / "econ_fetch_google.mjs"), str(req), str(out)],
                           check=False, timeout=timeout, capture_output=True, text=True,
                           env=dict(os.environ, HOME=str(Path.home())))
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": f"fetch timed out after {timeout}s"}
        res = read_json(out, None)
        if not isinstance(res, dict):
            return {"ok": False, "error": "fetcher wrote no result"}
        if request.get("kind") == "jobs" and res.get("ok"):
            try:
                res["csv"] = Path(request["csv_out"]).read_text(encoding="utf-8")
            except OSError:
                return {"ok": False, "error": "jobs csv missing after fetch"}
        return res


# ---------------------------------------------------------------------------
# Jobs
# ---------------------------------------------------------------------------
def _is_app_true(row: dict) -> bool:
    return (row.get("Is application") or "").strip().upper() in {"TRUE", "YES", "Y"}


def applied_count(rows: list[dict]) -> int:
    """Same applied test the funnel uses (Is application TRUE/Yes, or an applied status), so a sheet that
    switches Yes to TRUE or fills Status instead is not mistaken for lost applications."""
    import funnels as fn
    n = 0
    for r in rows:
        status = (r.get("Status") or "").strip()
        stage = (r.get("Stage") or "").strip()
        if _is_app_true(r) or ((fn.APPLIED_RE.search(status) or fn.APPLIED_RE.search(stage))
                               and not fn.NOT_APPLIED_RE.search(status)):
            n += 1
    return n


def refresh_jobs(q: Path, now: dt.datetime, fetch=None) -> tuple[bool, str]:
    fetch = fetch or (lambda req: node_fetch(q, req))
    res = fetch({"kind": "jobs", "sheet_id": JOBS_SHEET_ID, "sheet": JOBS_TAB})
    if not res.get("ok"):
        return False, str(res.get("error") or "jobs fetch failed")
    text = res.get("csv") or ""
    reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")))
    head = [h.strip() for h in (reader.fieldnames or [])]
    missing = [c for c in JOBS_REQUIRED if c not in head]
    if missing:
        return False, f"Jobs tab header missing {missing}; refusing to publish a snapshot"
    rows = []
    for r in reader:
        r = {(k or "").strip(): (v or "") for k, v in r.items()}
        if not (r.get("Company", "").strip() or r.get("URL", "").strip()):
            continue
        rows.append({c: r.get(c, "") for c in JOBS_COLUMNS})
    path = inputs_dir(q) / "jobs.csv"
    prev_rows = 0
    prev_apps = 0
    if path.is_file():
        with path.open(encoding="utf-8", newline="") as fh:
            old = list(csv.DictReader(fh))
        prev_rows = len(old)
        prev_apps = applied_count(old)
    apps = applied_count(rows)
    if len(rows) < 50:
        return False, f"Jobs tab returned only {len(rows)} rows; refusing to publish"
    if prev_rows and len(rows) < int(prev_rows * 0.9):
        return False, f"Jobs tab shrank from {prev_rows} to {len(rows)} rows; refusing to publish"
    if prev_apps and apps < int(prev_apps * 0.9):
        return False, f"application rows fell from {prev_apps} to {apps}; refusing to publish"
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=JOBS_COLUMNS, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    body = buf.getvalue()
    atomic_write(path, body)
    meta = {"as_of": stamp(now), "source": f"Jobs Sheet Jobs tab, read by the Mini (tools/econ_refresh.py via the "
            f"agent-parallel profile, CSV export (gviz fallback), no Grok)", "rows": len(rows), "applications": apps,
            "sha256": hashlib.sha256(body.encode("utf-8")).hexdigest()[:16]}
    atomic_write(inputs_dir(q) / "jobs.meta.json", json.dumps(meta, indent=1) + "\n")
    return True, f"{len(rows)} rows, {apps} application rows"


# ---------------------------------------------------------------------------
# Gmail (inbound threads and Sent threads, per-day slices because the list view caps at 50 rows)
# ---------------------------------------------------------------------------
def gmail_days(now: dt.datetime) -> list[dt.date]:
    today = now_et(now).date()
    return [today - dt.timedelta(days=i) for i in range(GMAIL_WINDOW_DAYS - 1, -1, -1)]


def gmail_query(kind: str, day: dt.date) -> str:
    after = day.strftime("%Y/%m/%d")
    before = (day + dt.timedelta(days=1)).strftime("%Y/%m/%d")
    base = INBOUND_FILTER if kind == "inbound" else "in:sent"
    return f"{base} after:{after} before:{before}"


def refresh_gmail(q: Path, now: dt.datetime, fetch=None) -> tuple[bool, str]:
    fetch = fetch or (lambda req: node_fetch(q, req, timeout=900))
    cache_path = inputs_dir(q) / "gmail-days.json"
    cache = read_json(cache_path, {}) or {}
    days = cache.get("days") or {}
    window = gmail_days(now)
    keep = {d.isoformat() for d in window}
    days = {k: v for k, v in days.items() if k in keep}
    must = {d.isoformat() for d in window[-GMAIL_ALWAYS_REFETCH_DAYS:]}
    todo = []
    for d in window:
        k = d.isoformat()
        for kind in ("inbound", "sent"):
            ent = (days.get(k) or {}).get(kind)
            if k in must or not ent or not ent.get("complete"):
                todo.append((k, kind, gmail_query(kind, d)))
    fetched_must_ok = True
    errors = []
    for i in range(0, len(todo), GMAIL_BATCH):
        batch = todo[i:i + GMAIL_BATCH]
        res = fetch({"kind": "gmail", "queries": [{"key": f"{k}|{kind}", "q": qq} for k, kind, qq in batch]})
        if not res.get("ok"):
            errors.append(str(res.get("error") or "gmail fetch failed"))
            if any(k in must for k, _, _ in batch):
                fetched_must_ok = False
            continue
        for k, kind, _ in batch:
            r = (res.get("results") or {}).get(f"{k}|{kind}") or {}
            ok = bool(r.get("complete"))
            if ok:
                days.setdefault(k, {})[kind] = {"fetched_at": stamp(now_et()), "complete": True,
                                                "total": r.get("total"), "rows": r.get("rows") or []}
            else:
                errors.append(f"{k} {kind}: {r.get('error') or 'incomplete'}")
                if k in must:
                    fetched_must_ok = False
    if not fetched_must_ok:
        return False, "; ".join(errors)[:200] or "recent Gmail days not read"
    atomic_write(cache_path, json.dumps({"days": days}) + "\n", mode=0o600)
    complete = True
    for kind in ("inbound", "sent"):
        for d in window:
            ent = (days.get(d.isoformat()) or {}).get(kind)
            if not ent or not ent.get("complete"):
                complete = False
    inbound, sent = {}, {}
    for k, ent in days.items():
        for r in (ent.get("inbound") or {}).get("rows") or []:
            inbound.setdefault(r["id"], r)
        for r in (ent.get("sent") or {}).get("rows") or []:
            sent.setdefault(r["id"], r)
    as_of = stamp(now)
    in_ids = sorted(inbound)
    atomic_write(inputs_dir(q) / "gmail_threads.json", json.dumps({
        "as_of": as_of,
        "source": f"Gmail search read by the Mini (tools/econ_refresh.py via the agent-parallel profile, no Grok): "
                  f"{INBOUND_FILTER}, last {GMAIL_WINDOW_DAYS} days, per-day slices",
        "complete": complete, "thread_ids": in_ids}, indent=1) + "\n")
    atomic_write(inputs_dir(q) / "gmail_threads_detail.json", json.dumps({
        "as_of": as_of, "complete": complete,
        "threads": [{"id": r["id"], "senders": r.get("senders") or [], "subject": r.get("subject") or "",
                     "date": r.get("date") or ""} for r in inbound.values()]}) + "\n", mode=0o600)
    atomic_write(inputs_dir(q) / "gmail_sent_threads.json", json.dumps({
        "as_of": as_of, "complete": complete, "window_days": GMAIL_WINDOW_DAYS,
        "source": "Gmail in:sent read by the Mini (tools/econ_refresh.py)", "thread_ids": sorted(sent)}, indent=1) + "\n")
    msg = f"{len(in_ids)} inbound threads, {len(sent)} sent threads, complete={complete}"
    if errors:
        msg += f"; older days incomplete: {len(errors)}"
    return True, msg


# ---------------------------------------------------------------------------
# Stripe
# ---------------------------------------------------------------------------
KEY_ENV = ("STRIPE_API_KEY", "STRIPE_SECRET_KEY", "STRIPE_API_KEY_2")
KEY_FILES = (".stripe-api-key", ".stripe-api-key-2")
KEY_RE = re.compile(r"^(sk|rk)_(live|test)_[A-Za-z0-9]+$")


def load_stripe_keys(q: Path, env=None, home: Path | None = None) -> list[str]:
    """Keys the Mini already holds. Never logged. Files must be chmod 600 (group/other bits refused)."""
    env = os.environ if env is None else env
    keys: list[str] = []
    for name in KEY_ENV:
        v = (env.get(name) or "").strip()
        if KEY_RE.match(v) and v not in keys:
            keys.append(v)
    base = Path(q)
    for name in KEY_FILES:
        p = base / name
        try:
            if p.is_file() and (p.stat().st_mode & 0o077) == 0:
                v = p.read_text(encoding="utf-8").strip()
                if KEY_RE.match(v) and v not in keys:
                    keys.append(v)
        except OSError:
            pass
    return keys


def stripe_get(path: str, key: str, params: dict, opener=None) -> dict:
    url = "https://api.stripe.com" + path + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}", "Accept": "application/json"})
    with (opener or urllib.request.urlopen)(req, timeout=30) as resp:
        return json.load(resp)


def stripe_pages(path: str, key: str, params: dict, getter) -> list[dict]:
    out, after = [], None
    for _ in range(50):
        p = dict(params, limit=100)
        if after:
            p["starting_after"] = after
        page = getter(path, key, p)
        data = page.get("data") or []
        out.extend(data)
        if not page.get("has_more") or not data:
            return out
        after = data[-1]["id"]
    raise RuntimeError("stripe pagination did not finish")


def refresh_stripe(q: Path, now: dt.datetime, getter=None, keys=None) -> tuple[bool, str]:
    keys = load_stripe_keys(q) if keys is None else keys
    if not keys:
        return False, ("no Stripe key on the Mini (set STRIPE_API_KEY or put a restricted read key in "
                       "~/agent-queue/.stripe-api-key with chmod 600)")
    getter = getter or (lambda path, key, params: stripe_get(path, key, params))
    start = dt.datetime.fromisoformat(STRIPE_WINDOW_START).replace(tzinfo=ET)
    created = {"created[gte]": int(start.timestamp())}
    accounts, raw_rows = [], []
    for i, key in enumerate(keys):
        label = "live account " + "AB"[i] if i < 2 else f"live account {i + 1}"
        letter = "AB"[i] if i < 2 else str(i + 1)
        try:
            sessions = stripe_pages("/v1/checkout/sessions", key, created, getter)
            charges = stripe_pages("/v1/charges", key, created, getter)
        except Exception as exc:  # noqa: BLE001 - never include the key in an error
            return False, f"{label}: {type(exc).__name__}: {str(exc).replace(key, '***')[:120]}"
        paid_s = [s for s in sessions if s.get("payment_status") in {"paid"}]
        ok_ch = [c for c in charges if c.get("paid") and c.get("status") == "succeeded"]
        cust = {c.get("customer") or (c.get("billing_details") or {}).get("email") or c.get("id") for c in ok_ch}
        cust |= {s.get("customer") or (s.get("customer_details") or {}).get("email") or s.get("id") for s in paid_s}
        by_link: dict[str, int] = {}
        for s in sessions:
            link = s.get("payment_link") or "no-link"
            amt = (s.get("amount_total") or 0) / 100.0
            lab = f"{link} (${amt:g})"
            by_link[lab] = by_link.get(lab, 0) + 1
        accounts.append({
            "label": label, "checkout_sessions": len(sessions), "paid_sessions": len(paid_s),
            "charges": len(ok_ch), "charges_amount_minor": sum(int(c.get("amount") or 0) - int(c.get("amount_refunded") or 0) for c in ok_ch),
            "customers_paid": len({c for c in cust if c}), "sessions_by_link": by_link})
        for s in sessions:
            email = (s.get("customer_details") or {}).get("email") or ""
            created_ts = int(s.get("created") or 0)
            raw_rows.append({
                "id": s.get("id"), "created": created_ts,
                "created_et": dt.datetime.fromtimestamp(created_ts, ET).strftime("%Y-%m-%d %H:%M:%S ET"),
                "status": s.get("status"), "payment_status": s.get("payment_status"),
                "amount": s.get("amount_total"), "currency": s.get("currency"),
                "payment_link": s.get("payment_link"), "client_reference_id": s.get("client_reference_id"),
                "metadata": s.get("metadata") or {}, "email_domain": email.split("@")[-1] if "@" in email else "",
                "has_email": bool(email), "success_url": s.get("success_url"), "cancel_url": s.get("cancel_url"),
                "mode": s.get("mode"), "expires_at": s.get("expires_at"), "account": letter})
    as_of = stamp(now)
    src = f"Stripe REST read by the Mini (tools/econ_refresh.py), live accounts ({len(accounts)}), created>={STRIPE_WINDOW_START}"
    atomic_write(inputs_dir(q) / "stripe.json", json.dumps({
        "as_of": as_of, "source": src, "window_start": STRIPE_WINDOW_START, "accounts": accounts}, indent=1) + "\n")
    try:
        import checkout_classify as ccl
        summary = ccl.summarize(raw_rows)
        atomic_write(inputs_dir(q) / "checkout-sessions.json",
                     json.dumps({"as_of": as_of, "source": src, **summary}, indent=1) + "\n")
    except Exception:  # noqa: BLE001 - classification is best effort; stripe.json is already written
        pass
    sess = sum(a["checkout_sessions"] for a in accounts)
    paid = sum(a["paid_sessions"] + a["charges"] for a in accounts)
    return True, f"{sess} sessions, {paid} paid across {len(accounts)} account(s)"


# ---------------------------------------------------------------------------
# Integrity audit
# ---------------------------------------------------------------------------
def snapshot_as_of(q: Path, source: str) -> str | None:
    name = {"jobs": "jobs.meta.json", "gmail": "gmail_threads.json", "gmail_sent": "gmail_sent_threads.json",
            "stripe": "stripe.json"}[source]
    d = read_json(inputs_dir(q) / name, None)
    return (d or {}).get("as_of") if isinstance(d, dict) else None


def source_health(q: Path, now: dt.datetime) -> dict:
    st = load_state(q)
    out = {}
    for src, limit in FRESH_MAX_H.items():
        s_key = "gmail" if src == "gmail_sent" else src
        as_of = snapshot_as_of(q, src)
        when = parse_stamp(as_of) if as_of else None
        age = round((now - when).total_seconds() / 3600, 1) if when else None
        state = st.get(s_key) or {}
        fails = int(state.get("consecutive_failures") or 0)
        if when is None:
            status = "missing"
        elif age > limit:
            status = "stale"
        else:
            status = "fresh"
        out[src] = {"as_of": as_of, "age_h": age, "max_h": limit, "status": status,
                    "last_ok_at": state.get("last_ok_at"), "last_attempt_at": state.get("last_attempt_at"),
                    "consecutive_failures": fails, "last_error": state.get("last_error") or "",
                    "failed_sync": fails > 0}
    return out


def _co_tokens(company: str) -> list[str]:
    c = re.sub(r"\(.*?\)|[,.]|\b(inc|llc|ltd|corp|co|company|technologies|labs|group|health|the)\b", " ", company.lower())
    toks = [t for t in re.split(r"[^a-z0-9]+", c) if len(t) >= 3]
    return toks[:2]


def interview_evidence(row: dict, threads: list[dict], evidence_rows: list[dict]) -> str:
    """'gmail' | 'curated' | 'narrative' | 'none'. A receipt does not count as interview evidence."""
    company = (row.get("Company") or "").strip()
    toks = _co_tokens(company)
    for ev in evidence_rows:
        if ev.get("company", "").strip().lower() == company.lower() and ev.get("evidence", "").strip():
            return "curated"
    if toks:
        for t in threads:
            blob = " ".join([t.get("subject") or ""] + [f"{s.get('name', '')} {s.get('email', '')}" for s in t.get("senders") or []]).lower()
            if all(tok in blob for tok in toks[:1]) and not RECEIPT_RE.search(t.get("subject") or ""):
                return "gmail"
    narrative = (row.get("Recruiter reply") or "").strip()
    if len(narrative) >= 25 and narrative.upper() not in {"TRUE", "FALSE", "YES", "NO"}:
        return "narrative"
    return "none"


def read_tsv(path: Path) -> list[dict]:
    try:
        with Path(path).open(encoding="utf-8", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []


def _row_date(row: dict, now: dt.datetime) -> dt.date | None:
    m = re.search(r"(20\d{2})-(\d{2})-(\d{2})", row.get("Last update") or "")
    if m:
        try:
            return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError:
            return None
    m = re.match(r"([A-Z][a-z]{2}) (\d{1,2})$", (row.get("Date") or "").strip())
    if m:
        try:
            d = dt.datetime.strptime(f"{m.group(1)} {m.group(2)} {now.year}", "%b %d %Y").date()
            return d if d <= now.date() else d.replace(year=now.year - 1)
        except ValueError:
            return None
    return None


def stage_audit(q: Path, now: dt.datetime) -> dict:
    """Interview flags with no evidence an outside party engaged. Needs a complete, fresh Gmail read."""
    import funnels as fn
    jobs_path = inputs_dir(q) / "jobs.csv"
    if not jobs_path.is_file():
        return {"checked": False, "reason": "no Jobs snapshot", "unsupported": []}
    with jobs_path.open(encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    detail = read_json(inputs_dir(q) / "gmail_threads_detail.json", None)
    when = parse_stamp((detail or {}).get("as_of") or "")
    fresh = bool(detail and detail.get("complete") and when
                 and (now - when).total_seconds() / 3600 <= FRESH_MAX_H["gmail"])
    if not fresh:
        return {"checked": False, "reason": "Gmail evidence is missing, incomplete or stale", "unsupported": []}
    threads = detail.get("threads") or []
    ev_rows = read_tsv(Path(q) / "funnels" / "stage-evidence.tsv")
    horizon = (now - dt.timedelta(days=GMAIL_WINDOW_DAYS - 2)).date()
    flagged, unsupported, unauditable = 0, [], 0
    for r in rows:
        status = r.get("Status") or ""
        stage = r.get("Stage") or ""
        blob = " ".join([status, stage])
        is_flag = (r.get("Interview process") or "").strip().upper() == "TRUE" or bool(
            fn.INTERVIEW_RE.search(fn.interview_blob(status, stage)))
        if not is_flag or CLOSED_RE.search(blob):
            continue
        d = _row_date(r, now)
        if d is not None and d < horizon:
            unauditable += 1
            continue
        flagged += 1
        ev = interview_evidence(r, threads, ev_rows)
        if ev == "none":
            unsupported.append({"company": r.get("Company"), "url": r.get("URL"), "role": (r.get("Role") or "")[:60],
                                "status": (r.get("Status") or "")[:60], "stage": (r.get("Stage") or "")[:60],
                                "reason": "interview flag with no inbound non-receipt thread, curated evidence or reply narrative"})
    return {"checked": True, "interview_flags": flagged, "unauditable_older_than_window": unauditable,
            "unsupported": unsupported}


def _has_self(row: dict) -> bool:
    return any(x.get("name") == "me" or (x.get("email") or "").strip().lower() in SELF_EMAILS
               for x in row.get("senders") or [])


def inbound_copies(days: dict) -> set:
    """(thread id, date text) for inbound search rows without the mailbox owner."""
    out = set()
    for ent in days.values():
        for r in (ent or {}).get("inbound", {}).get("rows", []) or []:
            tid = str(r.get("thread_id") or r.get("id") or "")
            if tid and r.get("date") and not _has_self(r):
                out.add((tid, r["date"]))
    return out


def is_inbound_copy(row: dict, copies: set) -> bool:
    """A sent-search result without the owner that duplicates inbound mail is not a send."""
    tid = str(row.get("thread_id") or row.get("threadId") or row.get("id") or "")
    return not _has_self(row) and (tid, row.get("date")) in copies


def receipt_audit(q: Path, now: dt.datetime) -> dict:
    out: dict = {"sends_checked": 0, "sends_missing_sent_record": [], "applications_without_confirmation": 0,
                 "checked_sends": False}
    sent = read_json(inputs_dir(q) / "gmail_sent_threads.json", None)
    if sent and sent.get("complete"):
        as_of = parse_stamp(sent.get("as_of"))
        ids = set(sent.get("thread_ids") or [])
        first_day = (now - dt.timedelta(days=GMAIL_WINDOW_DAYS - 1)).date()
        days = (read_json(inputs_dir(q) / "gmail-days.json", {}) or {}).get("days") or {}
        inbound_at = {(tid, _gmail_row_et(date)) for tid, date in inbound_copies(days)}
        for r in read_tsv(Path(q) / "sent-ledger.tsv"):
            if (r.get("status") or "").lower() != "sent":
                continue
            when = parse_stamp((r.get("sent_at_et") or "").replace(" ", "T") + ":00") if r.get("sent_at_et") else None
            if not when or when.date() <= first_day or (as_of and when > as_of - dt.timedelta(minutes=15)):
                continue
            tid = (r.get("thread_id") or r.get("gmail_message_id") or "").strip()
            if not tid:
                continue
            if not GMAIL_ID_RE.match(tid):
                out["non_gmail_sends_not_checked"] = out.get("non_gmail_sends_not_checked", 0) + 1  # LinkedIn etc.
                continue
            out["sends_checked"] += 1
            if tid not in ids:
                if r.get("source") == "gmail-sent-backfill" and not (r.get("gmail_message_id") or "").strip() \
                        and (tid, (r.get("sent_at_et") or "")[:16]) in inbound_at:
                    out.setdefault("inbound_rows_in_ledger", []).append(tid)
                    continue
                out["sends_missing_sent_record"].append({"sent_at_et": r.get("sent_at_et"), "to": r.get("to"),
                                                         "subject": (r.get("subject") or "")[:60], "task": r.get("task"),
                                                         "thread_id": tid})
        out["checked_sends"] = True
    jobs_path = inputs_dir(q) / "jobs.csv"
    if jobs_path.is_file():
        with jobs_path.open(encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                if _is_app_true(r) and (r.get("Confirmation") or "").strip().upper() in {"FALSE", "NO", ""} \
                        and not CLOSED_RE.search((r.get("Status") or "") + " " + (r.get("Stage") or "")):
                    out["applications_without_confirmation"] += 1
    return out


def audit(q: Path, now: dt.datetime | None = None) -> dict:
    now = now_et(now)
    src = source_health(q, now)
    problems = []
    for name, h in src.items():
        if h["status"] == "missing":
            problems.append({"kind": "missing", "source": name, "detail": f"no {name} snapshot"})
        elif h["status"] == "stale":
            problems.append({"kind": "stale", "source": name,
                             "detail": f"{name} snapshot is {h['age_h']} h old (max {h['max_h']} h)"})
        if h["failed_sync"] and name != "gmail_sent":
            problems.append({"kind": "failed_sync", "source": name,
                             "detail": f"{h['consecutive_failures']} failed sync(s): {h['last_error']}"[:200]})
    stages = stage_audit(q, now)
    if stages.get("unsupported"):
        problems.append({"kind": "wrong_stage", "source": "jobs",
                         "detail": f"{len(stages['unsupported'])} interview flag(s) with no inbound evidence: "
                                   + ", ".join(sorted({str(u['company']) for u in stages['unsupported']})[:6])})
    receipts = receipt_audit(q, now)
    if receipts["sends_missing_sent_record"]:
        problems.append({"kind": "missing_receipt", "source": "sent-ledger",
                         "detail": f"{len(receipts['sends_missing_sent_record'])} ledger send(s) have no Gmail Sent record"})
    report = {"generated": stamp(now), "sources": src, "stage_audit": stages, "receipts": receipts,
              "problems": problems, "ok": not problems}
    return report


def write_health(q: Path, report: dict) -> Path:
    path = Path(q) / "funnels" / "data-health.json"
    atomic_write(path, json.dumps(report, indent=1) + "\n")
    return path


def raise_flags(q: Path, report: dict, alert=None) -> list[str]:
    """ALERT-ECON-DATA flag while any problem stands, cleared when none. Never texts Rodney."""
    kinds = []
    try:
        import raise_alert as ra
    except Exception:  # noqa: BLE001
        ra = None
    alert = alert or (ra.raise_alert if ra else None)
    if alert is None:
        return kinds
    if report["problems"]:
        reason = "; ".join(f"{p['kind']}:{p['source']} {p['detail']}" for p in report["problems"])[:600]
        alert(Path(q), "ECON-DATA", reason, send_imsg=False)
        kinds.append("ECON-DATA")
    else:
        for ext in ("txt", "flag"):
            try:
                (Path(q) / f"ALERT-ECON-DATA.{ext}").unlink()
            except OSError:
                pass
    return kinds


# ---------------------------------------------------------------------------
# Advance-first list: real opportunities (outside parties who replied or scheduled) before internal tasks
# ---------------------------------------------------------------------------
AUTOMATED_RE = re.compile(
    r"no-?reply|do-?not-?reply|notification|mailer-daemon|postmaster|bounce|noreply|alerts?@|@(.*\.)?(greenhouse|ashbyhq|"
    r"lever|myworkday|workday|smartrecruiters|icims|jobvite|linkedin|indeed|glassdoor|wellfound|stripe|google|"
    r"vercel|github|apple|paypal|x|twitter)\.(com|io|co)$", re.I)
NOISE_SUBJECT_RE = re.compile(r"unsubscribe|newsletter|digest|webinar|receipt|invoice|your order|security alert|"
                              r"verify your|password|delivery status|undeliverable|out of office|automatic reply", re.I)
# Active opportunities that protect themselves: the next step belongs to Rodney, never to an automated send.
RODNEY_FIRST_RE = re.compile(r"company-04|company-06|Person-06|company-05|person-05|company-01|company-02|company-03|company-07|"
                             r"company-08 health|company-21|formerco|partnerco", re.I)


def _mail_date(text: str) -> dt.datetime | None:
    for fmt in ("%a, %b %d, %Y, %I:%M %p", "%b %d, %Y, %I:%M %p"):
        try:
            return dt.datetime.strptime((text or "").strip(), fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def build_advance_first(q: Path, now: dt.datetime, limit: int = 25, days: int = 21) -> dict:
    """Threads where an outside party wrote about a real opportunity and we have not replied.
    Tier 0 interviews/recruiters and active opportunities, tier 1 replies to our own outreach, tier 2
    companies we applied to. Receipts, codes, newsletters and bounces never count."""
    detail = read_json(inputs_dir(q) / "gmail_threads_detail.json", None) or {}
    sent = read_json(inputs_dir(q) / "gmail_sent_threads.json", None) or {}
    sent_ids = set(sent.get("thread_ids") or [])
    when = parse_stamp(detail.get("as_of") or "")
    fresh = bool(when and (now - when).total_seconds() / 3600 <= FRESH_MAX_H["gmail"])
    ledger_ids = {(r.get("thread_id") or r.get("gmail_message_id") or "").strip()
                  for r in read_tsv(Path(q) / "sent-ledger.tsv") if (r.get("status") or "").lower() == "sent"}
    applied = set()
    jp = inputs_dir(q) / "jobs.csv"
    if jp.is_file():
        with jp.open(encoding="utf-8", newline="") as fh:
            for r in csv.DictReader(fh):
                if _is_app_true(r) or (r.get("Status") or "").strip().lower() in {"submitted", "applied", "application received",
                                                                                   "confirmation received"}:
                    applied.update(t for t in _co_tokens(r.get("Company") or "")[:1] if len(t) >= 5)
    horizon = now - dt.timedelta(days=days)
    items, other = [], 0
    for t in detail.get("threads") or []:
        if t["id"] in sent_ids:
            continue
        subj = t.get("subject") or ""
        senders = t.get("senders") or []
        emails = [x.get("email", "") for x in senders if x.get("email")]
        if not emails or all(AUTOMATED_RE.search(e) for e in emails):
            continue
        if NOISE_SUBJECT_RE.search(subj) or RECEIPT_RE.search(subj) or re.search(r"verification|sign-?in|log-?in|access code|shipping|support request|pharma|painkiller|portfolio lab|received!?$|thank you for your message|confirm your|join the|payment extension|year-end update", subj, re.I):
            continue
        d = _mail_date(t.get("date") or "")
        if d is not None and d < horizon:
            continue
        blob = subj + " " + " ".join(f"{x.get('name', '')} {x.get('email', '')}" for x in senders)
        rodney_first = bool(RODNEY_FIRST_RE.search(blob))
        recruiterish = bool(re.search(r"interview|recruit|talent|hiring manager|availability|schedule|intro call", subj, re.I))
        if rodney_first or recruiterish:
            tier, kind = 0, "interview-or-recruiter"
        elif t["id"] in ledger_ids:
            tier, kind = 1, "reply-to-our-outreach"
        elif any(tok in blob.lower() for tok in applied):
            tier, kind = 2, "reply-from-applied-company"
        else:
            other += 1
            continue
        items.append({"thread_id": t["id"], "from": (senders[0].get("name") or emails[0]) if senders else "",
                      "subject": subj[:90], "date": t.get("date") or "", "tier": tier, "kind": kind,
                      "owner": "rodney-first" if rodney_first else "draft-for-rodney" if tier != 1 else "mini-draft",
                      "_d": d.timestamp() if d else 0})
    items.sort(key=lambda i: (i["tier"], -i["_d"]))
    for i in items:
        i.pop("_d", None)
    out = {"generated": stamp(now), "gmail_as_of": detail.get("as_of"), "fresh": fresh,
           "note": "Advance real opportunities before generating internal tasks. Recruiter, hiring and "
                   "active-interview replies are drafts for Rodney only. A receipt is not an interview.",
           "awaiting_action": items[:limit], "awaiting_total": len(items), "other_human_inbound_not_listed": other}
    atomic_write(Path(q) / "dispatch" / "advance-first.json", json.dumps(out, indent=1) + "\n")
    return out


# ---------------------------------------------------------------------------
# Recompute downstream (funnels, cohorts, odds loop with the 7/14/28 day model)
# ---------------------------------------------------------------------------
def flag_new_active_threads(q: Path, af: dict, alert=None) -> list[str]:
    """A new thread from an active opportunity (Company-04, Company-06, Company-05 invite, ...) is flagged once for
    Rodney. Flag only: no message is sent and nothing is replied to automatically."""
    st = load_state(q)
    seen = set((st.get("active_seen") or {}).get("ids") or [])
    fresh_items = [i for i in af.get("awaiting_action") or [] if i.get("owner") == "rodney-first" and i["thread_id"] not in seen]
    if not fresh_items:
        return []
    try:
        import raise_alert as ra
        alert = alert or ra.raise_alert
    except Exception:  # noqa: BLE001
        alert = alert or None
    if alert:
        reason = "New thread from an active opportunity, reply is Rodney's to send: " + "; ".join(
            f"{i['from'][:24]} / {i['subject'][:50]}" for i in fresh_items[:5])
        alert(Path(q), "ACTIVE-OPPORTUNITY", reason, send_imsg=False)
    st = load_state(q)
    st["active_seen"] = {"ids": sorted(seen | {i["thread_id"] for i in fresh_items})}
    atomic_write(state_path(q), json.dumps(st, indent=1) + "\n")
    return [i["thread_id"] for i in fresh_items]


ODDS_MIN_GAP_H = 6.0


def recompute(q: Path, force_odds: bool = False) -> dict:
    """Funnels every cycle (local, cheap). The odds loop (cohorts, pathways, 7/14/28 day model, Sheet queue)
    at most every ODDS_MIN_GAP_H hours so Sheet writes stay cheap; it keeps its own window gating."""
    out = {}
    py = sys.executable or "/usr/bin/python3"
    st = load_state(q)
    last = parse_stamp((st.get("odds_loop") or {}).get("last_run_at") or "")
    due = force_odds or last is None or (now_et() - last).total_seconds() / 3600 >= ODDS_MIN_GAP_H
    steps = [("funnels", [py, str(TOOLS / "funnels.py"), "--queue", str(q), "--no-sheet"])]
    if due:
        steps.append(("odds_loop", [py, str(TOOLS / "odds_loop.py"), "--queue", str(q)] + (["--force"] if force_odds else [])))
    else:
        out["odds_loop"] = f"skipped (ran {last.strftime('%H:%M')}, gap {ODDS_MIN_GAP_H} h)"
    for name, argv in steps:
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=600)
            out[name] = "ok" if p.returncode == 0 else f"exit {p.returncode}: {(p.stderr or p.stdout)[-160:]}"
            if name == "odds_loop" and p.returncode == 0 and "odds_loop skip" not in (p.stdout or ""):
                st = load_state(q)
                st["odds_loop"] = {"last_run_at": stamp(now_et())}
                atomic_write(state_path(q), json.dumps(st, indent=1) + "\n")
            elif name == "odds_loop" and "odds_loop skip" in (p.stdout or ""):
                out[name] = (p.stdout or "").strip()[:120]
        except Exception as exc:  # noqa: BLE001
            out[name] = f"{type(exc).__name__}: {str(exc)[:120]}"
    return out


# Nov 24 2026 7:30 PM ET: sent-ledger.tsv was missing today's Gmail sends (Ben, Person-68, Person-43, John at Starpilot,
# Zach) because only the send tools wrote it, so the duplicate check could not see mail sent by other paths. Every
# Gmail refresh now backfills Sent threads (last 2 days) that have no ledger row for that thread.
SELF_EMAILS = {"contact-1adc806f@example.com"}
BOUNCE_SENDERS = {"contact-b85e2156@example.com", "contact-0d8d6430@example.com"}
SENT_BACKFILL_DAYS = 2


def _gmail_row_et(text: str) -> str:
    t = re.sub(r"\s+", " ", (text or "").replace("\u202f", " ")).strip()
    for fmt in ("%a, %b %d, %Y, %I:%M %p", "%b %d, %Y, %I:%M %p"):
        try:
            return dt.datetime.strptime(t, fmt).strftime("%Y-%m-%d %H:%M")
        except ValueError:
            continue
    return ""


def ledger_message_id(explicit_mid: str) -> str:
    """Provider Gmail message id only. Never a thread: stand-in (PM-022)."""
    mid = (explicit_mid or "").strip()
    if not mid or mid.lower().startswith("thread:"):
        return ""
    return mid


def sent_backfill(q: Path, now: dt.datetime) -> int:
    q = Path(q)
    days = (read_json(inputs_dir(q) / "gmail-days.json", {}) or {}).get("days") or {}
    today = now_et(now).date()
    want = {(today - dt.timedelta(days=i)).isoformat() for i in range(SENT_BACKFILL_DAYS)}
    ledger = q / "sent-ledger.tsv"
    have_mids = set()
    thread_latest_et = {}
    for r in read_tsv(ledger):
        if (r.get("status") or "").lower() == "sent":
            mid = (r.get("gmail_message_id") or "").strip()
            tid = (r.get("thread_id") or "").strip()
            sat = (r.get("sent_at_et") or "").strip()[:16]
            if mid:
                have_mids.add(mid)
            if tid and sat > thread_latest_et.get(tid, ""):
                thread_latest_et[tid] = sat
    # COS-224 (Dec 1 2026): Gmail's in:sent listing is per THREAD and its date is the thread's LATEST message,
    # which is often the other side's reply. Six id-less rows on Nov 27 (Person-53, Person-50, Company-04,
    # Perpay, CreditStrong, FreeTaxUSA) recorded an inbound message's time as Rodney's send, so the reply
    # SLA thought those threads were answered. An inbound time is never our send time.
    inbound_at = {}
    for ent in days.values():
        for ir in (ent.get("inbound") or {}).get("rows") or []:
            itid = str(ir.get("thread_id") or ir.get("id") or "").strip()
            iat = _gmail_row_et(ir.get("date") or "")
            if itid and iat:
                inbound_at.setdefault(itid, set()).add(iat[:16])
    copies = inbound_copies(days)
    out = []
    for d in sorted(want):
        for r in ((days.get(d) or {}).get("sent") or {}).get("rows") or []:
            tid = str(r.get("thread_id") or r.get("threadId") or r.get("id") or "").strip()
            explicit_mid = str(r.get("message_id") or r.get("gmail_message_id") or "").strip()
            if not tid and not explicit_mid:
                continue
            if not explicit_mid and is_inbound_copy(r, copies):
                continue
            others = [x.get("email", "").strip().lower() for x in r.get("senders") or []
                      if x.get("email") and x.get("email", "").lower() not in SELF_EMAILS
                      and x.get("email", "").lower() not in BOUNCE_SENDERS
                      and not x.get("email", "").lower().startswith("mailer-daemon@")
                      and x.get("name") != "me"]
            if not others and r.get("to"):
                to_addr = str(r.get("to") or "").strip().lower()
                if to_addr and to_addr not in SELF_EMAILS and not to_addr.startswith("mailer-daemon@"):
                    others = [to_addr]
            if not others:
                continue
            sent_at = _gmail_row_et(r.get("date") or "") or f"{d} 00:00"
            mid = ledger_message_id(explicit_mid)
            if not mid:
                last = (r.get("senders") or [{}])[-1] or {}
                last_is_me = last.get("name") == "me" or str(last.get("email") or "").strip().lower() in (SELF_EMAILS | {"owner@example.com"})
                if not last_is_me or sent_at[:16] in inbound_at.get(tid, set()):
                    continue   # COS-224: thread date belongs to an inbound message, not a send
            if mid:
                if mid in have_mids:
                    continue
            else:
                # PM-022: never put a thread-derived value in gmail_message_id.
                # Message-level totals need a provider id; thread_id still records the thread.
                if tid in thread_latest_et and sent_at <= thread_latest_et[tid]:
                    continue
            row = {"sent_at_et": sent_at, "to": others[-1], "subject": r.get("subject") or "",
                   "gmail_message_id": mid, "thread_id": tid}
            if r.get("body"):
                row["body"] = r.get("body")
            if r.get("body_hash"):
                row["body_hash"] = r.get("body_hash")
            out.append(row)
            if mid:
                have_mids.add(mid)
            if tid and sent_at > thread_latest_et.get(tid, ""):
                thread_latest_et[tid] = sent_at
    if not out:
        return 0
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import send_queue as sq
    env_keys = {"SENT_LEDGER_PATH": str(ledger),
                "GMAIL_SENT_INDEX_PATH": str(q / Path(str(sq.DEFAULT_INDEX)).name),
                "SEND_QUEUE_LOCK": str(q / "locks" / "send-queue.lock")}
    (q / "locks").mkdir(parents=True, exist_ok=True)
    old = {k: os.environ.get(k) for k in env_keys}
    tmp = Path(tempfile.mkstemp(prefix="sent-backfill-", suffix=".tsv", dir=str(inputs_dir(q)))[1])
    try:
        with tmp.open("w", encoding="utf-8", newline="") as fh:
            fnames = list(dict.fromkeys(k for row in out for k in row))
            w = csv.DictWriter(fh, fieldnames=fnames, delimiter="\t", lineterminator="\n", restval="")
            w.writeheader()
            w.writerows(out)
        for k, v in env_keys.items():
            os.environ[k] = v
        import contextlib
        with contextlib.redirect_stdout(io.StringIO()):
            sq.cmd_backfill(tmp)
    finally:
        tmp.unlink(missing_ok=True)
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    return len(out)



def run(q: Path, sources=SOURCES, now: dt.datetime | None = None, fetch=None, stripe_getter=None,
        do_recompute: bool = True, alert=None, force_odds: bool = False) -> dict:
    q = Path(q)
    now = now_et(now)
    lock_path = inputs_dir(q) / ".refresh.lock"
    with open(lock_path, "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"skipped": "another refresh is running"}
        results = {}
        fns = {"jobs": lambda: refresh_jobs(q, now, fetch), "gmail": lambda: refresh_gmail(q, now, fetch),
               "stripe": lambda: refresh_stripe(q, now, stripe_getter)}
        for s in sources:
            try:
                ok, detail = fns[s]()
            except Exception as exc:  # noqa: BLE001
                ok, detail = False, f"{type(exc).__name__}: {str(exc)[:150]}"
            record(q, s, ok, now, detail)
            results[s] = {"ok": ok, "detail": detail}
        # Usage is an independent source: record failures, but always continue to funnels.
        try:
            collector = subprocess.run(
                [sys.executable, str(TOOLS / "collect_vercel_usage.py")],
                capture_output=True, text=True, timeout=240, cwd=str(q),
            )
            usage_detail = (collector.stdout or collector.stderr or "").strip()[-200:]
            usage_ok = collector.returncode == 0
            if not usage_detail:
                usage_detail = "collector completed" if usage_ok else f"collector exit {collector.returncode}"
        except Exception as exc:  # noqa: BLE001
            usage_ok = False
            usage_detail = f"{type(exc).__name__}: {str(exc)[:150]}"
        record(q, "vercel_usage", usage_ok, now, usage_detail)
        results["vercel_usage"] = {"ok": usage_ok, "detail": usage_detail}
        sent_added = None
        if results.get("gmail", {}).get("ok"):
            try:
                sent_added = sent_backfill(q, now)
            except Exception as exc:  # noqa: BLE001
                sent_added = f"error {type(exc).__name__}: {str(exc)[:80]}"
        report = audit(q, now_et())
        write_health(q, report)
        raise_flags(q, report, alert=alert)
        out = {"refresh": results, "health": report, "sent_backfill": sent_added}
        try:
            af = build_advance_first(q, now_et())
            out["advance_first"] = af["awaiting_total"]
            out["new_active_threads"] = len(flag_new_active_threads(q, af, alert=alert)) if af.get("fresh") else 0
        except Exception as exc:  # noqa: BLE001
            out["advance_first"] = f"error {type(exc).__name__}"
        if do_recompute and any(r["ok"] for r in results.values()):
            out["recompute"] = recompute(q, force_odds)
        return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--sources", default=",".join(SOURCES))
    ap.add_argument("--check", action="store_true", help="audit only, no fetch")
    ap.add_argument("--no-recompute", action="store_true")
    ap.add_argument("--force-odds", action="store_true", help="run the odds loop even if it ran under 6 h ago")
    args = ap.parse_args(argv)
    q = Path(args.queue).expanduser()
    if args.check:
        rep = audit(q)
        write_health(q, rep)
        raise_flags(q, rep)
        print(json.dumps({"ok": rep["ok"], "problems": rep["problems"]}, indent=1))
        return 0 if rep["ok"] else 2
    srcs = [s for s in args.sources.split(",") if s in SOURCES]
    out = run(q, srcs, do_recompute=not args.no_recompute, force_odds=args.force_odds)
    for s, r in (out.get("refresh") or {}).items():
        print(f"{s}: {'OK' if r['ok'] else 'FAILED'} {r['detail']}")
    for name, h in ((out.get("health") or {}).get("sources") or {}).items():
        print(f"health {name}: {h['status']} as_of={h['as_of']} age_h={h['age_h']}")
    for p in (out.get("health") or {}).get("problems") or []:
        print(f"PROBLEM {p['kind']} {p['source']}: {p['detail']}")
    if out.get("recompute"):
        print("recompute:", out["recompute"])
    if out.get("sent_backfill") is not None:
        print(f"sent-ledger backfill: {out['sent_backfill']}")
    # Nov 24 2026: a Stripe source with no key configured is a known setup gap (reported above as PROBLEM and in
    # data-health.json), not a refresh crash; it made the launchd job exit 1 on every run since Nov 24 09:15 ET.
    bad = [r for s, r in (out.get("refresh") or {}).items()
           if not r["ok"] and s != "vercel_usage" and not (s == "stripe" and "no Stripe key" in str(r.get("detail") or ""))]
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
