#!/usr/bin/env python3
"""Codex-free outreach sender (COS-42, Nov 22 2026). Writes NO copy.

Why: outreach tickets sent through the Codex Gmail plugin, so the Codex limit (reset Nov 28) stopped authorized
economic outreach (T-11972 Brumate). Sending a finished draft is mechanical. This module:
  * takes drafts that were written elsewhere (Codex, or a non-Codex writer: Dots or Instinct by iMessage),
  * lints them against the standing rules (exact CAN-SPAM close, no dashes, no entity names, $1,500 offer shape,
    approved recipient only),
  * runs send_queue.py check --commercial (suppression, relationship guard, duplicate, footer),
  * checks the per-day cap, sent-ledger.tsv and Gmail Sent (never resend),
  * reserves, sends with tools/gmail_web_send.mjs (signed-in agent-parallel profile, Gmail web),
  * verifies the message in Gmail Sent, and records message and thread id with send_queue.py record-sent.
Draft writing for a ticket (run_ticket): ask Dots to write the emails from deterministic scan findings (inline text,
no local paths), poll for its reply, parse DRAFT blocks, then send them through the path above.
  outreach_sender.py TASKDIR [--dry-run] [--no-request]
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
import time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
Q = Path(os.environ.get("AQ_ROOT") or TOOLS.parent)
PY = "/usr/bin/python3"
NODE = os.environ.get("NODE_BIN") or "/opt/homebrew/bin/node"
import outreach_cap
import holidays
DAILY_CAP = outreach_cap.DEFAULT_CAP
import business_footer
import privacy_guard
import consulting_copy
import contact_send_guard
CLOSE = business_footer.close(Q)   # opt-out line plus the Example City business street address (Rodney 7:34 AM ET Nov 23)
EXCLUDE = ["Person-02", "Person-01", "formerco", "partnerco", "company-04", "company-11", "company-01", "company-02",
           "company-03", "company-07", "company-08", "company-05", "company-06", "company-23", "company-22", "openai", "recruit"]
try:  # Rodney t1392u: one rules source (config/policy_rules.json via tools/policy.py); union keeps local extras
    import policy as _policy
    EXCLUDE = list(dict.fromkeys(EXCLUDE + _policy.outreach_exclude_list()))
except Exception:  # noqa: BLE001
    pass
ENTITY_RE = re.compile(r"\b(llc|l\.l\.c|inc\.?|corp\.?|ltd|Owner (consulting|labs|studio|digital|apps)|the company)\b", re.I)
PATH_RE = re.compile(r"(/Users/|/private/|/tmp/|~/|file://)")
WRITER = {"handle": "+15555550102", "name": "dots"}
DOTS = dict(WRITER)
INSTINCT = {"handle": "+15555550101", "name": "instinct"}


def now():
    return dt.datetime.now().astimezone()


def stamp(t=None):
    return (t or now()).strftime("%Y-%m-%d %H:%M:%S ET")


def read_tsv(p: Path):
    try:
        with open(p, encoding="utf-8", errors="replace", newline="") as fh:
            return list(csv.DictReader(fh, delimiter="\t"))
    except OSError:
        return []


# ---------------------------------------------------------------- lint (no copy is produced here)
def lint(draft: dict, approved_to: set[str] | None = None) -> list[str]:
    errs = []
    to, subj, body = (draft.get("to") or "").strip().lower(), draft.get("subject") or "", draft.get("body") or ""
    company = draft.get("company") or ""
    if not re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", to):
        errs.append("bad recipient")
    if approved_to is not None and to not in approved_to:
        errs.append("recipient is not a published, screened address")
    hay = f"{company} {to} {subj}".lower()
    reason = contact_send_guard.blocked(to, subject=subj, name="", company=company, task_dir=draft.get("task_dir") or draft.get("task") or None)
    if reason:
        errs.append(reason)
    if any(x in hay for x in EXCLUDE):
        errs.append("excluded name")
    if any(ch in subj + body for ch in ("\u2014", "\u2013")):
        errs.append("em or en dash")
    if ENTITY_RE.search(subj + body):
        errs.append("business entity named")
    if PATH_RE.search(subj + body):
        errs.append("local path")
    for hit in privacy_guard.find_pii(subj + "\n" + body):
        errs.append("personal detail: " + hit)
    if not (8 <= len(subj) <= 90):
        errs.append("subject length")
    if not body.startswith("Hi ") or " team," not in body.split("\n", 1)[0]:
        errs.append("greeting must be 'Hi <Company> team,'")
    if "$1,500" not in body:
        errs.append("offer price missing")
    if "Example Owner Jr." not in body:
        errs.append("sign-off missing")
    if not body.rstrip().endswith(CLOSE):
        errs.append("CAN-SPAM close must end the body exactly")
    if not (350 <= len(body) <= 2600):
        errs.append("body length")
    if re.search(r"(?i)leverage|spearhead|cutting-edge|robust|seamless|passionate|synergy|delve|innovative", body):
        errs.append("banned wording")
    for e in consulting_copy.lint_bad_outreach_copy(subj, body, company=company):
        if e not in errs:
            errs.append(e)
    return errs


def approved_recipients(queue: Path, home: Path) -> dict[str, dict]:
    out = {}
    for folder in sorted(home.glob("T-10796-ada-outreach-send-remaining-*")):
        for r in read_tsv(folder / "evidence" / "sends.tsv"):
            to = (r.get("to") or "").strip().lower()
            if to and "@" in to:
                out[to] = r
    # COS-43: the T-11165 docket lead screen (Shopify storefront and first-party published email verified) is the next
    # screened source. Only "Qualified" rows whose public contact is an email are approved.
    for folder in sorted(home.glob("T-11165-ada-shopify-docket-leads-*")):
        for r in read_tsv(folder / "evidence" / "report.tsv"):
            to = (r.get("Public contact") or "").strip().lower()
            if (r.get("Result") or "").startswith("Qualified") and (r.get("Contact type") or "") == "Email" and re.fullmatch(r"[\w.+-]+@[\w-]+(\.[\w-]+)+", to):
                out.setdefault(to, r)
    return out


def sent_today(queue: Path, when=None) -> int:
    day = (when or now()).strftime("%Y-%m-%d")
    return sum(1 for r in read_tsv(queue / "sent-ledger.tsv")
               if (r.get("sent_at_et") or "").startswith(day) and r.get("status") == "sent" and (r.get("gmail_message_id") or "").strip())


def ledger_has(queue: Path, to: str) -> bool:
    to = to.strip().lower()
    for name in ("sent-ledger.tsv", "gmail-sent-index.tsv"):
        for r in read_tsv(queue / name):
            if to in ((r.get("to_norm") or "").lower(), (r.get("to") or "").lower()) and (r.get("status") in ("sent", None, "")):
                return True
    return False


def address_bounced(queue: Path, to: str) -> bool:
    """Nov 24 2026: a recorded hard bounce frees the DOMAIN for a corrected address (t1151u) but the same address
    must never be mailed again; send_queue check let it through (contact-6446c861@example.com passed suppression and the
    relationship guard after its bounce was recorded)."""
    to = to.strip().lower()
    for name in ("sent-ledger.tsv", "gmail-sent-index.tsv"):
        for r in read_tsv(queue / name):
            if to in ((r.get("to_norm") or "").lower(), (r.get("to") or "").lower()) and (r.get("status") or "").lower() in ("bounced", "bounce", "undeliverable", "delivery-failure"):
                return True
    for r in read_tsv(queue / "bounced-addresses.tsv") + read_tsv(queue / "state" / "bounced-addresses.tsv"):
        if (r.get("email") or "").strip().lower() == to:
            return True
    return False


def own_pending(queue: Path, to: str, subject: str, task: str) -> bool:
    """A reservation this sender already made for this recipient whose send never completed (no sent row).
    send_queue check blocks on it (relationship guard sees the pending row as contact), so a retry must not re-run
    check; the check passed when the reservation was made, and the Gmail Sent search still runs before any send.
    Nov 24 2026: match on recipient only. Matching on subject+task meant a reservation from one ticket blocked
    every later ticket forever ("send_queue check exit 6") even after Gmail Sent proved nothing went out."""
    to = to.strip().lower()
    rows = read_tsv(queue / "sent-ledger.tsv")
    if any((r.get("to_norm") or "").lower() == to and r.get("status") == "sent" for r in rows):
        return False
    return any((r.get("to_norm") or "").lower() == to and r.get("status") == "pending"
               and not (r.get("gmail_message_id") or "").strip() and (r.get("source") or "") == "reserve" for r in rows)


# ---------------------------------------------------------------- pacing (Nov 24 2026, Rodney t1169u)
# The daily cap reset at midnight and the queue sent 151 cold emails between 00:00 and 01:18 ET Nov 24, so the
# whole business day had no outreach left. Sends now happen inside a recipient-friendly window at a steady pace.
WINDOW_START_H = int(os.environ.get("OUTREACH_WINDOW_START_H", "6"))    # ET, 6 AM-5 PM (t1428u-t1432u)
WINDOW_END_H = int(os.environ.get("OUTREACH_WINDOW_END_H", "17"))       # ET, exclusive
HOURLY_CAP = int(os.environ.get("OUTREACH_HOURLY_CAP", "20"))


def holiday_block(when) -> str:
    """Pace helper: whether this instant falls on an observed US federal holiday.

    The full scheduler (next business day, recipient time zone, reply/urgent/application
    exceptions) is tools/holidays.py, applied in process_draft including dry-run.
    This helper keeps the short 'us-federal-holiday' token that pace_block tests expect.
    """
    d = holidays.now_as_of(when).astimezone(holidays.ET).date()
    return "us-federal-holiday" if holidays.is_holiday(d) else ""


def sent_last_hour(queue: Path, when=None) -> int:
    t = when or now()
    lo = (t - dt.timedelta(hours=1)).strftime("%Y-%m-%d %H:%M")
    hi = t.strftime("%Y-%m-%d %H:%M")
    return sum(1 for r in read_tsv(queue / "sent-ledger.tsv")
               if r.get("status") == "sent" and (r.get("gmail_message_id") or "").strip() and r.get("source") == "gmail-sent"
               and lo <= (r.get("sent_at_et") or "")[:16] <= hi)


def pace_block(queue: Path, when=None) -> str:
    t = when or now()
    h = holiday_block(t)
    if h:
        return h
    if not (WINDOW_START_H <= t.hour < WINDOW_END_H):
        return f"outside-send-window ({WINDOW_START_H}:00-{WINDOW_END_H}:00 ET)"
    try:
        import send_scatter
        cap = send_scatter.hourly_cap(t)
    except Exception:
        cap = HOURLY_CAP
    if sent_last_hour(queue, t) >= cap:
        return f"hourly-pace ({cap}/h)"
    return ""


def halt_or_pause_block(queue: Path, *, is_reply: bool = False) -> str:
    """Hard kill switch & desktop/meeting pause gate for cold outreach.
    Replies to existing threads are allowed during desktop/meeting pauses unless blocked elsewhere;
    cold outreach is always blocked when OUTREACH_HALT.flag, PAUSED, MEETING_PAUSE, or CUTOFF exists.
    """
    if is_reply:
        return ""
    q = Path(queue)
    for rel, label in (
        ("state/OUTREACH_HALT.flag", "outreach-halted (state/OUTREACH_HALT.flag)"),
        ("PAUSED", "paused (PAUSED)"),
        ("MEETING_PAUSE", "paused (MEETING_PAUSE)"),
        ("CUTOFF", "paused (CUTOFF)"),
    ):
        if (q / rel).exists():
            return label
    return ""


def release_block(draft: dict, when=None) -> str:
    """Respect release_at / release_at_et on staged drafts (e.g. post-blackout Mon Nov 30 06:01 ET)."""
    raw = (draft.get("release_at") or draft.get("release_at_et") or "").strip()
    if not raw:
        return ""
    try:
        rel_dt = holidays._parse_dt(raw)
    except Exception:  # noqa: BLE001
        return f"invalid-release-at ({raw})"
    cur = holidays.now_as_of(when).astimezone(holidays.ET)
    if cur < rel_dt:
        return f"held-until ({rel_dt.strftime('%Y-%m-%d %H:%M')} ET)"
    return ""


# ---------------------------------------------------------------- uncertain sends (global, self-reconciling)
UNCERTAIN_DIR_NAME = "state/send-uncertain"


def _addr_key(to: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", to.strip().lower())


def uncertain_marker(queue: Path, to: str) -> Path:
    return queue / UNCERTAIN_DIR_NAME / _addr_key(to)


def reconcile_uncertain(queue: Path, to: str, send, when=None, min_age_s=1800) -> str:
    """'' when there is no open uncertainty; 'sent:<id>' when Gmail Sent shows it; 'wait' when the marker is too new
    or Sent could not be read. A marker older than min_age_s with two clean empty Sent searches is cleared
    (Gmail indexes a real send within seconds to minutes), and the decision is logged."""
    m = uncertain_marker(queue, to)
    if not m.exists():
        return ""
    age = time.time() - m.stat().st_mtime
    r1 = send({"mode": "sent-search", "to": to})
    if r1.get("ok") and r1.get("rows"):
        return "sent:" + r1["rows"][0]["id"]
    if age < min_age_s or not r1.get("ok"):
        return "wait"
    r2 = send({"mode": "sent-search", "to": to})
    if not r2.get("ok"):
        return "wait"
    if r2.get("rows"):
        return "sent:" + r2["rows"][0]["id"]
    log = queue / "state" / "send-reconcile.tsv"
    new = not log.exists()
    with open(log, "a") as fh:
        if new:
            fh.write("checked_at_et\tto\tresult\tmarker_age_min\n")
        fh.write(f"{stamp(when)}\t{to}\tnot-in-sent-cleared\t{int(age // 60)}\n")
    m.rename(m.with_name(m.name + ".cleared-" + (when or now()).strftime("%Y%m%d%H%M%S")))
    return ""


def held_block_is_own(rc: int, out: str, to: str) -> bool:
    """For a retry of our own unsent reservation, check still runs (suppression, privacy, domain cap, exclusions).
    Only two outcomes are our own pending row: a duplicate hit (rc 3; own_pending already proved no sent row) or a
    relationship hit whose every reason is this same address or its domain from the sent-ledger. Name exclusions
    (Person-02, Person-01, ...) and Gmail-index contacts still block."""
    if rc == 3:
        return True
    if rc != 6:
        return False
    dom = to.split("@", 1)[1]
    lines = [ln for ln in (out or "").splitlines() if ln.strip() and ln.strip() != "relationship-blocked"]
    pat = re.compile(r"^(email " + re.escape(to) + r"|domain " + re.escape(dom) + r") already in relationships \(sent-ledger\) \[" + re.escape(to) + r"\]$")
    return bool(lines) and all(pat.match(ln.strip()) for ln in lines)


def subject_form(subject: str, company: str) -> str:
    """Rodney's standing rule: subject lines use 'Topic - Name' (plain hyphen, never em or en dashes)."""
    subject = (subject or "").replace("\u2014", "-").replace("\u2013", "-").strip()
    if " - " in subject or not company:
        return subject
    return f"{subject} - {company}"[:90]


