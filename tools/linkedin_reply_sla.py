"""Track LinkedIn reply SLA so inbound messages are answered within 24 hours.

Rodney (Nov 24, 2026): people we reached out to should not be left hanging when
they reply. Replies do not need to be instant, but we should be responsive
within 24 hours. Instinct owns non-recruiter LinkedIn replies. Recruiter and
hiring-thread replies are drafts for Rodney (Chief of Staff flags them). This
module keeps one tracking view and escalates anything waiting about 20 hours
so nothing passes 24 hours.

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
from pathlib import Path
from zoneinfo import ZoneInfo

import holidays
from stage_linkedin_instinct_replies import (
    EXCLUDED_COMPANIES,
    EXCLUDED_PEOPLE,
    QUEUE_DEFAULT,
    conversation_key as li_conversation_key,
    exclusion_reason,
    existing_task_for_key,
    is_linkedin_row,
    load_tsv,
    stage_instinct_replies,
    staged_record_is_open,
    stalled_handoffs,
    stamp_et,
)

HANDOFF_STALL_HOURS = 2.0  # t1916u: a staged reply with no send evidence after 2 h is stalled, not "in flight"
_DUP_STAGED_RE = re.compile(r"(?:\s*(?:already )?staged(?: already)?(?: staged)?(?: as)? T-\d+)+")


def clean_staged_notes(notes: str) -> str:
    """t1916u: excluded rows skipped escalate_rows, so the COS-224 de-dup never ran on them and the CoS
    report printed "already staged as T-10541" 60+ times. Collapse any repeat to one tag."""
    text = notes or ""
    tags = re.findall(r"T-\d+", " ".join(re.findall(r"staged[^;]*?T-\d+", text)))
    if not tags:
        return text
    base = _DUP_STAGED_RE.sub("", text).strip()
    base = re.sub(r"\bstaged\s*$", "", base).strip()
    return f"{base} already staged as {tags[-1]}".strip()


def write_coverage(queue: Path, channel: str, info: dict) -> None:
    """Shared freshness + coverage ledger (state/comms-coverage.json) read by the CoS watchers."""
    import json as _json
    path = Path(queue) / "state" / "comms-coverage.json"
    try:
        data = _json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        data = {}
    data[channel] = info
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(_json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)

ET = ZoneInfo("America/Detroit")
SLA_WARN_HOURS = 20
SLA_LIMIT_HOURS = 24
LEDGER_TSV = "linkedin-reply-sla.tsv"
SWEEP_TSV = "linkedin-sweep-latest.tsv"
COS_REPORT = "dispatch/linkedin-sla-for-cos.md"
SHEET_STATE_KEY = "linkedin-replies-tab"
SHEET_TAB = "LinkedIn Replies"
BOARD_ID = "1JTpsqMj6pWvJNHn9kRnVDMmrFU4bqCLoKsAYMCiBV90"

LEDGER_FIELDS = [
    "person",
    "company",
    "kind",
    "last_from_them",
    "our_last_reply",
    "waiting_hours",
    "owner",
    "status",
    "escalated_at",
    "conversation_key",
    "link",
    "notes",
]

SHEET_HEADER = [
    "Person",
    "Company",
    "Kind",
    "Last reply from them",
    "Our last reply",
    "Waiting hours",
    "Owner",
    "Status",
    "Escalated at",
    "Conversation key",
    "Link",
    "Notes",
]

# Standing active-interview exclusions (Rodney). Also include companies
# already listed in stage_linkedin_instinct_replies.EXCLUDED_COMPANIES.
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
}
# t1916u: rest of the active-interview list. Held for Rodney as a draft card (never handed to Instinct).
ACTIVE_INTERVIEW_DRAFT = {"company-13", "company-14", "getcompany-14", "company-12", "getcompany-12", "company-18", "company-19", "company-10", "company-20", "company-09 studios", "company-09studios", "company-08 health", "joincompany-08"}

HIGH_STAKES_RE = re.compile(
    r"\b(cto|chief technology|funding|investor|compensation|equity|offer letter|legal)\b",
    re.I,
)
RECRUITER_RE = re.compile(
    r"\b(recruiter|recruiting|talent partner|talent acquisition|hiring|inmail|"
    r"job requisition|role at|open role|job opening)\b",
    re.I,
)
_DT_BITS = re.compile(r"(\d{4})-(\d{2})-(\d{2})(?:[ T](\d{2}):(\d{2})(?::(\d{2}))?)?")


def now_et(when: dt.datetime | None = None) -> dt.datetime:
    if when is None:
        return dt.datetime.now(ET)
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone(ET)


def parse_stamp(text: str) -> dt.datetime | None:
    match = _DT_BITS.search(text or "")
    if not match:
        return None
    year, month, day, hour, minute, second = (int(part or 0) for part in match.groups())
    if not hour and not minute and not second and re.fullmatch(r"\s*\d{4}-\d{2}-\d{2}\s*", text or ""):
        # Date-only stamps are the start of that day in ET, a lower bound.
        hour = minute = second = 0
    try:
        return dt.datetime(year, month, day, hour, minute, second, tzinfo=ET)
    except ValueError:
        return None


def format_stamp(when: dt.datetime | None) -> str:
    if when is None:
        return ""
    return now_et(when).strftime("%Y-%m-%d %H:%M:%S ET")


def hours_waiting(
    last_from_them: str,
    our_last_reply: str,
    now: dt.datetime | None = None,
) -> float | None:
    """Hours since their last message, if that message is still unanswered.

    Returns None when we cannot tell (no inbound timestamp, or we already
    replied after it).
    """
    theirs = parse_stamp(last_from_them)
    if theirs is None:
        return None
    ours = parse_stamp(our_last_reply)
    if ours is not None and ours >= theirs:
        return 0.0
    delta = now_et(now) - theirs
    hours = delta.total_seconds() / 3600.0
    return max(0.0, round(hours, 1))


def classify_kind(
    person: str = "",
    company: str = "",
    role: str = "",
    source: str = "",
    notes: str = "",
    title: str = "",
) -> str:
    reason = exclusion_reason(person, company, title or role)
    if reason:
        return "excluded"
    blob_for_exclusion = " ".join([person or "", company or "", title or "", role or ""]).lower()
    for name in sorted(ACTIVE_INTERVIEW_COMPANIES, key=len, reverse=True):
        if name in blob_for_exclusion:
            return "excluded"
    for name in ACTIVE_INTERVIEW_DRAFT:
        if name in blob_for_exclusion:
            return "high-stakes"
    blob = " ".join([person or "", company or "", role or "", source or "", notes or "", title or ""])
    if HIGH_STAKES_RE.search(blob):
        return "high-stakes"
    if RECRUITER_RE.search(blob) or "inmail" in (source or "").lower():
        return "recruiter-hiring"
    return "economic"


def owner_for(kind: str, status: str = "") -> str:
    # Rodney, Nov 24 2026 11:13 AM ET: recruiter and hiring threads go to
    # Instinct in his style. High-stakes (investor, funding, CTO-partner)
    # still go to Rodney first, as do excluded companies and people.
    if status in {"replied", "skipped"}:
        return "—"
    if status == "escalated":
        return "Instinct"
    if kind == "high-stakes":
        return "Rodney"
    if kind == "excluded":
        return "Rodney"
    return "Instinct"


def status_for(kind: str, waiting: float | None, our_last: str, last_from: str) -> str:
    if kind == "excluded":
        return "excluded"
    if hours_waiting(last_from, our_last) == 0.0 and parse_stamp(our_last):
        return "replied"
    if waiting is None and not last_from and not our_last:
        return "waiting"
    if waiting is None and last_from and not parse_stamp(our_last):
        return "waiting"
    if waiting is not None and waiting > 0:
        return "waiting"
    if parse_stamp(our_last) and (waiting == 0.0 or waiting is None):
        return "replied"
    return "waiting"


def _clean(text: str) -> str:
    return (text or "").replace("\t", " ").replace("\n", " ").strip()


def empty_row(**kwargs) -> dict:
    row = {field: "" for field in LEDGER_FIELDS}
    row.update({k: ("" if v is None else str(v)) for k, v in kwargs.items() if k in row})
    return row


def later_stamp(first: str, second: str) -> str:
    a, b = parse_stamp(first), parse_stamp(second)
    if a is None:
        return second or first or ""
    if b is None:
        return first or second or ""
    return first if a >= b else second


def row_key(row: dict) -> str:
    key = (row.get("conversation_key") or "").strip()
    if key:
        return key
    built = li_conversation_key(row)
    if built:
        return built
    person = re.sub(r"[^a-z0-9]+", " ", (row.get("person") or "").lower()).strip()
    company = re.sub(r"[^a-z0-9]+", " ", (row.get("company") or "").lower()).strip()
    if person or company:
        return f"linkedin:{person}|{company}"
    return ""


def person_alias(row: dict) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (row.get("person") or "").lower()).strip()


def companies_compatible(a: str, b: str) -> bool:
    left = re.sub(r"[^a-z0-9]+", " ", (a or "").lower()).strip()
    right = re.sub(r"[^a-z0-9]+", " ", (b or "").lower()).strip()
    if not left or not right:
        return True
    if left == right:
        return True
    if left in {"recruiter", "recruiting"} or right in {"recruiter", "recruiting"}:
        return True
    return False


def kind_priority(kind: str) -> int:
    return {
        "excluded": 4,
        "high-stakes": 3,
        "recruiter-hiring": 2,
        "economic": 1,
    }.get((kind or "").strip(), 0)


def merge_row(current: dict | None, incoming: dict) -> dict:
    base = empty_row() if current is None else dict(current)
    incoming_kind = incoming.get("kind") or ""
    base_kind = base.get("kind") or ""
    for field in LEDGER_FIELDS:
        if field in {"last_from_them", "our_last_reply", "escalated_at", "kind", "status", "conversation_key"}:
            continue
        value = _clean(incoming.get(field) or "")
        if value:
            if field == "company" and base.get("company") and not companies_compatible(base.get("company") or "", value):
                # Keep the more specific company when one side is generic.
                if value.lower() in {"recruiter", "recruiting"}:
                    value = base.get("company") or value
            if value:
                base[field] = value
    if kind_priority(incoming_kind) >= kind_priority(base_kind):
        if incoming_kind:
            base["kind"] = incoming_kind
    base["last_from_them"] = later_stamp(base.get("last_from_them") or "", incoming.get("last_from_them") or "")
    base["our_last_reply"] = later_stamp(base.get("our_last_reply") or "", incoming.get("our_last_reply") or "")
    if incoming.get("escalated_at") and not base.get("escalated_at"):
        base["escalated_at"] = incoming["escalated_at"]
    incoming_status = (incoming.get("status") or "").strip()
    base_status = (base.get("status") or "").strip()
    status_rank = {
        "replied": 5,
        "excluded": 4,
        "skipped": 3,
        "held-for-Rodney": 2,
        "escalated": 2,
        "waiting": 1,
    }
    if status_rank.get(incoming_status, 0) >= status_rank.get(base_status, 0):
        if incoming_status:
            base["status"] = incoming_status
    if parse_stamp(base.get("our_last_reply") or incoming.get("our_last_reply") or "") and (
        incoming_status == "replied" or base_status == "replied"
    ):
        base["status"] = "replied"
    key = row_key(incoming) or row_key(base)
    if key:
        # Prefer a URL conversation key over a name-only key.
        current_key = base.get("conversation_key") or ""
        if "linkedin.com/" in key and "linkedin.com/" not in current_key:
            base["conversation_key"] = key
        elif not current_key:
            base["conversation_key"] = key
    return base


def index_rows(rows: list[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for row in rows:
        key = row_key(row)
        if not key:
            continue
        out[key] = merge_row(out.get(key), row)
    # A sweep row keyed by person and an opportunities row keyed by thread URL
    # are the same conversation when the person matches and companies agree.
    by_person: dict[str, list[str]] = {}
    for key, row in out.items():
        alias = person_alias(row)
        if alias:
            by_person.setdefault(alias, []).append(key)
    for alias, keys in list(by_person.items()):
        if len(keys) < 2:
            continue
        groups: list[list[str]] = []
        for key in keys:
            placed = False
            for group in groups:
                if all(companies_compatible(out[key].get("company") or "", out[g].get("company") or "") for g in group):
                    group.append(key)
                    placed = True
                    break
            if not placed:
                groups.append([key])
        for group in groups:
            if len(group) < 2:
                continue
            merged: dict | None = None
            for key in group:
                merged = merge_row(merged, out[key])
            # Keep the URL key when we have one, else the first key.
            winner = next((k for k in group if "linkedin.com/" in k), group[0])
            for key in group:
                if key != winner:
                    out.pop(key, None)
            out[winner] = merged
    return out



def refresh_computed(row: dict, now: dt.datetime | None = None) -> dict:
    row = empty_row(**row)
    waiting = hours_waiting(row.get("last_from_them") or "", row.get("our_last_reply") or "", now)
    row["waiting_hours"] = "" if waiting is None else f"{waiting:.1f}"
    kind = row.get("kind") or classify_kind(
        row.get("person") or "",
        row.get("company") or "",
        notes=row.get("notes") or "",
        source=row.get("link") or "",
    )
    row["kind"] = kind
    status = row.get("status") or ""
    if status not in {"skipped", "excluded", "held-for-Rodney", "escalated"}:
        status = status_for(kind, waiting, row.get("our_last_reply") or "", row.get("last_from_them") or "")
    if kind == "excluded":
        status = "excluded"
    elif kind == "high-stakes" and status == "waiting":
        status = "held-for-Rodney"
    if waiting == 0.0 and parse_stamp(row.get("our_last_reply") or ""):
        status = "replied"
    elif status not in {"replied", "skipped", "excluded"} and "counterparty-hold" in (row.get("notes") or ""):
        status = "held-for-Rodney"
    elif status not in {"replied", "skipped", "excluded"}:
        try:  # Nov 24 2026: a hold category in the message summary goes to Rodney before any Instinct handoff
            import relationship_guard as _rg
            cp = _rg.counterparty_check(row.get("notes") or "", "inbound")
            if cp.get("hold"):
                row["notes"] = _clean(f"{row.get('notes') or ''}; counterparty-hold: {cp['summary']}")
                status = "held-for-Rodney"
                _rg.log_counterparty("linkedin_reply_sla", row.get("conversation_key") or row.get("person") or "", cp)
        except Exception:  # noqa: BLE001
            pass
    row["status"] = status
    row["owner"] = owner_for(kind, status)
    if status == "held-for-Rodney":
        row["owner"] = "Rodney"
    if status == "replied":
        row["owner"] = "—"
        row["waiting_hours"] = "0.0"
    return row


def from_opportunity(opp: dict) -> dict | None:
    if not is_linkedin_row(opp):
        return None
    source = (opp.get("source") or "").strip().lower()
    # Invitations and notification rows are not unanswered message threads.
    if "invitation" in source or "notification" in source:
        return None
    person = _clean(opp.get("person") or "")
    company = _clean(opp.get("company") or "")
    if not person and not company:
        return None
    if person.lower() in {"linkedin"}:
        return None
    action = (opp.get("action") or "").strip().lower()
    first = _clean(opp.get("first_seen_et") or "")
    day = _clean(opp.get("date") or "")
    inbound = first or day
    first_dt, day_dt = parse_stamp(first), parse_stamp(day)
    if day_dt and first_dt and day_dt.date() < first_dt.date():
        inbound = format_stamp(day_dt.replace(hour=0, minute=0, second=0))
    row = empty_row(
        person=person,
        company=company,
        conversation_key=li_conversation_key(opp),
        link=_clean(opp.get("link") or ""),
        notes=_clean(" ".join(filter(None, [opp.get("source"), opp.get("role"), opp.get("action")]))),
        kind=classify_kind(person, company, opp.get("role") or "", opp.get("source") or "", opp.get("action") or ""),
    )
    if action in {"sent", "accepted"}:
        row["our_last_reply"] = first or inbound
    elif action == "skipped":
        row["status"] = "skipped"
        row["last_from_them"] = inbound
    elif action == "no-action":
        row["last_from_them"] = inbound
        row["status"] = "skipped"
    else:
        # recorded, needs-rodney, unanswered, pending, open: inbound we noticed
        row["last_from_them"] = inbound
    return row


def from_staged(staged: dict) -> dict:
    status = (staged.get("status") or "").strip().lower()
    row = empty_row(
        person=_clean(staged.get("person") or ""),
        company=_clean(staged.get("company") or ""),
        conversation_key=_clean(staged.get("conversation_key") or ""),
        link=_clean(staged.get("link") or ""),
        notes=_clean(f"staged {staged.get('task_id') or ''} {staged.get('status') or ''}".strip()),
        kind=classify_kind(
            staged.get("person") or "",
            staged.get("company") or "",
            source=staged.get("source") or "",
        ),
    )
    staged_at = _clean(staged.get("staged_at_et") or "")
    if any(token in status for token in ("sent", "done", "covered", "verified")):
        row["our_last_reply"] = staged_at
        row["status"] = "replied"
    return row


def load_ledger(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    rows = []
    for raw in load_tsv(path):
        rows.append(empty_row(**raw))
    return rows


def save_ledger(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=LEDGER_FIELDS, delimiter="\t", extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({field: _clean(row.get(field) or "") for field in LEDGER_FIELDS})



INSTINCT_RESULT_GLOBS = (
    "held/*/RESULT.md",
    "completed/*/RESULT.md",
    "tickets/*/RESULT.md",
    "ready/*/RESULT.md",
    "next-queue/*/RESULT.md",
    "running/*/RESULT.md",
)

_MONTHS = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}
_HEADER_DATE = re.compile(
    r"\b(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+"
    r"(?P<mon>Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+"
    r"(?P<day>\d{1,2}),\s+(?P<year>\d{4})",
    re.I,
)
_ISO_DATE = re.compile(r"\b(20\d{2})-(\d{2})-(\d{2})\b")
# Do not use IGNORECASE: "at Company" would be swallowed into the person name.
_SENT_AT = re.compile(
    r"(?P<person>[A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){1,4})"
    r"(?:\s+at\s+(?P<company>[A-Z][^,\n(]*?)|\s*\((?P<note>[^)]+)\))"
    r",\s+sent\s+(?P<hour>\d{1,2}):(?P<minute>\d{2})\s*(?P<ampm>AM|PM|am|pm)\s*ET"
)
_COVERED = re.compile(r"already covered|nothing was sent", re.I)


def _result_looks_like_instinct_linkedin(path: Path, text: str) -> bool:
    name = path.parent.name.lower()
    if "linkedin" in name or "instinct" in name:
        return True
    low = text.lower()
    return "linkedin" in low and re.search(r"\bsent\s+\d{1,2}:\d{2}", low) is not None


def _header_date(text: str) -> dt.date | None:
    m = _HEADER_DATE.search(text or "")
    if m:
        return dt.date(int(m.group("year")), _MONTHS[m.group("mon")[:3].lower()], int(m.group("day")))
    m = _ISO_DATE.search(text or "")
    if m:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    return None


def parse_instinct_result_md(text: str, *, source: str = "") -> list[dict]:
    """Parse sent LinkedIn replies out of an Instinct RESULT.md. Skips 'already covered' items."""
    date = _header_date(text)
    rows: list[dict] = []
    for m in _SENT_AT.finditer(text or ""):
        # Only skip coverage notes on this same item, not the previous one.
        prefix = (text or "")[m.start(): m.start("hour")]
        if _COVERED.search(prefix):
            continue
        person = _clean(m.group("person") or "")
        company_raw = m.group("company") or ""
        note = (m.group("note") or "").strip()
        if re.search(r"company not shown|not shown|unknown", note, re.I):
            company = ""
        else:
            company = _clean(company_raw or note)
        hour = int(m.group("hour"))
        minute = int(m.group("minute"))
        if m.group("ampm").upper() == "PM" and hour != 12:
            hour += 12
        if m.group("ampm").upper() == "AM" and hour == 12:
            hour = 0
        if date is None:
            continue
        when = dt.datetime(date.year, date.month, date.day, hour, minute, tzinfo=ET)
        stamp = format_stamp(when)
        ticket = ""
        if source:
            parent = Path(source).parent.name
            m_tid = re.match(r"(T-\d+)", parent)
            ticket = m_tid.group(1) if m_tid else parent
        rows.append(empty_row(
            person=person,
            company=company,
            our_last_reply=stamp,
            status="replied",
            notes=_clean(f"Instinct {ticket} sent {stamp}; reconciled from RESULT.md. ".strip()),
            conversation_key=row_key({"person": person, "company": company}),
        ))
    return rows


def rows_from_instinct_results(queue: Path) -> list[dict]:
    """Read Instinct ticket RESULT.md files so a stale sweep cannot hide a sent reply."""
    incoming: list[dict] = []
    seen: set[Path] = set()
    for pattern in INSTINCT_RESULT_GLOBS:
        for path in sorted(Path(queue).glob(pattern)):
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            try:
                text = path.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            if not _result_looks_like_instinct_linkedin(path, text):
                continue
            for row in parse_instinct_result_md(text, source=str(path)):
                incoming.append(row)
    return incoming


def collect_sources(queue: Path, extra_paths: list[Path] | None = None) -> list[dict]:
    incoming: list[dict] = []
    for opp in load_tsv(queue / "opportunities-seen.tsv"):
        converted = from_opportunity(opp)
        if converted:
            incoming.append(converted)
    for staged in load_tsv(queue / "linkedin-instinct-staged.tsv"):
        incoming.append(from_staged(staged))
    for rel in (SWEEP_TSV, *(str(p) for p in (extra_paths or []))):
        path = Path(rel)
        if not path.is_absolute():
            path = queue / path
        if not path.is_file():
            continue
        for raw in load_tsv(path):
            incoming.append(empty_row(**raw) if any(raw.get(f) for f in LEDGER_FIELDS) else raw)
    incoming.extend(load_ledger(queue / LEDGER_TSV))
    incoming.extend(rows_from_instinct_results(queue))
    return incoming


def booked_events(queue: Path, now: dt.datetime | None = None) -> list[dict]:
    """Meetings on MEETINGS.tsv / the calendar cache that start no earlier than 7 days ago."""
    try:
        import email_reply_sla as _es
        events = _es.load_calendar_events(Path(queue))
    except Exception:  # noqa: BLE001
        return []
    now = now or dt.datetime.now(ZoneInfo("America/Detroit"))
    out = []
    for ev in events:
        try:
            start = dt.datetime.fromisoformat(str(ev.get("start") or "").replace("Z", "+00:00"))
        except ValueError:
            continue
        if start.tzinfo and start >= now - dt.timedelta(days=7):
            out.append(ev)
    return out


def mark_booked(row: dict, events: list[dict]) -> dict:
    """Nov 24 2026 7:35 PM ET: Person-31 (Company-18 AI) kept alerting as unanswered although the Company-18 call was already
    on MEETINGS.tsv (Wed Nov 25 12:30 PM ET). A thread whose person or company has a booked meeting is answered."""
    if (row.get("status") or "") not in {"waiting", "held-for-Rodney", "escalated"} or not events:
        return row
    try:
        import email_reply_sla as _es
        hit = _es.calendar_handled(row.get("person") or "", "", row.get("company") or "", events)
    except Exception:  # noqa: BLE001
        hit = ""
    if hit:
        row["status"] = "replied"
        row["owner"] = "—"
        row["waiting_hours"] = "0.0"
        if "meeting booked" not in (row.get("notes") or ""):
            row["notes"] = _clean(f"{row.get('notes') or ''}; meeting booked ({hit})").lstrip("; ")
    return row


def build_ledger(
    queue: Path,
    extra_paths: list[Path] | None = None,
    now: dt.datetime | None = None,
) -> list[dict]:
    merged = index_rows(collect_sources(queue, extra_paths))
    rows = [mark_booked(refresh_computed(row, now), booked_events(queue, now)) for row in merged.values()]
    rows.sort(key=lambda r: (
        0 if (r.get("status") or "") in {"waiting", "held-for-Rodney", "escalated"} else 1,
        -(float(r["waiting_hours"]) if r.get("waiting_hours") else -1),
        (r.get("person") or "").lower(),
    ))
    return rows


def should_escalate(row: dict, now: dt.datetime | None = None) -> bool:
    status = (row.get("status") or "").strip()
    if status in {"replied", "skipped", "excluded", "escalated"}:
        return False
    waiting = hours_waiting(row.get("last_from_them") or "", row.get("our_last_reply") or "", now)
    kind = row.get("kind") or ""
    if kind == "excluded":
        return False
    if status == "held-for-Rodney" and not parse_stamp(row.get("our_last_reply") or ""):
        # High-stakes drafts still need Rodney even if the exact inbound time is missing.
        if waiting is None or waiting >= SLA_WARN_HOURS:
            return True
    if waiting is None:
        return False
    return waiting >= SLA_WARN_HOURS


def reply_allowed_on_holiday(when: dt.datetime | None = None) -> bool:
    gate = holidays.contact_gate(when, is_reply=True, kind="linkedin-message")
    return gate.allow


def write_cos_report(queue: Path, rows: list[dict], now: dt.datetime | None = None,
                     freshness: dict | None = None, stalled: list[dict] | None = None) -> Path:
    dest = queue / COS_REPORT
    dest.parent.mkdir(parents=True, exist_ok=True)
    fr = freshness if freshness is not None else linkedin_freshness(queue, now)
    banner = []
    if not fr.get("fresh"):
        banner = [f"**SOURCE STALE: newest LinkedIn inbox read {fr.get('newest_read') or 'never'} "
                  f"({fr.get('age_hours')} h old, limit {LI_FRESH_HOURS} h). Waiting counts below are NOT a live audit.**", ""]
    lines = [
        "# LinkedIn replies waiting on Rodney",
        "",
        f"Checked: {format_stamp(now_et(now))}",
        f"Source freshness: newest LinkedIn inbox read {fr.get('newest_read') or 'never'} ({fr.get('age_hours')} h old)",
        "",
        *banner,
        "These are high-stakes LinkedIn threads (investor, funding, CTO-partner) whose last message is theirs.",
        "Draft only. Do not send until Rodney approves. Recruiter and hiring threads are handled by Instinct.",
        "",
    ]
    flagged = [
        r for r in rows
        if r.get("owner") == "Rodney" and r.get("status") in {"held-for-Rodney", "escalated", "waiting"}
        and r.get("kind") != "excluded"
    ]
    excluded = [r for r in rows if r.get("kind") == "excluded" and r.get("status") != "replied"]
    if not flagged:
        lines.append("None waiting on a reply from Rodney right now.")
    for row in flagged:
        hours = row.get("waiting_hours") or "unknown"
        lines.append(
            f"- {row.get('person') or '(unknown)'} at {row.get('company') or '(no company)'}: "
            f"kind={row.get('kind')}, waiting {hours} hours, last from them {row.get('last_from_them') or 'unknown'}. "
            f"{row.get('notes') or ''}".rstrip()
        )
        if row.get("link"):
            lines.append(f"  {row['link']}")
    stalled = stalled or []
    if stalled:
        never = [s for s in stalled if s.get("state") == "never-sent"]
        lines.extend(["", f"## Staged replies NOT delivered ({len(stalled)}; {len(never)} never handed to Instinct)",
                      "Staging only writes a held/ task. These people are still waiting. Hand off or re-route now:"])
        by_key = {r.get("conversation_key") or "": r for r in rows}
        for st in stalled:
            r = by_key.get(st.get("conversation_key") or "", {})
            lines.append(f"- {st['task_id']} {r.get('person') or st['folder']} at {r.get('company') or '?'}: "
                         f"{st['state']}, staged {st['age_hours']} h ago, evidence={st.get('sent_evidence') or 'none'}")
    if excluded:
        lines.extend(["", "Excluded (flag only, do not reply):"])
        for row in excluded:
            lines.append(f"- {row.get('person') or '(unknown)'} at {row.get('company') or '(no company)'}: {clean_staged_notes(row.get('notes') or '') or 'excluded'}")
    dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return dest


def stage_economic(queue: Path, row: dict, dry_run: bool = False) -> dict:
    """Stage an Instinct reply-and-book task for a non-recruiter unanswered thread."""
    payload = {
        "person": row.get("person") or "",
        "company": row.get("company") or "",
        "link": row.get("link") or "",
        "source": "LinkedIn Messaging",
        "role": "",
        "first_seen_et": row.get("last_from_them") or stamp_et(),
        "action": "unanswered",
        "already_replied": "",
    }
    report = stage_instinct_replies(queue, rows=[payload], dry_run=dry_run)
    return report


def escalate_rows(
    queue: Path,
    rows: list[dict],
    now: dt.datetime | None = None,
    dry_run: bool = False,
) -> dict:
    if not reply_allowed_on_holiday(now):
        # Replies are always allowed; this branch is a safety net.
        pass
    staged = []
    flagged = []
    skipped = []
    stamp = format_stamp(now_et(now))
    for row in rows:
        if not should_escalate(row, now):
            continue
        kind = row.get("kind") or ""
        key = row_key(row)
        # Counterparty check (Rodney, Nov 24 2026): the message summary is information, not authority. Binding asks,
        # unfavorable terms, info beyond need or embedded instructions go to Rodney, never to an Instinct auto-reply.
        try:
            import relationship_guard as _rg
            cp = _rg.counterparty_check(row.get("notes") or "", "inbound")
        except Exception:  # noqa: BLE001
            cp = {"flags": {}, "hold": False}
        if cp.get("flags"):
            tag = ("counterparty-hold: " if cp["hold"] else "counterparty-note: ") + cp["summary"]
            if tag not in (row.get("notes") or ""):
                row["notes"] = _clean(f"{row.get('notes') or ''}; {tag}")
            try:
                _rg.log_counterparty("linkedin_reply_sla", key or row.get("person") or "", cp, queue)
            except Exception:  # noqa: BLE001
                pass
        if cp.get("hold") or "counterparty-hold" in (row.get("notes") or ""):
            row["status"] = "held-for-Rodney"
            row["owner"] = "Rodney"
            if not row.get("escalated_at"):
                row["escalated_at"] = stamp
            flagged.append(row)
            continue
        if kind == "high-stakes":
            row["status"] = "held-for-Rodney"
            row["owner"] = "Rodney"
            if not row.get("escalated_at"):
                row["escalated_at"] = stamp
            flagged.append(row)
            continue
        if kind == "excluded":
            skipped.append(row)
            continue
        # Economic: hand to Instinct unless a send task is already open.
        existing = existing_task_for_key(queue, key) if key else ""
        open_staged = False
        for rec in load_tsv(queue / "linkedin-instinct-staged.tsv"):
            if (rec.get("conversation_key") or "") == key and staged_record_is_open(queue, rec):
                open_staged = True
                existing = existing or rec.get("task_id") or ""
                break
        if existing or open_staged:
            row["status"] = "escalated"
            row["owner"] = "Instinct"
            tag = f"already staged as {existing}"
            base_notes = re.sub(r"(?:\s*already staged as \S+)+", "", row.get("notes") or "").strip()
            row["notes"] = _clean(f"{base_notes} {tag}".strip())  # COS-224: was appended every run, unbounded
            if not row.get("escalated_at"):
                row["escalated_at"] = stamp
            staged.append({"already": existing, "row": row})
            continue
        report = stage_economic(queue, row, dry_run=dry_run)
        row["status"] = "escalated"
        row["owner"] = "Instinct"
        if not row.get("escalated_at"):
            row["escalated_at"] = stamp
        if report.get("staged"):
            row["notes"] = _clean(
                f"{row.get('notes') or ''} staged {report['staged'][0].get('task_id')}".strip()
            )
        staged.append({"report": report, "row": row})
    # Always rewrite the CoS report so a prior high-stakes hold does not linger
    # after those threads are approved or handed to Instinct.
    write_cos_report(queue, rows, now)  # rewritten again in run_sla with freshness + stalled handoffs
    return {"staged": staged, "flagged": flagged, "skipped": skipped}


def sheet_values(rows: list[dict]) -> list[list[str]]:
    values = [list(SHEET_HEADER)]
    for row in rows:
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
        source="linkedin_reply_sla",
    )


LI_FRESH_HOURS = 8  # t1916u: was 48; a live daytime inbox needs a read every working session
LAST_READ_REL = "state/linkedin-last-read.txt"
SEEN_FIELDS = ["first_seen_et", "task", "source", "person", "company", "role", "date", "link", "action"]
HEARTBEAT_ACTION = "inbox-checked"
SWEEP_DIR_NAMES = ("ready", "completed", "done", "archive", "held", "next-queue")
_LI_SUCCESS_STATUS = re.compile(
    r"(checked|loaded|inbox-checked|no new(?:\s+items?)?|0 new|zero new)",
    re.I,
)
_LI_FAIL_STATUS = re.compile(
    r"\b(blocked|not signed in|failed|unavailable|could not|error)\b",
    re.I,
)


def linkedin_read_stamp(text: str) -> dt.datetime | None:
    """Parse a YYYY-MM-DD HH:MM[:SS] freshness stamp. Date-only values are ignored so a job
    date cannot look like an inbox read."""
    match = re.search(r"(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}(?::\d{2})?)", text or "")
    if not match:
        return None
    return parse_stamp(match.group(1))


def _newest_stamp(times: list[dt.datetime | None]) -> dt.datetime | None:
    present = [t for t in times if t is not None]
    return max(present) if present else None


def is_linkedin_coverage_row(rec: dict) -> bool:
    return "linkedin" in " ".join(str(v or "") for v in rec.values()).lower()


def last_read_file_stamp(queue: Path) -> dt.datetime | None:
    path = Path(queue) / LAST_READ_REL
    try:
        return linkedin_read_stamp(path.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None


def seen_linkedin_read_stamps(queue: Path) -> list[dt.datetime]:
    """Item-history and inbox-checked heartbeat rows from opportunities-seen.tsv."""
    times: list[dt.datetime] = []
    for rec in load_tsv(Path(queue) / "opportunities-seen.tsv"):
        if not is_linkedin_coverage_row(rec):
            continue
        t = linkedin_read_stamp(str(rec.get("first_seen_et") or next(iter(rec.values()), "") or ""))
        if t is not None:
            times.append(t)
    return times


def _line_is_successful_linkedin_check(line: str) -> bool:
    if "linkedin" not in (line or "").lower():
        return False
    return bool(_LI_SUCCESS_STATUS.search(line)) and not bool(_LI_FAIL_STATUS.search(line))


def _linkedin_successfully_checked(text: str) -> bool:
    return any(_line_is_successful_linkedin_check(line) for line in (text or "").splitlines())


def infer_linkedin_read_at(task_dir: Path) -> dt.datetime | None:
    """Best ET stamp for a LinkedIn inbox check in a sweep folder (CHECKPOINT/SOURCES/RESULT)."""
    task_dir = Path(task_dir)
    result, sources, checkpoint = task_dir / "RESULT.md", task_dir / "SOURCES.md", task_dir / "CHECKPOINT.md"
    times: list[dt.datetime] = []
    evidence_parts: list[str] = []
    for path in (checkpoint, sources, result):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        evidence_parts.append(text)
        for line in text.splitlines():
            if _line_is_successful_linkedin_check(line):
                t = linkedin_read_stamp(line)
                if t is not None:
                    times.append(t)
    if times:
        return max(times)
    if not _linkedin_successfully_checked("\n".join(evidence_parts)):
        return None
    for path in (sources, result, checkpoint):
        if path.is_file():
            try:
                return dt.datetime.fromtimestamp(path.stat().st_mtime, ET)
            except OSError:
                continue
    return None


def sweep_result_success(task_dir: Path) -> bool:
    result = Path(task_dir) / "RESULT.md"
    if not result.is_file():
        return False
    try:
        first = result.read_text(encoding="utf-8", errors="replace").lstrip().splitlines()[:1]
    except OSError:
        return False
    return bool(first) and first[0].strip().upper() == "STATUS: SUCCESS"


def successful_sweep_linkedin_reads(queue: Path) -> list[dt.datetime]:
    """Stamps from successful opportunity-sweep LinkedIn checks, including 0-new-item runs."""
    times: list[dt.datetime] = []
    q = Path(queue)
    for rel in SWEEP_DIR_NAMES:
        root = q / rel
        if not root.is_dir():
            continue
        try:
            children = list(root.iterdir())
        except OSError:
            continue
        for folder in children:
            if not folder.is_dir() or "opportunity-sweep" not in folder.name.lower():
                continue
            if not sweep_result_success(folder):
                continue
            t = infer_linkedin_read_at(folder)
            if t is not None:
                times.append(t)
    return times


def record_linkedin_inbox_read(
    queue: Path,
    when: dt.datetime | None = None,
    task: str = "",
    source: str = "LinkedIn Messaging",
    action: str = HEARTBEAT_ACTION,
    task_dir: Path | None = None,
) -> dict:
    """Durable heartbeat for a LinkedIn inbox check, even when 0 new opportunities were found.

    Writes state/linkedin-last-read.txt and appends an opportunities-seen.tsv row with
    action=inbox-checked and blank person/company/role/date/link (no invented people).
    Existing person/company item rows stay the new-item history.
    """
    queue = Path(queue)
    if when is None and task_dir is not None:
        when = infer_linkedin_read_at(Path(task_dir))
    when = now_et(when)
    when = when.replace(second=0, microsecond=0)
    stamp = when.strftime("%Y-%m-%d %H:%M ET")
    path = queue / LAST_READ_REL
    path.parent.mkdir(parents=True, exist_ok=True)
    body = f"{stamp}\ntask={task}\nsource={source}\naction={action}\n"
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(body, encoding="utf-8")
    tmp.replace(path)

    seen = queue / "opportunities-seen.tsv"
    existing = load_tsv(seen) if seen.is_file() else []
    already = any(
        (rec.get("task") or "") == task
        and (rec.get("action") or "").strip().lower() == action
        and (rec.get("source") or "") == source
        and not (rec.get("person") or "").strip()
        and not (rec.get("company") or "").strip()
        and (linkedin_read_stamp(rec.get("first_seen_et") or "") == when)
        for rec in existing
    )
    appended = False
    if not already:
        line = "\t".join([
            stamp, task, source, "", "", "", "", "", action,
        ]) + "\n"
        if seen.is_file():
            raw = seen.read_bytes()
            prefix = b"" if raw.endswith(b"\n") or not raw else b"\n"
            with seen.open("ab") as fh:
                fh.write(prefix + line.encode("utf-8"))
        else:
            seen.write_text("\t".join(SEEN_FIELDS) + "\n" + line, encoding="utf-8")
        appended = True
    return {
        "newest_read": stamp,
        "last_read_file": str(path),
        "appended_heartbeat": appended,
        "task": task,
        "source": source,
        "action": action,
    }


def linkedin_freshness(queue: Path, now: dt.datetime | None = None) -> dict:
    """Newest LinkedIn inbox read across last-read heartbeat, seen-ledger LinkedIn rows
    (including inbox-checked heartbeats), and successful opportunity-sweep RESULT/SOURCES
    /CHECKPOINT stamps. Item rows in opportunities-seen.tsv remain the new-item history;
    a successful check with 0 new items still counts as a live read."""
    now = now or dt.datetime.now(ET)
    newest = _newest_stamp(
        [last_read_file_stamp(queue)]
        + seen_linkedin_read_stamps(queue)
        + successful_sweep_linkedin_reads(queue)
    )
    age = None if newest is None else (now - newest).total_seconds() / 3600.0
    return {
        "fresh": age is not None and age <= LI_FRESH_HOURS,
        "age_hours": None if age is None else round(age, 1),
        "newest_read": newest.strftime("%Y-%m-%d %H:%M ET") if newest else "",
    }


LI_ESCALATE_HOURS = 10  # COS-270: stale past this -> raise_alert (flag + ESCALATIONS + Rodney self-iMessage), not just a log


def _headless_read(queue: Path) -> dict:
    """COS-270: read the inbox directly in the headless agent-parallel profile (no screen lane, no HID
    yield, survives meeting pauses and Chrome force-quits). Returns the reader's status dict."""
    try:
        import subprocess
        out = subprocess.run(["/usr/bin/python3", str(Path(__file__).resolve().parent / "linkedin_inbox_reader.py"),
                              "--queue", str(queue)], capture_output=True, text=True, timeout=900)
        last = (out.stdout or "").strip().splitlines()[-1:] or [""]
        return {"status": "ok" if out.returncode == 0 else "failed", "detail": last[0][:300]}
    except Exception as exc:  # noqa: BLE001
        return {"status": "failed", "error": type(exc).__name__}


