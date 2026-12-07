"""Track email reply SLA so inbound mail is answered within 24 hours.

Rodney (Nov 24, 2026, t1180u): the same 24-hour rule as LinkedIn, applied to
email. People who email him back (replies to our outreach, recruiters,
opportunities, people who contacted him) should not be left hanging. Replies
do not need to be instant, but we should be responsive within 24 hours.

This checker reads Gmail inbound and Sent snapshots (tools/econ_refresh.py
and gmail-sent-index.tsv). It flags threads where their message is last and
older than about 20 hours, writes a tracking tab, and drafts a short reply.

It does not send mail. Recruiter threads are drafts for Rodney (DraftExternalMessage
card). Investor, Company-04, and active-interview threads go to Rodney first.
Economic outreach replies may be sent later under standing permission.
Never contact Person-02, Person-01, FormerCo, or PartnerCo.

Holiday rule: new outreach is deferred on US federal holidays; replies to
people who contacted us still go out.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import re
import sys
from collections import defaultdict
from pathlib import Path
from zoneinfo import ZoneInfo

import holidays

ET = ZoneInfo("America/Detroit")
SLA_WARN_HOURS = 20
SLA_LIMIT_HOURS = 24
# t1916u: recruiter / investor / interview / warm-intro / personal threads surface to Rodney after 2 h, not 20 h
# (Company-09's take-home timing ask sat 9 h unflagged; Company-12's "ready now" got no surfacing at all).
FAST_FLAG_HOURS = 2.0
FAST_FLAG_KINDS = {"recruiter", "investor", "warm-intro", "personal", "excluded"}
LEDGER_TSV = "email-reply-sla.tsv"
SNIPPETS_FILE = "email-sla-snippets.json"
CALENDAR_FILE = "email-sla-calendar.json"
MEETINGS_TSV = "MEETINGS.tsv"
LINKEDIN_LEDGER = "linkedin-reply-sla.tsv"
# Cold inbound older than this, with no prior send and no live ask, is stale.
STALE_COLD_HOURS = 21 * 24
# Anything older than this is stale unless it is still an active opportunity.
STALE_HARD_HOURS = 30 * 24
COS_REPORT = "dispatch/email-sla-for-cos.md"
SHEET_STATE_KEY = "email-replies-tab"
SHEET_TAB = "Email Replies"
BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"
SHEET_GID = 903930597

ME_EMAILS = {
    "owner@example.com",
    "me",
}
ME_NAMES = {"me", "rodney Owner", "rodney Owner jr"}

ACTIVE_INTERVIEW_COMPANIES = {
    "company-11",
    "company-01",
    "company-02",
    "company-03",
    "company-03",
    "company-04",
    "company-05",
    "company-06",
    "company-07",
    # t1916u: full active-interview list from Rodney's standing rules (draft card, never auto-send)
    "company-13",
    "company-14",
    "getcompany-14",
    "company-12",
    "getcompany-12",
    "company-18",
    "company-19",
    "company-10",
    "company-20",
    "company-09 studios",
    "company-09studios",
    "company-08 health",
    "joincompany-08",
}
EXCLUDED_COMPANIES = ACTIVE_INTERVIEW_COMPANIES | {
    "formerco",
    "partnerco",
    "company-08",
    "company-08 health",
}
UNRELATED_ORG_PHRASES = ("formerco ftc", "sunset ventures")
EXCLUDED_PEOPLE = {
    "Person-02",
    "Person-01",
}
EXCLUDED_DOMAINS = {
    "company-11.com",
    "company-01.com",
    "company-02.auto",
    "company-02.com",
    "company-03.com",
    "nestcompany-04.com",
    "usecompany-04.com",
    "company-04.com",
    "company-05tutor.com",
    "company-05.com",
    "company-06.com",
    "company-07.com",
    "partnerco.com",
    # t1818u: "formerco.com" removed. It is FormerCo FTC (Person-50's CCs), not Person-54's FormerCo.
    "joincompany-08.com",
}

INVESTOR_RE = re.compile(
    r"\b(investor|investors|funding|venture|ventures|capital|year-end update|"
    r"path forward|catch up|catching up|partnership opportunity|founding partnership)\b",
    re.I,
)
INVESTOR_DOMAINS = re.compile(
    r"(\.vc$|ventures\.|capital\.|Person-54\.com$|acquisconsulting\.com$)",
    re.I,
)
RECRUITER_RE = re.compile(
    r"\b(recruiter|recruiting|talent partner|talent acquisition|hiring|"
    r"job opening|open role|opportunity|opportunities|application link|"
    r"interview request|founding engineer role|engineering opportunities|"
    r"thank you for applying|applied to|application to)\b",
    re.I,
)
RECRUITER_DOMAINS = re.compile(
    r"(careers@|recruiting@|talent@|jobs@|hiring@|.+\.breezy-mail\.com$|"
    r"candidatelabs\.com$|dayonepartners\.io$|company-12-careers\.com$|"
    r"hellorealign\.com$|jobconnect)",
    re.I,
)
TRANSACTIONAL_SUBJ = re.compile(
    r"(shipping confirmation|order confirmation|your receipt|payment received|"
    r"delivery update|password|verify your|verification code|security code|"
    r"security alert|sign-in|signin|two-step|2-step|multifactor|access code|"
    r"use code |login to |new login|invoice #|tracking number|"
    r"package delivered|subscription|newsletter|unsubscribe|"
    r"monthly statement|account statement|reset your|"
    r"we have received your application|application to .+ received|"
    r"webinar submission|user activation|request received|"
    r"we.re catching up|no longer with |out of office|"
    r"confirm your email|welcome to |we've received your message|"
    r"thank you for your message|"
    r"thank you for reaching out)",
    re.I,
)
TRANSACTIONAL_EMAIL = re.compile(
    r"(noreply|no-reply|no_reply|notifications?@|mailer-daemon|postmaster|"
    r"bounce@|newsletter@|news@|updates@|security@|system@|notification@)",
    re.I,
)
TRANSACTIONAL_DOMAIN = re.compile(
    r"(updates\.linear\.app|email\.meta\.com|vercel\.com|"
    r"verification\.perpay\.com|recruiting\.uhg\.com|"
    r"lockheedmartin\.vssend\.com|stripe\.com|techfrontrow\.com|"
    r"arenacommerce\.com|apple\.com|amazon\.com|giftingunlimited\.com|"
    r"mail\.toolfolio\.com|shipboard\.live|zendesk\.com)$",
    re.I,
)
SPAM_SUBJ = re.compile(
    r"(pharmaceutical|painkiller|carisprodol|worldwide shipping|"
    r"featured slot|webinx)",
    re.I,
)
PERSONAL_RE = re.compile(
    r"(publicstorage|public storage|payment extension|account \d)",
    re.I,
)

LEDGER_FIELDS = [
    "person",
    "email",
    "company",
    "kind",
    "subject",
    "last_from_them",
    "our_last_reply",
    "waiting_hours",
    "owner",
    "status",
    "route",
    "escalated_at",
    "thread_id",
    "proposed_reply",
    "notes",
]

SHEET_HEADER = [
    "Person",
    "Email",
    "Company",
    "Kind",
    "Subject",
    "Last reply from them",
    "Our last reply",
    "Waiting hours",
    "Owner",
    "Status",
    "Route",
    "Escalated at",
    "Thread id",
    "Proposed reply",
    "Notes",
]

_GMAIL_DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%d %H:%M",
    "%a, %b %d, %Y, %I:%M %p",
    "%a, %b %d, %Y, %I:%M:%S %p",
)
_DT_BITS = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?")


def now_et(when: dt.datetime | None = None) -> dt.datetime:
    if when is None:
        return dt.datetime.now(ET)
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone(ET)


def format_stamp(when: dt.datetime | None) -> str:
    if when is None:
        return ""
    return now_et(when).strftime("%Y-%m-%d %H:%M:%S ET")


def parse_gmail_date(text: str) -> dt.datetime | None:
    raw = re.sub(r"[\u202f\u00a0]", " ", text or "").replace(" ET", "").strip()
    if not raw:
        return None
    for fmt in _GMAIL_DATE_FORMATS:
        try:
            return dt.datetime.strptime(raw, fmt).replace(tzinfo=ET)
        except ValueError:
            continue
    match = _DT_BITS.search(raw)
    if not match:
        return None
    year, month, day, hour, minute, second = (int(part or 0) for part in match.groups())
    return dt.datetime(year, month, day, hour, minute, second, tzinfo=ET)


def parse_stamp(text: str) -> dt.datetime | None:
    return parse_gmail_date(text)


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("\t", " ")).strip()


def normalize(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def hours_waiting(
    last_from_them: str,
    our_last_reply: str,
    now: dt.datetime | None = None,
) -> float | None:
    theirs = parse_stamp(last_from_them)
    if theirs is None:
        return None
    ours = parse_stamp(our_last_reply)
    if ours is not None and ours >= theirs:
        return 0.0
    hours = (now_et(now) - theirs).total_seconds() / 3600.0
    return max(0.0, round(hours, 1))


def is_me_sender(sender: dict) -> bool:
    email = (sender.get("email") or "").strip().lower()
    name = (sender.get("name") or "").strip().lower()
    return email in ME_EMAILS or name in ME_NAMES


def other_senders(row: dict) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for sender in row.get("senders") or []:
        if is_me_sender(sender):
            continue
        key = (sender.get("email") or "").strip().lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(sender)
    return out


def company_from_email(email: str) -> str:
    domain = (email or "").split("@")[-1].lower()
    if not domain or domain in {"gmail.com", "outlook.com", "yahoo.com", "hotmail.com", "icloud.com"}:
        return ""
    base = domain.split(".")[0]
    special = {
        "company-11": "Company-11",
        "joincompany-08": "Company-08 Health",
        "nestcompany-04": "Company-04",
        "usecompany-04": "Company-04",
        "company-05tutor": "Company-05",
        "company-02": "Company-02",
        "dayonepartners": "Day One Partners",
        "company-12-careers": "Company-12",
        "candidatelabs": "Candidate Labs",
        "Person-54": "Person-54",
        "company-21capital": "Company-21 Capital",
        "company-22": "COMPANY-22",
        "company-23": "COMPANY-23 Ventures",
        "hellorealign": "ReAlign",
    }
    if base in special:
        return special[base]
    return base.replace("-", " ").title()


def exclusion_reason(person: str = "", email: str = "", company: str = "", subject: str = "") -> str:
    domain = (email or "").split("@")[-1].lower()
    blob_email = email
    if "formerco" in domain and not domain.endswith("Person-54.com"):
        blob_email = (email or "").split("@")[0]  # t1818u: formerco.com (FormerCo FTC) is not Rodney's FormerCo
    blob = normalize(f"{person} {blob_email} {company} {subject}")
    for phrase in UNRELATED_ORG_PHRASES:  # t1818u: unrelated orgs that share a no-go word
        blob = blob.replace(phrase, " ")
    domain = (email or "").split("@")[-1].lower()
    if "person-02" in blob and "person-02" in blob:
        return "Person-02 is never contacted"
    if "person-01" in blob and "person-01" in blob:
        return "Person-01 is on the no-go list"
    if domain in EXCLUDED_DOMAINS or any(name in blob for name in EXCLUDED_COMPANIES):
        if "partnerco" in blob or domain.endswith("partnerco.com"):
            return "FormerCo/PartnerCo is on the no-go list"
        if "formerco" in blob:
            return "FormerCo/PartnerCo is on the no-go list"
        if "company-04" in blob or "company-04" in domain:
            return "Company-04 goes to Rodney first"
        return "active-interview or excluded company; goes to Rodney first"
    return ""


AUTO_ACK_LOCAL = re.compile(
    r"^(support|help|hello|hi|care|customerservice|customer|customercare|"
    r"affiliate|affiliates|marketing|info|team|noreply)@",
    re.I,
)
CALENDAR_SUBJ = re.compile(r"invitation from an unknown sender|calendar invitation", re.I)
JOB_TITLE_RE = re.compile(
    r"\b((senior|staff|principal|lead|sr\.?|senior/lead)\s+)?(software engineer|full-stack|"
    r"backend engineer|frontend engineer|mobile engineer|ai engineer|engineering manager)\b",
    re.I,
)
QUICK_ACK_MINUTES = 5

# t1818u (Dec 1 2026): Perpay offered a financial hardship program on Nov 27 ("confirm acceptance within 48 hours",
# ticket #159841461) and it lapsed. The subject ("...welcome to Perpay...") matched TRANSACTIONAL_SUBJ, the sender is a
# role inbox (hello@), and the snapshot only kept the Company-01 "Waiting on you" status card, so the thread was dropped
# before any SLA check. Rodney: "next time, don't drop the ball." Time-sensitive creditor / hardship offers and support
# tickets waiting on Rodney now bypass the transactional and role-inbox filters and escalate to Rodney immediately.
FINANCIAL_RE = re.compile(
    r"\b(hardship|forbearance|deferment|deferral|payment (pause|plan|arrangement|relief)|reduced payment|"
    r"settlement offer|past due|delinquen\w*|collections?|card (has been )?suspended|minimum payment|"
    r"fees? and interest|interest waived|waiv\w+ (any )?fees)\b",
    re.I,
)
DEADLINE_RE = re.compile(
    r"\b(within \d+\s*(business\s+)?(hours?|days?)|\d+[- ]hours?|expir(es|ed|ing|ation)|deadline|"
    r"respond by|reply by|accept(ance)? by|confirm (your )?acceptance|offer (is )?valid (until|through)|"
    r"final notice|time[- ]sensitive|last day to)\b",
    re.I,
)
TICKET_WAITING_RE = re.compile(r"(ticket\W.{0,80}waiting on you|waiting on you.{0,80}ticket|"
                               r"waiting on you\W+we need more information)", re.I | re.S)
OTP_SUBJ_RE = re.compile(r"verification code|security code|one-time code|sign-in code|login code|passcode", re.I)


def deadline_offer_reason(subject: str, text: str) -> str:
    """Return a reason when a thread carries a time-sensitive financial offer or a support ticket waiting on Rodney."""
    if OTP_SUBJ_RE.search(subject or ""):
        return ""
    blob = f"{subject or ''} {text or ''}"
    if FINANCIAL_RE.search(blob) and DEADLINE_RE.search(blob):
        return "time-sensitive creditor/hardship offer with a deadline"
    if TICKET_WAITING_RE.search(blob):
        return "support ticket is waiting on Rodney (offer or request may expire)"
    return ""


def is_transactional(subject: str, email: str) -> bool:
    domain = (email or "").split("@")[-1].lower()
    subj = subject or ""
    if TRANSACTIONAL_SUBJ.search(subj):
        return True
    if re.search(r"thank you for applying", subj, re.I) and not re.match(r"^\s*re\s*:", subj, re.I):
        return True
    if TRANSACTIONAL_EMAIL.search(email or ""):
        return True
    if TRANSACTIONAL_DOMAIN.search(domain):
        return True
    if SPAM_SUBJ.search(subj):
        return True
    return False


def is_quick_auto_ack(them: dt.datetime | None, ours: dt.datetime | None, email: str, snippet: str = "") -> bool:
    """t1916u: Aluseg's founder answered from hello@ 4 min after our send ("Yes ... please go ahead and send it
    over") and was dropped as an auto-ack for 7 days. A fast reply with a human ask is not an auto-ack."""
    if them is None or ours is None:
        return False
    if snippet and ASK_RE.search(snippet) and not AUTO_BODY_RE.search(snippet):
        return False
    delta = (them - ours).total_seconds() / 60.0
    if delta < 0 or delta > QUICK_ACK_MINUTES:
        return False
    return bool(AUTO_ACK_LOCAL.search((email or "").strip()))