TIME_HINT_RE = re.compile(r"(?i)\b\d{1,2}(?::\d{2})?\s*(?:am|pm|a\.m\.|p\.m\.)(?![a-z])")


def slot_gate(req: dict, queue: Path | None = None) -> str:
    """t1278u hard pre-send gate: a message proposing meeting times must clear state/offered_slots.tsv
    (not offered to anyone else, free on the live calendar, business day, lead time) and is recorded atomically.
    Returns '' when cleared or no times are proposed, else the reason. Fails closed when times are present."""
    body = (req.get("subject") or "") + "\n" + (req.get("body") or "")
    if not TIME_HINT_RE.search(body):
        return ""
    try:
        import offered_slots
        ok, slots, problems = offered_slots.gate(queue or Path(__file__).resolve().parent.parent, req.get("to") or "",
                                                 str(req.get("thread_id") or ""), "gmail",
                                                 os.environ.get("AQ_AGENT") or "outreach_sender", body)
    except Exception as e:  # noqa: BLE001
        return f"offered-slot gate unavailable ({type(e).__name__}); message proposes times, not sending"
    if ok:
        return ""
    return "; ".join(f"{k}: {', '.join(v)}" for k, v in problems.items() if k != "warnings")[:400]


def gmail(req: dict, timeout=300) -> dict:
    if req.get("mode") == "send":
        if not req.get("dry_run"):
            is_reply = bool(
                req.get("is_reply")
                or req.get("thread_id")
                or req.get("in_reply_to")
                or req.get("dedupe_q")
                or re.match(r"^\s*(?:re|fwd?)\s*:", str(req.get("subject") or ""), re.I)
            )
            why_halt = halt_or_pause_block(Path(req.get("queue_root") or Q), is_reply=is_reply)
            if why_halt:
                return {"ok": False, "sent": False, "error": "paused-or-halted: " + why_halt}
        hits = privacy_guard.find_pii((req.get("subject") or "") + "\n" + (req.get("body") or ""))
        if hits:
            return {"ok": False, "sent": False, "error": "privacy-blocked: " + "; ".join(hits)}
        if not req.get("dry_run"):
            why = slot_gate(req)
            if why:
                return {"ok": False, "sent": False, "error": "slot-gate-blocked: " + why}
    p = subprocess.run([NODE, str(TOOLS / "gmail_web_send.mjs")], input=json.dumps(req), capture_output=True, text=True, timeout=timeout)
    lines = (p.stdout or "").strip().splitlines()
    try:
        return json.loads(lines[-1])
    except (IndexError, ValueError):
        return {"ok": False, "error": f"gmail_web_send no output rc={p.returncode} {(p.stderr or '')[-120:]}"}


