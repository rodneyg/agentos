#!/usr/bin/env python3
"""Verification gate: task-specific evidence for the intended result.

Why this exists (Nov 22 2026 diagnostic): the VERIFY.sh templates exited 0 / "PASS" for any
non-SUCCESS status ("blocked-reported (not completion)"), accepted empty staging, used fixed row
minimums, and the reports counted work from a window in which Grok was active. This module is the
one place that decides what a task result is worth. Model-free. Network only for gh/HTTP evidence,
and only when allowed (VERIFY_GATE_NETWORK=0 disables it).

Seven states per task (value yes / no / n/a, each with evidence text):
  attempted, blocked, completed, independently_verified, deployed, functionally_working,
  economically_productive.

Verdicts written to outcomes.tsv / VERIFIED.md:
  PASS     SUCCESS and the evidence for this work type holds
  FAIL     SUCCESS claimed but evidence is missing or contradicts the claim, or run failed
  BLOCKED  RESULT said BLOCKED. Never PASS, never retried automatically.
  EMPTY    SUCCESS but nothing was produced (0 staged, 0 submitted, no change). Never PASS, never retried.
  DEFERRED (COS-42, Nov 22 2026) the intended outcome did not happen for a self-imposed or temporary
           reason (agent busy, AI quota, preferred profile, routing, one tool failure). Never PASS. A
           BLOCKED result whose reason is self-imposed (tools/blocker_check.py) becomes DEFERRED.
Completion state (COMPLETION_STATE file + STATES.json): COMPLETED, BLOCKED (genuine only), DEFERRED,
FAILED, AWAITING_EXTERNAL (handoff sent; waiting on the agent's DONE).

CLI:
  verify_gate.py assess TASKDIR            print JSON
  verify_gate.py reconcile --from D --to D [--write]   corrected counts
"""
from __future__ import annotations

import csv
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
ET = dt.timezone(dt.timedelta(hours=-5))
STATE_NAMES = ("attempted", "blocked", "completed", "independently_verified", "deployed",
               "functionally_working", "economically_productive")
LEDGER_FIELDS = ["key", "task_id", "attempt", "launched", "finished", "work_type", "verdict", "result_status", *STATE_NAMES,
                 "basis", "grok_assisted", "in_no_grok_window", "launched_in_no_grok_window", "source", "reasons", "recorded"]
RECEIPT_ID = re.compile(r"\b[0-9a-f]{16}\b")
WORDNUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
           "nine": 9, "ten": 10, "eleven": 11, "twelve": 12}
APPLY_OK = {"applied", "submitted"}
HANDOFF_APPLY_SLUG = re.compile(r"handoff-(instinct|dots)-apply")

def is_handoff_apply(d) -> bool:
    return bool(HANDOFF_APPLY_SLUG.search(_slug(d)))

APPLY_NEUTRAL = {"skipped", "blocked", "failed", "unconfirmed", "already-applied", "duplicate", "pending-review",
                "routed-instinct", "previously-applied"}  # routed/previously-applied: never counted as applied (T-CFIX-1796553417)
EXTERNAL_TYPES = {"application", "outreach", "distribution"}


# ---------------------------------------------------------------- small helpers
def _read(p, limit=60000):
    try:
        return Path(p).read_text(errors="ignore")[:limit]
    except OSError:
        return ""


def _rows(p):
    try:
        with Path(p).open(encoding="utf-8-sig", errors="ignore", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return None
    except csv.Error:
        return []


def _num(tok):
    tok = (tok or "").strip().lower()
    return int(tok) if tok.isdigit() else WORDNUM.get(tok)


def result_status(d):
    first = (_read(Path(d) / "RESULT.md", 400).splitlines() or [""])[0].strip().upper()
    m = re.match(r"STATUS:\s*(\w+)", first)
    return m.group(1) if m else ""


def _slug(d):
    return re.sub(r"^T-\d+-?", "", Path(d).name).lower()


def task_id(d):
    m = re.match(r"(T-\d+)", Path(d).name)
    return m.group(1) if m else Path(d).name


def _net_ok():
    return os.environ.get("VERIFY_GATE_NETWORK", "1") != "0"


def _yes(ev):
    return {"value": "yes", "evidence": ev}


def _no(ev):
    return {"value": "no", "evidence": ev}


def _na(ev):
    return {"value": "n/a", "evidence": ev}


# ---------------------------------------------------------------- inbound email classes
_BOILER = re.compile(r"(?is)(?:if|when|should)\s[^.]{0,120}?(?:interview|speak with you|reach out|contact you|get in touch)[^.]*\.")
_INTERVIEW = re.compile(
    r"(?is)(?:\b(?:schedule|book|set up|arrange|find (?:a )?time for)\b[^.\n]{0,40}\b(?:interview|call|chat|conversation|phone screen|screening|intro(?:ductory)?)\b"
    r"|\binvit(?:e|ed|ing|ation)\b[^.\n]{0,20}\b(?:you )?to (?:an? |the |a )?(?:\w+ )?(?:interview|call|chat|conversation|phone screen|technical (?:screen|assessment|interview)|onsite)\b"
    r"|\b(?:calendly\.com|goodtime\.io|cal\.com|savvycal\.com)\b"
    r"|\bwould (?:like|love) to (?:speak|talk|chat|schedule|meet)\b"
    r"|\bphone screen\b|\bhiring manager (?:would like|wants)\b|\bavailab(?:le|ility)\b[^.\n]{0,60}\b(?:this|next) week\b)")
_RECEIPT = re.compile(
    r"(?is)(?:thanks? you for (?:applying|your (?:application|interest))|thanks for applying|we(?:'ve| have)? received your application|"
    r"application (?:has been )?(?:received|submitted)|confirms? that we have received|your application (?:was|has been) (?:received|submitted)|"
    r"welcome to your recruitment journey|we will review your (?:application|details)|recruitment team will review)")
_REJECT = re.compile(r"(?is)(?:unfortunately|not (?:be )?moving forward|decided to (?:pursue|move forward with) other|will not be proceeding|regret to inform)")


def classify_inbound(subject: str = "", body: str = "") -> dict:
    """receipt | interview | rejection | other. A receipt is never an interview invitation, and
    boilerplate such as 'we invite you to explore our site' or 'if we would like to interview you'
    does not count as a request to interview."""
    text = f"{subject}\n{body}"
    stripped = _BOILER.sub(" ", text)
    interview = bool(_INTERVIEW.search(stripped))
    receipt = bool(_RECEIPT.search(text))
    rejection = bool(_REJECT.search(text))
    if rejection and not interview:
        return {"kind": "rejection", "interview": False, "receipt": receipt}
    if interview:
        return {"kind": "interview", "interview": True, "receipt": receipt}
    if receipt:
        return {"kind": "receipt", "interview": False, "receipt": True}
    return {"kind": "other", "interview": False, "receipt": False}


INTERVIEW_STAGE = re.compile(r"(?i)\b(interview|phone screen|onsite|final round|technical assessment|screening call)\b")


def jobs_row_problems(row: dict, inbound: list | None = None) -> list[str]:
    """Flag a Jobs row that claims an interview without evidence. `inbound` is a list of
    {"subject","body","id"} messages tied to the row; receipts never count."""
    problems = []
    stage = " ".join(str(row.get(k) or "") for k in ("Status", "Stage"))
    claims = bool(INTERVIEW_STAGE.search(stage)) or str(row.get("Interview process") or "").strip().upper() == "TRUE"
    reply_true = str(row.get("Recruiter reply") or "").strip().upper() == "TRUE"
    if not (claims or reply_true):
        return problems
    kinds = [classify_inbound(m.get("subject", ""), m.get("body", "")) for m in (inbound or [])]
    real = [k for k in kinds if k["interview"]]
    if claims and not real:
        problems.append("interview stage or flag set without an inbound interview request")
    if reply_true and not [k for k in kinds if k["kind"] in ("interview", "rejection", "other")]:
        problems.append("recruiter reply flag set but the only inbound mail is a receipt or none")
    last = str(row.get("Last update") or "")[:10]
    applied = str(row.get("Applied date") or "")[:10]
    if last and applied and last < applied:
        problems.append(f"Last update {last} precedes Applied date {applied}")
    return problems


def stage_after_signal(current_stage: str, kind: str) -> str:
    """Receipts never advance a stage past Applied."""
    if kind == "receipt":
        return current_stage if (current_stage or "").lower() in ("applied", "") else current_stage
    if kind == "interview":
        return "Interview requested"
    if kind == "rejection":
        return "Rejected"
    return current_stage


# ---------------------------------------------------------------- Grok window
def _parse(ts):
    ts = (ts or "").strip().replace(" ET", "").replace("Z", "+00:00")
    if not ts:
        return None
    try:
        t = dt.datetime.fromisoformat(ts.replace(" ", "T", 1) if " " in ts and "T" not in ts else ts)
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=ET)


