#!/usr/bin/env python3
"""Automatic pre-send gate for scheduled outreach (Rodney t1444u, Nov 26 2026).

Runs in the existing send_queue check/reserve path. Never sends mail. Failures
return a category and a reason so the row can stay held. Checks:

  recipient       valid address; Person-02 / Person-01 / FormerCo /
                  PartnerCo blocked; active-interview list and Company-11 held;
                  Person-61 may appear in BCC only
  personalization real greeting name; concrete mutual reason; no AI/recap opener;
                  fresh-thread holiday opener is Hey/Hi/Hello [name], then
                  'Happy Holidays! Hope you're well.' (canonical form is Hey);
                  follow-ups must not use that line; subject is 'Topic - Name';
                  no em or en dashes
  duplicates      one queued/held/sent email per person per calendar day ET
  privacy         no street address, phone, birth date, business entity, protected product, or
                  local file paths
  deliverability  sender auth for Gmail (no live DNS in tests); link count;
                  obvious spam words; bounced addresses

copy_gate / policy quality scoring stays in send_queue.preflight_policy.
This module is model-free and does not touch the network during tests.
"""
from __future__ import annotations

import os
import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")

# Exit codes already used by send_queue.py
EXIT_DUP = 3
EXIT_SUPPRESSION = 5
EXIT_PRIVACY = 7
EXIT_COPY = 14
EXIT_CONTACT = 15

ALWAYS_BLOCK_NAMES = ("Person-02", "Person-01")
ALWAYS_BLOCK_ORGS = ("formerco", "partnerco")
INTERVIEW_DOMAINS = (
    "nestcompany-04.com", "usecompany-04.com", "company-01.com", "company-01.io",
    "company-02.com", "company-03.com", "company-05homeschool.com", "company-06.com",
    "company-07.com", "company-08health.com", "company-09studios.xyz", "company-09studios.com",
    "company-10.co", "company-11.com",
)
INTERVIEW_NEEDLES = (
    "company-01", "company-03", "company-03", "nestcompany-04", "usecompany-04",
    "company-05homeschool", "company-06", "company-07", "company-08 health", "company-08health",
    "company-09 studios", "company-09studios", "company-10", "company-11", "company-11",
)
# "company-02" and "company-04" and "company-08" are too easy to false-positive in prose;
# those are caught via domains and the existing contact_send_guard.
BCC_ONLY_NAMES = ("person-61",)
BCC_ONLY_LOCALS = ("person-61",)

EMAIL_RE = re.compile(r"^[^@\s,<>]+@[^@\s,<>]+\.[A-Za-z]{2,}$")
EM_DASH_RE = re.compile(r"[\u2013\u2014\u2212]")
SUBJECT_RE = re.compile(r"^.+ - .+$")
HEY_RE = re.compile(r"^(?:Hey|Hi|Hello) ([^,\n]+),\s*$")
HOLIDAY_LINE = "Happy Holidays! Hope you're well."
AI_OPENER_RE = re.compile(
    r"(your post on .{0,80} caught my eye|"
    r"i came across your (?:post|profile|work)|"
    r"i['’]ve been following your|"
    r"i hope this (?:email|message) finds you|"
    r"i wanted to reach out because|"
    r"i['’]m reaching out because|"
    r"as an? (?:ai|artificial intelligence))",
    re.I,
)
PHONE_RE = re.compile(r"\b(?:\+?1[-.\s]?)?(?:\(?\d{3}\)?[-.\s]?)\d{3}[-.\s]?\d{4}\b")
ADDR_RE = re.compile(
    r"\b\d{1,6}\s+[A-Za-z0-9.'-]+\s+(Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|"
    r"Boulevard|Blvd\.?|Drive|Dr\.?|Lane|Ln\.?|Way|Court|Ct\.?|Circle|Cir\.?)\b",
    re.I,
)
DOB_RE = re.compile(r"\b(?:date of birth|\bDOB\b|born\s+on\b)\b", re.I)
LLC_RE = re.compile(r"\bLLC\b|ExampleProduct|ExampleProduct", re.I)
PATH_RE = re.compile(
    r"(?:/Users/[^\s]+|~/[A-Za-z0-9_\-./]+|/home/[^\s]+|[A-Za-z]:\\[^\s]+|/workspace/[^\s]+)"
)
URL_RE = re.compile(r"https?://[^\s<>]+", re.I)
SPAM_RE = re.compile(
    r"\b(act now|limited time only|make money fast|guaranteed income|"
    r"dear friend|you have been selected|this is not spam|click here now)\b",
    re.I,
)
FOLLOWUP_RE = re.compile(r"follow[ -]?up", re.I)
CONTINUATION_RE = re.compile(
    r"^\s*(following (?:up on|my) earlier (?:note|email|message)|"
    r"as (?:i|we) (?:mentioned|wrote|said)(?: earlier| above| before)?|"
    r"just following up|"
    r"please disregard my (?:earlier |previous |prior )?note)\b",
    re.I | re.M,
)
NO_AUTO_RELEASE_RE = re.compile(
    r"no send authorized|drafts only|manual-release|wait for reply|"
    r"same-person second email|presend-gate",
    re.I,
)
MAX_LINKS = 4
GMAIL_DOMAINS = {"gmail.com", "googlemail.com"}