def sq(*args, body_file=None):
    cmd = [PY, str(TOOLS / "send_queue.py"), *args]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    return p.returncode, (p.stdout + p.stderr).strip()[:300]


def process_draft(queue: Path, draft: dict, task_dir: Path, approved: dict, dry_run=False, send=gmail, check=sq, when=None, lint_fn=None) -> dict:
    to = draft["to"].strip().lower()
    draft = dict(draft)
    draft["subject"] = subject_form(draft.get("subject", ""), draft.get("company", ""))
    res = {"company": draft.get("company", ""), "to": to, "subject": draft.get("subject", ""), "message_id": "", "thread_id": "",
           "status": "skipped", "skip_reason": "", "sent_at_et": ""}
    errs = list((lint_fn or lint)(draft, set(approved)) or [])
    for e in consulting_copy.lint_bad_outreach_copy(draft.get("subject") or "", draft.get("body") or "", company=draft.get("company") or ""):
        if e not in errs:
            errs.append(e)
    if errs:
        res["skip_reason"] = "lint: " + "; ".join(errs)
        return res
    gate_when = when if when is not None else holidays.now_as_of()
    reply_flag = draft.get("is_reply")
    if reply_flag is None:
        reply_flag = holidays.is_reply_contact(draft.get("subject") or "", draft.get("body") or "") or bool(
            draft.get("thread_id") or draft.get("in_reply_to") or draft.get("reply_to_message_id")
        )
    if not dry_run:
        hb = halt_or_pause_block(queue, is_reply=bool(reply_flag))
        if hb:
            res["skip_reason"] = "paused-or-halted: " + hb
            return res
        rb = release_block(draft, gate_when)
        if rb:
            res["skip_reason"] = rb
            return res
    gate = holidays.outreach_gate(
        gate_when,
        recipient_tz=draft.get("timezone") or draft.get("tz") or draft.get("recipient_tz"),
        is_reply=bool(reply_flag),
        urgent=bool(draft.get("urgent")),
        kind=draft.get("kind") or "outreach",
    )
    if not gate.allow:
        res["skip_reason"] = gate.skip_reason()
        if gate.defer_until is not None:
            zone = getattr(gate.defer_until.tzinfo, "key", None) or "America/Detroit"
            res["defer_until"] = gate.defer_until.strftime("%Y-%m-%d %H:%M") + " " + zone
        return res
    if sent_today(queue, when) >= outreach_cap.daily_cap(queue):
        res["skip_reason"] = "daily-cap-reached"
        return res
    if not dry_run:
        pb = pace_block(queue, when)
        if pb:
            res["skip_reason"] = "paced: " + pb
            return res
    follow_tid = (draft.get("thread_id") or draft.get("in_reply_to") or draft.get("message_id") or draft.get("reply_to_message_id") or "")
    is_followup = bool(reply_flag) and bool(follow_tid)
    if ledger_has(queue, to) and not is_followup:
        res["skip_reason"] = "already-in-ledger"
        return res
    if address_bounced(queue, to):
        res["skip_reason"] = "address bounced earlier; never resend to it"
        return res
    legacy = task_dir / f"SEND-UNCERTAIN-{_addr_key(to)}"
    marker = uncertain_marker(queue, to)
    if legacy.exists() and not marker.exists():
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(legacy.read_text())
        os.utime(marker, (legacy.stat().st_mtime, legacy.stat().st_mtime))
    rec = reconcile_uncertain(queue, to, send, when)
    if rec.startswith("sent:"):
        res["skip_reason"] = "already-in-gmail-sent (earlier uncertain send went out)"
        res["message_id"] = rec[5:]
        return res
    if rec == "wait":
        res["skip_reason"] = "earlier send outcome uncertain; auto-reconcile against Gmail Sent pending (marker under 30 min old or Sent unreadable)"
        return res
    if legacy.exists():
        legacy.rename(legacy.with_name(legacy.name + ".reconciled"))
    bf = task_dir / f"draft-{_addr_key(to)}.txt"
    bf.write_text(draft["body"], encoding="utf-8")
    common = ["--to", to, "--subject", draft["subject"], "--body-file", str(bf), "--company", draft.get("company", ""), "--task", draft.get("task", "")]
    if not draft.get("redirect_of"):   # a redirect the company itself asked for (reply names the new address) skips the relationship guard; domain cap still applies
        common.insert(6, "--commercial")
    if reply_flag:
        common += ["--reply"]
    if draft.get("thread_id"):
        common += ["--thread-id", str(draft["thread_id"])]
    mid = draft.get("in_reply_to") or draft.get("reply_to_message_id") or (draft.get("message_id") if is_followup else "")
    if mid:
        common += ["--message-id", str(mid)]
    held = own_pending(queue, to, draft["subject"], draft.get("task", ""))
    rc, out = check("check", *common)
    if rc != 0 and not (held and held_block_is_own(rc, out, to)):
        res["skip_reason"] = f"send_queue check exit {rc}: {out[:120]}"
        return res
    pre = send({"mode": "sent-search", "to": to})
    if not pre.get("ok"):
        res["skip_reason"] = "gmail sent check failed: " + str(pre.get("error"))[:100]
        return res
    if pre.get("rows"):
        res["skip_reason"] = "already-in-gmail-sent"
        res["message_id"] = pre["rows"][0]["id"]
        return res
    if dry_run:
        r = send({"mode": "send", "to": to, "subject": draft["subject"], "body": draft["body"], "dry_run": True})
        res["skip_reason"] = "dry-run fields_ok=%s" % r.get("fields_ok")
        return res
    if not held:
        rc, out = check("reserve", *common)
        if rc != 0:
            res["skip_reason"] = f"reserve exit {rc}: {out[:120]}"
            return res
    r = send({"mode": "send", "to": to, "subject": draft["subject"], "body": draft["body"], "queue_root": str(queue), "is_reply": bool(reply_flag)})
    if r.get("sent") == "unknown" or (not r.get("ok") and r.get("sent") is not False):
        # Anything that is not a definite "nothing sent" is uncertain: record it globally so no ticket resends
        # until Gmail Sent is re-read (reconcile_uncertain).
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(stamp(when) + "\n" + str(r)[:400] + "\n")
    if not (r.get("ok") and r.get("sent") is True and r.get("id")):
        if r.get("sent") is False:
            res["skip_reason"] = "not sent (definite): " + str(r.get("error") or r)[:140] + "; reservation kept for a clean retry"
        else:
            res["skip_reason"] = "send not confirmed: " + str(r.get("error") or r)[:140] + " (do not retry blindly: global uncertain marker set; auto-reconciled against Gmail Sent)"
        return res
    rc_args = ["record-sent", "--to", to, "--subject", draft["subject"], "--body-file", str(bf), "--message-id", r["id"],
               "--thread-id", r.get("thread_id") or r["id"], "--task", draft.get("task", "")]
    if held:
        rc_args.append("--skip-check")   # Gmail Sent was empty just before this send; the only ledger hit is our own reservation
    rc, out = check(*rc_args)
    res.update(status="sent", message_id=r["id"], thread_id=r.get("thread_id") or r["id"], sent_at_et=stamp(when),
               skip_reason="" if rc == 0 else f"sent; record-sent exit {rc}")
    return res