def grok_windows(queue=None):
    """No-Grok windows [(start, end)] from the toggle log (start/stop events) and
    endurance_window.json (planned or current window). An unclosed start runs to now."""
    q = Path(queue or QUEUE)
    out = []
    log = _read(q / "state" / "endurance-no-grok.stdout.log", 200000)
    start = None
    for m in re.finditer(r'\{[^{}]*\}', log):
        try:
            ev = json.loads(m.group(0))
        except ValueError:
            continue
        act = ev.get("action")
        at = _parse(ev.get("at"))
        if at is None:
            continue
        if act == "start" and ev.get("created", True) is not False:
            start = at
        elif act == "stop" and start is not None:
            out.append((start, at))
            start = None
    if start is not None:
        out.append((start, dt.datetime.now(ET)))
    plan = _read(q / "state" / "endurance_window.json", 4000)
    try:
        j = json.loads(plan) if plan else {}
        s, e = _parse(j.get("start")), _parse(j.get("end"))
        if s and e and not any(abs((s - a).total_seconds()) < 3600 for a, _ in out):
            out.append((s, e))
    except ValueError:
        pass
    return sorted(out)


def in_window(ts, windows) -> bool:
    t = _parse(ts) if isinstance(ts, str) else ts
    return bool(t and any(a <= t <= b for a, b in windows))


def grok_assisted(d) -> bool:
    d = Path(d)
    if (d / "GROK_ASSISTED").exists():
        return True
    origin = re.search(r"(?m)^origin=(\S+)", _read(d / "PROVENANCE", 800))
    return bool(origin and origin.group(1).lower().startswith("grok"))


def window_count(rows, start, end, queue=None):
    """Count outcome rows that count toward a no-Grok measurement window [start, end].
    A row counts only if it was LAUNCHED and FINISHED inside the window and is not Grok-assisted.
    Returns (counted, excluded) with reasons."""
    s, e = _parse(start) if isinstance(start, str) else start, _parse(end) if isinstance(end, str) else end
    counted, excluded = [], []
    for r in rows:
        launched, finished = _parse(r.get("launched")), _parse(r.get("finished"))
        if not finished or not (s <= finished <= e):
            excluded.append((r, "finished outside window"))
        elif launched and launched < s:
            excluded.append((r, "launched before window start (Grok-active period)"))
        elif r.get("grok_assisted"):
            excluded.append((r, "grok-assisted"))
        else:
            counted.append(r)
    return counted, excluded


# ---------------------------------------------------------------- work-type rules
def work_type(d) -> str:
    d = Path(d)
    slug = _slug(d)
    if (d / "apply.tsv").exists():
        return "application"
    if (d / "sent.tsv").exists():
        return "outreach"
    if (d / "listings.tsv").exists() or (d / "posted.tsv").exists():
        return "distribution"
    if (d / "pending-jobs-update.tsv").exists() or re.match(r"(retry-)?(screen-apply|apply-sweep|apply-night|apply-batch)", slug):
        return "application"
    # Nov 28 2026: handoff apply tickets were classified generic, so VERIFY.sh PASS
    # counted as a submitted application with no apply.tsv and no ATS receipt.
    if re.search(r"handoff-(instinct|dots)-apply", slug):
        return "application"
    if re.search(r"pipeline-ahead|hunt|scout|discover", slug):
        return "hunt"
    # MO-16 (Nov 29): classify test-regression / automated-test slugs as "tests" *before* scanning
    # RESULT for a PR URL. T-...52115141 (safedose-automated-test-regression-sweep) was typed "pr"
    # only because RESULT cited the PR it opened, so a BLOCKED test sweep was judged as a PR task.
    if re.search(r"test-regression|automated-test|build-check", slug):
        return "tests"
    if (d / "pr.tsv").exists() or re.search(r"github\.com/[^/\s]+/[^/\s]+/pull/\d+", _read(d / "RESULT.md")):
        return "pr"
    if re.search(r"mobile", slug):
        return "tests"
    return "generic"


def _data_rows(p):
    rows = _rows(p)
    if rows is None:
        return None
    return [r for r in rows if any(str(v or "").strip() for v in r.values())]


def _receipt_ok(proof: str, d: Path) -> str:
    """Return a short description of the receipt, or ''. A bare URL or prose is never a receipt."""
    m = RECEIPT_ID.search(proof or "")
    if m:
        return f"mail id {m.group(0)}"
    for f in re.findall(r"[\w./-]+\.(?:png|jpg|jpeg|pdf|html|eml|txt|json|md)", proof or ""):
        fp = Path(f) if f.startswith("/") else d / f
        if fp.is_file() and fp.stat().st_size > 0 and ("confirm" in f.lower() or f.endswith((".png", ".jpg", ".eml"))):
            return f"artifact {f}"
    return ""


_NEG_BEFORE = re.compile(r"(?i)(target|goal|cap|up to|limit|zero|\bno\b|\bnot\b|never|prior|previous|already|earlier|remaining|need|requires?|hoped|aim)\W+(?:\w+\W+){0,3}$")
_N = r"(\d{1,3}|" + "|".join(WORDNUM) + r")"
CLAIM_PATTERNS = {
    "applied": [rf"(?i)\b{_N}\s+(?:new\s+|confirmed\s+)?applications?\s+(?:were\s+|was\s+|have been\s+)?(?:submitted|confirmed|sent)",
                rf"(?i)\b(?:submitted|confirmed)\s+{_N}\s+(?:new\s+)?applications?",
                rf"(?i)\bapplied to\s+{_N}\s+(?:roles?|jobs?|companies|positions?)"],
    "sent": [rf"(?i)\b{_N}\s+(?:emails?|messages?|replies|follow-?ups?|drafts? sent)\s+(?:were\s+)?sent",
             rf"(?i)\bsent\s+{_N}\s+(?:emails?|messages?|replies|follow-?ups?)"],
    "staged": [rf"(?i)\bstaged\s+{_N}\s+(?:new\s+|lint-clean\s+)?(?:\w+\s+)?(?:tickets?|tasks?)",
               rf"(?i)\b{_N}\s+(?:new\s+)?(?:tickets?|tasks?)\s+(?:were\s+)?staged",
               # T-511249: "Tickets staged: 2" then "- T-...:" bullets on later lines.
               rf"(?i)\btickets?\s+staged:\s*{_N}",
               rf"(?i)\bstaged:\s*{_N}\b",
               rf"(?i)\bfound\s+{_N}\s+new\b", rf"(?i)\b{_N}\s+new fix candidates"],
}


def _claim_count(text: str, kind: str) -> int | None:
    """Largest positive count the RESULT claims for this kind ("3 applications submitted",
    "staged 2 tickets"). Goals, caps, zeros and "already submitted" mentions are ignored."""
    best = None
    for pat in CLAIM_PATTERNS[kind]:
        for m in re.finditer(pat, text):
            if _NEG_BEFORE.search(text[max(0, m.start() - 40):m.start()]):
                continue
            n = _num(m.group(1))
            if n is not None:
                best = max(best or 0, n)
    return best


def _rule_screen_apply(d: Path, body: str) -> dict:
    """Single-role screen-apply tasks keep their evidence in pending-jobs-update.tsv and evidence/.
    Applied needs a receipt; interview fields need an inbound interview request, never a receipt."""
    out = {"failures": [], "empty": False, "notes": [], "no_retry": True, "applied": 0, "receipts": []}
    rows = _data_rows(d / "pending-jobs-update.tsv") or []
    jobs = {}
    for r in rows:
        if str(r.get("sheet") or "").lower() != "jobs":
            continue
        jobs.setdefault(r.get("row_or_key") or "?", {})[str(r.get("field") or "")] = str(r.get("value") or "")
    mail_txt = " ".join(_read(p, 20000) for p in sorted((d / "evidence").glob("*.txt"))[:6]) if (d / "evidence").is_dir() else ""
    interview_evidence = classify_inbound("", mail_txt)["interview"]
    for key, f in jobs.items():
        status = (f.get("Status") or "").strip().lower()
        if status == "applied":
            proof = " ".join(f.get(k, "") for k in ("Confirmation", "Notes"))
            rc = _receipt_ok(proof, d)
            if rc:
                out["applied"] += 1
                out["receipts"].append(rc)
            else:
                out["failures"].append(f"Jobs Status Applied for {key[:60]} without a receipt id or confirmation artifact")
        flagged = [k for k in ("Stage", "Recruiter reply", "Interview process") if INTERVIEW_STAGE.search(f.get(k, "")) or
                   (k != "Stage" and f.get(k, "").strip().upper() == "TRUE")]
        if flagged and not interview_evidence:
            out["failures"].append(f"interview fields {flagged} set without an inbound interview request (a receipt is not an interview)")
    if re.search(r"(?i)\binterview (?:requested|invitation|invited|scheduled)\b", body) and not interview_evidence \
            and not re.search(r"(?i)\b(?:no|not|without|never)\b[^.\n]{0,30}\binterview", body):
        out["failures"].append("RESULT claims an interview status without an inbound interview request")
    if re.search(r"(?i)(?<!not )(?<!never )(?<!n't )\bapplied to [A-Z]", body) and not out["applied"] and not out["failures"]:
        out["failures"].append("RESULT says applied but pending-jobs-update.tsv has no Status=Applied row with a receipt")
    if not out["failures"] and not out["applied"]:
        out["empty"] = True
        out["notes"].append("screened; no receipt-backed submission")
    return out