def _norm(text: str) -> str:
    return (text or "").replace("\u2019", "'").replace("\u2018", "'")


def recipients(value: str) -> list[str]:
    out = []
    for part in re.split(r"[,\s]+", value or ""):
        part = part.strip().strip("<>").lower()
        if part and "@" in part:
            out.append(part)
    return out


def _hay(*parts: str) -> str:
    return " ".join(p or "" for p in parts).lower()


def _is_followup(subject: str = "", task: str = "", body: str = "",
                 reply: bool = False, thread_id: str = "") -> bool:
    if reply or (thread_id or "").strip():
        return True
    if re.match(r"(?i)^\s*(re|fwd?):", subject or ""):
        return True
    if FOLLOWUP_RE.search(subject or "") or FOLLOWUP_RE.search(task or ""):
        return True
    first_para = "\n".join((body or "").splitlines()[:8])
    if CONTINUATION_RE.search(first_para):
        return True
    return False


def _day_key(value: str, when: datetime | None) -> str:
    text = (value or "").strip()
    if text:
        return text[:10]
    if when is not None:
        dt = when if when.tzinfo else when.replace(tzinfo=ET)
        return dt.astimezone(ET).strftime("%Y-%m-%d")
    return ""


def check_sender_auth(from_addr: str = "owner@example.com") -> list[str]:
    """Gmail is known to publish SPF, DKIM and DMARC. No live DNS in tests."""
    addr = (from_addr or "").strip().lower()
    domain = addr.rsplit("@", 1)[-1] if "@" in addr else addr
    if domain in GMAIL_DOMAINS or domain == "":
        # Verified from public records on Nov 26 2026: v=spf1 redirect=_spf.google.com,
        # DKIM present, DMARC v=DMARC1; p=none.
        return []
    if os.environ.get("AQ_TEST_NO_IMSG") or os.environ.get("PYTHONDONTWRITEBYTECODE"):
        return [f"sender domain {domain} is not a known authenticated mailbox (gmail.com)"]
    return [f"sender domain {domain} is not gmail.com; live SPF/DKIM was not re-checked"]


def no_auto_release(hold_reason: str = "", resume_condition: str = "") -> bool:
    return bool(NO_AUTO_RELEASE_RE.search(f"{hold_reason} {resume_condition}"))