DECLINE_RE = re.compile(
    r"(not (to )?move forward|not the best fit|no need to book a call|"
    r"proceed with other candidates|no thanks|we have decided not to|"
    r"cannot provide our services)",
    re.I,
)
NO_ASK_RE = re.compile(
    r"(i('?ll| will) let you know|will connect you when|posted!|"
    r"rent has already been paid|do not offer payment plans|"
    r"your answers are complete|next payment will be due)",
    re.I,
)
AUTO_BODY_RE = re.compile(
    r"(we('?ve| have) received your|will follow up shortly|"
    r"expect to hear back within|aim to respond|"
    r"if we determine you to be a fit|fill out the form|"
    r"complet(?:e|ed) your application|only handles customer inquiries|"
    r"required for your software feature page)",
    re.I,
)
ASK_RE = re.compile(
    r"(\?|could you|can you|please (clarify|provide|share|send)|"
    r"need updated|before (proceeding|moving forward) we ask|"
    r"would you|let me know if|go ahead and send|send (it|it over|over|me|us|the plan|an invite|a calendar|the invite)|"
    r"interested in (seeing|learning|hearing|talking|chatting)|either (one )?works|send (over )?(a |an )?(invite|link|times)|"
    r"what times|when (are|is) (you|a good)|let'?s (do|find|set|schedule|chat|talk))",
    re.I,
)


def latest_snippet(tid: str, inbound: dict, snippets: dict | None = None) -> str:
    for key in ("latest_body", "snippet", "body", "text"):
        value = (inbound.get(key) or "").strip()
        if value:
            return value
    if snippets and tid in snippets:
        value = snippets[tid]
        if isinstance(value, dict):
            return (value.get("latest_body") or value.get("snippet") or "").strip()
        return str(value).strip()
    return ""