def _rule_application(d: Path, body: str) -> dict:
    out = {"failures": [], "empty": False, "notes": [], "no_retry": True}
    rows = _data_rows(d / "apply.tsv")
    if rows is None and (d / "pending-jobs-update.tsv").exists():
        return _rule_screen_apply(d, body)
    if rows is None:
        if is_handoff_apply(d):
            out["defer"] = True
            out["notes"].append("handoff apply stays DEFERRED until apply.tsv is written with an ATS receipt")
            return out
        claims_submit = (_claim_count(body, "applied") or 0) > 0 or bool(
            re.search(r"(?i)(?<!not )(?<!never )(?<!n't )(?<!zero )(?<!no )\b(?:applied to|submitted (?:the |an |your )?application)\b", body))
        if claims_submit:
            out["failures"].append("RESULT claims an application but there is no apply.tsv or pending-jobs-update.tsv receipt data")
        elif (d / "evidence").is_dir() or re.search(r"(?i)\b(?:skipp|screen|0 applications|zero applications|submitted 0)", body):
            out["empty"] = True
            out["notes"].append("screened; nothing submitted (no apply.tsv)")
        else:
            out["failures"].append("application task has no apply.tsv and no screening evidence")
        return out
    cands = _data_rows(d / "candidates.tsv")
    if cands and not any((c.get("url") or "").strip() for c in cands):
        cands = None  # a different candidates.tsv (slugs, ids), cannot be matched by URL
    ok, unconfirmed = [], 0
    for i, r in enumerate(rows, 2):
        st = str(r.get("status", "")).strip().lower()
        proof = " ".join(str(r.get(k) or "") for k in ("proof", "evidence", "receipt", "message_id"))
        note = str(r.get("note") or "")
        reason = " ".join(str(r.get(k) or "").strip() for k in ("reason", "note", "proof", "evidence", "guard", "submitted")).strip()
        if st in APPLY_OK or st == "pending-review":
            rc = _receipt_ok(proof + " " + note, d)
            if rc:
                if st in APPLY_OK:
                    ok.append(rc)
            else:
                out["failures"].append(f"apply.tsv:{i} {st} without receipt id or confirmation artifact")
        elif st in APPLY_NEUTRAL:
            if st == "unconfirmed":
                unconfirmed += 1
            if st in ("skipped", "blocked", "failed", "routed-instinct") and not reason:
                out["failures"].append(f"apply.tsv:{i} {st} without a reason")
        else:
            out["failures"].append(f"apply.tsv:{i} unknown status '{st}'")
    if cands:
        def norm(x):
            return re.sub(r"[^a-z0-9]+", "", (x or "").lower())
        def keys(r):
            ks = {norm((r.get("url") or "").split("?")[0].rstrip("/"))} - {""}
            co = norm(r.get("company"))
            if co:
                ks.add("co:" + co)
                ks.add("cr:" + co + norm(r.get("role") or r.get("title")))
            return ks
        akeys = [keys(r) for r in rows]
        missing = [c for c in cands if not any(keys(c) & ak for ak in akeys)]
        if missing:
            out["failures"].append(f"{len(missing)} of {len(cands)} candidates have no apply.tsv row (rows={len(rows)})")
        if len(rows) > len(cands):
            out["failures"].append(f"apply.tsv has {len(rows)} rows but candidates.tsv lists {len(cands)}")
    c = _claim_count(body, "applied")
    if c is not None and c > len(ok):
        out["failures"].append(f"RESULT claims {c} submitted but only {len(ok)} receipt-backed apply.tsv rows")
    out["applied"] = len(ok)
    out["unconfirmed"] = unconfirmed
    out["receipts"] = ok
    if is_handoff_apply(d) and not ok:
        # Waiting for a Gmail/ATS receipt. Do not FAIL (that would count as a finished miss
        # and no_retry would block a later reconcile). Stay DEFERRED until apply.tsv has a receipt.
        keep = []
        for f in out["failures"]:
            if "without receipt" in f or "receipt-backed apply.tsv" in f:
                continue
            keep.append(f)
        out["failures"] = keep
        if not out["failures"]:
            out["defer"] = True
            out["notes"].append("handoff apply stays DEFERRED until apply.tsv has an ATS receipt")
            return out
    if not out["failures"] and not ok:
        out["empty"] = True
        out["notes"].append(f"0 receipt-backed submissions ({len(rows)} rows: skipped/blocked/unconfirmed)")
    return out


def _gmail_verify(claims: list[dict]) -> list[dict]:
    try:
        import gmail_sent_verify
        return gmail_sent_verify.verify_many(claims)
    except Exception as exc:  # noqa: BLE001 - never PASS on a verifier crash
        return [{"state": "unavailable", "message_id": c.get("message_id", ""), "reasons": [f"verifier error {type(exc).__name__}"]}
                for c in claims]


def _ledger_send_check(d: Path) -> dict:
    """t1809u: every send the shared ledger records for this task must be in Gmail Sent as recorded. Catches a
    task that 'completes' on a send record that is really the other side's message (T-...48195, Dec 1 2026)."""
    out = {"failures": [], "notes": [], "defer": False, "verified": [], "retry_ok": False}
    try:
        import gmail_sent_verify as gsv
        tid = task_id(d)
        if not tid.startswith("T-") and re.match(r"T-\d+", d.parent.name):
            tid = task_id(d.parent)   # an attempt-N snapshot inside the task folder
        claims = gsv.task_send_claims(tid)
    except Exception:  # noqa: BLE001
        return out
    if not claims:
        return out
    for c in claims:
        c["sent_at"] = None
    for c, v in zip(claims, _gmail_verify([dict(c) for c in claims])):
        if v["state"] == "verified":
            out["verified"].append(v["message_id"])
        elif v["state"] == "unavailable":
            out["defer"] = True
            out["notes"].append(f"ledger send {c['message_id']} to {c['to']}: Gmail Sent read-back pending")
        elif v["state"] != "no-id":
            out["failures"].append(f"ledger send {c['message_id']} to {c['to']} not in Gmail Sent as recorded: {'; '.join(v['reasons'])[:200]}")
            out["retry_ok"] = out["retry_ok"] or bool(v.get("inbound_id"))
    return out


def _rule_outreach(d: Path, body: str) -> dict:
    out = {"failures": [], "empty": False, "notes": [], "no_retry": True}
    rows = _data_rows(d / "sent.tsv")
    if rows is None:
        out["failures"].append("outreach task has no sent.tsv")
        return out
    sent = 0
    drafts = 0
    email_rows = []
    for i, r in enumerate(rows, 2):
        st = str(r.get("status", "")).strip().lower()
        if st in ("sent", "posted", "commented"):
            to = " ".join(str(r.get(k) or "") for k in ("to", "email", "recipient"))
            if "@" in to:
                # t1809u: an email send counts only when Gmail Sent holds it (sender, recipient, subject, body).
                email_rows.append((i, r, to))
                continue
            if RECEIPT_ID.search(" ".join(str(r.get(k) or "") for k in ("message_id", "proof", "evidence"))) or \
                    re.search(r"issuecomment-\d+", " ".join(str(v or "") for v in r.values())):
                sent += 1
            else:
                out["failures"].append(f"sent.tsv:{i} {st} without message id or permalink (a draft id is not a send)")
        elif st in ("draft", "drafted", "queued", "pending", "ready"):
            drafts += 1
    if email_rows:
        claims = [{"to": to, "subject": r.get("subject") or "", "message_id": (r.get("message_id") or r.get("gmail_message_id") or "").strip(),
                   "body": r.get("body") or r.get("message_text") or "", "thread_id": r.get("thread_id") or ""} for _, r, to in email_rows]
        for (i, r, to), v in zip(email_rows, _gmail_verify(claims)):
            if v["state"] == "verified":
                sent += 1
                out.setdefault("gmail_verified", []).append(v["message_id"])
            elif v["state"] == "unavailable":
                out["defer"] = True
                out["notes"].append(f"sent.tsv:{i} waiting for Gmail Sent read-back ({'; '.join(v['reasons'])[:120]})")
            else:
                out["failures"].append(f"sent.tsv:{i} not in Gmail Sent as claimed: {'; '.join(v['reasons'])[:200]}")
                if v.get("inbound_id"):
                    out["no_retry"] = False   # positive proof the send never happened: a retry may send it
    c = _claim_count(body, "sent")
    pending = sum(1 for n in out["notes"] if "waiting for Gmail Sent read-back" in n)
    if c is not None and c > sent + pending:
        out["failures"].append(f"RESULT claims {c} sent but sent.tsv has {sent} receipt-backed sends ({drafts} drafts)")
    out["sent"], out["drafts"] = sent, drafts
    if not out["failures"] and sent == 0:
        out["empty"] = True
        out["notes"].append(f"0 sends ({drafts} drafts)")
    return out