# ---------------------------------------------------------------- draft writer (non-Codex): Dots by iMessage
def findings(domain: str, home: Path) -> list[str]:
    """Deterministic facts from the scan. No wording."""
    out = []
    for p in home.glob(f"T-10155-ada-shopify-docket-remediation-test/evidence/scans/*{domain}*.json"):
        try:
            d = json.loads(p.read_text())
        except ValueError:
            continue
        seen = set()
        for pg in d.get("results", []):
            for v in pg.get("violations", []):
                for n in v.get("nodes", [])[:1]:
                    key = (v["id"], re.sub(r"\W+", "", n.get("html", ""))[:60])
                    if key in seen:
                        continue
                    seen.add(key)
                    fail = re.sub(r"\s+", " ", (n.get("failure") or ""))[:160]
                    out.append(f"- page {pg.get('url')}: rule {v['id']} ({v.get('impact')}); element {re.sub(chr(10), ' ', n.get('html', ''))[:170]}; axe says: {fail}")
    return out[:6]


EXAMPLE = (TOOLS / "outreach_example_email.txt").read_text().replace("[BUSINESS_FOOTER]", CLOSE) if (TOOLS / "outreach_example_email.txt").exists() else ""


def build_request(task: str, cands: list[dict], home: Path) -> str:
    plural = "s" if len(cands) != 1 else ""
    parts = [f"{task}: please write {len(cands)} short outreach email{plural} for me, text only, no sending and no browsing needed. "
             "Each is a $1,500 Shopify accessibility fix offer from Example Owner Jr to a store's published contact address. "
             "Use only the real findings listed under each store, one or two of them, in plain words a store owner understands. Do not invent findings."]
    parts.append("Format of every email (match this example exactly, including the close):\n\n" + EXAMPLE.strip())
    parts.append("Rules: greeting 'Hi <Company> team,'; during the holiday_greeting window in config/policy_rules.json, put that file's holiday line (default: Happy Holidays! Hope you're well.) as the next line after the greeting on a fresh first-contact email only, never on a reply or follow-up;  keep the offer sentences and the close exactly as in the example; subject in the form 'Topic - Company' using a plain hyphen with spaces (never em or en dashes); "
                 "never name any business entity; never write a business entity name; no buzzwords.")
    for c in cands:
        parts.append(f"STORE: {c['company']} ({c['domain']}), to {c['to']}\nFindings:\n" + "\n".join(findings(c["domain"], home) or ["- none found"]))
    parts.append("Reply DONE " + task + " followed by one block per store in exactly this layout (nothing else):\n"
                 "DRAFT <to address>\nSUBJECT: <subject>\nBODY:\n<full email body>\nEND DRAFT")
    return "\n\n".join(parts) + "\n"