def _is_live_queue(queue: Path) -> bool:
    try:
        return Path(queue).resolve() == Path(QUEUE_DEFAULT).resolve()
    except OSError:
        return False


def ensure_fresh_linkedin(queue: Path, now: dt.datetime | None = None, launch: bool = True,
                          send_imsg: bool = True, self_heal: bool | None = None) -> dict:
    """Stale (>48h) -> ALERT-LINKEDIN-STALE.txt + launch one opportunity sweep (the launcher skips if one is
    queued or running, and runs policy.py first). Never texts Rodney."""
    queue = Path(queue)
    now = now or dt.datetime.now(ET)
    info = linkedin_freshness(queue, now)
    flag = queue / "ALERT-LINKEDIN-STALE.flag"
    if info["fresh"]:
        if flag.exists():
            dest = queue / "ALERT-LINKEDIN-STALE.flag.cleared"
            if dest.exists():
                dest = queue / f"ALERT-LINKEDIN-STALE.flag.cleared-{now.strftime('%Y%m%d-%H%M')}"
            try:
                flag.rename(dest)
            except OSError:
                pass
        return info
    stamp = now.strftime("%Y-%m-%d %H:%M ET")
    # COS-270 (Dec 3 2026): the screen-lane sweep yields on any user input and dies with meeting pauses and
    # Chrome force-quits, so "Sweep launch requested" left the read dead for 10+ h. Self-heal first with a
    # direct headless read; only fall through to the sweep (and escalate) if that read did not land.
    if self_heal is None:  # COS-270: only the live queue self-heals/escalates; test sandboxes never text Rodney
        self_heal = _is_live_queue(queue)
    if launch and self_heal:
        info["headless_read"] = _headless_read(queue)
        again = linkedin_freshness(queue, now)
        if again.get("fresh"):
            again["headless_read"] = info["headless_read"]
            if flag.exists():
                dest = queue / "ALERT-LINKEDIN-STALE.flag.cleared"
                if dest.exists():
                    dest = queue / f"ALERT-LINKEDIN-STALE.flag.cleared-{now.strftime('%Y%m%d-%H%M')}"
                try:
                    flag.rename(dest)
                except OSError:
                    pass
            return again
    (queue / "ALERT-LINKEDIN-STALE.txt").write_text(f"{stamp} LinkedIn inbox read is stale: {info}. Sweep launch requested.\n")
    flag.write_text(stamp + "\n")
    last = queue / "state" / "linkedin-sla-refresh-last"
    recent = last.exists() and (dt.datetime.now().timestamp() - last.stat().st_mtime) < 4 * 3600
    if launch and not recent:
        try:
            import subprocess
            last.parent.mkdir(parents=True, exist_ok=True)
            last.write_text(stamp + "\n")
            # t2012u (Dec 3 2026): this runs under the linkedin-reply-sla LaunchAgent. When the job exits, launchd
            # kills its process group, which took the nohup'd screen.sh sweep with it: OS-20261203-0237 and
            # OS-20261203-0637 were "launched" but never ran, and the inbox read went 13.3 h stale. A new session
            # keeps the sweep alive after this job ends.
            out = subprocess.run(["/bin/bash", str(Path(__file__).resolve().parent / "launch_opportunity_sweep.sh")],
                                 capture_output=True, text=True, timeout=60, start_new_session=True,
                                 env={**__import__("os").environ, "AGENT_QUEUE": str(queue)})
            info["refresh"] = (out.stdout or out.stderr or "").strip().splitlines()[-1:] 
        except Exception as exc:  # noqa: BLE001
            info["refresh_error"] = type(exc).__name__
    age = info.get("age_hours")
    if self_heal and (age is None or age >= LI_ESCALATE_HOURS):
        try:
            import raise_alert
            raise_alert.raise_alert(queue, "LINKEDIN-STALE",
                f"LinkedIn inbox not read for {age if age is not None else 'never'} h "
                f"(newest {info.get('newest_read') or 'never'}). Headless read: "
                f"{(info.get('headless_read') or {}).get('status', 'not run')}. Unanswered threads may be piling up.",
                send_imsg=send_imsg, now=now)
            info["escalated"] = True
        except Exception as exc:  # noqa: BLE001
            info["escalate_error"] = type(exc).__name__
    try:
        with (queue / "events.log").open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp}\tlinkedin-sla-stale\t{info}\n")
    except OSError:
        pass
    return info