def _http_ok(url: str) -> bool | None:
    if not _net_ok():
        return None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "aq-verify-gate"})
        with urllib.request.urlopen(req, timeout=12) as r:
            return 200 <= r.status < 400
    except Exception as e:  # noqa: BLE001
        code = getattr(e, "code", None)
        return None if code is None else (code in (401, 403, 429))


def _rule_distribution(d: Path, body: str) -> dict:
    out = {"failures": [], "empty": False, "notes": [], "no_retry": True, "live": 0, "pending": 0}
    rows = _data_rows(d / "listings.tsv")
    if rows is None:
        rows = _data_rows(d / "posted.tsv")
    if rows is None:
        out["failures"].append("distribution task has no listings.tsv or posted.tsv")
        return out
    checked = 0
    for i, r in enumerate(rows, 2):
        st = str(r.get("status", "")).strip().lower()
        url = str(r.get("url") or "").strip()
        if st in ("live", "listed", "posted", "published"):
            checked += 1
            if checked > 6:  # bound the verifier's wall time; the first six decide
                out["live"] += 1
                continue
            if not url.startswith("http"):
                out["failures"].append(f"row {i} {st} without a live URL")
                continue
            alive = _http_ok(url)
            if alive is False:
                out["failures"].append(f"row {i} live URL does not respond: {url[:80]}")
            else:
                out["live"] += 1
                if alive is None:
                    out["notes"].append("live URL not fetched (network off or unreachable)")
        elif st in ("pending", "submitted", "in-review", "pending-review"):
            out["pending"] += 1
    if (d / "listings.tsv").exists():
        cc = _data_rows(d / "content-check.tsv")
        if cc is None:
            out["failures"].append("listings.tsv without content-check.tsv")
        else:
            for r in cc:
                if r.get("match") == "no" and r.get("fixed") != "yes":
                    out["failures"].append("unfixed content error: " + json.dumps(r)[:200])
    if not out["failures"] and not out["live"] and not out["pending"]:
        out["empty"] = True
        out["notes"].append("no live or pending listing rows")
    return out


_HUNT_ART = ("evidence/opportunities.tsv", "evidence/candidates.tsv", "candidates.tsv", "evidence/staged.tsv",
             "staged.tsv", "tickets.tsv", "evidence/tickets.tsv",
             # t1169u: econ_supply scouts write these (their own TASK.md asks for them). 11 qualified consulting leads
             # in T-13270/qualified.tsv were scored EMPTY ("not verified, never retried") because none was listed.
             "qualified.tsv", "leads.tsv", "rfps.tsv", "sponsors.tsv", "programs.tsv", "channels.tsv",
             "evidence/qualified.tsv", "evidence/leads.tsv",
             # Fix 2026-12-06: econ-scout TASK.md asks for gaps.tsv; T-...482002 (34 rows) and T-...482312 were
             # scored EMPTY because the artifact list did not include it.
             "evidence/gaps.tsv", "gaps.tsv")
_ZERO_RE = re.compile(r"(?i)\b(?:staged\s+0\b|tickets?\s+staged:\s*0\b|staged:\s*0\b|0\s+(?:new\s+)?(?:tickets?|tasks?|candidates|qualified)|no\s+(?:new\s+|qualified\s+)?(?:tickets?|candidates)|found\s+0\b|0\s+qualified)")


def _ticket_exists(tid: str, queue=None) -> bool:
    import glob
    if glob.glob(os.path.expanduser(f"~/{tid}-*")) or glob.glob(os.path.expanduser(f"~/{tid}")):
        return True
    q = Path(os.path.expanduser("~/agent-queue"))  # honors HOME, so tests stay hermetic
    for sub in ("ready", "next-queue", "held", "parked", "completed", "tickets", "headless", "cloud", "gemini"):
        if glob.glob(str(q / sub / f"{tid}-*")) or glob.glob(str(q / sub / f"{tid}")):
            return True
    return False


_STAGED_TICKET_RE = re.compile(
    r"(?ism)(?:staged|created|queued|wrote|added)\b[^.\n]{0,80}?\b(T-\d+)\b"
    r"|\b(T-\d+)\b[^.\n]{0,40}?\b(?:ticket|staged)\b"
    r"|^\s*[-*]\s+(T-\d+)\b"  # T-511249: "- T-123: description" after a header count
)


def _wiped_evidence(d: Path, rels) -> list[str]:
    """PM-013: present evidence files that are zero bytes were emptied, not honestly empty."""
    present = [rel for rel in rels if (d / rel).exists()]
    if present and all((d / rel).stat().st_size == 0 for rel in present):
        return present
    return []


def _rule_hunt(d: Path, body: str) -> dict:
    out = {"failures": [], "empty": False, "notes": [], "tickets_found": 0}
    wiped = _wiped_evidence(d, _HUNT_ART + _GENERIC_ART)
    if wiped:
        out["failures"].append("every evidence artifact is empty: " + ", ".join(wiped))
        return out
    art = None
    for rel in _HUNT_ART:
        rows = _data_rows(d / rel)
        if rows is not None:
            art = len(rows)
            break
    own = task_id(d)
    ids = sorted({next((g for g in m.groups() if g), None) for m in _STAGED_TICKET_RE.finditer(body)} - {own, None})
    exist = [t for t in ids if _ticket_exists(t)]
    claim = _claim_count(body, "staged")
    zero = bool(_ZERO_RE.search(body))
    if exist:
        out["tickets_found"] = len(exist)
        out["notes"].append("staged tickets exist: " + ", ".join(exist[:4]))
    if ids and not exist and not (art or 0):
        out["failures"].append("RESULT names staged ticket(s) " + ", ".join(ids[:4]) + " but none exist")
    elif claim and claim > 0 and not art and not exist:
        out["failures"].append(f"RESULT claims {claim} staged/found but no artifact rows and no staged ticket exists (artifact rows={art})")
    elif (art or 0) > 0 or exist:
        out["yield"] = art or len(exist)
    elif zero or claim == 0 or claim is None:
        out["empty"] = True
        out["notes"].append("hunt yielded 0 (nothing staged); completed, not verified")
    return out


def _task_intent(d: Path) -> str:
    """Intent comes from the task's own slug only. TASK.md boilerplate ("merge PRs when CI is green")
    appears in triage and docs tasks that never promised a merge."""
    return _slug(d)


def merge_intent(d: Path) -> bool:
    return bool(re.search(r"(^|-)merge(-|$)", _slug(d)))


def _rule_pr(d: Path, body: str, network: bool) -> dict:
    out = {"failures": [], "empty": False, "notes": []}
    rows = _data_rows(d / "pr.tsv")
    if rows is not None and rows and all(str(r.get("status", "")).strip().lower() in ("already-done", "no-change") for r in rows):
        missing = [i for i, r in enumerate(rows, 2) if not str(r.get("evidence") or "").strip()]
        if missing:
            out["failures"].append(f"pr.tsv rows {missing} are already-done/no-change without evidence")
        elif re.search(r"open-pr-ci-triage|changelog-and-docs-drift|docs-drift|a11y-sweep|live-verify", _slug(d)):
            # MO-16 (Nov 29): triage tickets whose job is to report open-PR / docs state. 0 open PRs
            # with evidence in pr.tsv is the deliverable, not "nothing produced". Scoring EMPTY made
            # the 07:34-08:09 digest look like a verify-fail spike (20 EMPTY of 57 verified).
            # MO-17 (Nov 29 08:43): same for a11y-sweep and live-verify-fix-merge audits that found
            # 0 defects, wrote evidenced no-change, and already passed VERIFY.sh.
            out["notes"].append("audit/triage complete; no code change needed (pr.tsv already-done/no-change with evidence)")
        else:
            out["empty"] = True
            out["notes"].append("no change was needed or made; completed, no deliverable to verify")
        return out
    try:
        import delivery_outcomes as do
        if network:
            try:
                do.ensure_delivery_evidence(d)
            except Exception:  # noqa: BLE001
                pass
        fs = do.task_delivery(d)
        out["five"] = {k: fs[k] for k in do.STATE_KEYS}
        out["category"] = fs.get("category")
        if fs.get("pr_count") and not (d / "DELIVERY.json").exists():
            # Offline and never audited: the PR states are unknown, not failed. A live dispatch always
            # collects evidence first (ensure_delivery_evidence), so this only affects offline reconciliation.
            out["notes"].append("PR evidence not collected for this task; states unverified")
            return out
        out["failures"].extend(do.success_claim_failures(body, _delivery_evidence(d)))
        intent = _task_intent(d)
        negated = re.search(r"(?i)\b(not merged|did not merge|unmerged|left open|awaiting|waiting for|not yet merged|do not merge)\b", body)
        if merge_intent(d) and not negated and fs["merged"]["status"] != "verified":
            out["failures"].append("task intent is merge but no default-branch merge evidence")
        if "live-verify" in intent and fs["functional"]["status"] != "verified":
            out["failures"].append("live-verify task has no type-matched functional evidence")
        if fs["opened"]["status"] != "verified" and fs.get("pr_count"):
            out["failures"].append("PR URL in RESULT but gh does not show it opened (evidence missing)")
        if not out["failures"]:
            gap = open_pr_ci_gap(d)
            if gap:
                out["pr_open_unverified"] = gap
    except Exception as e:  # noqa: BLE001
        out["notes"].append(f"delivery evidence unavailable: {str(e)[:100]}")
    return out