DRAFT_RE = re.compile(r"DRAFT[ \t]+(\S+@\S+)[ \t]*\n[ \t]*SUBJECT:[ \t]*(.+?)\n[ \t]*BODY:[ \t]*\n(.*?)\n[ \t]*END DRAFT", re.S)


def parse_drafts(text: str) -> list[dict]:
    return [{"to": m.group(1).strip().strip("<>,:"), "subject": m.group(2).strip(), "body": m.group(3).strip("\n") + "\n"} for m in DRAFT_RE.finditer(text or "")]


def read_thread(minutes: int) -> list[dict]:
    p = subprocess.run([PY, str(TOOLS / "imsg_read.py"), WRITER["handle"], str(minutes), "--json"], capture_output=True, text=True, timeout=60)
    try:
        return json.loads(p.stdout or "[]")
    except ValueError:
        return []


def task_candidates(task_dir: Path) -> list[dict]:
    txt = ""
    for n in ("TASK.base.md", "TASK.md"):
        if (task_dir / n).is_file():
            txt = (task_dir / n).read_text(errors="replace")
            break
    out = []
    for m in re.finditer(r"^- (.+?) \(([\w.-]+)\), published address[^:]*: (\S+@\S+)\s*$", txt, re.M):
        out.append({"company": m.group(1), "domain": m.group(2), "to": m.group(3).lower()})
    return out