def load_snippets(queue: Path | None) -> dict:
    if not queue:
        return {}
    data = load_json(queue / SNIPPETS_FILE, {}) or {}
    return data if isinstance(data, dict) else {}


def load_calendar_events(queue: Path | None) -> list[dict]:
    events: list[dict] = []
    if not queue:
        return events
    raw = load_json(queue / CALENDAR_FILE, []) or []
    if isinstance(raw, list):
        events.extend(raw)
    # t1919u: the live Google Calendar feed (tools/calendar_refresh.py) carries summaries; use it too.
    busy = load_json(queue / "state" / "calendar-busy.json", {}) or {}
    for ev in (busy.get("busy") if isinstance(busy, dict) else None) or []:
        if isinstance(ev, dict) and ev.get("start"):
            events.append({"start": ev.get("start"), "end": ev.get("end") or "", "summary": ev.get("summary") or "",
                           "attendees": ev.get("attendees") or "", "status": ev.get("status") or ""})
    meetings = queue / MEETINGS_TSV
    if meetings.is_file():
        import csv as _csv
        # Nov 24 2026 7:35 PM ET: MEETINGS.tsv opens with '#' comment lines, so DictReader took the first comment
        # as the header and every row's keys were wrong (start/end never read). Skip comments; read start_iso/end_iso.
        with meetings.open(encoding="utf-8", newline="") as fh:
            lines = [ln for ln in fh if ln.strip() and not ln.lstrip().startswith("#")]
            for rec in _csv.DictReader(lines, delimiter="	"):
                events.append({
                    "start": rec.get("start_iso") or rec.get("start") or rec.get("start_et") or (list(rec.values())[0] if rec else ""),
                    "end": rec.get("end_iso") or rec.get("end") or rec.get("end_et") or "",
                    "summary": rec.get("summary") or rec.get("title") or (list(rec.values())[2] if len(rec) > 2 else ""),
                    "attendees": rec.get("attendees") or "",
                })
    return events


def calendar_handled(person: str, email: str, company: str, events: list[dict], after: dt.datetime | None = None) -> str:
    """after = their latest message time. t1916u: an event that started BEFORE their message cannot answer it
    (Company-12 "I'm ready now" after the 8:45 AM call, Company-13 "next steps" after the intro call were hidden)."""
    email_l = (email or "").strip().lower()
    person_n = normalize(person)
    company_n = normalize(company)
    for ev in events:
        # t1919u: a canceled or declined meeting does not answer anyone (MEETINGS.tsv marks them in the title).
        if re.search(r"\b(CANCELL?ED|DECLINED_BY_GUEST|DECLINED)\b|^\s*(canceled|cancelled)\b", str(ev.get("summary") or "")) \
                or str(ev.get("status") or "").lower() == "cancelled":
            continue
        if after is not None:
            try:
                start = dt.datetime.fromisoformat(str(ev.get("start") or "").replace("Z", "+00:00"))
                if start.tzinfo is None:
                    start = start.replace(tzinfo=ET)
                if start < after:
                    continue
            except ValueError:
                pass
        blob = normalize(
            f"{ev.get('summary') or ''} {ev.get('attendees') or ''} {ev.get('company') or ''}"
        )
        attendees = normalize(ev.get("attendees") or "")
        if email_l and (email_l in (ev.get("attendees") or "").lower() or email_l in (ev.get("summary") or "").lower()):
            return f"calendar event: {ev.get('summary') or ev.get('start') or 'matched'}"
        # COS-224: a bare first name never matches (Person-09 was hidden by "Person-43" on the calendar).
        if person_n and len(person_n) > 3 and len(person_n.split()) >= 2 and person_n in blob:
            return f"calendar event: {ev.get('summary') or ev.get('start') or 'matched'}"
        # First and last name tokens
        tokens = [tok for tok in person_n.split() if len(tok) > 2]
        if len(tokens) >= 2 and all(tok in blob for tok in tokens):
            return f"calendar event: {ev.get('summary') or ev.get('start') or 'matched'}"
        if company_n and company_n not in {"gmail", "recruiter"} and len(company_n) > 3 and company_n in blob:
            return f"calendar event: {ev.get('summary') or ev.get('start') or 'matched'}"
        if attendees and email_l and email_l.split("@")[0] in attendees and email_l.split("@")[-1].split(".")[0] in blob:
            return f"calendar event: {ev.get('summary') or ev.get('start') or 'matched'}"
    return ""


def load_linkedin_handled(queue: Path | None) -> list[dict]:
    rows = []
    if not queue:
        return rows
    path = queue / LINKEDIN_LEDGER
    if not path.is_file():
        return rows
    import csv as _csv
    with path.open(encoding="utf-8", newline="") as fh:
        for rec in _csv.DictReader(fh, delimiter="	"):
            rows.append(rec)
    return rows


def other_channel_handled(person: str, email: str, company: str, li_rows: list[dict]) -> str:
    person_n = normalize(person)
    company_n = normalize(company)
    tokens = [tok for tok in person_n.split() if len(tok) > 2]
    for rec in li_rows:
        status = (rec.get("status") or "").strip()
        other = normalize(rec.get("person") or "")
        other_co = normalize(rec.get("company") or "")
        if not other:
            continue
        other_tokens = [tok for tok in other.split() if len(tok) > 2]
        if other == person_n or (len(tokens) >= 2 and all(tok in other for tok in tokens)):
            same_person = True
        elif len(tokens) == 1 and other_tokens and tokens[0] == other_tokens[0]:
            # First name only: require the same company so "Person-71" does not
            # match a different Person-71 already answered on LinkedIn.
            same_person = bool(company_n and other_co and (company_n in other_co or other_co in company_n))
        else:
            same_person = False
        if not same_person:
            continue
        same_co = (not company_n or not other_co or company_n in other_co or other_co in company_n)
        if not same_co:
            continue
        notes = (rec.get("notes") or "").lower()
        if status in {"replied", "excluded"} or "already" in notes or "scheduled" in notes or "call already" in notes:
            return f"already handled on LinkedIn ({status or 'logged'})"
    return ""


SPAM_BODY_RE = re.compile(
    r"(career connector|job connect|write back yes if you.?d take an interview|"
    r"select executive and leadership opportunities)",
    re.I,
)

def body_skip_reason(snippet: str) -> str:
    text = snippet or ""
    if not text:
        return ""
    if DECLINE_RE.search(text):
        return "declined or closed in the latest message"
    if SPAM_BODY_RE.search(text):
        return "generic spam or spray outreach"
    has_ask = bool(ASK_RE.search(text))
    if AUTO_BODY_RE.search(text) and not has_ask:
        return "automated or transactional latest message"
    if not has_ask:
        return "no outstanding ask in the latest message"
    return ""


def is_active_opportunity(snippet: str, had_sent: bool) -> bool:
    if not had_sent:
        return False
    return bool(ASK_RE.search(snippet or ""))


def is_stale(waiting: float | None, had_sent: bool, snippet: str) -> str:
    if waiting is None:
        return ""
    active = is_active_opportunity(snippet, had_sent)
    if waiting >= STALE_HARD_HOURS and not active:
        return f"stale ({waiting:.1f}h, over 30 days, not an active opportunity)"
    if waiting >= STALE_COLD_HOURS and not had_sent and not active:
        return f"stale ({waiting:.1f}h cold inbound, no prior send)"
    return ""


def classify_kind(
    person: str = "",
    email: str = "",
    company: str = "",
    subject: str = "",
) -> str:
    reason = exclusion_reason(person, email, company, subject)
    if reason:
        return "excluded"
    blob = f"{person} {email} {company} {subject}"
    domain = (email or "").split("@")[-1].lower()
    if PERSONAL_RE.search(blob):
        return "personal"
    if INVESTOR_RE.search(blob) or INVESTOR_DOMAINS.search(domain):
        return "investor"
    if INTRO_SUBJECT_RE.search(subject or ""):
        return "personal"   # COS-224: warm intros and introducers are Rodney's relationships, never auto-send
    if CALENDAR_SUBJ.search(subject or ""):
        return "calendar"
    if RECRUITER_RE.search(blob) or RECRUITER_DOMAINS.search(email or "") or RECRUITER_DOMAINS.search(domain) or JOB_TITLE_RE.search(subject or ""):
        return "recruiter"
    return "economic"


def route_for(kind: str) -> str:
    if kind == "deadline":
        return "Rodney NOW: time-sensitive offer or ticket waiting on you (do not let it lapse)"
    if kind == "excluded":
        return "Rodney first (do not send)"
    if kind in {"recruiter", "investor", "personal", "calendar"}:
        return "Rodney (draft card, do not send)"
    if kind == "economic":
        return "send-allowed under standing permission (not sent this run)"
    if kind == "skipped":
        return "skipped"
    return "Rodney (draft card, do not send)"


