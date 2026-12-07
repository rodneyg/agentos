#!/usr/bin/env python3
"""Match Gmail 'thanks for applying' mail to handoffs/sent.tsv and write apply.tsv (no model).

Read only on Gmail (tools/gmail_read.py). Never sends mail or submits applications.
For each match: append a receipt-backed row to the ticket's apply.tsv (and a rollup at
handoffs/apply.tsv), and queue keyed Jobs Sheet updates for columns M/N/O
(Applied date, Is application, Confirmation) through the Google outbox.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import shutil
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import handoff_reconcile as hr  # noqa: E402

QUEUE = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
APPLY_FIELDS = ["company", "role", "url", "status", "proof", "message_id", "subject",
                "ticket", "agent", "confirmed_at", "note"]
ROLLUP = "handoffs/apply.tsv"
STATE = "state/apply-receipt-reconcile.json"
# Jobs M/N/O updates stay in this held file until Chief of Staff / Jobs approve the review file.
REVIEW_APPROVED = "state/APPLY_RECEIPT_REVIEW_APPROVED"
HELD_OUTBOX_REL = "dispatch/google-outbox-held-apply-reconcile.jsonl"
RUNS_LOG = "state/apply-receipt-reconcile-runs.jsonl"
RECEIPT_SOURCE = "apply_receipt_reconcile.py"
RECEIPT_FIELDS = ("Applied date", "Is application", "Confirmation")


def now_et() -> dt.datetime:
    return dt.datetime.now(ET)


def find_folder(queue: Path, tid: str) -> Path | None:
    if not tid:
        return None
    home = Path.home()
    roots = [queue / "ready", queue / "parked", queue / "held", queue / "superseded",
             queue / "headless", queue / "next-queue", home]
    for root in roots:
        if not root.is_dir():
            continue
        hits = sorted(p for p in root.glob(tid + "*") if p.is_dir())
        if hits:
            return hits[0]
    return None


def load_rollup(path: Path) -> set:
    seen = set()
    if not path.is_file():
        return seen
    for row in hr._dict_tsv(path):
        mid = (row.get("message_id") or "").strip()
        url = (row.get("url") or "").strip()
        if mid or url:
            seen.add((mid, url))
    return seen


def append_tsv(path: Path, fields: list, rows: list[dict], backup: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = []
    if path.is_file():
        if backup and not path.with_suffix(path.suffix + ".bak-20261128").exists():
            shutil.copy2(path, path.with_suffix(path.suffix + ".bak-20261128"))
        existing = hr._dict_tsv(path)
    have = {(r.get("message_id") or "", r.get("url") or "", r.get("ticket") or "") for r in existing}
    new = [r for r in rows if (r.get("message_id") or "", r.get("url") or "", r.get("ticket") or "") not in have]
    if not new and path.is_file():
        return
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in existing + new:
            w.writerow({k: r.get(k, "") for k in fields})


def review_approved(queue: Path) -> bool:
    """Jobs has signed off on handoffs/apply-reconcile-review-*.tsv. Until this marker
    exists, M/N/O updates must not enter the live Google outbox."""
    return (queue / REVIEW_APPROVED).is_file()


def _held_upsert(queue: Path, ops: list[dict]) -> int:
    """Append or replace ops in the held apply-reconcile outbox. Never touches the live outbox."""
    import fcntl
    import hashlib
    import time
    path = queue / HELD_OUTBOX_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_suffix(path.suffix + ".lock")
    with lock_path.open("a+") as lf:
        fcntl.flock(lf.fileno(), fcntl.LOCK_EX)
        existing = []
        if path.is_file() and path.stat().st_size:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    existing.append(json.loads(line))
                except json.JSONDecodeError:
                    existing.append({"_raw": line})
        by_key = {(r.get("key") or ""): r for r in existing if r.get("key")}
        leftovers = [r for r in existing if not r.get("key")]
        now = time.time()
        n = 0
        for op in ops:
            key = op.get("key") or ""
            op.setdefault("queued_at", now)
            op.setdefault("attempts", 0)
            old = by_key.get(key)
            if old:
                op["queued_at"] = min(float(op["queued_at"]), float(old.get("queued_at") or op["queued_at"]))
                if old.get("id"):
                    op["id"] = old.get("id")
            if not op.get("id"):
                payload = json.dumps({k: op.get(k) for k in sorted(op) if k not in
                                      {"queued_at", "attempts", "id", "last_error"}}, sort_keys=True, default=str)
                op["id"] = hashlib.sha1(f"{key}:{op['queued_at']}:{payload}".encode()).hexdigest()[:10]
            by_key[key] = op
            n += 1
        rows = leftovers + list(by_key.values())
        tmp = path.with_suffix(path.suffix + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, default=str) + "\n")
        tmp.replace(path)
    return n



def newest_sheet_csv(queue: Path) -> Path | None:
    """Newest Jobs Sheet snapshot, then newest verify export. Read-only.

    t2012u (Dec 3 2026): every hourly run compared Gmail receipts with the frozen Nov 29
    backfill snapshot, so rows added after Nov 29 (e.g. Convene, Dec 1) looked missing and the
    same receipt was re-enqueued and quarantined every hour. funnels/inputs/jobs.csv is the
    3-hourly live export (CSV export endpoint since t2012u, exact cell values); prefer it
    whenever it is newer than the backfill snapshot.
    """
    root = Path(queue)
    live = [p for p in (root / "state").glob("backfill-*/jobs-sheet-live.csv") if p.is_file()]
    fresh = root / "funnels" / "inputs" / "jobs.csv"
    if fresh.is_file() and (not live or fresh.stat().st_mtime_ns > max(p.stat().st_mtime_ns for p in live)):
        return fresh
    if live:
        return max(live, key=lambda p: (p.stat().st_mtime_ns, str(p)))
    exports = [p for p in (root / "verify").glob("jobs-all*.csv")
               if p.is_file() and "handoff" not in p.name.lower()]
    if exports:
        return max(exports, key=lambda p: (p.stat().st_mtime_ns, str(p)))
    return None


def _sheet_row_by_url(sheet_rows: list[dict] | None, url: str) -> dict | None:
    url_n = _norm_url(url)
    if not url_n or not sheet_rows:
        return None
    for row in sheet_rows:
        if _norm_url(row.get("URL") or row.get("url") or "") == url_n:
            return row
    return None


def _field_value(row: dict, field: str) -> str:
    aliases = {
        "Applied date": ("Applied date", "applied_date"),
        "Is application": ("Is application", "is_application"),
        "Confirmation": ("Confirmation", "confirmation"),
    }
    for key in aliases.get(field, (field,)):
        if key in (row or {}):
            return str(row.get(key) or "")
    return str((row or {}).get(field) or "")


def queue_jobs_sheet(queue: Path, matches: list[dict], dry_run: bool,
                     sheet_rows: list[dict] | None = None) -> dict:
    """Keyed single-row Jobs Sheet updates for columns M, N, O.

    Never fills a non-empty cell when sheet_rows are provided. A URL with no
    existing row is enqueued as sheet_update_by_key (the writer appends one new
    row after the last non-empty column A, once). Until
    state/APPLY_RECEIPT_REVIEW_APPROVED exists, ops go only to
    dispatch/google-outbox-held-apply-reconcile.jsonl, never the live outbox.
    This function enqueues; it does not flush the outbox.
    """
    stats = {"enqueued": 0, "cells_written": 0, "rows_appended": 0,
             "skipped_nonempty": 0, "errors": []}
    if dry_run or not matches:
        return stats
    try:
        import google_outbox as go
    except Exception as exc:
        stats["errors"].append(f"jobs sheet enqueue skipped: {type(exc).__name__}: {exc}")
        print(f"jobs sheet enqueue skipped: {type(exc).__name__}: {exc}", file=sys.stderr)
        return stats
    ops = []
    for row in matches:
        url = (row.get("url") or "").strip()
        if not url.startswith("http"):
            continue
        conf = " ".join(x for x in (row.get("message_id"), row.get("subject")) if x).strip()
        applied = (row.get("confirmed_at") or "")[:10]
        wanted = {"Applied date": applied, "Is application": "yes", "Confirmation": conf}
        existing = _sheet_row_by_url(sheet_rows, url)
        if existing is None and sheet_rows is not None:
            stats["rows_appended"] += 1
        wrote_any = False
        for field, value in wanted.items():
            if not value:
                continue
            if existing is not None and _cell_filled(_field_value(existing, field)):
                stats["skipped_nonempty"] += 1
                continue
            ops.append({
                "kind": "sheet_update_by_key",
                "spreadsheet_id": go.JOBS_ID if hasattr(go, "JOBS_ID") else "EXAMPLE_DOC_ID_01",
                "tab": "Jobs",
                "key_header": "URL",
                "row_key": url,
                "field": field,
                "value": value,
                "if_empty": True,
                "key": f"jobs-receipt:{url}:{field}",
                "source": RECEIPT_SOURCE,
            })
            wrote_any = True
        if wrote_any and existing is None and sheet_rows is None:
            # No snapshot: the writer still appends if the URL is absent, once per URL.
            stats["rows_appended"] += 1
    if not ops:
        return stats
    if not review_approved(queue):
        n = _held_upsert(queue, ops)
        stats["enqueued"] = n
        stats["cells_written"] = n
        return stats
    n = 0
    for op in ops:
        go.enqueue(queue, op)
        n += 1
    stats["enqueued"] = n
    stats["cells_written"] = n
    return stats


def in_browser_quiet_window(now=None) -> bool:
    """True during the Mon Nov 30 5:45-7:30 AM ET shared-browser quiet window."""
    try:
        import sendwindow_quiet as sw
        return bool(sw.in_quiet_window(now))
    except Exception:
        return False


def append_run_log(queue: Path, record: dict) -> Path:
    path = Path(queue) / RUNS_LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
    return path


def scoped_receipt_flush(queue: Path, now=None) -> dict:
    """Flush only apply_receipt_reconcile.py ops. Never drains the rest of the outbox."""
    try:
        import google_outbox as go
        if isinstance(now, dt.datetime):  # cos255: google_outbox.flush takes epoch seconds, not datetime
            now = now.timestamp()
        return go.flush(queue, force=True, only_source=RECEIPT_SOURCE, now=now) or {}
    except Exception as exc:
        return {"action": "error", "error": f"{type(exc).__name__}: {exc}"}


def scheduled_run(queue: Path, now: dt.datetime | None = None, *,
                  mail=None, mail_error: str | None = None,
                  sheet_rows: list[dict] | None = None,
                  do_flush: bool = True) -> dict:
    """Launchd entry: no-op in the send quiet window; otherwise reconcile and
    scoped-flush only this job's outbox ops. Always appends one jsonl read-back
    line. A run that writes nothing stays quiet (no alert, no extra stdout).
    """
    now = now or now_et()
    record = {
        "ts": now.strftime("%Y-%m-%d %H:%M:%S ET"),
        "receipts_seen": 0,
        "cells_written": 0,
        "rows_appended": 0,
        "skipped_nonempty": 0,
        "errors": [],
        "quiet_window": False,
        "flush_action": "",
    }
    if in_browser_quiet_window(now):
        record["quiet_window"] = True
        record["reason"] = "sendwindow quiet: no-op (no Gmail, no outbox flush, no browser)"
        append_run_log(queue, record)
        return record
    csvp = None
    if sheet_rows is None:
        csvp = newest_sheet_csv(queue)
        if csvp:
            sheet_rows = load_sheet_rows(csvp)
            record["sheet_csv"] = str(csvp)
    report = run(queue, now=now, dry_run=False, mail=mail, mail_error=mail_error,
                 sheet_rows=sheet_rows)
    sheet = report.get("sheet") or {}
    # jobbet Dec 4: receipts_seen counts genuine ATS confirmations in the Gmail window (not new Sheet writes).
    record["receipts_seen"] = int(report.get("receipts_confirmed") or 0)
    record["new_sheet_matches"] = int(report.get("matches") or 0)
    record["receipts_by_match"] = report.get("receipts_by_match") or {}
    try:
        record.update(ledger_counts(queue, now.date()))
    except Exception as exc:  # noqa: BLE001
        record.setdefault("errors", []).append(f"ledger_counts: {type(exc).__name__}: {exc}")
    record["cells_written"] = int(sheet.get("cells_written") or 0)
    record["rows_appended"] = int(sheet.get("rows_appended") or 0)
    record["skipped_nonempty"] = int(sheet.get("skipped_nonempty") or 0)
    errors = list(sheet.get("errors") or [])
    if report.get("gmail_error"):
        errors.append(str(report["gmail_error"]))
    if do_flush and record["cells_written"]:
        flushed = scoped_receipt_flush(queue, now=now)
        record["flush_action"] = flushed.get("action") or ""
        if flushed.get("error"):
            errors.append(str(flushed["error"]))
        landed = flushed.get("landed_cells")
        if landed is None:
            # Some flush results use done/sent rather than landed_cells
            landed = flushed.get("sent") or flushed.get("done")
        if isinstance(landed, int) and landed >= 0:
            record["cells_written"] = landed
            record["flush_landed_cells"] = landed
        if flushed.get("action") in {"error", "all-failed"} or flushed.get("failed"):
            errors.append(f"flush {flushed.get('action')}: failed={flushed.get('failed')}")
    record["errors"] = errors
    append_run_log(queue, record)
    return record


def _mail_text(msg: dict) -> str:
    names = " ".join((s.get("name") or "") for s in msg.get("senders") or [])
    emails = " ".join((s.get("email") or "") for s in msg.get("senders") or [])
    domains = " ".join((s.get("email") or "").split("@")[-1] for s in msg.get("senders") or [])
    return " ".join((msg.get("subject") or "", names, emails, domains, msg.get("snippet") or ""))


RECEIVED_RX = re.compile(
    r"thank you for applying|thanks for applying|thanks for your application|"
    r"thanks very much for your application|"
    r"thank you for your application|application received|received your application|"
    r"application has been received|application was submitted|"
    r"we (have )?received your (application|resume)|your application is under review|"
    r"application is under review|application confirmation|"
    r"which we have received|your application.{0,80}we have received",
    re.I,
)
REJECT_RX = re.compile(
    r"not moving forward|moving forward with other|will not be proceeding|not be proceeding|"
    r"position filled|position has been filled|not the right match|other candidates|"
    r"we('ve| have) decided (not )?to|decided not to move forward|^application update$|\ban update on your application|"
    r"^a note from |\bsent you a message\b|taking the time to meet",
    re.I,
)
# Distinctive role words ignore these, so "Staff Software Engineer" still requires "staff".
ROLE_GENERIC = set(hr.GENERIC) | {
    "the", "a", "an", "of", "and", "or", "for", "to", "in", "at", "on", "ii", "iii",
}


# jobbet Dec 4 2026: status/rejection notices and recruiter spam are not receipts. "Update on your application"
# (Truemed 1a00000000000006), "Reflow Application Update", "Important information about your application"
# (Datavant) and "Regarding your application" (Company-11) all reached apply.tsv or the count before this.
NOT_RECEIPT_SUBJ = re.compile(
    r"\bupdate\b|\bregarding your application\b|\bimportant information\b|\bapplication links\b|"
    r"\bstatus of your application\b|\bnext steps\b|\binterview\b",
    re.I,
)
# Greenhouse (and similar) send a login/security-code or verification mail just before
# the real confirmation. Those must never count as receipts (Planet, ASG, Alpaca, etc.).
SECURITY_VERIFICATION_RX = re.compile(
    r"security code for your application|"
    r"\b(security|verification|one[- ]time)\s+code\b|"
    r"verify your (email|account|application)|"
    r"confirm your email|"
    r"enter the (security )?code|"
    r"after you enter the code",
    re.I,
)
LLM_FLAG_RX = re.compile(
    r"detected llm assistance|llm assistance associated with your application",
    re.I,
)
# Company values that are just the ATS sender domain, not an employer name.
ATS_SENDER_DOMAIN_RX = re.compile(
    r"(?i)^(us\.)?greenhouse-mail\.io$|^(mail\.)?greenhouse\.io$|"
    r"^ashbyhq\.com$|^lever\.co$|^(ats\.)?rippling\.com$|"
    r"^myworkday\.com$|^smartrecruiters\.com$|^workablemail\.com$",
)


def _message_body(msg: dict) -> str:
    """Full email body when the fetcher stored it; empty if only a snippet is available."""
    for k in ("body", "body_text", "text", "plain", "html", "latest_body"):
        v = msg.get(k)
        if isinstance(v, str) and v.strip():
            return v
    return ""


def classify_receipt(msg: dict) -> tuple[bool, str]:
    """Shared receipt classifier for the ledger, the daily report, and the bets scoreboard.

    True only for application-received confirmations. Security-code and verification
    emails, LLM/authenticity flags, rejections, position-filled notices, and status
    updates are not receipts. Reads the full email body when the fetcher stored it,
    not just subject and snippet. A thank-you subject with rejection language later
    in the body (Bayesian Health, 1a00000000000007) must not count as a receipt.
    """
    subj = (msg.get("subject") or "").strip()
    text = " ".join((subj, msg.get("snippet") or "", _message_body(msg)))
    if SECURITY_VERIFICATION_RX.search(subj) or SECURITY_VERIFICATION_RX.search(text):
        return False, "security_or_verification"
    if LLM_FLAG_RX.search(subj) or LLM_FLAG_RX.search(text):
        return False, "llm_or_authenticity_flag"
    if REJECT_RX.search(subj) or REJECT_RX.search(text):
        return False, "rejection"
    if NOT_RECEIPT_SUBJ.search(subj):
        return False, "not_receipt_subject"
    if RECEIVED_RX.search(text):
        return True, "receipt"
    return False, "not_application_received"


def is_application_received(msg: dict) -> bool:
    """True only for application-received confirmations, not rejections or codes."""
    return classify_receipt(msg)[0]


def is_ats_sender_domain(company: str) -> bool:
    """True when 'company' is an ATS mailbox domain, not an employer name."""
    name = (company or "").strip().lower().lstrip(".")
    return bool(name and ATS_SENDER_DOMAIN_RX.search(name))


def msg_from_ledger_row(row: dict) -> dict:
    sender = (row.get("sender") or "").strip()
    return {
        "subject": row.get("subject") or "",
        "snippet": row.get("snippet") or "",
        "body": row.get("body") or row.get("body_text") or "",
        "senders": [{"email": sender, "name": row.get("company") or ""}] if sender or row.get("company") else [],
    }


def ledger_row_is_receipt(row: dict) -> bool:
    """Filter stored ledger rows. Do not require RECEIVED_RX on the subject alone:
    some confirmations (Planet, Hummingbird, Helius) only carry received-language
    in the body, which the ledger does not store. Still drop security-code mail,
    rejections visible from the subject, LLM flags, and ATS-domain placeholders.
    """
    if is_ats_sender_domain(row.get("company") or ""):
        return False
    msg = msg_from_ledger_row(row)
    subj = (msg.get("subject") or "").strip()
    text = " ".join((subj, msg.get("snippet") or "", _message_body(msg)))
    if SECURITY_VERIFICATION_RX.search(subj) or SECURITY_VERIFICATION_RX.search(text):
        return False
    if LLM_FLAG_RX.search(subj) or LLM_FLAG_RX.search(text):
        return False
    if REJECT_RX.search(subj) or REJECT_RX.search(text):
        return False
    if NOT_RECEIPT_SUBJ.search(subj):
        return False
    return True


def daily_results_window(now: dt.datetime) -> tuple[dt.datetime, dt.datetime]:
    """The daily results window: last 8:15 PM ET through the next 8:15 PM ET.

    After 8:15 PM, 'today' is the completed window ending at today's 8:15, so the
    scoreboard matches the daily report. Before 8:15 PM, the window is still open
    and ends at now.
    """
    if now.tzinfo is None:
        now = now.replace(tzinfo=ET)
    else:
        now = now.astimezone(ET)
    cut = now.replace(hour=20, minute=15, second=0, microsecond=0)
    end = cut if now >= cut else now
    start = end.replace(hour=20, minute=15, second=0, microsecond=0)
    if start >= end:
        start = start - dt.timedelta(days=1)
    return start, end


def parse_ledger_ts(raw: str) -> dt.datetime | None:
    s = (raw or "").replace(" ET", "").strip()
    if not s:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(s[:len(fmt) + 4 if "%Y" in fmt else 19], fmt)
            return d.replace(tzinfo=ET)
        except ValueError:
            continue
    return None


def classified_ledger_receipts(queue: Path, start: dt.datetime | None = None,
                               end: dt.datetime | None = None) -> list[dict]:
    """Ledger rows that still pass the shared exclusions, optionally windowed.

    Window is start inclusive, end exclusive, matching morning_report_doc.Window.has.
    """
    path = Path(queue) / LEDGER_REL
    rows = hr._dict_tsv(path) if path.is_file() else []
    out = []
    seen = set()
    for r in rows:
        mid = (r.get("message_id") or "").strip()
        if not mid or mid in seen or not ledger_row_is_receipt(r):
            continue
        ts = parse_ledger_ts(r.get("confirmed_at") or "")
        if start is not None or end is not None:
            if ts is None:
                continue
            if start is not None and ts < start:
                continue
            if end is not None and ts >= end:
                continue
        seen.add(mid)
        rec = dict(r)
        rec.setdefault("proof", mid)
        rec.setdefault("status", "submitted")
        rec["_source_file"] = LEDGER_REL
        rec["_ts"] = ts
        out.append(rec)
    return out


def company_matches(company: str, url: str, msg: dict) -> bool:
    """Require the company name or its ATS slug in the sender, subject, or domain. First-word-only is not enough."""
    head = _mail_text(msg)
    squashed = hr._squash(head)
    head_words = set(re.findall(r"[a-z0-9]+", head.lower()))
    full = hr._squash(re.sub(r"(?i)\b(inc|llc|ltd|corp|co|hq)\b\.?", "", company or ""))
    slugs = []
    m = re.search(
        r"jobs\.(?:ashbyhq|lever)\.co/([^/?#]+)|greenhouse\.io/([^/?#]+)|"
        r"job-boards\.greenhouse\.io/([^/?#]+)|apply\.workable\.com/([^/?#]+)",
        url or "",
    )
    if m:
        slug = next(g for g in m.groups() if g)
        slugs.append(hr._squash(re.sub(r"(?i)-(inc|labs|hq|ai|careers|jobs)$", "", slug)))
        slugs.append(hr._squash(slug))
    needles = []
    if len(full) >= 4:
        needles.append(full)
    for s in slugs:
        if s and len(s) >= 4 and s not in needles:
            needles.append(s)
    for val in needles:
        if val in squashed and (len(val) >= 5 or val in head_words):
            return True
    return False


def role_matches(role: str, msg: dict) -> bool:
    """The email must name this role (full string or every distinctive word)."""
    text = (msg.get("subject") or "") + " " + (msg.get("snippet") or "")
    rsq = hr._squash(role or "")
    if len(rsq) >= 6 and rsq in hr._squash(text):
        return True
    words = [w for w in re.findall(r"[a-z0-9]+", (role or "").lower()) if w not in ROLE_GENERIC and len(w) >= 3]
    if not words:
        return bool(rsq) and rsq in hr._squash(text)
    hay = set(re.findall(r"[a-z0-9]+", text.lower()))
    return all(w in hay for w in words)


def email_is_receipt_match(sent: dict, msg: dict) -> tuple[bool, str]:
    if not is_application_received(msg):
        return False, "not_application_received"
    if not company_matches(sent.get("company") or "", sent.get("url") or "", msg):
        return False, "company_mismatch"
    if not role_matches(sent.get("role") or "", msg):
        return False, "role_mismatch"
    return True, "email_ok"


def _norm_url(url: str) -> str:
    u = (url or "").strip()
    u = re.sub(r"/application/?$", "", u)
    return u.rstrip("/").lower()


def _norm_name(s: str) -> str:
    return hr._squash(re.sub(r"(?i)\b(inc|llc|ltd|corp|co|hq)\b\.?", "", s or ""))


def _cell_filled(value: str) -> bool:
    return bool((value or "").strip())


def _row_has_gmail(row: dict, mid: str) -> bool:
    if not mid:
        return False
    blob = " ".join(str(row.get(k) or "") for k in ("Confirmation", "Notes", "notes", "confirmation", "proof"))
    return mid.lower() in blob.lower()


def _already_recorded(row: dict, mid: str) -> bool:
    """True when the Sheet already has this application recorded.

    An Applied date already filled, a real Confirmation value, or Status
    'Confirmation received' counts. Status 'Applied' with an empty Applied date
    is not a duplicate (Jobs: fill the date, do not overwrite N/O). A Gmail id
    mentioned only in Notes also does not block filling an empty Applied date.
    """
    if _cell_filled(row.get("Applied date") or row.get("applied_date") or ""):
        return True
    conf = (row.get("Confirmation") or row.get("confirmation") or "").strip()
    if conf and conf.upper() not in {"FALSE", "NO", "N", ""}:
        return True
    status = (row.get("Status") or row.get("status") or "").strip().lower()
    if "confirmation received" in status:
        return True
    return False


def find_sheet_hits(match: dict, sheet_rows: list[dict]) -> list[dict]:
    url = _norm_url(match.get("url") or "")
    mid = (match.get("message_id") or match.get("proof") or "").strip()
    company = _norm_name(match.get("company") or "")
    role = _norm_name(match.get("role") or "")
    hits = []
    for row in sheet_rows or []:
        row_url = _norm_url(row.get("URL") or row.get("url") or "")
        row_co = _norm_name(row.get("Company") or row.get("company") or "")
        row_role = _norm_name(row.get("Role") or row.get("role") or "")
        reason = ""
        if url and row_url and url == row_url:
            reason = "url"
        elif mid and _row_has_gmail(row, mid):
            reason = "gmail_id"
        elif company and role and row_co == company and row_role == role:
            reason = "company_role"
        if reason:
            hits.append({"row": row, "why": reason, "blank_url": not row_url})
    return hits


def sheet_verdict(match: dict, sheet_rows: list[dict] | None) -> tuple[str, str]:
    """correct = safe to accept (append or fill an empty Applied date). duplicate otherwise.

    Never treat an existing filled row as a new application. Never append when an
    existing row for this role or Gmail id has a blank URL (a URL-keyed write would miss it).
    """
    if not sheet_rows:
        return "correct", "no_sheet_provided"
    hits = find_sheet_hits(match, sheet_rows)
    if not hits:
        return "correct", "append"
    if any(h["blank_url"] for h in hits):
        return "duplicate", "existing_blank_url_row"
    if any(_already_recorded(h["row"], (match.get("message_id") or "")) for h in hits):
        return "duplicate", "already_on_sheet"
    # Existing URL row with empty Applied date: accept, fill empty cells only.
    return "correct", "fill_empty_applied_date"


def decide(sent: dict, msg: dict, now: dt.datetime, sheet_rows: list[dict] | None = None) -> dict:
    mid = (msg.get("id") or "").strip()
    when = hr.parse_gmail_date(msg.get("date") or "", now)
    ok, email_reason = email_is_receipt_match(sent, msg)
    row = {
        "company": sent["company"],
        "role": sent["role"],
        "url": sent["url"],
        "status": "submitted",
        "proof": mid,
        "message_id": mid,
        "subject": (msg.get("subject") or "")[:160],
        "ticket": sent["ticket"],
        "agent": sent.get("agent") or "",
        "confirmed_at": (when or now).strftime("%Y-%m-%d %H:%M"),
        "note": "gmail confirmation matched to handoffs/sent.tsv",
        "email_reason": email_reason,
    }
    if not ok:
        row["verdict"] = "wrong"
        row["reason"] = email_reason
        return row
    verdict, reason = sheet_verdict(row, sheet_rows)
    row["verdict"] = verdict
    row["reason"] = reason
    return row


def match_mail(sent_rows: list, mail: list, now: dt.datetime,
               sheet_rows: list[dict] | None = None) -> list[dict]:
    """Return accepted receipt matches only (verdict=correct). One Gmail id is used at most once."""
    used = set()
    out = []
    for sent in sent_rows:
        for msg in mail:
            mid = (msg.get("id") or "").strip()
            when = hr.parse_gmail_date(msg.get("date") or "", now)
            if mid and mid in used:
                continue
            if when and when < sent["sent_at"] - dt.timedelta(minutes=5):
                continue
            decided = decide(sent, msg, now, sheet_rows)
            if decided["verdict"] != "correct":
                continue
            if mid:
                used.add(mid)
            out.append(decided)
            break
    return out


def decide_all(sent_rows: list, mail: list, now: dt.datetime,
               sheet_rows: list[dict] | None = None) -> list[dict]:
    """Evaluate every sent row against mail; used by the Jobs-verdict regression test."""
    used = set()
    out = []
    for sent in sent_rows:
        chosen = None
        for msg in mail:
            mid = (msg.get("id") or "").strip()
            when = hr.parse_gmail_date(msg.get("date") or "", now)
            if mid and mid in used:
                continue
            if when and when < sent.get("sent_at", now) - dt.timedelta(minutes=5):
                continue
            decided = decide(sent, msg, now, sheet_rows)
            # Prefer a real email match (correct or duplicate) over a wrong non-match
            # when several messages exist; otherwise keep the first wrong reason.
            if decided["verdict"] in {"correct", "duplicate"} or email_is_receipt_match(sent, msg)[0]:
                chosen = decided
                if mid:
                    used.add(mid)
                break
            if chosen is None:
                # Keep looking; a later message may be the real one.
                continue
        if chosen is None:
            # No message even attempted a pair; try any unused message that company-matches, else skip.
            for msg in mail:
                mid = (msg.get("id") or "").strip()
                if mid and mid in used:
                    continue
                decided = decide(sent, msg, now, sheet_rows)
                if decided["email_reason"] != "not_application_received" or company_matches(sent.get("company") or "", sent.get("url") or "", msg):
                    chosen = decided
                    if mid:
                        used.add(mid)
                    break
        if chosen is not None:
            out.append(chosen)
    return out


def load_sheet_rows(path: Path) -> list[dict]:
    if not path or not Path(path).is_file():
        return []
    rows = []
    with Path(path).open(encoding="utf-8", errors="replace", newline="") as fh:
        for rec in csv.DictReader(fh):
            rows.append(dict(rec))
    return rows


def write_candidates_tsv(path: Path, rows: list[dict]) -> None:
    fields = ["verdict", "reason", "company", "role", "ticket", "agent", "url",
              "gmail_message_id", "subject", "confirmed_at", "email_reason"]
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, delimiter="\t", lineterminator="\n", extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({
                "verdict": r.get("verdict") or "correct",
                "reason": r.get("reason") or "",
                "company": r.get("company") or "",
                "role": r.get("role") or "",
                "ticket": r.get("ticket") or "",
                "agent": r.get("agent") or "",
                "url": r.get("url") or "",
                "gmail_message_id": r.get("message_id") or "",
                "subject": r.get("subject") or "",
                "confirmed_at": r.get("confirmed_at") or "",
                "email_reason": r.get("email_reason") or "",
            })


NON_APPLICATION_URL = re.compile(r"linkedin\.com/(messaging|in/|feed)|mail\.google\.com|docs\.google\.com", re.I)
NON_APPLICATION_ROLE = re.compile(r"^(linkedin (reply|follow-up|dm|message)|handoff-|reply\b)", re.I)


def is_application_handoff(url: str, role: str, status: str = "") -> bool:
    """jobbet Dec 4 2026: 13 of the 20 Dec 2-4 sent.tsv rows were LinkedIn replies or alt work, which can never
    have an ATS receipt. Only job-application handoffs enter the receipt match and the receipted percentage."""
    if NON_APPLICATION_URL.search(url or ""):
        return False
    if NON_APPLICATION_ROLE.search((role or "").strip()):
        return False
    # A lane-reported skip is not an application; a later receipt for that role came from another path.
    if re.match(r"(?i)\s*(skip|skipped|held|blocked|handed-off|failed)\b", status or ""):
        return False
    return True


def load_sent(queue: Path, now: dt.datetime, lookback_days: int) -> list:
    cutoff = now - dt.timedelta(days=lookback_days)
    rows = []
    for r in hr._tsv(queue / "handoffs" / "sent.tsv"):
        if len(r) < 6:
            continue
        when = hr.parse_sent(r[0])
        agent = (r[2] or "").strip().lower()
        company, role, url = r[3], r[4], r[5]
        if not when or when < cutoff:
            continue
        if agent not in hr.AGENTS or not str(url).startswith("http") or str(company).startswith("alt:"):
            continue
        if not is_application_handoff(url, role, r[6] if len(r) > 6 else ""):
            continue
        rows.append({"sent_at": when, "ticket": r[1], "agent": agent,
                     "company": company, "role": role, "url": url})
    return rows


LEDGER_REL = "state/apply-receipts-ledger.tsv"
LEDGER_FIELDS = ["confirmed_at", "message_id", "company", "subject", "sender", "matched", "ticket", "proof_kind"]
_SUBJ_COMPANY = re.compile(
    r"(?:applying|application|applied|interest)\s+(?:to|at|with|in|for)\s+(?:join\s+)?(?:the\s+)?(.+?)[!.]?$", re.I)


_BODY_COMPANY = re.compile(
    r"(?:application|applying|interest)\s+(?:to|at|with|in)\s+(?:the\s+)?([A-Z][^,\n.!?]{1,60})",
    re.I,
)


def receipt_company(msg: dict) -> str:
    subj = (msg.get("subject") or "").strip()
    # Drop trailing emoji / decoration so "Planet 🌎" becomes "Planet".
    subj_clean = re.sub(r"[\U00010000-\U0010ffff]", "", subj).strip()
    if "|" in subj_clean:
        head, _, rest = subj_clean.partition("|")
        if not _SUBJ_COMPANY.search(rest.strip()):
            return head.strip()
        subj_clean = rest.strip()
    m = _SUBJ_COMPANY.search(subj_clean)
    if m and re.search(r"\sat\s", m.group(1)):
        return m.group(1).rsplit(" at ", 1)[-1].strip(" !.,")
    if m:
        name = re.sub(r"(?i),?\s*(rodney|hiring team)$", "", m.group(1)).strip(" !.,")
        if name and len(name) <= 60 and not is_ats_sender_domain(name):
            return name
    blob = " ".join((subj_clean, msg.get("snippet") or "", _message_body(msg)))
    bm = _BODY_COMPANY.search(blob)
    if bm:
        name = re.sub(r"(?i),?\s*(rodney|hiring team|which we have received.*)$", "", bm.group(1)).strip(" !.,")
        name = re.split(r"(?i)\s+which\s+", name)[0].strip(" !.,")
        if name and len(name) <= 60 and not is_ats_sender_domain(name):
            return name
    senders = msg.get("senders") or []
    name = (senders[0].get("name") if senders else "") or ""
    name = re.sub(r"(?i)\b(hiring team|recruiting|talent( acquisition)?|careers|no-?reply)\b", "", name).strip()
    if name and not is_ats_sender_domain(name):
        return name
    domain = (senders[0].get("email") or "").split("@")[-1] if senders else ""
    return "" if is_ats_sender_domain(domain) else domain


def build_receipt_ledger(sent_rows: list, mail: list, now: dt.datetime,
                         sheet_rows: list[dict] | None = None) -> list[dict]:
    """Every genuine ATS confirmation email in the fetched window, one row per Gmail id.

    jobbet Dec 4 2026 root cause: the reconciler only counted receipts it could match to
    handoffs/sent.tsv AND write as a new Jobs Sheet cell. sent.tsv got no application row after
    Dec 2 14:37 (Dec 3-4 applications were logged on the Jobs Sheet only), and receipts already on
    the Sheet counted as duplicates, so every run logged receipts_seen=0 while Gmail held 20+ real
    confirmations. The ledger counts receipts, not writes. A receipt is matched to a handoff ticket
    when company and role match, to a Jobs Sheet application row when the company matches, else
    'unmatched'. Rejections, status updates and recruiter spam never count.
    """
    out = []
    seen = set()
    sheet_cos = {}
    for row in sheet_rows or []:
        status = " ".join(str(row.get(k) or "") for k in ("Status", "Stage", "Is application")).lower()
        if re.search(r"applied|submitted|confirmation received|application received|\btrue\b|\byes\b", status):
            key = _norm_name(row.get("Company") or "")
            if key:
                sheet_cos[key] = row
    for msg in mail or []:
        mid = (msg.get("id") or "").strip()
        if not mid or mid in seen or not is_application_received(msg):
            continue
        company = receipt_company(msg)
        if is_ats_sender_domain(company) or not (company or "").strip():
            continue
        seen.add(mid)
        when = hr.parse_gmail_date(msg.get("date") or "", now) or now
        matched, ticket = "unmatched", ""
        for sent in sent_rows or []:
            if when and when < sent["sent_at"] - dt.timedelta(minutes=5):
                continue
            if email_is_receipt_match(sent, msg)[0]:
                matched, ticket = "handoff", sent["ticket"]
                break
        if matched == "unmatched":
            ck = _norm_name(company)
            for key in sheet_cos:
                if ck and len(ck) >= 3 and (ck == key or ck in key or key in ck):
                    matched = "jobs-sheet"
                    break
        senders = msg.get("senders") or []
        out.append({
            "confirmed_at": when.strftime("%Y-%m-%d %H:%M"),
            "message_id": mid,
            "company": company,
            "subject": (msg.get("subject") or "")[:160],
            "sender": (senders[0].get("email") if senders else "") or "",
            "matched": matched,
            "ticket": ticket,
            "proof_kind": "confirmation-email",
        })
    return out


def write_receipt_ledger(queue: Path, rows: list[dict]) -> dict:
    """Upsert by Gmail id. Rows are never removed, so an incomplete Gmail read cannot shrink the count."""
    path = Path(queue) / LEDGER_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = hr._dict_tsv(path) if path.is_file() else []
    by_id = {(r.get("message_id") or ""): r for r in existing if r.get("message_id")}
    added = 0
    for r in rows:
        mid = r.get("message_id") or ""
        if not mid:
            continue
        if mid not in by_id:
            added += 1
            by_id[mid] = r
        elif by_id[mid].get("matched") == "unmatched" and r.get("matched") != "unmatched":
            by_id[mid] = r
    ordered = sorted(by_id.values(), key=lambda r: (r.get("confirmed_at") or "", r.get("message_id") or ""))
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=LEDGER_FIELDS, delimiter="\t", extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in ordered:
            w.writerow({k: r.get(k, "") for k in LEDGER_FIELDS})
    tmp.replace(path)
    return {"ledger_rows": len(ordered), "ledger_added": added, "path": str(path)}


def ledger_counts(queue: Path, today: dt.date) -> dict:
    path = Path(queue) / LEDGER_REL
    rows = hr._dict_tsv(path) if path.is_file() else []
    week0 = today - dt.timedelta(days=today.weekday())
    def day(r):
        try:
            return dt.date.fromisoformat((r.get("confirmed_at") or "")[:10])
        except ValueError:
            return None
    return {
        "receipts_today": sum(1 for r in rows if day(r) == today),
        "receipts_week": sum(1 for r in rows if day(r) and week0 <= day(r) <= today),
    }


def run(queue: Path, now: dt.datetime | None = None, lookback_days: int = 14,
        dry_run: bool = False, mail=None, mail_error: str | None = None,
        sheet_rows: list[dict] | None = None, candidates_path: Path | None = None) -> dict:
    now = now or now_et()
    sent = load_sent(queue, now, lookback_days)
    if mail is None and mail_error is None:
        try:
            mail = hr.fetch_mail(queue)
        except Exception as exc:
            mail_error = f"{type(exc).__name__}: {exc}"[:300]
            mail = []
    mail = mail or []
    accepted = match_mail(sent, mail, now, sheet_rows) if mail and not mail_error else []
    ledger = build_receipt_ledger(sent, mail, now, sheet_rows) if mail and not mail_error else []
    ledger_stats = write_receipt_ledger(queue, ledger) if (ledger and not dry_run) else {}
    if candidates_path is not None:
        # Dry-run review file includes accepted rows only (Jobs reviews these before any write).
        write_candidates_tsv(Path(candidates_path), accepted)
    ticket_writes = 0
    if not dry_run and accepted:
        by_tid = {}
        for row in accepted:
            by_tid.setdefault(row["ticket"], []).append(row)
        for tid, rows in by_tid.items():
            folder = find_folder(queue, tid)
            if folder is None:
                continue
            append_tsv(folder / "apply.tsv", APPLY_FIELDS, rows)
            ticket_writes += 1
        append_tsv(queue / ROLLUP, APPLY_FIELDS, accepted)
        sheet_stats = queue_jobs_sheet(queue, accepted, dry_run=False, sheet_rows=sheet_rows)
    else:
        sheet_stats = {"enqueued": 0, "cells_written": 0, "rows_appended": 0,
                       "skipped_nonempty": 0, "errors": []}
    report = {
        "checked_at": now.strftime("%Y-%m-%d %H:%M:%S ET"),
        "sent_rows": len(sent),
        "gmail_messages": len(mail),
        "gmail_error": mail_error or "",
        "matches": len(accepted),
        "receipts_confirmed": len(ledger),
        "receipts_by_match": {k: sum(1 for r in ledger if r["matched"] == k) for k in ("handoff", "jobs-sheet", "unmatched")},
        "ledger": ledger_stats,
        "unique_tickets": len({r["ticket"] for r in accepted}),
        "unique_companies": len({r["company"] for r in accepted}),
        "ticket_apply_tsv_written": ticket_writes,
        "dry_run": dry_run,
        "candidates_path": str(candidates_path or ""),
        "sheet": sheet_stats,
        "match_rows": [{k: r.get(k, "") for k in
                        ("company", "role", "ticket", "message_id", "confirmed_at", "verdict", "reason")}
                       for r in accepted],
    }
    if not dry_run:
        path = queue / STATE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report, indent=2) + "\n")
    return report


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Reconcile ATS confirmation mail to sent handoffs")
    ap.add_argument("--queue", type=Path, default=QUEUE)
    ap.add_argument("--lookback-days", type=int, default=14)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--scheduled", action="store_true",
                    help="launchd mode: quiet-window no-op, jsonl read-back, scoped outbox flush")
    ap.add_argument("--sheet-csv", type=Path, default=None,
                    help="Jobs sheet export used to reject duplicates and avoid blank-URL appends")
    ap.add_argument("--write-candidates", type=Path, default=None,
                    help="Write accepted candidate matches to this TSV (use with --dry-run)")
    args = ap.parse_args(argv)
    sheet_rows = load_sheet_rows(args.sheet_csv) if args.sheet_csv else None
    if args.scheduled:
        record = scheduled_run(args.queue, sheet_rows=sheet_rows)
        wrote = int(record.get("cells_written") or 0) or int(record.get("rows_appended") or 0)
        if args.json:
            print(json.dumps(record, indent=2, default=str))
        elif wrote or record.get("errors"):
            # Quiet when nothing was written and there is no error (jsonl only).
            if wrote:
                print(f"receipts_seen={record['receipts_seen']} cells_written={record['cells_written']} "
                      f"rows_appended={record['rows_appended']} skipped_nonempty={record['skipped_nonempty']}")
            if record.get("errors"):
                print("errors:", "; ".join(map(str, record["errors"])))
        return 0
    report = run(args.queue, lookback_days=args.lookback_days, dry_run=args.dry_run,
                 sheet_rows=sheet_rows, candidates_path=args.write_candidates)
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        print(f"sent_rows={report['sent_rows']} gmail_messages={report['gmail_messages']} "
              f"matches={report['matches']} tickets={report['unique_tickets']} "
              f"companies={report['unique_companies']}")
        if report["gmail_error"]:
            print("gmail_error:", report["gmail_error"])
        if report.get("candidates_path"):
            print("candidates_path:", report["candidates_path"])
        for row in report["match_rows"][:40]:
            print(f"  {row.get('verdict') or 'correct'}  {row['ticket']}  {row['company']}  {row['role'][:60]}  mid={row['message_id']}")
    return 0 if not report["gmail_error"] else 2


if __name__ == "__main__":
    sys.exit(main())