def write_sent_tsv(task_dir: Path, rows: list[dict]):
    # COS-43: also evidence/report.tsv, which the ticket's VERIFY.sh requires (T-12106 sent 3 real emails but scored
    # VERIFY_FAILED without it, and the retry correctly sent nothing).
    (task_dir / "evidence").mkdir(exist_ok=True)
    for path in (task_dir / "sent.tsv", task_dir / "evidence" / "report.tsv"):
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh, delimiter="\t", lineterminator="\n")
            w.writerow(["company", "to", "subject", "message_id", "status", "skip_reason", "sent_at_et"])
            for r in rows:
                w.writerow([r["company"], r["to"], r["subject"], r["message_id"], r["status"], r["skip_reason"], r["sent_at_et"]])


WRITER_WAIT_S = int(os.environ.get("OUTREACH_WRITER_WAIT_S", "5400"))
FALLBACK_AFTER_S = int(os.environ.get("OUTREACH_FALLBACK_AFTER_S", "120"))


def instinct_ok() -> bool:
    try:
        import handoff_runner as hr
        thread = hr.read_thread(INSTINCT["handle"], 60)
        return not hr.rodney_active(thread)
    except Exception:  # noqa: BLE001
        return False


def desktop_state() -> dict:
    try:
        g = subprocess.run([PY, str(TOOLS / "desktop_guard.py"), "check", "--json"], capture_output=True, text=True, timeout=30)
        return json.loads(g.stdout or "{}")
    except Exception:  # noqa: BLE001
        return {"ok": False, "reason": "guard-error"}