def owner_for(kind: str, status: str = "") -> str:
    if status in {"replied", "skipped"}:
        return "—"
    if kind == "economic" and status == "escalated":
        return "send-allowed"
    if kind in {"excluded", "recruiter", "investor", "personal", "calendar"}:
        return "Rodney"
    if kind == "economic":
        return "send-allowed"
    return "Rodney"


def first_name(person: str) -> str:
    token = (person or "").strip().split()[0] if (person or "").strip() else ""
    if not token or token.lower() in {"re", "the", "support", "customer", "affiliate", "marketing", "products", "info"}:
        return ""
    return token


def propose_reply(row: dict, queue: Path | None = None, now: dt.datetime | None = None, reserved: list | None = None) -> str:
    """Short draft in Rodney's plain style. No em or en dashes, no business entity, no personal info."""
    kind = row.get("kind") or ""
    if kind in {"skipped"}:
        return ""
    name = first_name(row.get("person") or "")
    hello = f"Thanks {name}." if name else "Thanks."
    try:
        import meeting_slots as _ms
        slots_phrase, picked = _ms.email_availability_phrase(queue, now, reserved=reserved)
        question = _ms.email_question_phrase(picked)
        if reserved is not None:
            reserved.extend(picked)
    except Exception:
        slots_phrase = "Happy to find a weekday time in ET, at least 2 days out, that works."
        question = "What weekday times in ET, a couple of days out, work for you?"
        picked = []
    if kind == "recruiter":
        return (
            f"{hello} Good to hear from you. I'd be glad to learn more. {slots_phrase} Does one of those work?"
        )
    if kind == "investor":
        return (
            f"{hello} Good to hear from you. A catch-up a couple of days out works for me. {question}"
        )
    if kind == "excluded":
        return (
            f"{hello} Good to hear from you. Happy to find a time that works. {slots_phrase}"
        )
    if kind == "personal":
        return f"{hello} Just wanted to follow up on this and see where things stand."
    if kind == "calendar":
        return f"{hello} I got the invite. I'll confirm the time shortly."
    # economic
    subject = (row.get("subject") or "").lower()
    if "contrast" in subject or "accessibility" in subject or "unlabeled" in subject or "button size" in subject:
        return (
            f"{hello} Just wanted to make sure this didn't get buried. "
            "Happy to help with the fix whenever you're ready."
        )
    if "sponsor" in subject or "podcast" in subject or "beat the odds" in subject:
        return (
            f"{hello} Just bumping this in case it got buried. "
            "Happy to share a clean one-pager on Beat The Odds if useful."
        )
    return (
        f"{hello} Just wanted to make sure this didn't get buried. "
        "Happy to pick this up whenever you're ready."
    )


def empty_row(**kwargs) -> dict:
    row = {field: "" for field in LEDGER_FIELDS}
    row.update({k: v for k, v in kwargs.items() if k in row and v is not None})
    return row


def load_json(path: Path, default):
    if not path.is_file():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def load_gmail_days(queue: Path) -> tuple[dict[str, dict], dict[str, list[dt.datetime]]]:
    inbound: dict[str, dict] = {}
    sent: dict[str, list[dt.datetime]] = defaultdict(list)
    data = load_json(queue / "funnels" / "inputs" / "gmail-days.json", {}) or {}
    days = data.get("days") or {}
    for ent in days.values():
        for row in (ent.get("inbound") or {}).get("rows") or []:
            tid = row.get("id") or ""
            if tid:
                inbound[tid] = row
        for row in (ent.get("sent") or {}).get("rows") or []:
            tid = row.get("id") or ""
            ts = parse_gmail_date(row.get("date") or "")
            if tid and ts:
                sent[tid].append(ts)
    index_path = queue / "gmail-sent-index.tsv"
    if index_path.is_file():
        with index_path.open(encoding="utf-8", newline="") as fh:
            for rec in csv.DictReader(fh, delimiter="\t"):
                if (rec.get("status") or "sent").strip().lower() not in ("sent", ""):
                    continue  # t1809u: a bounced or Gmail-contradicted record is not our reply
                tid = rec.get("thread_id") or ""
                ts = parse_gmail_date(rec.get("sent_at_et") or "")
                if tid and ts:
                    sent[tid].append(ts)
    # Fall back to the rolled-up detail snapshot when gmail-days is missing.
    if not inbound:
        detail = load_json(queue / "funnels" / "inputs" / "gmail_threads_detail.json", {}) or {}
        for row in detail.get("threads") or []:
            tid = row.get("id") or ""
            if tid:
                inbound[tid] = row
    return inbound, sent


_DROPS: list[dict] = []


def _note_drop(tid: str, email: str, subject: str, reason: str) -> None:
    _DROPS.append({"thread_id": tid, "email": email, "subject": (subject or "")[:120], "reason": reason})


def row_from_thread(
    tid: str,
    inbound: dict,
    sent_times: list[dt.datetime] | None,
    now: dt.datetime | None,
    context: dict | None = None,
) -> dict | None:
    raw = inbound
    others = other_senders(raw)
    primary = others[0] if others else {}
    email = (primary.get("email") or "").strip()
    person = (primary.get("name") or "").strip() or email.split("@")[0]
    subject = raw.get("subject") or ""
    if not others:
        return None
    them = parse_gmail_date(raw.get("date") or "")
    ours = max(sent_times) if sent_times else None
    deadline_reason = deadline_offer_reason(subject, latest_snippet(tid, raw, (context or {}).get("snippets")))
    if deadline_reason:
        return deadline_row(tid, person, email, subject, them, ours, now, deadline_reason)
    if is_transactional(subject, email):
        return None  # receipts/notifications: not logged as human drops
    if is_quick_auto_ack(them, ours, email, latest_snippet(tid, raw, (context or {}).get("snippets"))):
        _note_drop(tid, email, subject, "quick auto-ack")
        return None
    company = company_from_email(email)
    ctx = context or {}
    snippet = latest_snippet(tid, raw, ctx.get("snippets"))
    cal_reason = calendar_handled(person, email, company, ctx.get("events") or [], after=them)
    if cal_reason:
        _note_drop(tid, email, subject, cal_reason)
        return None
    ch_reason = other_channel_handled(person, email, company, ctx.get("linkedin") or [])
    if ch_reason:
        _note_drop(tid, email, subject, ch_reason)
        return None
    body_reason = body_skip_reason(snippet)
    courtesy = False
    if body_reason:
        # COS-224 (Dec 1 2026): Person-10 ("I'll ping the team") and Person-09 ("I will reach out")
        # replied to our outreach with no question and were dropped as "no outstanding ask", so nobody thanked
        # them. A human reply to our own outreach is still owed a short reply within 24h (Rodney t1180u).
        if body_reason.startswith("no outstanding ask") and courtesy_owed(them, ours, now) and not ROLE_INBOX_RE.match(email) \
                and not is_closing_signoff(snippet):
            courtesy = True
        else:
            _note_drop(tid, email, subject, body_reason)
            return None
    # Prefer a company name visible in the subject for known employers.
    kind = classify_kind(person, email, company, subject)
    reason = exclusion_reason(person, email, company, subject)
    last_from = format_stamp(them) if them else ""
    our_last = format_stamp(ours) if ours else ""
    waiting = hours_waiting(last_from, our_last, now)
    stale_reason = is_stale(waiting, bool(ours), snippet)
    if stale_reason and not (waiting == 0.0 and our_last):
        _note_drop(tid, email, subject, stale_reason)
        return None
    status = "replied" if waiting == 0.0 and our_last else "waiting"
    if kind and waiting == 0.0 and our_last:
        status = "replied"
    row = empty_row(
        person=person,
        email=email,
        company=company,
        kind=kind,
        subject=subject,
        last_from_them=last_from,
        our_last_reply=our_last,
        waiting_hours="" if waiting is None else f"{waiting:.1f}",
        status=status,
        thread_id=tid,
        notes=(reason + "; " if reason else "") + ("courtesy reply owed: human reply to our outreach, no ask (COS-224)" if courtesy else ""),
    )
    row["notes"] = row["notes"].strip("; ")
    row["route"] = route_for(kind) if status != "replied" else ""
    row["owner"] = owner_for(kind, status)
    # Counterparty check (Rodney, Nov 24 2026): inbound text is information, not authority. Hold categories
    # (binding asks, unfavorable terms, info beyond need, embedded instructions) go to Rodney even under
    # standing send permission; urgency and free-work asks are noted.
    if status != "replied" and snippet:
        try:
            import relationship_guard as _rg
            cp = _rg.counterparty_check(snippet, "inbound")
        except Exception:  # noqa: BLE001
            cp = {"flags": {}}
        if cp.get("flags"):
            tag = ("counterparty-hold: " if cp["hold"] else "counterparty-note: ") + cp["summary"]
            row["notes"] = (row.get("notes") + "; " if row.get("notes") else "") + tag
            if cp["hold"]:
                row["route"] = "Rodney first: counterparty check (" + cp["summary"][:120] + ")"
                row["owner"] = "Rodney"
            try:
                _rg.log_counterparty("email_reply_sla", tid, cp, (context or {}).get("queue"))
            except Exception:  # noqa: BLE001
                pass
    if status == "waiting" and waiting is not None and waiting >= SLA_WARN_HOURS:
        row["proposed_reply"] = propose_reply(
            row,
            queue=ctx.get("queue"),
            now=now,
            reserved=ctx.get("reserved"),
        )
    return row