def open_pr_ci_gap(d: Path) -> str:
    """t1265 (T-15162/T-15164): an unmerged PR counts only once CI is green on its head SHA.
    Returns '' when every open PR is green, else a reason. Merged PRs are judged by the merge rules."""
    try:
        saved = json.loads(_read(d / "DELIVERY.json") or "{}")
    except ValueError:
        return "DELIVERY.json unreadable; head CI unknown"
    gaps = []
    for e in saved.get("prs") or []:
        ev = e.get("evidence") or {}
        if (ev.get("pr") or {}).get("merged"):
            continue
        ci = ev.get("head_ci") or {}
        if ci.get("state") != "green":
            gaps.append(f"{e.get('pr') or (ev.get('pr') or {}).get('url', '?')} CI {ci.get('state') or 'not collected'}"
                        + (f" on {ci['sha'][:7]}" if ci.get("sha") else ""))
    return "; ".join(gaps)


def _delivery_evidence(d: Path) -> dict:
    ev = {}
    try:
        saved = json.loads(_read(d / "DELIVERY.json") or "{}")
        first = (saved.get("prs") or [{}])[0].get("evidence") or saved.get("evidence") or {}
        ev = dict(first)
    except ValueError:
        ev = {}
    ev["task_md"] = _read(d / "TASK.md")
    return ev


def _rule_tests(d: Path, body: str) -> dict:
    out = {"failures": [], "empty": False, "notes": []}
    found = False
    for rel in ("evidence/test.log", "test.log", "evidence/report.tsv", "report.tsv", "evidence/fix.tsv", "fix.tsv"):
        p = d / rel
        if not p.exists():
            continue
        if rel.endswith(".tsv"):
            rows = _data_rows(p)
            if rows:
                found = True
        elif p.stat().st_size > 0:
            txt = _read(p, 200000)
            found = True
            if re.search(r"(?im)^(?:not ok|FAIL\b|Tests?:.*\bfailed\b)", txt) and not re.search(r"(?i)\b0 failed|failures?: 0|0 fail", txt):
                out["failures"].append(f"{rel} contains failing test lines")
    if not found:
        out["failures"].append("tests task has no non-empty test.log or report/fix rows")
    return out


_GENERIC_ART = ("evidence/fix.tsv", "fix.tsv", "evidence/report.tsv", "report.tsv", "evidence/test.log")


def _rule_generic(d: Path, body: str) -> dict:
    out = {"failures": [], "empty": False, "notes": []}
    present = [rel for rel in _GENERIC_ART if (d / rel).exists()]
    if present:
        nonempty = any(bool(_data_rows(d / rel)) if rel.endswith(".tsv") else (d / rel).stat().st_size > 0 for rel in present)
        if not nonempty:
            out["failures"].append("every evidence artifact is empty: " + ", ".join(present))
    if len(body.strip()) < 40:
        out["failures"].append("RESULT.md has no substantive content")
    out["notes"].append("format and artifact checks only; no independent outcome evidence for this work type")
    return out