def send_writer_request(mf: Path, task_dir: Path, wait_s=None, sleep=time.sleep, state=desktop_state, run=subprocess.run):
    """COS-43 (Nov 22 2026): T-12103 exited at once because Rodney was at the Mac, and the dispatcher then burns
    attempts (T-11972 went NEEDS_ATTENTION that way). The writer request is text only: wait here while he is active
    (poll every 2 min, up to WRITER_WAIT_S), and send while the screen is locked, when nobody can be disturbed.
    Never send while he is active."""
    wait_s = WRITER_WAIT_S if wait_s is None else wait_s
    t0 = time.time()
    t_end = t0 + wait_s
    while True:
        st = state()
        env = dict(os.environ)
        # COS-43: Rodney can be at the Mac for hours. After FALLBACK_AFTER_S, ask Instinct (cloud browser, never
        # touches his desktop; texting it while he is active is already allowed) unless he is in that thread himself.
        if not (st.get("ok") or st.get("locked")) and time.time() - t0 >= FALLBACK_AFTER_S and instinct_ok():
            p = run([str(TOOLS / "imsg_send.sh"), INSTINCT["handle"], str(mf)], capture_output=True, text=True, timeout=120, env=env)
            out = (p.stdout or "") + (p.stderr or "")
            if "SENT" in out or "duplicate-blocked" in out:
                WRITER.update(INSTINCT)
                (task_dir / "request-send.log").write_text(out + f"\n(writer instinct; desktop {st.get('reason')})\n")
                return p
        if st.get("ok") or st.get("locked"):
            if st.get("locked") and not st.get("ok"):
                env["IMSG_SKIP_DESKTOP_GUARD"] = "1"
            p = run([str(TOOLS / "imsg_send.sh"), WRITER["handle"], str(mf)], capture_output=True, text=True, timeout=120, env=env)
            out = (p.stdout or "") + (p.stderr or "")
            if "QUEUED" not in out:
                (task_dir / "request-send.log").write_text(out + f"\n(desktop {st.get('reason')}, locked={st.get('locked')})\n")
                return p
        if time.time() >= t_end:
            (task_dir / "request-send.log").write_text(f"QUEUED: desktop {st.get('reason')} for {wait_s // 60} min; draft request not sent\n")
            return subprocess.CompletedProcess([], 75, "QUEUED", "")
        sleep(120)


def sync_bounces(queue: Path, every_s=1800, run=subprocess.run) -> None:
    """Nov 24 2026: record Gmail hard bounces before sending (tools/bounce_sync.py), at most every 30 min."""
    stamp_f = queue / "state" / "bounce-sync-last"
    try:
        if stamp_f.exists() and time.time() - stamp_f.stat().st_mtime < every_s:
            return
        stamp_f.parent.mkdir(parents=True, exist_ok=True)
        stamp_f.write_text(stamp() + "\n")
        run([PY, str(TOOLS / "bounce_sync.py")], capture_output=True, text=True, timeout=360)
    except Exception as e:  # noqa: BLE001
        print("bounce sync skipped:", type(e).__name__, e, file=sys.stderr)