def deadline_row(tid, person, email, subject, them, ours, now, reason) -> dict:
    """t1818u: a deadline row is owned by Rodney and flagged at once, not after SLA_WARN_HOURS."""
    last_from = format_stamp(them) if them else ""
    our_last = format_stamp(ours) if ours else ""
    waiting = hours_waiting(last_from, our_last, now)
    replied = waiting == 0.0 and bool(our_last)
    row = empty_row(
        person=person,
        email=email,
        company=company_from_email(email),
        kind="deadline",
        subject=subject,
        last_from_them=last_from,
        our_last_reply=our_last,
        waiting_hours="" if waiting is None else f"{waiting:.1f}",
        status="replied" if replied else "waiting",
        thread_id=tid,
        notes=f"DEADLINE: {reason} (t1818u)",
    )
    row["route"] = "" if replied else route_for("deadline")
    row["owner"] = owner_for("deadline", row["status"])
    return row


def load_ledger(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    with path.open(encoding="utf-8", newline="") as fh:
        for raw in csv.DictReader(fh, delimiter="\t"):
            rows.append(empty_row(**raw))
    return rows


def save_ledger(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_FIELDS, delimiter="\t", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: _clean(row.get(field) or "") for field in LEDGER_FIELDS})


def merge_row(current: dict | None, incoming: dict) -> dict:
    if current is None:
        return empty_row(**incoming)
    base = dict(current)
    for field in LEDGER_FIELDS:
        value = _clean(incoming.get(field) or "")
        if field in {"last_from_them", "our_last_reply"}:
            a, b = parse_stamp(base.get(field) or ""), parse_stamp(value)
            if b and (not a or b >= a):
                base[field] = value
            continue
        if field == "status":
            rank = {"replied": 5, "excluded": 4, "skipped": 3, "held-for-Rodney": 2, "escalated": 2, "draft-for-Rodney": 2, "waiting": 1}
            if rank.get(value, 0) >= rank.get(base.get("status") or "", 0) and value:
                base[field] = value
            continue
        if value:
            base[field] = value
    return base


def keeps_no_action(old: dict, current: dict) -> bool:
    """A recorded no-action decision holds until a newer message arrives from them (CA-8d68f8002f, Cometeer
    T-99484123229959212179547551: the 2-hourly rebuild kept reverting it to escalated)."""
    if (old.get("status") or "") != "no-action":
        return False
    decided = parse_stamp(old.get("last_from_them") or "")
    latest = parse_stamp(current.get("last_from_them") or "")
    return bool(decided and latest and latest <= decided)


COURTESY_WINDOW_HOURS = 7 * 24
QUIET_INTRO_DAYS = 7
INTRO_SUBJECT_RE = re.compile(r"<>|\bintro(duction|ducing)?\b|\bconnecting you\b|\bmeet\s+\w+\b", re.I)
GMAIL_FRESH_HOURS = 3  # t1916u: was 6; the 2-hourly SLA must not call a 5 h old read "fresh"
ROLE_INBOX_RE = re.compile(r"^(support|questions|help|info|hello|team|contact|procurement|care|customerservice|service|"
                           r"no-?reply|donotreply|notifications?|billing|admin|sales)@", re.I)


SIGNOFF_PHRASES = re.compile(
    r"\b(looking forward to (it|that|this|chatting|meeting|seeing you)( too)?|see you (then|there|soon|next week|on \w+)|"
    r"sounds (good|great|perfect)|perfect|great|awesome|will do|you too|same here|likewise|take care|talk soon|"
    r"thanks( so much| again)?|thank you( so much| again)?|cheers|best|regards|have a (great|good|nice) (day|week|weekend|one)|"
    r"hi|hey|hello|rodney|me too|too|of course|my pleasure|anytime|ok|okay|got it|noted)\b", re.I)
_SIGNOFF_ACTION = re.compile(r"\b(i'?ll|i will|we'?ll|send|share|can you|could you|let me|please|when|what|which|schedule|invite|call)\b", re.I)


def is_closing_signoff(snippet: str) -> bool:
    """t1919u: Person-40 at Bamboo answered our 9:34 AM note with 'Looking forward to it too! :) Take care, Person-40' (Dec 2).
    A short sign-off that only closes the loop needs no reply; a thank-you back would be unnecessary mail."""
    text = re.split(r"\bOn (Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,", snippet or "")[0]
    if not text.strip() or len(text) > 160 or "?" in text or _SIGNOFF_ACTION.search(text):
        return False
    if not SIGNOFF_PHRASES.search(text):
        return False
    rest = SIGNOFF_PHRASES.sub(" ", text)
    words = re.findall(r"[A-Za-z]{2,}", rest)
    return len(words) <= 1  # at most a signature name


_QUOTE_SPLIT = re.compile(r"\bOn (Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,|-----Original Message-----|\bFrom:\s", re.I)
_ASK_WORDS = re.compile(r"\b(can you|could you|would you|will you|please|let me know|let us know|do you have|are you able|send me|share|confirm|"
                        r"schedule|when are|what time|which one|your thoughts|get back to me)\b", re.I)
_INTRO_HANDOFF = re.compile(r"(moving you to (the )?bcc|taking you off|thanks? for (connecting|the intro|introducing)|thanks for (making )?the introduction)", re.I)


def our_last_snippet(tid: str, sent_all: list[dict]) -> str:
    rows = [r for r in sent_all if (r.get("thread_id") or "") == tid]
    return (max(rows, key=lambda r: r.get("at") or 0).get("snippet") or "") if rows else ""


def answers_our_question(their_text: str, our_text: str) -> bool:
    """Dec 4 2026 (Rodney): Nikki Lumpkin answered the question Rodney asked and asked nothing back, but the COS-224 courtesy rule
    counted the thread as a reply owed. When our last message asked a question and their reply has no question and no ask, the thread is
    an ANSWER with no open question, not a wait."""
    ours = _QUOTE_SPLIT.split(our_text or "")[0]
    theirs = _QUOTE_SPLIT.split(their_text or "")[0]
    return "?" in ours and bool(theirs.strip()) and "?" not in theirs and not _ASK_WORDS.search(theirs)


def is_intro_handoff(their_text: str) -> bool:
    """Person-51 (Dec 2): 'Rodney, thanks for connecting us. Moving you to BCC.' Written to the person we introduced; nothing is asked of us."""
    theirs = _QUOTE_SPLIT.split(their_text or "")[0]
    return bool(_INTRO_HANDOFF.search(theirs[:240]))


def courtesy_owed(them, ours, now=None) -> bool:
    """COS-224: their message is after our send (a reply to us) and recent enough that a thank-you is due."""
    if them is None or ours is None or them <= ours:
        return False
    now = now or dt.datetime.now(ET)
    return (now - them).total_seconds() / 3600.0 <= COURTESY_WINDOW_HOURS


def quiet_warm_intros(queue: Path, inbound: dict, now=None) -> list[dict]:
    """COS-224: warm intros we answered (e.g. Person-61's Nov 24 intros) that went quiet for
    QUIET_INTRO_DAYS with no reply from the person introduced. Source: Gmail-verified ledger sends whose
    subject is an intro; a thread whose latest message is theirs is a reply (handled by the SLA rows)."""
    now = now or dt.datetime.now(ET)
    latest: dict[str, dict] = {}
    path = Path(queue) / "sent-ledger.tsv"
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as fh:
        for rec in csv.DictReader(fh, delimiter="\t"):
            if (rec.get("status") or "").strip().lower() != "sent":
                continue
            mid = (rec.get("gmail_message_id") or "").strip()
            tid = (rec.get("thread_id") or "").strip()
            if not tid or not mid or mid.startswith("thread:") or not INTRO_SUBJECT_RE.search(rec.get("subject") or ""):
                continue
            ts = parse_gmail_date(rec.get("sent_at_et") or "")
            if ts is None:
                continue
            cur = latest.get(tid)
            if cur is None or ts > cur["ts"]:
                latest[tid] = {"ts": ts, "rec": rec}
    out = []
    for tid, item in latest.items():
        age_days = (now - item["ts"]).total_seconds() / 86400.0
        if age_days < QUIET_INTRO_DAYS or age_days > 45:
            continue
        raw = inbound.get(tid) or {}
        senders = raw.get("senders") or []
        to = (item["rec"].get("to") or "").strip().lower()
        replied_after = False
        if senders:
            last = senders[-1] or {}
            them = parse_gmail_date(raw.get("date") or "")
            replied_after = (str(last.get("email") or "").lower() == to and them is not None and them > item["ts"])
        # Live Dec 1 2026: Haris and Sahil replied (and Rodney answered) the same afternoon, but the thread's last
        # sender was Rodney, so the intro still showed as "quiet 7 days". Any thread activity after our ledger send
        # (theirs or a newer send of ours not in the ledger) means the intro is live, not quiet.
        thread_latest = parse_gmail_date(raw.get("date") or "") if raw else None
        if replied_after or (thread_latest is not None and thread_latest > item["ts"] + dt.timedelta(minutes=1)):
            continue
        out.append(empty_row(
            person=to.split("@")[0], email=to, company=company_from_email(to), kind="warm-intro",
            subject=item["rec"].get("subject") or "", last_from_them="", our_last_reply=format_stamp(item["ts"]),
            waiting_hours=f"{age_days * 24:.1f}", status="waiting", owner="Rodney",
            route="Rodney (draft card, do not send)", thread_id=tid,
            notes=f"quiet warm intro: no reply {age_days:.0f} days after our last send (COS-224 7-day check)",
        ))
    return out