def evaluate(
    *,
    to: str,
    subject: str,
    body: str | None,
    task: str = "",
    cc: str = "",
    bcc: str = "",
    name: str = "",
    company: str = "",
    reply: bool = False,
    thread_id: str = "",
    when: datetime | None = None,
    from_addr: str = "owner@example.com",
    queue_rows: list[dict[str, str]] | None = None,
    hold_rows: list[dict[str, str]] | None = None,
    ledger_rows: list[dict[str, str]] | None = None,
    self_key: tuple[str, str, str] | None = None,
) -> dict[str, Any]:
    """Return {passed, fails, reasons, exit_code}. exit_code is 0 when passed."""
    body = body or ""
    subject = subject or ""
    fails: dict[str, list[str]] = {
        "recipient": [],
        "personalization": [],
        "duplicates": [],
        "privacy": [],
        "deliverability": [],
    }
    addrs = recipients(to)
    cc_addrs = recipients(cc)
    bcc_addrs = recipients(bcc)
    hay = _hay(to, cc, subject, body, name, company, task)
    text = subject + "\n" + body

    # --- recipient ---
    if not addrs:
        fails["recipient"].append("missing or invalid recipient address")
    for addr in addrs:
        if not EMAIL_RE.match(addr):
            fails["recipient"].append(f"invalid address {addr}")
        domain = addr.rsplit("@", 1)[-1]
        if domain in INTERVIEW_DOMAINS:
            fails["recipient"].append(f"active-interview or held company domain {domain}")
        local = addr.split("@")[0]
        if local == "person-61" or "person-61" in addr:
            fails["recipient"].append(f"Person-61 must be BCC only, not To ({addr})")
    for addr in cc_addrs:
        if addr.split("@")[0] == "person-61" or "person-61" in addr:
            fails["recipient"].append(f"Person-61 must be BCC only, not CC ({addr})")
    for person in ALWAYS_BLOCK_NAMES + BCC_ONLY_NAMES:
        # BCC-only names in To/CC already flagged; also catch display names.
        if person in hay and person != "person-61":
            fails["recipient"].append(f"blocked recipient {person}")
        if person == "person-61" and person in _hay(to, cc, name):
            if not any("person-61" in a or "person-61" in a for a in addrs + cc_addrs):
                fails["recipient"].append("Person-61 must be BCC only")
    for org in ALWAYS_BLOCK_ORGS:
        if re.search(rf"\b{re.escape(org)}\b", hay):
            fails["recipient"].append(f"blocked organization {org}")
    for needle in INTERVIEW_NEEDLES:
        if needle in hay:
            fails["recipient"].append(f"active-interview or held company ({needle})")

    # --- personalization ---
    if EM_DASH_RE.search(text):
        fails["personalization"].append("em or en dash in subject or body")
    first_line = (body.strip().splitlines() or [""])[0].strip()
    follow = _is_followup(subject, task, body, reply, thread_id)
    if not follow:
        if not SUBJECT_RE.match(subject) or " – " in subject or " — " in subject:
            fails["personalization"].append("subject is not 'Topic - Name'")
    official = _norm(HOLIDAY_LINE)
    has_hol = official in _norm(body)
    if follow and has_hol:
        fails["personalization"].append("holiday greeting must not appear on a follow-up")
    if not follow:
        if not has_hol:
            fails["personalization"].append("fresh thread is missing the holiday greeting line")
        if not HEY_RE.match(first_line):
            fails["personalization"].append(
                f"fresh thread must open with 'Hey/Hi/Hello [name],' (got {first_line!r})"
            )
        elif has_hol:
            lines = body.splitlines()
            # holiday line must be the next non-empty line
            j = 1
            while j < len(lines) and lines[j].strip() == "":
                j += 1
            if j >= len(lines) or _norm(lines[j]) != official:
                fails["personalization"].append(
                    "holiday greeting must be the next line after the Hey/Hi/Hello greeting"
                )
        m = HEY_RE.match(first_line)
        if m and m.group(1).strip().lower() in {"there", "team", "all", "friend"}:
            # Allowed for a genuinely generic inbox; flag when the To looks like a person.
            if addrs and all(a.split("@")[0] not in {
                "info", "hello", "partners", "partnerships", "affiliates", "marketing",
                "influencers", "creator", "social", "team", "support", "rfp",
                "communications", "administration", "procurement", "purchase",
            } for a in addrs):
                fails["personalization"].append(
                    f"greeting uses a generic name ({m.group(1)}) for a person address"
                )
    # concrete mutual reason: first-touch only; replies can be short.
    compact = re.sub(r"\s+", " ", body).strip()
    if not follow and len(compact) < 80:
        fails["personalization"].append("body is too short to state a concrete mutual reason")
    if AI_OPENER_RE.search(body):
        fails["personalization"].append("AI-sounding or recap opener")

    # --- duplicates: one per person per day in the outgoing set ---
    send_day = _day_key("", when) if when is not None else ""
    key = self_key or ("", to, subject)
    peers: list[str] = []
    seen_addrs = set(addrs)
    for source, rows in (("queue", queue_rows or []), ("holds", hold_rows or []), ("ledger", ledger_rows or [])):
        # A threaded reply to mail already sent may go out the same day.
        # Two still-unsent queue/hold rows to the same person the same day may not.
        if source == "ledger" and (reply or (thread_id or "").strip()):
            continue
        for row in rows:
            status = (row.get("status") or "").strip().lower()
            if status in {"superseded", "cancelled", "failed", "bounced", "bounce", "undeliverable"}:
                continue
            other_to = row.get("to") or ""
            overlap = seen_addrs & set(recipients(other_to))
            if not overlap:
                continue
            other_key = ((row.get("task") or "").strip(), other_to, row.get("subject") or "")
            if self_key and other_key == self_key:
                continue
            # same subject+task+to is the same row (queue and holds often both list it)
            if (row.get("task") or "").strip() == (task or "").strip() and (row.get("subject") or "") == subject and set(recipients(other_to)) == seen_addrs:
                continue
            row_day = _day_key(row.get("send_at_et") or row.get("sent_at_et") or "", None)
            if send_day and row_day and row_day != send_day:
                continue
            row_time = row.get("send_at_et") or row.get("sent_at_et") or ""
            # Keep the earlier email; only the later one on the same day is the duplicate.
            if send_day and when is not None and row_time:
                peer_dt = row_time
                self_dt = when.strftime("%Y-%m-%d %H:%M") if hasattr(when, "strftime") else str(when)
                if self_dt < peer_dt[:16]:
                    continue
            peers.append(f"{source} {row_time} {other_to} {row.get('subject') or ''}")
    if peers:
        fails["duplicates"].append("same-person second email the same day: " + peers[0][:180])

    # bounced in ledger
    for row in (ledger_rows or []):
        status = (row.get("status") or "").strip().lower()
        if status in {"bounced", "bounce", "undeliverable", "delivery-failure"}:
            if seen_addrs & set(recipients(row.get("to") or row.get("to_norm") or "")):
                fails["deliverability"].append("bounced address; do not resend")

    # --- privacy ---
    if PHONE_RE.search(text):
        fails["privacy"].append("phone-like number in subject or body")
    if ADDR_RE.search(text):
        fails["privacy"].append("street address in subject or body")
    if DOB_RE.search(text):
        fails["privacy"].append("birth date in subject or body")
    if LLC_RE.search(text):
        fails["privacy"].append("names a protected business entity")
    if PATH_RE.search(text):
        fails["privacy"].append("contains a local file path")

    # --- deliverability ---
    links = URL_RE.findall(body)
    if len(links) > MAX_LINKS:
        fails["deliverability"].append(f"too many links ({len(links)})")
    if SPAM_RE.search(text):
        fails["deliverability"].append("spam-like wording")
    fails["deliverability"].extend(check_sender_auth(from_addr))

    # drop empty cats
    fails = {k: v for k, v in fails.items() if v}
    exit_code = 0
    if fails.get("recipient"):
        exit_code = EXIT_CONTACT
    elif fails.get("duplicates"):
        exit_code = EXIT_DUP
    elif fails.get("privacy"):
        exit_code = EXIT_PRIVACY
    elif fails.get("deliverability") and any("bounced" in x for x in fails["deliverability"]):
        exit_code = EXIT_SUPPRESSION
    elif fails:
        exit_code = EXIT_COPY
    reasons = [f"{cat}: {item}" for cat, items in fails.items() for item in items]
    hard_cats = {"recipient", "privacy", "duplicates"}
    hard_reasons = [f"{cat}: {item}" for cat, items in fails.items() for item in items
                    if cat in hard_cats or (cat == "deliverability" and "bounced" in item)]
    return {
        "passed": not fails,
        "fails": fails,
        "reasons": reasons,
        "hard_reasons": hard_reasons,
        "exit_code": exit_code,
        "followup": follow,
    }


def format_reasons(result: dict[str, Any]) -> str:
    return "; ".join(result.get("reasons") or []) or "presend-gate failed"