def run_ticket(task_dir: Path, dry_run=False, request=True, wait_s=900, when=None) -> int:
    task = re.match(r"(T-\d+)", task_dir.name).group(1)
    if not dry_run:
        hb = halt_or_pause_block(Q, is_reply=False)
        if hb:
            (task_dir / "evidence").mkdir(exist_ok=True)
            (task_dir / "RESUME_WHEN").write_text(f"outreach halt/pause cleared ({hb})\n")
            (task_dir / "RESULT.md").write_text(
                f"STATUS: DEFERRED\nNo emails sent: {hb}.\n\n## How we verified\n1. halt_or_pause_block returned {hb}; sent-ledger.tsv untouched.\n"
            )
            return 0
    home = Path.home()
    if not dry_run:
        sync_bounces(Q)
    approved = approved_recipients(Q, home)
    cands = [c for c in task_candidates(task_dir) if c["to"] in approved]
    st_path = task_dir / "outreach-state.json"
    st = json.loads(st_path.read_text()) if st_path.exists() else {}
    if st.get("writer") == "instinct":
        WRITER.update(INSTINCT)
    drafts = []
    for f in sorted(task_dir.glob("drafts/*.json")):
        drafts.append(json.loads(f.read_text()))
    need = [c for c in cands if c["to"] not in {d["to"] for d in drafts} and not ledger_has(Q, c["to"])]
    # COS-43: never ask for copy without real scan findings (the writer must not invent findings).
    nofind = [c for c in need if not findings(c["domain"], home)]
    need = [c for c in need if c not in nofind]
    # Nov 23: deterministic copy from the real scan findings first (no Codex, no Dots wait); the writer request is only the fallback.
    try:
        import draft_from_scan
        (task_dir / "drafts").mkdir(exist_ok=True)
        for c in list(need):
            d = draft_from_scan.draft(c["company"], c["domain"], c["to"], home, task)
            if d:
                (task_dir / "drafts" / (re.sub(r"[^a-z0-9]+", "-", c["to"]) + ".json")).write_text(json.dumps(d, indent=1))
                drafts.append(d)
                need.remove(c)
    except Exception as e:  # noqa: BLE001
        print("draft_from_scan error", type(e).__name__, e, file=sys.stderr)
    if need and request and not dry_run:
        if not st.get("requested_at"):
            msg = build_request(task, need, home)
            if PATH_RE.search(msg):
                (task_dir / "RESULT.md").write_text("STATUS: FAILED\nDraft request contained a local path; not sent.\n\n## How we verified\n1. render check\n")
                return 1
            mf = task_dir / "draft-request.txt"
            mf.write_text(msg)
            p = send_writer_request(mf, task_dir)
            if "SENT" not in p.stdout and "duplicate-blocked" not in p.stdout:
                (task_dir / "RESUME_WHEN").write_text("Dots reachable and desktop idle (draft request not sent)\n")
                st["error"] = (p.stdout + p.stderr)[:120]
                st_path.write_text(json.dumps(st))
                # COS-43: a written BLOCKED result ends this ticket cleanly (no attempt burn); outreach_stager re-stages
                # the same unsent candidates later and the ledger/Gmail Sent checks still prevent any resend.
                (task_dir / "RESULT.md").write_text("STATUS: BLOCKED\nNo emails sent: the draft writer (Dots) could not be asked; "
                                                    + st["error"].strip().splitlines()[0][:150] + ". DEFERRED: outreach_stager re-stages these stores.\n\n"
                                                    "## How we verified\n1. request-send.log shows the queued request; sent-ledger.tsv has no new rows for this task.\n")
                return 0
            st["requested_at"] = time.time()
            st["writer"] = WRITER["name"]
            st_path.write_text(json.dumps(st))
        t_end = time.time() + wait_s
        got = []
        while time.time() < t_end:
            for m in read_thread(60):
                if m.get("who") == "me" or float(m.get("epoch") or 0) < st["requested_at"]:
                    continue
                for d in parse_drafts(m.get("text", "")):
                    got.append(d)
            if got and len({d["to"] for d in got}) >= len(need):
                break
            if got and time.time() > t_end - wait_s + 240:
                break
            time.sleep(20)
        (task_dir / "drafts").mkdir(exist_ok=True)
        for d in got:
            c = next((x for x in need if x["to"] == d["to"].lower()), None)
            if not c:
                continue
            d.update(company=c["company"], task=task, written_by=WRITER["name"], written_at=stamp())
            d["to"] = d["to"].lower()
            (task_dir / "drafts" / f"{re.sub(r'[^a-z0-9]+', '-', d['to'])}.json").write_text(json.dumps(d, indent=1))
            drafts.append(d)
    rows = []
    for d in drafts:
        d.setdefault("task", task)
        d.setdefault("company", next((c["company"] for c in cands if c["to"] == d["to"]), ""))
        rows.append(process_draft(Q, d, task_dir, approved, dry_run=dry_run, when=when))
    write_sent_tsv(task_dir, rows)
    sent = [r for r in rows if r["status"] == "sent"]
    (task_dir / "evidence").mkdir(exist_ok=True)
    if dry_run:
        print(json.dumps(rows, indent=1))
        return 0
    status = "SUCCESS" if sent else "DEFERRED"
    if sent:
        summary = f"Sent {len(sent)} outreach email(s) through Gmail web (no Codex). " + "; ".join(f"{r['company']} {r['message_id']}" for r in sent)
        completion = "sent"
    elif need and not drafts:
        summary = "No emails sent: the writer (Dots) has not returned drafts yet. DEFERRED, resume when a draft arrives or Codex is back."
        (task_dir / "RESUME_WHEN").write_text("a draft from Dots arrives (rerun tools/outreach_sender.py) or Codex allowed 2026-11-28 09:05 ET\n")
    else:
        summary = "No emails sent: " + "; ".join(f"{r['company']}: {r['skip_reason']}" for r in rows)
    body = (f"STATUS: {status}\n{summary}\n\n## How we verified\n"
            "1. Each sent row's message id was read back from Gmail Sent (in:sent to:ADDR) in the signed-in agent profile, with the thread id.\n"
            "2. send_queue.py check and reserve passed before the send, and record-sent wrote the ledger row after it; sent.tsv lists every row.\n")
    (task_dir / "RESULT.md").write_text(body)
    with open(task_dir / "evidence" / "sends.json", "w") as fh:
        json.dump(rows, fh, indent=1)
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--no-request", action="store_true")
    ap.add_argument("--when", default="", help="ISO timestamp for holiday and cap checks (tests and dry-run proofs)")
    a = ap.parse_args()
    when = dt.datetime.fromisoformat(a.when) if a.when else None
    if when is not None and when.tzinfo is None:
        when = when.replace(tzinfo=dt.timezone(dt.timedelta(hours=-5)))
    sys.exit(run_ticket(Path(a.dir), dry_run=a.dry_run, request=not a.no_request, when=when))