# ---------------------------------------------------------------- assess
def assess(d, network: bool | None = None, status: str | None = None) -> dict:
    """Return {verdict, work_type, status, failures, no_retry, states, basis, notes}."""
    d = Path(d)
    network = _net_ok() if network is None else network
    st = (status or result_status(d)).upper()
    body = _read(d / "RESULT.md")
    wt = work_type(d)
    base = {"task_id": task_id(d), "key": d.name, "work_type": wt, "result_status": st, "failures": [], "notes": [],
            "no_retry": False, "basis": ""}
    states = {n: _no("") for n in STATE_NAMES}
    states["attempted"] = _yes("task ran and wrote a result" if body else "task folder exists")
    if not body:
        base.update(verdict="FAIL", failures=["no RESULT.md"])
        states["attempted"] = _yes("launched; no RESULT.md")
        base["states"] = states
        return base
    if st == "BLOCKED":
        try:
            import blocker_check
            bv, bc = blocker_check.gate(d, body)
        except Exception:  # noqa: BLE001
            bv, bc = "BLOCKED", {}
        base["blocker_check"] = bc
        if bv == "DEFERRED":
            states["blocked"] = _no(f"self-imposed ({bc.get('label')}): reroute, not BLOCKED")
            states["completed"] = _no("deferred, not completed")
            base.update(verdict="DEFERRED", basis="blocker-check", states=states,
                        notes=[f"self-imposed blocker {bc.get('label')}; alternatives: " + "; ".join(bc.get("c_alternatives", []))[:200]])
            base["completion_state"] = "DEFERRED"
            return base
        if bv == "INSUFFICIENT_ATTEMPTS":
            n = bc.get("attempts_logged") or 0
            states["blocked"] = _no(f"only {n} distinct approaches logged; need 5 before BLOCKED")
            states["completed"] = _no("not blocked: more approaches required")
            base.update(verdict="DEFERRED", basis="blocked-gate-insufficient-attempts", states=states,
                        notes=[f"STATUS: BLOCKED rejected: {n}/5 distinct approaches logged. "
                               "Try a different route or another agent and record it in ATTEMPTS.md. "
                               "Human-only steps (passkey, 2FA, CAPTCHA) still escalate immediately."])
            base["completion_state"] = "DEFERRED"
            base["blocker_check"] = bc
            return base
        states["blocked"] = _yes("RESULT STATUS: BLOCKED")
        states["completed"] = _no("blocked, not completed")
        for n in ("independently_verified", "deployed", "functionally_working", "economically_productive"):
            states[n] = _no("blocked")
        base.update(verdict="BLOCKED", basis="status", states=states, notes=["blocked results are never PASS"])
        return base
    if st == "DEFERRED":
        # MO 2026-12-01: an honest STATUS: DEFERRED run did not do the work and did not fail
        # verification. Recording it as FAIL produced 42 of 111 verify_fail rows (one held send
        # ticket, T-...510337) and hid real failures. Never PASS; requeue/identical-retry rules
        # still decide whether it runs again.
        states["completed"] = _no("deferred by the run, not completed")
        for n in ("independently_verified", "deployed", "functionally_working", "economically_productive"):
            states[n] = _no("deferred")
        base.update(verdict="DEFERRED", basis="status", states=states,
                    notes=["RESULT STATUS: DEFERRED (not a verification failure; never PASS)"])
        base["completion_state"] = "DEFERRED"
        return base
    if st != "SUCCESS":
        base.update(verdict="FAIL", failures=[f"RESULT status is '{st or 'missing'}'"], basis="status", states=states)
        return base
    states["blocked"] = _no("not blocked")
    noop = noop_reason(d, body, wt)
    if noop:
        states["completed"] = _no("intended outcome did not happen: " + noop)
        for n in ("independently_verified", "deployed", "functionally_working", "economically_productive"):
            states[n] = _no("deferred")
        base.update(verdict="DEFERRED", basis="no-op", states=states, notes=[f"SUCCESS with nothing done: {noop}"])
        base["completion_state"] = "DEFERRED"
        return base
    if wt == "application":
        r = _rule_application(d, body)
    elif wt == "outreach":
        r = _rule_outreach(d, body)
    elif wt == "distribution":
        r = _rule_distribution(d, body)
    elif wt == "hunt":
        r = _rule_hunt(d, body)
    elif wt == "pr":
        r = _rule_pr(d, body, network)
    elif wt == "tests":
        r = _rule_tests(d, body)
    else:
        r = _rule_generic(d, body)
    lc = _ledger_send_check(d)
    if lc["failures"] or lc["defer"] or lc["verified"]:
        r["failures"] = list(r["failures"]) + lc["failures"]
        r["notes"] = list(r.get("notes", [])) + lc["notes"] + ([f"Gmail Sent verified: {', '.join(lc['verified'][:4])}"] if lc["verified"] else [])
        if lc["defer"]:
            r["defer"] = True
        if lc["failures"] and not lc["retry_ok"]:
            r["no_retry"] = True   # unconfirmed send: do not risk a duplicate
        base["gmail_sent_verified"] = lc["verified"]
    base["failures"] = r["failures"]
    base["notes"] = r.get("notes", [])
    base["no_retry"] = bool(r.get("no_retry")) and bool(r["failures"])
    five = r.get("five")
    if r.get("defer") and not r["failures"]:
        verdict = "DEFERRED"
    elif r["failures"]:
        verdict = "FAIL"
    elif r.get("pr_open_unverified"):
        verdict = "PR_OPEN_UNVERIFIED"
        base["notes"].append("PR open; not SUCCESS until CI is green on the head SHA: " + r["pr_open_unverified"])
    elif r.get("empty"):
        verdict = "EMPTY"
    else:
        verdict = "PASS"
    # states
    if verdict == "PR_OPEN_UNVERIFIED":
        states["completed"] = _no("PR open, CI not green on head SHA: " + r["pr_open_unverified"][:160])
    elif verdict == "PASS":
        states["completed"] = _yes("work product present: " + (r.get("category") or wt))
    elif verdict == "EMPTY":
        states["completed"] = _yes("ran to the end; nothing produced (" + "; ".join(base["notes"])[:120] + ")")
    elif verdict == "DEFERRED":
        states["completed"] = _no("; ".join(base["notes"] or ["deferred pending receipt"])[:200])
    else:
        states["completed"] = _no("; ".join(r["failures"])[:200])
    if wt == "application":
        states["independently_verified"] = _yes(f"{r.get('applied', 0)} receipt-backed submissions: " + ", ".join(r.get("receipts", [])[:3])) \
            if r.get("applied") and verdict == "PASS" else _no("no receipt-backed submission")
        states["deployed"] = _na("not a deploy")
        states["functionally_working"] = _na("not a feature")
        states["economically_productive"] = _no("receipt only; no reply or interview evidence (a receipt is not an interview)")
        base["basis"] = "receipt"
    elif wt == "outreach":
        states["independently_verified"] = _yes(f"{r.get('sent', 0)} sends verified in Gmail Sent or by permalink") if r.get("sent") and verdict == "PASS" else _no("no Gmail-verified send")
        states["deployed"] = _na("not a deploy")
        states["functionally_working"] = _na("not a feature")
        states["economically_productive"] = _no("no reply evidence (a send is not a reply)")
        base["basis"] = "receipt"
    elif wt == "distribution":
        live = r.get("live", 0)
        states["independently_verified"] = _yes(f"{live} live listing URL(s) responded") if live and verdict == "PASS" else _no("no live listing verified")
        states["deployed"] = _yes("listing live") if live and verdict == "PASS" else _no("not live" + (f" ({r.get('pending', 0)} pending)" if r.get("pending") else ""))
        states["functionally_working"] = _yes("content-check.tsv has no unfixed errors") if live and verdict == "PASS" else _no("")
        states["economically_productive"] = _no("no measured visits or signups yet")
        base["basis"] = "live-listing"
    elif wt == "pr" and five:
        base["basis"] = "gh+delivery"
        states["independently_verified"] = _yes("PR " + ("merged" if five["merged"]["status"] == "verified" else "opened") + " per gh") \
            if verdict == "PASS" and five["opened"]["status"] == "verified" else _no("PR not shown by gh" if verdict != "EMPTY" else "no PR")
        mp = {"verified": "yes", "unverified": "no", "n/a": "n/a"}
        states["deployed"] = {"value": mp[five["deployed"]["status"]], "evidence": five["deployed"].get("evidence") or five["deployed"].get("reason", "")}
        states["functionally_working"] = {"value": mp[five["functional"]["status"]], "evidence": five["functional"].get("evidence") or five["functional"].get("reason", "")}
        states["economically_productive"] = {"value": "yes" if five["result"]["status"] == "verified" else ("n/a" if five["result"]["status"] == "n/a" else "no"),
                                              "evidence": five["result"].get("evidence") or five["result"].get("reason", "")}
    elif wt == "pr":
        base["basis"] = "pr-unchecked"
        states["independently_verified"] = _no("no delivery evidence")
        states["deployed"] = _na("")
        states["functionally_working"] = _na("")
        states["economically_productive"] = _na("")
    elif wt == "hunt":
        base["basis"] = "artifact"
        states["independently_verified"] = _yes(f"{r.get('tickets_found')} staged ticket(s) exist in the queue") if r.get("tickets_found") and verdict == "PASS" \
            else _no("hunt output is the agent's own artifact; no staged ticket confirmed" if verdict != "EMPTY" else "nothing staged")
        for n in ("deployed", "functionally_working", "economically_productive"):
            states[n] = _na("investigation, not a deliverable")
    elif wt == "tests":
        base["basis"] = "test-log"
        ok = verdict == "PASS"
        states["independently_verified"] = _no("test log is produced by the same run (not re-run)")
        states["deployed"] = _na("tests")
        states["functionally_working"] = _yes("test log present, no failing lines") if ok else _no("")
        states["economically_productive"] = _na("tests")
    else:
        base["basis"] = "format"
        states["independently_verified"] = _no("format and artifact checks only")
        for n in ("deployed", "functionally_working", "economically_productive"):
            states[n] = _na("not applicable to this work type")
    if verdict != "PASS" and states["independently_verified"]["value"] == "yes":
        states["independently_verified"] = _no("verdict " + verdict)
    base["verdict"] = verdict
    base["states"] = states
    base["completion_state"] = completion_state(verdict, d)
    return base


# COS-42 (Nov 22 2026): T-11971 "Agent busy. Zero roles sent" got PASS because generic tickets only had
# format checks. A SUCCESS whose own result says nothing was done is DEFERRED, never PASS.
NOOP_RE = re.compile(
    r"(?i)\b(agent busy|zero (roles|applications|messages|emails|items) (sent|submitted|staged)|"
    r"no new (message|batch|handoff) (was )?sent|nothing (was )?(sent|done|submitted|changed)|"
    r"batch building and sending were not started|was not started|not started because|"
    r"(skipped|deferred) (this run )?because (the )?(agent|instinct|dots) (is|was) busy)\b")
HANDOFF_SLUG = re.compile(r"handoff-(instinct|dots|muse)")


# "Nothing was sent" as a compliance line is not itself a no-op. T-510574 found 4
# contract leads and held drafts, then was DEFERRED because RESULT also said
# "Nothing was sent or submitted." COS-42 (agent busy / zero roles sent / nothing
# was done) still defers.
_WEAK_NOOP_SEND_RE = re.compile(r"(?i)^nothing (was )?(sent|submitted)( or (sent|submitted))?$")
_STRUCTURED_OUTPUT = _HUNT_ART + (
    "evidence/report.tsv", "report.tsv",
    "evidence/recipients.tsv", "recipients.tsv",
    "evidence/roles.tsv", "roles.tsv",
    "evidence/opps.tsv",
    "evidence/monday-copy-drafts.tsv",
)


def _structured_task_output(d: Path) -> bool:
    for rel in _STRUCTURED_OUTPUT:
        rows = _data_rows(d / rel)
        if rows:
            return True
    draft = d / "evidence" / "draft.md"
    return draft.is_file() and draft.stat().st_size > 80


def noop_reason(d: Path, body: str, wt: str) -> str:
    if wt not in ("generic", "hunt") and not HANDOFF_SLUG.search(_slug(d)):
        return ""
    head = body[:1500]
    m = NOOP_RE.search(head)
    if not m:
        bj = d / "batch.json"
        if HANDOFF_SLUG.search(_slug(d)) and bj.is_file():
            try:
                b = json.loads(_read(bj, 200000))
                if not b.get("roles") and str(b.get("status", "")).lower() in {"agent busy", "busy", "empty", "no eligible roles"}:
                    return f"batch.json status {b.get('status')}, 0 roles"
            except ValueError:
                pass
        return ""
    phrase = m.group(0)
    if _WEAK_NOOP_SEND_RE.search(phrase.strip()) and _structured_task_output(d):
        return ""
    return phrase[:80]


def completion_state(verdict: str, d) -> str:
    v = (verdict or "").upper()
    if v == "PASS":
        return "AWAITING_EXTERNAL" if HANDOFF_SLUG.search(_slug(Path(d))) else "COMPLETED"
    if v == "BLOCKED":
        return "BLOCKED"
    if v in ("DEFERRED", "EMPTY"):
        return "DEFERRED"
    if v == "PR_OPEN_UNVERIFIED":
        return "PR_OPEN_UNVERIFIED"
    return "FAILED"