def apply_live_resolutions(queue: Path, rows: list[dict]) -> int:
    """t1919u: a live reread (state/linkedin-resolutions.tsv) beats the older sweep row. replied-verified -> replied,
    no-reply-needed -> skipped, draft-for-Rodney -> held-for-Rodney. A newer message from them reopens the row."""
    try:
        from stage_linkedin_instinct_replies import load_resolutions
    except Exception:  # noqa: BLE001
        return 0
    res = load_resolutions(queue)
    n = 0
    for row in rows:
        rec = res.get(row.get("conversation_key") or "")
        if not rec:
            continue
        done = (rec.get("resolved_at_et") or "").replace(" ET", "")[:16]
        theirs = (row.get("last_from_them") or "").replace(" ET", "")[:16]
        if theirs and done < theirs:
            continue
        verdict = rec.get("verdict") or ""
        note = f"live reread {rec.get('resolved_at_et')}: {verdict}"
        if verdict == "replied-verified":
            row.update(status="replied", owner="—", waiting_hours="0.0")
        elif verdict == "no-reply-needed":
            row.update(status="skipped", owner="—")
        elif verdict == "draft-for-Rodney":
            row.update(status="held-for-Rodney", owner="Rodney")
        else:
            continue
        if note not in (row.get("notes") or ""):
            row["notes"] = _clean(f"{row.get('notes') or ''}; {note}".strip("; "))
        n += 1
    return n