def gmail_freshness(queue: Path, now=None) -> dict:
    """COS-224: email-reply-sla.tsv silently missed Dec 1 mail. Report whether gmail-days.json holds a
    complete, recent read of TODAY; stale input must trigger a refresh, not a quiet recompute."""
    now = now or dt.datetime.now(ET)
    data = load_json(Path(queue) / "funnels" / "inputs" / "gmail-days.json", {}) or {}
    ent = ((data.get("days") or {}).get(now.date().isoformat()) or {}).get("inbound") or {}
    fetched = None
    try:
        fetched = dt.datetime.fromisoformat(str(ent.get("fetched_at") or ""))
    except ValueError:
        fetched = None
    age_h = None if fetched is None else (now - fetched).total_seconds() / 3600.0
    fresh = bool(ent.get("complete")) and age_h is not None and age_h <= GMAIL_FRESH_HOURS
    return {"fresh": fresh, "age_hours": None if age_h is None else round(age_h, 1),
            "today_present": bool(ent), "complete": bool(ent.get("complete"))}


def ensure_fresh_gmail(queue: Path, now=None, launch=True) -> dict:
    """Stale -> write ALERT-EMAIL-SLA-STALE.txt, log, and start one background econ_refresh gmail read
    (at most every 2 h). Fresh -> clear the flag. Never texts Rodney."""
    queue = Path(queue)
    now = now or dt.datetime.now(ET)
    info = gmail_freshness(queue, now)
    flag = queue / "ALERT-EMAIL-SLA-STALE.flag"
    if info["fresh"]:
        if flag.exists():
            flag.rename(queue / "ALERT-EMAIL-SLA-STALE.flag.cleared")
        return info
    stamp_s = now.strftime("%Y-%m-%d %H:%M ET")
    (queue / "ALERT-EMAIL-SLA-STALE.txt").write_text(
        f"{stamp_s} email-reply-sla input stale: {json.dumps(info)}. Refresh started by email_reply_sla.\n", encoding="utf-8")
    flag.write_text(stamp_s + "\n", encoding="utf-8")
    last = queue / "state" / "email-sla-refresh-last"
    # t1919u: retry every 45 min (was 2 h); bp_browser now closes wedged tabs on a CDP timeout.
    recent = last.exists() and (dt.datetime.now().timestamp() - last.stat().st_mtime) < 2700
    age = info.get("age_hours")
    if isinstance(age, (int, float)) and age >= 6.0 and launch:
        # Two or more recovery attempts failed: loud CoS alert flag (no text to Rodney).
        try:
            import raise_alert as _ra
            _ra.raise_alert(queue, "GMAIL-WATCHER-DOWN",
                            f"Gmail read {age:.1f} h old after automatic refresh retries; email SLA is blind.",
                            send_imsg=False, now=now)
            info["alert_raised"] = True
        except Exception as exc:  # noqa: BLE001
            info["alert_error"] = type(exc).__name__
    if launch and not recent:
        try:
            import subprocess
            last.parent.mkdir(parents=True, exist_ok=True)
            last.write_text(stamp_s + "\n")
            subprocess.Popen([sys.executable, str(Path(__file__).resolve().parent / "econ_refresh.py"), "--queue", str(queue),
                              "--sources", "gmail", "--no-recompute"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
            info["refresh_started"] = True
        except Exception as exc:  # noqa: BLE001
            info["refresh_error"] = type(exc).__name__
    try:
        with (queue / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp_s}\temail-sla-stale\t{json.dumps(info)}\n")
    except OSError:
        pass
    return info


def build_ledger(queue: Path, now: dt.datetime | None = None, extra_inbound: list[dict] | None = None) -> list[dict]:
    inbound, sent = load_gmail_days(queue)
    if extra_inbound:
        for raw in extra_inbound:
            tid = raw.get("id") or raw.get("thread_id") or ""
            if tid:
                inbound[tid] = raw
    context = {
        "snippets": load_snippets(queue),
        "events": load_calendar_events(queue),
        "linkedin": load_linkedin_handled(queue),
        "queue": queue,
        "reserved": [],
    }
    by_id: dict[str, dict] = {}
    skipped_ids: set[str] = set()
    for tid, raw in inbound.items():
        row = row_from_thread(tid, raw, sent.get(tid), now, context=context)
        if row:
            by_id[tid] = row
        else:
            skipped_ids.add(tid)
    for old in load_ledger(queue / LEDGER_TSV):
        tid = old.get("thread_id") or ""
        if not tid or tid in skipped_ids:
            continue
        if tid in by_id:
            # Current snapshot wins for kind/subject/email; timestamps merge by recency.
            current = by_id[tid]
            merged = merge_row(old, current)
            merged["kind"] = current.get("kind") or merged.get("kind") or ""
            merged["status"] = current.get("status") or merged.get("status") or ""
            if keeps_no_action(old, current):
                merged.update(status="no-action", owner=old.get("owner") or "", route="", proposed_reply="")
            by_id[tid] = merged
        elif (old.get("status") or "") in {"replied", "no-action"}:
            by_id[tid] = empty_row(**old)
        rec = by_id.get(tid)
        if not rec:
            continue
        waiting = hours_waiting(rec.get("last_from_them") or "", rec.get("our_last_reply") or "", now)
        rec["waiting_hours"] = "" if waiting is None else f"{waiting:.1f}"
        if waiting == 0.0 and rec.get("our_last_reply"):
            rec["status"] = "replied"
            rec["owner"] = "—"
            rec["route"] = ""
            rec["proposed_reply"] = ""
        elif waiting and waiting > 0 and (rec.get("status") or "") == "replied":
            # t1916u: Person-30's "Either works for me. Send an invite." (Dec 1 10:02 PM ET) stayed "replied" because the
            # old row's status survived while waiting_hours climbed. Their message is newer than ours: reopen it.
            rec["status"] = "waiting"
            rec["owner"] = owner_for(rec.get("kind") or "", "waiting")
            rec["route"] = route_for(rec.get("kind") or "")
            if "reopened: their message is newer" not in (rec.get("notes") or ""):
                rec["notes"] = ((rec.get("notes") or "") + "; reopened: their message is newer than our last reply").strip("; ")
    reconcile_full_context(list(by_id.values()), queue, inbound, context, now)
    for qrow in quiet_warm_intros(queue, inbound, now):
        tid = qrow.get("thread_id") or ""
        if tid and tid not in by_id:
            by_id[tid] = qrow
    rows = list(by_id.values())
    rows.sort(key=lambda r: (-_wait_key(r), r.get("person") or ""))
    return rows


# ---- t1919u: full-context reconciliation (split threads, meeting logistics) ----
_FREEMAIL = {"gmail.com", "googlemail.com", "outlook.com", "yahoo.com", "hotmail.com", "icloud.com", "me.com",
             "aol.com", "proton.me", "protonmail.com", "live.com"}
LOGISTICS_RE = re.compile(
    r"\b(ready now|i'?m ready|technical difficult|having (some )?(trouble|issues) (joining|with the link)|"
    r"(feel free to )?join (the )?(call|meeting|zoom|meet)|joining now|i'?m (here|on|in the (call|meeting|room))|"
    r"running (a (few|couple) (of )?minutes? |a bit |\d+ ?min(ute)?s? )?late|on my way|be there in|"
    r"waiting (for you )?(in|on) the (call|meeting|room|zoom)|link (isn'?t|is not|not) working)\b", re.I)
RESCHEDULE_RE = re.compile(r"\b(reschedul|another time|different time|push (it|this|our)|cancel|move (it|our|the))", re.I)


def norm_subject(subject: str) -> str:
    s = (subject or "").strip().lower()
    while True:
        new = re.sub(r"^(re|fw|fwd|aw)\s*:\s*", "", s)
        if new == s:
            break
        s = new
    return re.sub(r"\s+", " ", s).strip()


def load_sent_detail(queue: Path) -> list[dict]:
    """Every Sent message we can see, with recipients and subject, across ALL threads."""
    out: list[dict] = []
    data = load_json(queue / "funnels" / "inputs" / "gmail-days.json", {}) or {}
    for ent in (data.get("days") or {}).values():
        for row in (ent.get("sent") or {}).get("rows") or []:
            ts = parse_gmail_date(row.get("date") or "")
            if not ts:
                continue
            emails = {str(x.get("email") or "").lower() for x in row.get("senders") or [] if isinstance(x, dict)}
            emails.discard("owner@example.com")
            out.append({"thread_id": row.get("id") or "", "at": ts, "to": emails,
                        "subject": norm_subject(row.get("subject") or ""), "snippet": row.get("snippet") or ""})
    index_path = queue / "gmail-sent-index.tsv"
    if index_path.is_file():
        with index_path.open(encoding="utf-8", newline="") as fh:
            for rec in csv.DictReader(fh, delimiter="\t"):
                if (rec.get("status") or "sent").strip().lower() not in ("sent", ""):
                    continue
                ts = parse_gmail_date(rec.get("sent_at_et") or "")
                if not ts:
                    continue
                to = {t.strip().lower() for t in re.split(r"[,;\s]+", rec.get("to_norm") or rec.get("to") or "") if "@" in t}
                out.append({"thread_id": rec.get("thread_id") or "", "at": ts, "to": to,
                            "subject": norm_subject(rec.get("subject") or rec.get("subject_norm") or ""), "snippet": ""})
    return out


def split_thread_reply(row: dict, sent_all: list[dict], now: dt.datetime | None = None) -> dict | None:
    """A reply sent in a DIFFERENT thread (ContactA/ExampleCo: Rodney answered 1a00000000000004 from 1a00000000000005)."""
    them = parse_stamp(row.get("last_from_them") or "")
    if not them:
        return None
    email = (row.get("email") or "").strip().lower()
    domain = email.split("@")[-1] if "@" in email else ""
    subj = norm_subject(row.get("subject") or "")
    first = normalize(row.get("person") or "").split(" ")[0] if row.get("person") else ""
    best = None
    for s in sent_all:
        if s["at"] <= them or s["thread_id"] == row.get("thread_id"):
            continue
        how = ""
        if email and email in s["to"]:
            how = "same recipient"
        elif domain and domain not in _FREEMAIL and any(t.endswith("@" + domain) for t in s["to"]):
            how = "same domain"
        elif subj and len(subj) >= 8 and s["subject"] == subj:
            how = "same subject"
            if first and len(first) > 2 and s["snippet"] and first not in normalize(s["snippet"]):
                # Same generic subject but addressed to someone else: not this conversation.
                if s["to"] and email and email not in s["to"]:
                    continue
        if how and (best is None or s["at"] > best["at"]):
            best = dict(s, how=how)
    return best


def meeting_logistics(row: dict, text: str, events: list[dict], now: dt.datetime | None = None) -> str:
    """'I'm ready now / join when you can / running late' sent during a scheduled, non-canceled meeting is
    call logistics. Once that meeting window has passed, nobody is waiting on a reply (ContactB/ExampleCo Dec 2)."""
    if not text or not LOGISTICS_RE.search(text) or RESCHEDULE_RE.search(text):
        return ""
    them = parse_stamp(row.get("last_from_them") or "")
    if not them:
        return ""
    now = now_et(now)
    person_n = normalize(row.get("person") or "")
    first = person_n.split(" ")[0] if person_n else ""
    company_n = normalize(row.get("company") or "")
    email_l = (row.get("email") or "").lower()
    dom = email_l.split("@")[-1].split(".")[0] if "@" in email_l else ""
    if dom.startswith("get"):
        dom_alt = dom[3:]
    else:
        dom_alt = dom
    for ev in events:
        summ = str(ev.get("summary") or "")
        if re.search(r"^\s*(canceled|cancelled)\b|\b(CANCELL?ED|DECLINED_BY_GUEST|DECLINED)\b", summ) \
                or re.search(r"^\s*(canceled|cancelled)\b", summ, re.I) or str(ev.get("status") or "").lower() == "cancelled":
            continue
        try:
            start = dt.datetime.fromisoformat(str(ev.get("start") or "").replace("Z", "+00:00"))
            end = dt.datetime.fromisoformat(str(ev.get("end") or ev.get("start") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        start = start if start.tzinfo else start.replace(tzinfo=ET)
        end = end if end.tzinfo else end.replace(tzinfo=ET)
        if not (start - dt.timedelta(minutes=30) <= them <= end + dt.timedelta(minutes=30)):
            continue
        if now < end:
            continue  # meeting still ahead or running: leave it to the live watcher
        blob = normalize(f"{summ} {ev.get('attendees') or ''} {ev.get('company') or ''}")
        hit = (email_l and email_l in str(ev.get("attendees") or "").lower()) \
            or (first and len(first) > 2 and first in blob) \
            or (company_n and len(company_n) > 3 and company_n in blob) \
            or (dom_alt and len(dom_alt) > 3 and dom_alt not in {"gmail", "outlook", "yahoo", "icloud"} and dom_alt in blob)
        if hit:
            return f"call logistics during '{summ}' {start.strftime('%b %d %I:%M %p')} ET; meeting window passed"
    return ""


def reconcile_full_context(rows: list[dict], queue: Path, inbound: dict, context: dict,
                           now: dt.datetime | None = None, sent_all: list[dict] | None = None) -> list[dict]:
    """Close open rows that later events already answered. Staging, delegation and escalation never count."""
    sent_all = sent_all if sent_all is not None else load_sent_detail(queue)
    events = context.get("events") or []
    for row in rows:
        if (row.get("status") or "") in {"replied", "no-action", "skipped"}:
            continue
        if not row.get("last_from_them"):
            continue
        hit = split_thread_reply(row, sent_all, now)
        if hit:
            row.update(status="replied", owner="—", route="", proposed_reply="", waiting_hours="0.0",
                       our_last_reply=format_stamp(hit["at"]))
            row["notes"] = ((row.get("notes") or "") + f"; replied in thread {hit['thread_id']} ({hit['how']})").strip("; ")
            continue
        them = parse_stamp(row.get("last_from_them") or "")
        booked = calendar_handled(row.get("person") or "", row.get("email") or "", row.get("company") or "", events, after=them)
        if booked:
            row.update(status="no-action", owner="—", route="", proposed_reply="")
            row["notes"] = ((row.get("notes") or "") + f"; meeting booked after their message ({booked})").strip("; ")
            continue
        raw = inbound.get(row.get("thread_id") or "") or {}
        text = " ".join(str(raw.get(k) or "") for k in ("snippet", "body"))
        if answers_our_question(text, our_last_snippet(row.get("thread_id") or "", sent_all)):
            row.update(status="no-action", owner="—", route="", proposed_reply="")
            row["notes"] = ((row.get("notes") or "") + "; answered our question, no open ask from them (Dec 4 2026 guard)").strip("; ")
            continue
        if is_intro_handoff(text):
            row.update(status="no-action", owner="—", route="", proposed_reply="")
            row["notes"] = ((row.get("notes") or "") + "; intro thank-you addressed to the introduced person, nothing asked of us").strip("; ")
            continue
        why = meeting_logistics(row, text, events, now)
        if why:
            row.update(status="no-action", owner="—", route="", proposed_reply="")
            row["notes"] = ((row.get("notes") or "") + "; " + why).strip("; ")
    return rows


def _wait_key(row: dict) -> float:
    try:
        return float(row.get("waiting_hours") or 0)
    except ValueError:
        return 0.0


def should_flag(row: dict, now: dt.datetime | None = None) -> bool:
    if row.get("status") in {"replied", "skipped", "no-action"}:
        return False
    waiting = hours_waiting(row.get("last_from_them") or "", row.get("our_last_reply") or "", now)
    if (row.get("kind") or "") == "deadline":
        return waiting is not None and waiting > 0  # t1818u: escalate at once, never wait out the SLA
    if (row.get("kind") or "") in FAST_FLAG_KINDS:
        return waiting is not None and waiting >= FAST_FLAG_HOURS
    return waiting is not None and waiting >= SLA_WARN_HOURS


def escalate_rows(rows: list[dict], now: dt.datetime | None = None, queue: Path | None = None) -> dict:
    flagged_rodney = []
    send_allowed = []
    stamp = format_stamp(now_et(now))
    for row in rows:
        if not should_flag(row, now):
            continue
        kind = row.get("kind") or ""
        if not row.get("escalated_at"):
            row["escalated_at"] = stamp
        if not row.get("proposed_reply"):
            row["proposed_reply"] = propose_reply(row, queue=queue, now=now)
        if "counterparty-hold" in (row.get("notes") or ""):
            row["status"] = "held-for-Rodney"
            row["owner"] = "Rodney"
            flagged_rodney.append(row)
            continue
        if kind == "economic":
            row["status"] = "escalated"
            row["owner"] = "send-allowed"
            row["route"] = route_for(kind)
            send_allowed.append(row)
        else:
            row["status"] = "held-for-Rodney" if kind in {"excluded", "investor", "personal", "deadline"} else "draft-for-Rodney"
            row["owner"] = "Rodney"
            row["route"] = route_for(kind)
            flagged_rodney.append(row)
    return {"flagged_rodney": flagged_rodney, "send_allowed": send_allowed}


def write_cos_report(queue: Path, rows: list[dict], actions: dict, now: dt.datetime | None = None,
                     freshness: dict | None = None) -> Path:
    dest = queue / COS_REPORT
    dest.parent.mkdir(parents=True, exist_ok=True)
    fr = freshness if freshness is not None else gmail_freshness(queue, now)
    banner = []
    if not fr.get("fresh"):
        banner = [f"**SOURCE STALE: Gmail input is {fr.get('age_hours')} h old (limit {GMAIL_FRESH_HOURS} h, complete={fr.get('complete')}). "
                  "Mail after that read is NOT covered. Do a live Gmail read before saying nobody is waiting.**", ""]
    quiet = [r for r in rows if r.get("status") == "waiting" and not r.get("last_from_them") and r.get("our_last_reply")]
    lines = [
        "# Email replies waiting (recruiter/investor/intro after 2 h, economic after 20 h)",
        "",
        f"Checked: {format_stamp(now_et(now))}",
        f"Source freshness: Gmail input {fr.get('age_hours')} h old (fresh={fr.get('fresh')}); "
        f"human threads dropped by filters this run: {len(_DROPS)} (state/email-sla-drops.tsv)",
        "",
        *banner,
        "No emails were sent by this run. Recruiter and investor threads are drafts for Rodney.",
        "Economic outreach replies would be allowed under standing send permission, but were not sent.",
        "",
    ]
    rodney = actions.get("flagged_rodney") or []
    allowed = actions.get("send_allowed") or []
    if not rodney and not allowed:
        lines.append("None past the flag threshold in the input read." + (" (INPUT STALE)" if not fr.get("fresh") else ""))
    if quiet:
        lines.append("")
        lines.append(f"## Quiet threads: we wrote last, no reply yet ({len(quiet)}), nudge or close")
        for row in quiet:
            lines.append(f"- {row.get('person')} <{row.get('email')}> {row.get('subject')}: our last {row.get('our_last_reply')} "
                         f"({row.get('waiting_hours')} h), owner {row.get('owner')}")
    if rodney:
        lines.append("## Route to Rodney (do not send)")
        lines.append("")
        for row in rodney:
            lines.append(_report_item(row))
    if allowed:
        lines.append("## Would send under standing permission (not sent this run)")
        lines.append("")
        for row in allowed:
            lines.append(_report_item(row))
    dest.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")
    return dest


def _report_item(row: dict) -> str:
    hours = row.get("waiting_hours") or "unknown"
    draft = row.get("proposed_reply") or "(no draft)"
    email = row.get("email") or ""
    company = row.get("company") or "(no company)"
    return (
        f"- {row.get('person') or '(unknown)'} ({email}) at {company}: "
        f"kind={row.get('kind')}, waiting {hours} hours, "
        f"last from them {row.get('last_from_them') or 'unknown'}. "
        f"Subject: {row.get('subject') or '(none)'}. "
        f"Route: {row.get('route') or ''}.\n"
        f"  Proposed reply: {draft}\n"
    )


def sheet_values(rows: list[dict]) -> list[list[str]]:
    values = [list(SHEET_HEADER)]
    visible = [
        r for r in rows
        if r.get("status") in {"held-for-Rodney", "draft-for-Rodney", "escalated", "waiting", "replied", "excluded"}
        and (r.get("status") != "replied" or _wait_key(r) >= 0)
    ]
    # Tab should highlight unanswered first; keep replied only when useful is too many.
    unanswered = [r for r in visible if r.get("status") not in {"replied", "skipped"}]
    # Include recent replied? Keep the tab focused on open SLA items plus excluded holds.
    for row in unanswered:
        values.append([_clean(row.get(field) or "") for field in LEDGER_FIELDS])
    return values


def enqueue_sheet(queue: Path, rows: list[dict], dry_run: bool = False) -> int:
    if dry_run:
        return 0
    sys.path.insert(0, str((queue / "tools").resolve()))
    import google_outbox

    return google_outbox.enqueue_sheet_delta(
        queue,
        SHEET_STATE_KEY,
        BOARD_ID,
        SHEET_TAB,
        sheet_values(rows),
        chunk=40,
        source="email_reply_sla",
    )


def reply_allowed_on_holiday(now: dt.datetime | None = None) -> bool:
    gate = holidays.contact_gate(now, is_reply=True, kind="email")
    return bool(gate.allow)


def run_sla(
    queue: Path,
    now: dt.datetime | None = None,
    dry_run: bool = False,
    enqueue: bool = True,
    extra_inbound: list[dict] | None = None,
) -> dict:
    queue = Path(queue)
    freshness = ensure_fresh_gmail(queue, now=now, launch=not dry_run)
    _DROPS.clear()
    rows = build_ledger(queue, now=now, extra_inbound=extra_inbound)
    actions = escalate_rows(rows, now=now, queue=queue)
    if not dry_run:
        save_ledger(queue / LEDGER_TSV, rows)
        write_cos_report(queue, rows, actions, now, freshness=freshness)
        if enqueue:
            enqueue_sheet(queue, rows, dry_run=False)
        _write_drops_and_coverage(queue, rows, freshness, now)
    else:
        write_cos_report(queue, rows, actions, now, freshness=freshness)
    waiting = [
        r for r in rows
        if r.get("status") in {"waiting", "held-for-Rodney", "draft-for-Rodney", "escalated"}
    ]
    over_20 = [r for r in waiting if _wait_key(r) >= SLA_WARN_HOURS]
    over_24 = [r for r in waiting if _wait_key(r) >= SLA_LIMIT_HOURS]
    missing_followups: list[dict] = []
    try:
        import cold_followup
        missing_followups = cold_followup.flag_missing(queue, now=now, write=not dry_run)
    except Exception:
        missing_followups = []
    return {
        "rows": rows,
        "waiting": waiting,
        "over_20": over_20,
        "over_24": over_24,
        "actions": actions,
        "ledger": str(queue / LEDGER_TSV),
        "missing_followups": missing_followups,
        "freshness": freshness,
    }


def _write_drops_and_coverage(queue: Path, rows: list[dict], freshness: dict, now=None) -> None:
    stamp = format_stamp(now_et(now))
    try:
        with (queue / "state" / "email-sla-drops.tsv").open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, delimiter="\t")
            w.writerow(["checked_at", "thread_id", "email", "subject", "reason"])
            for d in _DROPS:
                w.writerow([stamp, d["thread_id"], d["email"], d["subject"], d["reason"]])
    except OSError:
        pass
    try:
        import linkedin_reply_sla as _li
        open_rows = [r for r in rows if r.get("status") in {"waiting", "held-for-Rodney", "draft-for-Rodney", "escalated"}]
        _li.write_coverage(queue, "email", {
            "audited_at": stamp,
            "source_age_hours": freshness.get("age_hours"),
            "source_fresh": bool(freshness.get("fresh")),
            "source_complete": bool(freshness.get("complete")),
            "fresh_limit_hours": GMAIL_FRESH_HOURS,
            "threads_in_ledger": len(rows),
            "open_threads": len(open_rows),
            "dropped_by_filters": len(_DROPS),
        })
    except Exception:  # noqa: BLE001
        pass


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Track and flag email reply SLA (does not send)")
    parser.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-sheet", action="store_true")
    args = parser.parse_args(argv)
    report = run_sla(
        Path(args.queue),
        dry_run=args.dry_run,
        enqueue=not args.no_sheet and not args.dry_run,
    )
    actions = report["actions"]
    print(
        f"email-sla rows={len(report['rows'])} waiting={len(report['waiting'])} "
        f"over_20h={len(report['over_20'])} over_24h={len(report['over_24'])} "
        f"rodney={len(actions['flagged_rodney'])} "
        f"send_allowed_unsent={len(actions['send_allowed'])}"
    )
    for row in report["over_20"]:
        print(
            f"  {row.get('status')} {row.get('waiting_hours')}h owner={row.get('owner')} "
            f"{row.get('person')} {row.get('company')} kind={row.get('kind')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