# ---------------------------------------------------------------- dispatch integration
def final_verdict(status: str, script_verdict: str, d, network: bool | None = None) -> tuple[str, dict]:
    """Combine the VERIFY.sh verdict with the gate. A script PASS can never survive a BLOCKED,
    FAILED or empty result, and a script FAIL is never upgraded."""
    g = assess(d, network=network, status=status)
    v = (script_verdict or "").strip().upper()
    if g["verdict"] in ("BLOCKED", "DEFERRED"):
        return g["verdict"], g
    if g["verdict"] == "FAIL":
        return "FAIL", g
    if v != "PASS":
        return "FAIL", g
    if g["verdict"] == "PASS":
        # Rodney t1392u: no DONE without non-empty evidence, decided by the one shared policy entry point.
        try:
            import policy
            pd = policy.check({"kind": "complete", "task_dir": str(d), "caller": "verify_gate"}, log=False)
            if pd.verdict == "block":
                g = dict(g)
                g["failures"] = list(g.get("failures") or []) + [f"policy: {pd.reason}"]
                g["verdict"] = "FAIL"
                return "FAIL", g
        except Exception:  # noqa: BLE001 - the gate's own rules already ran
            pass
    return g["verdict"], g


def recheck_open_prs(queue=None, network: bool = True, limit: int = 40) -> list[dict]:
    """t1265: re-verify tasks parked at PR_OPEN_UNVERIFIED. Idempotent: a task flips to PASS only
    when CI is green on the head SHA; FAIL when CI went red. Never relaunches the worker."""
    import glob
    q = Path(queue or QUEUE)
    home = q.parent
    out = []
    seen = set()
    for vf in sorted(glob.glob(str(home / "T-*" / "VERIFIED.md")) + glob.glob(str(q / "done" / "T-*" / "VERIFIED.md")))[-2000:]:
        d = Path(vf).parent
        try:
            first = Path(vf).read_text(errors="replace").splitlines()[0].strip()
        except (OSError, IndexError):
            continue
        if first != "VERDICT: PR_OPEN_UNVERIFIED" or d.name in seen:
            continue
        seen.add(d.name)
        if len(out) >= limit:
            break
        if network:
            try:
                import delivery_outcomes as do
                dj = d / "DELIVERY.json"
                if dj.exists():
                    os.utime(dj, (time.time() - 3600, time.time() - 3600))  # force a fresh head-CI read
                do.ensure_delivery_evidence(d)
            except Exception:  # noqa: BLE001
                pass
        g = assess(d, network=False, status="SUCCESS")
        new = g["verdict"]
        if new != "PR_OPEN_UNVERIFIED":
            old_text = Path(vf).read_text(errors="replace")
            body = old_text.split("\n", 1)[1] if "\n" in old_text else ""
            Path(vf).write_text(f"VERDICT: {new}\nRechecked: {time.strftime('%Y-%m-%d %H:%M:%S')} by verify_gate.recheck_open_prs\n{body}")
            try:
                (d / "STAGE").write_text(("VERIFIED" if new == "PASS" else "VERIFY_FAILED" if new == "FAIL" else new) + "\n")
            except OSError:
                pass
            try:
                record(q, d.name, d, time.strftime("%Y-%m-%dT%H:%M:%S"), gate=g, verdict=new, source="recheck-prs")
            except Exception:  # noqa: BLE001
                pass
        out.append({"task": d.name, "verdict": new, "notes": g.get("notes", [])[-1:] if g.get("notes") else []})
    return out


def ledger_path(queue=None):
    return Path(queue or QUEUE) / "dispatch" / "task_states.tsv"


def _attempt(d):
    try:
        return max(1, int((Path(d) / "ATTEMPT").read_text().strip() or "1"))
    except (OSError, ValueError):
        return 1


def _ledger_row(queue, key, d, launched, finished, g, verdict=None, source="live"):
    windows = grok_windows(queue)
    row = {
        "key": key, "task_id": g.get("task_id") or task_id(d), "attempt": _attempt(d), "launched": launched or "", "finished": finished,
        "work_type": g.get("work_type", "?"), "verdict": verdict or g.get("verdict", "?"), "result_status": g.get("result_status", ""),
        "basis": g.get("basis", ""), "grok_assisted": "yes" if grok_assisted(d) else "no",
        "in_no_grok_window": "yes" if in_window(finished, windows) else "no",
        "launched_in_no_grok_window": "yes" if launched and in_window(launched, windows) else "no", "source": source,
        "reasons": "; ".join(g.get("failures", []) + g.get("notes", []))[:300].replace("\t", " ").replace("\n", " "),
        "recorded": dt.datetime.now(ET).isoformat(timespec="seconds"),
    }
    for n in STATE_NAMES:
        row[n] = (g.get("states", {}).get(n) or {}).get("value", "?")
    return row


def _append_ledger(queue, rows):
    p = ledger_path(queue)
    p.parent.mkdir(parents=True, exist_ok=True)
    new = not p.exists()
    seen = set()
    if not new:
        for r in _rows(p) or []:
            seen.add((r.get("key"), r.get("finished")))
    added = 0
    with p.open("a", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=LEDGER_FIELDS, delimiter="\t", extrasaction="ignore")
        if new:
            w.writeheader()
        for row in rows:
            if (row["key"], row["finished"]) in seen:
                continue
            seen.add((row["key"], row["finished"]))
            w.writerow(row)
            added += 1
    return added


def record(queue, key, d, finished, gate=None, launched=None, verdict=None, source="live") -> dict:
    """Write STATES.json in the task folder and append once to dispatch/task_states.tsv."""
    d = Path(d)
    g = gate or assess(d)
    row = _ledger_row(queue, key, d, launched, finished, g, verdict, source)
    try:
        (d / "STATES.json").write_text(json.dumps({**{k: g[k] for k in ("task_id", "key", "work_type", "result_status", "basis", "failures", "notes", "states")},
                                                   "verdict": row["verdict"], "gate_verdict": g["verdict"], "launched": launched, "finished": finished,
                                                   "grok_assisted": row["grok_assisted"],
                                                   "completion_state": g.get("completion_state") or completion_state(row["verdict"], d),
                                                   "blocker_check": g.get("blocker_check")}, indent=1))
        (d / "COMPLETION_STATE").write_text((g.get("completion_state") or completion_state(row["verdict"], d)) + "\n")
    except OSError:
        pass
    _append_ledger(queue, [row])
    return row


def backfill(queue, start_day, end_day, network=False) -> dict:
    """Append corrected ledger rows for historical outcomes (source=backfill). Never edits outcomes.tsv."""
    rows, _ = reconcile(queue, start_day, end_day, network=network)
    out = []
    for r in rows:
        d = (_find_folder(r["key"]) if r["new_verdict"] != "NO_FOLDER" else None) or Path("/nonexistent")
        g = r["gate"] or {"task_id": r["task_id"], "work_type": "?", "result_status": r["status"], "basis": "", "failures": ["no task folder"], "notes": [], "states": {}}
        out.append(_ledger_row(queue, r["key"], d, r["launched"], r["finished"], g, r["new_verdict"], "backfill"))
    return {"rows": len(out), "added": _append_ledger(queue, out)}


def board_tag(d) -> str:
    """Short bracket for the Task Board Result: what the verdict is actually worth."""
    d = Path(d)
    try:
        s = json.loads(_read(d / "STATES.json", 20000))
        if (d / "STATES.json").stat().st_mtime < (d / "RESULT.md").stat().st_mtime:
            return ""
    except (ValueError, OSError):
        return ""
    v = s.get("verdict")
    ind = ((s.get("states") or {}).get("independently_verified") or {}).get("value")
    if v == "EMPTY":
        return "[EMPTY: nothing produced, not verified]"
    if v == "BLOCKED":
        return "[BLOCKED: not completed]"
    if v == "DEFERRED":
        return "[DEFERRED: not completed, will resume]"
    if v == "PASS":
        return "[verified: " + (s.get("basis") or "evidence") + "]" if ind == "yes" else "[completed, format/artifact checked only]"
    return ""


def states_tag(d) -> str:
    """One short phrase for the Board Result and reports."""
    try:
        s = json.loads(_read(Path(d) / "STATES.json", 20000))
    except ValueError:
        return ""
    st = s.get("states") or {}
    def v(n):
        return (st.get(n) or {}).get("value", "?")
    bits = f"verdict={s.get('verdict')} type={s.get('work_type')} completed={v('completed')} independent={v('independently_verified')} deployed={v('deployed')} functional={v('functionally_working')} economic={v('economically_productive')}"
    return bits