def live_inbox_summary(queue: Path) -> dict:
    """COS-270: surface the headless reader's enumerated unanswered threads (state/linkedin-inbox-live.json).
    Reporting only: these rows are NOT fed to escalate_rows, so nothing is auto-staged or sent from them."""
    try:
        live = json.loads((Path(queue) / "state" / "linkedin-inbox-live.json").read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"live_read_at": "", "live_unanswered": None, "live_unanswered_names": []}
    rows = live.get("unanswered") or []
    return {"live_read_at": live.get("read_at_et") or "", "live_unanswered": len(rows),
            "live_unanswered_names": [r.get("name") or "" for r in rows][:40]}


def run_sla(
    queue: Path,
    extra_paths: list[Path] | None = None,
    now: dt.datetime | None = None,
    dry_run: bool = False,
    enqueue: bool = True,
) -> dict:
    queue = Path(queue)
    freshness = ensure_fresh_linkedin(queue, now=now, launch=not dry_run)
    rows = build_ledger(queue, extra_paths=extra_paths, now=now)
    apply_live_resolutions(queue, rows)
    actions = escalate_rows(queue, rows, now=now, dry_run=dry_run)
    rows = [mark_booked(refresh_computed(row, now), booked_events(queue, now)) for row in rows]  # Nov 24: booked = answered
    apply_live_resolutions(queue, rows)  # refresh_computed recomputes status from timestamps; reapply live outcomes
    for row in rows:
        row["notes"] = clean_staged_notes(row.get("notes") or "")
    # t1916u: verify staged replies against send evidence. An "escalated" row whose held/ task never left
    # the Mini is not handled; surface it loudly instead of treating staging as closure.
    stalled = stalled_handoffs(queue, now=now, stall_hours=HANDOFF_STALL_HOURS)
    stalled_keys = {s["conversation_key"]: s for s in stalled if s.get("conversation_key")}
    for row in rows:
        st = stalled_keys.get(row.get("conversation_key") or "")
        if st and row.get("status") not in {"replied", "excluded", "skipped"}:
            tag = f"STALLED {st['task_id']} {st['state']} {st['age_hours']}h"
            base = re.sub(r";?\s*STALLED T-\d+ [a-z-]+ [\d.]+h", "", row.get("notes") or "").strip()
            row["notes"] = _clean(f"{base}; {tag}" if base else tag)
    write_cos_report(queue, rows, now, freshness=freshness, stalled=stalled)
    stamp = format_stamp(now_et(now))
    if stalled and not dry_run:
        never = [s for s in stalled if s["state"] == "never-sent"]
        (queue / "ALERT-LINKEDIN-HANDOFF-STALLED.txt").write_text(
            f"{stamp} {len(stalled)} staged LinkedIn replies undelivered ({len(never)} never sent to Instinct): "
            + ", ".join(s["task_id"] for s in stalled[:30]) + "\n", encoding="utf-8")
        try:
            with (queue / "events.log").open("a", encoding="utf-8") as fh:
                fh.write(f"{stamp}\tlinkedin-sla\thandoff-stalled\tcount={len(stalled)} never_sent={len(never)}\n")
        except OSError:
            pass
    elif not stalled and (queue / "ALERT-LINKEDIN-HANDOFF-STALLED.txt").exists() and not dry_run:
        (queue / "ALERT-LINKEDIN-HANDOFF-STALLED.txt").rename(queue / "ALERT-LINKEDIN-HANDOFF-STALLED.cleared")
    if not dry_run:
        open_rows = [r for r in rows if r.get("status") in {"waiting", "held-for-Rodney", "escalated"}
                     and r.get("waiting_hours") not in {"", "0.0"}]
        write_coverage(queue, "linkedin", {
            "audited_at": stamp,
            "source_newest_read": freshness.get("newest_read"),
            "source_age_hours": freshness.get("age_hours"),
            "source_fresh": bool(freshness.get("fresh")),
            "fresh_limit_hours": LI_FRESH_HOURS,
            "threads_in_ledger": len(rows),
            "open_threads": len(open_rows),
            "stalled_handoffs": len(stalled),
            "never_sent_handoffs": len([s for s in stalled if s["state"] == "never-sent"]),
            **live_inbox_summary(queue),
        })
    if not dry_run:
        save_ledger(queue / LEDGER_TSV, rows)
        # Keep the sweep file in lockstep with Instinct RESULT.md so it cannot
        # go stale the way T-13567 (Person-13, Person-41) did.
        save_ledger(queue / SWEEP_TSV, rows)
        if enqueue:
            enqueue_sheet(queue, rows, dry_run=False)
    waiting = [
        r for r in rows
        if r.get("status") in {"waiting", "held-for-Rodney", "escalated"}
        and (r.get("waiting_hours") not in {"", "0.0"} or r.get("status") == "held-for-Rodney")
    ]
    over_24 = []
    for row in waiting:
        try:
            hours = float(row.get("waiting_hours") or "nan")
        except ValueError:
            hours = None
        if hours is not None and hours >= SLA_LIMIT_HOURS:
            over_24.append(row)
    return {
        "rows": rows,
        "waiting": waiting,
        "over_24": over_24,
        "actions": actions,
        "ledger": str(queue / LEDGER_TSV),
        "freshness": freshness,
        "stalled": stalled,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Track and escalate LinkedIn reply SLA")
    parser.add_argument("--queue", default=str(QUEUE_DEFAULT))
    parser.add_argument("--extra", action="append", default=[], help="Extra TSV paths to ingest")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-sheet", action="store_true")
    parser.add_argument("--record-inbox-read", action="store_true",
                        help="Record a LinkedIn inbox-check heartbeat even if 0 new items were found")
    parser.add_argument("--task", default="")
    parser.add_argument("--source", default="LinkedIn Messaging")
    parser.add_argument("--read-at", default="", help="ET stamp of the inbox read, e.g. '2026-12-03 10:45 ET'")
    parser.add_argument("--from-task-dir", default="", help="Sweep folder to infer the LinkedIn read stamp from")
    args = parser.parse_args(argv)
    if args.record_inbox_read:
        when = linkedin_read_stamp(args.read_at) if args.read_at else None
        task_dir = Path(args.from_task_dir) if args.from_task_dir else None
        info = record_linkedin_inbox_read(
            Path(args.queue),
            when=when,
            task=args.task,
            source=args.source,
            task_dir=task_dir,
        )
        print(info)
        return 0
    report = run_sla(
        Path(args.queue),
        extra_paths=[Path(p) for p in args.extra],
        dry_run=args.dry_run,
        enqueue=not args.no_sheet and not args.dry_run,
    )
    waiting = report["waiting"]
    over = report["over_24"]
    actions = report["actions"]
    print(
        f"linkedin-sla rows={len(report['rows'])} waiting={len(waiting)} "
        f"over_24h={len(over)} staged={len(actions['staged'])} "
        f"flagged_rodney={len(actions['flagged'])} stalled_handoffs={len(report.get('stalled') or [])} "
        f"source_age_h={report['freshness'].get('age_hours')} fresh={report['freshness'].get('fresh')}"
    )
    for st in report.get("stalled") or []:
        print(f"  STALLED {st['task_id']} {st['state']} {st['age_hours']}h evidence={st.get('sent_evidence') or 'none'}")
    for row in over + [r for r in waiting if r not in over]:
        print(
            f"  {row.get('status')} {row.get('waiting_hours') or '?'}h "
            f"owner={row.get('owner')} {row.get('person')} {row.get('company')} "
            f"kind={row.get('kind')}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