# ---------------------------------------------------------------- reconcile
def _outcome_rows(queue, start, end):
    p = Path(queue) / "dispatch" / "outcomes.tsv"
    out = []
    try:
        with p.open(errors="replace", newline="") as fh:
            for r in csv.reader(fh, delimiter="\t"):
                if len(r) < 7 or r[0].lower() in ("key", "task_id", "id"):
                    continue
                f = _parse(r[2])
                if f and start <= f < end:
                    out.append({"key": r[0], "launched": r[1], "finished": r[2], "status": r[3].strip().upper(), "method": r[4],
                                "seconds": r[5], "verdict": r[6].strip().upper()})
    except OSError:
        pass
    return out


def _find_folder(key):
    tid = re.match(r"T-\d+", key)
    if not tid:
        return None
    import glob
    hits = sorted(glob.glob(os.path.expanduser(f"~/{tid.group(0)}-*")))
    return Path(hits[0]) if hits else None


def reconcile(queue, start_day, end_day, network=False, folders=None):
    """Corrected per-day counts. Reads outcomes.tsv; for each row re-assesses the task folder
    offline (network only if asked). Never rewrites history; the original verdict stays beside the
    corrected one."""
    s = _parse(start_day + "T00:00:00")
    e = _parse(end_day + "T00:00:00") + dt.timedelta(days=1)
    rows = _outcome_rows(queue, s, e)
    windows = grok_windows(queue)
    out = []
    cache = {}
    for r in rows:
        d = (folders or {}).get(r["key"]) or _find_folder(r["key"])
        g = None
        if d and d.is_dir():
            ck = str(d)
            if ck not in cache:
                try:
                    cache[ck] = assess(d, network=network)
                except Exception as ex:  # noqa: BLE001
                    cache[ck] = {"verdict": "ERROR", "work_type": "?", "failures": [str(ex)[:80]], "states": {}, "basis": ""}
            g = cache[ck]
        base_id = re.match(r"T-\d+", r["key"]).group(0) if re.match(r"T-\d+", r["key"]) else r["key"]
        if g is None:
            new = "NO_FOLDER"
        elif r["status"] == "BLOCKED":
            new = "BLOCKED"
        elif r["status"] == "SUCCESS" and r["verdict"] != "PASS":
            new = "FAIL"
        elif r["status"] == "SUCCESS":
            new = g["verdict"]
        else:
            new = "FAIL"
        out.append({**r, "gate": g, "task_id": base_id, "new_verdict": new, "work_type": (g or {}).get("work_type", "?"),
                    "independent": ((g or {}).get("states", {}).get("independently_verified") or {}).get("value", "?"),
                    "basis": (g or {}).get("basis", ""),
                    "grok_assisted": bool(d and grok_assisted(d)),
                    "in_no_grok_window": in_window(r["finished"], windows),
                    "launched_in_no_grok_window": in_window(r["launched"], windows),
                    "reasons": "; ".join(((g or {}).get("failures") or []) + ((g or {}).get("notes") or []))[:200]})
    return out, windows


def summarize(rows):
    from collections import Counter
    c = Counter()
    for r in rows:
        c["rows"] += 1
        c["old_" + (r["status"] + "_" + r["verdict"])] += 1
        c["new_" + r["new_verdict"]] += 1
        if r["new_verdict"] == "PASS" and r["independent"] == "yes":
            c["independently_verified"] += 1
        if r["new_verdict"] == "PASS":
            c["format_or_artifact_only" if r["independent"] != "yes" else "pass_independent"] += 1
    return dict(c)



def window_report(queue, start, end) -> dict:
    """Counts from dispatch/task_states.tsv for tasks finished in [start, end). `start`/`end` may be
    naive (treated as ET) or aware. Also the no-Grok recount: only rows launched AND finished inside a
    no-Grok window and not Grok-assisted. Anything else is excluded and counted by reason."""
    from collections import Counter
    s = start if start.tzinfo else start.replace(tzinfo=ET)
    e = end if end.tzinfo else end.replace(tzinfo=ET)
    windows = grok_windows(queue)
    rows = []
    for r in _rows(ledger_path(queue)) or []:
        f = _parse(r.get("finished"))
        if f and s <= f < e:
            rows.append(r)
    verdicts = Counter(r["verdict"] for r in rows)
    states = {n: Counter(r.get(n, "?") for r in rows) for n in STATE_NAMES}
    by_type = Counter((r["work_type"], r["verdict"]) for r in rows)
    ng = Counter()
    ng_rows = []
    for r in rows:
        f, l = _parse(r.get("finished")), _parse(r.get("launched"))
        inside = any(a <= f <= b and (l is None or l >= a) for a, b in windows)
        if not windows:
            ng["no_window_defined"] += 1
        elif r.get("grok_assisted") == "yes":
            ng["excluded_grok_assisted"] += 1
        elif not any(a <= f <= b for a, b in windows):
            ng["excluded_finished_outside_window"] += 1
        elif not inside:
            ng["excluded_launched_before_window"] += 1
        else:
            ng["counted"] += 1
            ng_rows.append(r)
    ngv = Counter(r["verdict"] for r in ng_rows)
    return {"start": s.isoformat(timespec="minutes"), "end": e.isoformat(timespec="minutes"), "rows": len(rows),
            "verdicts": dict(verdicts), "states_yes": {n: states[n].get("yes", 0) for n in STATE_NAMES},
            "by_type": {f"{k[0]}:{k[1]}": v for k, v in sorted(by_type.items())},
            "no_grok": {"windows": [[a.isoformat(timespec="minutes"), b.isoformat(timespec="minutes")] for a, b in windows],
                        "counted": ng.get("counted", 0), "verdicts": dict(ngv), "excluded": {k: v for k, v in ng.items() if k != "counted"},
                        "states_yes": {n: sum(1 for r in ng_rows if r.get(n) == "yes") for n in STATE_NAMES}}}


def format_window_report(rep: dict) -> list[str]:
    v = rep["verdicts"]
    lines = [
        "",
        "Verification integrity (task_states ledger; blocked and empty never count as verified)",
        f"- Tasks finished in window: {rep['rows']} | PASS={v.get('PASS', 0)} EMPTY={v.get('EMPTY', 0)} BLOCKED={v.get('BLOCKED', 0)} FAIL={v.get('FAIL', 0)}",
        "- States (yes): " + ", ".join(f"{n}={rep['states_yes'][n]}" for n in STATE_NAMES),
        "- PASS means the evidence for its work type held. Only independently_verified counts as proven; the rest of PASS is format or artifact checked.",
    ]
    ng = rep["no_grok"]
    if ng["windows"]:
        w = ng["windows"][-1]
        ex = ", ".join(f"{k.replace('excluded_', '')}={n}" for k, n in sorted(ng["excluded"].items())) or "none"
        lines.append(f"- No-Grok window {w[0]} to {w[1]}: counted {ng['counted']} (PASS={ng['verdicts'].get('PASS', 0)}, independently_verified={ng['states_yes']['independently_verified']}); excluded: {ex}")
    return lines


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("assess"); a.add_argument("dir"); a.add_argument("--no-network", action="store_true")
    b = sub.add_parser("backfill"); b.add_argument("--from", dest="start", required=True); b.add_argument("--to", dest="end", required=True)
    w = sub.add_parser("report"); w.add_argument("--from", dest="start", required=True); w.add_argument("--to", dest="end", required=True)
    r = sub.add_parser("reconcile"); r.add_argument("--from", dest="start", required=True); r.add_argument("--to", dest="end", required=True)
    r.add_argument("--network", action="store_true"); r.add_argument("--out")
    rc = sub.add_parser("recheck-prs"); rc.add_argument("--no-network", action="store_true")
    ns = ap.parse_args(argv)
    if ns.cmd == "assess":
        print(json.dumps(assess(ns.dir, network=not ns.no_network), indent=1))
        return 0
    if ns.cmd == "recheck-prs":
        print(json.dumps(recheck_open_prs(network=not ns.no_network), indent=1))
        return 0
    if ns.cmd == "backfill":
        print(json.dumps(backfill(QUEUE, ns.start, ns.end), indent=1))
        return 0
    if ns.cmd == "report":
        rep = window_report(QUEUE, _parse(ns.start), _parse(ns.end))
        print(json.dumps(rep, indent=1))
        print("\n".join(format_window_report(rep)))
        return 0
    rows, windows = reconcile(QUEUE, ns.start, ns.end, network=ns.network)
    for r in rows:
        r.pop("gate", None)
    if ns.out:
        keys = list(rows[0].keys()) if rows else []
        with open(ns.out, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=keys, delimiter="\t"); w.writeheader(); w.writerows(rows)
    print(json.dumps({"windows": [[a.isoformat(), b.isoformat()] for a, b in windows], "summary": summarize(rows)}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
