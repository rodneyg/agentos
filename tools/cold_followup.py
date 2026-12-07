"""Stage and guard cold-email follow-ups.

Only follow-ups to cold sends that are 5+ days old with no reply and no bounce,
one per thread, never a duplicate of a prior follow-up (sent-ledger and Gmail Sent).
Addresses must be a published founder or contact-page address, never a CX/support
inbox. Subjects use "Topic - Name". Staging uses tools/send_queue.py (the path the
sender actually reads) and never sends mail.

The missing-follow-up guard is hooked from email_reply_sla.run_sla (launchd every
2 hours, including around the daily 8:30 AM follow-up sweep) and can be run as:

    python3 tools/cold_followup.py guard
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import re
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import consulting_copy
import outreach_stager
import outreach_sender
import send_queue

ET = ZoneInfo("America/Detroit")
FOLLOWUP_DAYS = 5
HOURLY_CAP = 20
DAILY_CAP = 150
SLOT_MINUTES = 60 // HOURLY_CAP  # 3 minutes -> 20/hour
TASK_ID = "cold-followup-20261130"
DEFAULT_RELEASE = dt.datetime(2026, 11, 30, 6, 1, tzinfo=ET)
HOLD_REASON = "Thanksgiving blackout; release Mon Nov 30 9:00 AM ET (cold follow-up)"
OPT_OUT = consulting_copy.OPT_OUT
FOLLOWUP_HINT = re.compile(r"\bfollow[ -]?up\b|\bfollowing up\b|\bcircling back\b", re.I)
EM_EN_DASH = re.compile(r"[\u2014\u2013\u2212\u2010\u2011\u2012\u2015]")
EMAIL_RE = re.compile(r"[A-Z0-9._%+\-]+@[A-Z0-9.\-]+\.[A-Z]{2,}", re.I)

# Guessed generics that are not treated as published contact-page addresses.
BLOCKED_LOCAL = {"info", "admin", "office", "billing", "sales", "noreply", "no-reply", "donotreply"}
# Role locals commonly published on a contact or partnerships page (not CX).
PUBLISHED_ROLE_LOCAL = {
    "partners", "partnerships", "hello", "creator", "affiliates",
    "marketing", "influencers", "social", "press", "media",
}

ACTIVE_INTERVIEW = {
    "company-11", "company-01", "company-02", "company-03", "company-03", "company-04",
    "company-05", "company-06", "company-07", "company-08", "company-08 health", "company-09", "company-09 studios",
}
NO_GO_COMPANIES = {"formerco", "partnerco"}
EXCLUDED_PEOPLE = {"Person-02", "Person-01", "person-61", "Person-06"}
EXCLUDED_DOMAINS = {
    "company-11.com", "company-01.com", "company-02.auto", "company-02.com", "company-03.com",
    "nestcompany-04.com", "usecompany-04.com", "company-04.com", "company-05tutor.com", "company-05.com",
    "company-06.com", "company-07.com", "partnerco.com", "formerco.com", "joincompany-08.com",
    "company-09.com", "company-09.studio", "company-09studios.com",
}
INVESTOR_DOMAINS = re.compile(r"(\.vc$|ventures\.|capital\.|Person-54\.com$)", re.I)

DOMAIN_NAMES = {
    "base44.com": "Base44",
    "plaud.ai": "Plaud",
    "surfshark.com": "Surfshark",
    "threatlocker.com": "ThreatLocker",
    "beehiiv.com": "beehiiv",
    "mailtrap.io": "Mailtrap",
    "nativephp.com": "NativePHP",
    "hostingermedia.com": "Hostinger",
    "macro.com": "Macro",
    "magellan.ai": "Magellan",
    "1password.com": "1Password",
    "mercury.com": "Mercury",
    "relocate.me": "Relocate",
    "manager.dev": "Manager",
    "honigmanmedia.com": "Honigman Media",
    "techtalksweekly.io": "Tech Talks Weekly",
    "atchisontechnology.com": "Atchison Technology",
    "devleader.ca": "Dev Leader",
    "diversifytech.co": "Diversify Tech",
}

PERSON_NAMES = {
    "contact-ed513198@example.com": "Jim",
    "contact-d15ca6ad@example.com": "Andrew",
    "contact-7081a930@example.com": "Anton",
    "contact-1c41fe90@example.com": "Brian",
    "contact-00c7cbe5@example.com": "Cmecid",
    "contact-fc1b5bfa@example.com": "Lee",
    "contact-49ecbc44@example.com": "Peter Friese",
    "contact-178897d9@example.com": "Veni",
    "contact-782d804a@example.com": "Xuyang",
}


def now_et(when: dt.datetime | None = None) -> dt.datetime:
    if when is None:
        return dt.datetime.now(tz=ET)
    if when.tzinfo is None:
        return when.replace(tzinfo=ET)
    return when.astimezone(ET)


def parse_et(value: str) -> dt.datetime | None:
    return send_queue.parse_et(value)


def followup_due_at(sent_at: dt.datetime) -> dt.datetime:
    return sent_at + dt.timedelta(days=FOLLOWUP_DAYS)


def normalize_addr(value: str) -> str:
    return (value or "").strip().lower()


def is_email(value: str) -> bool:
    text = (value or "").strip()
    return bool(EMAIL_RE.fullmatch(text))


def local_part(email: str) -> str:
    return (email or "").split("@", 1)[0].lower()


def domain_part(email: str) -> str:
    if "@" not in (email or ""):
        return ""
    return email.rsplit("@", 1)[-1].lower()


def is_cx_or_support(email: str) -> bool:
    if outreach_stager.is_cx_queue(email):
        return True
    return local_part(email) in {"support", "help", "helpdesk", "orders", "customerservice", "cs"}


def is_published_contact_or_founder(email: str, inbox_type: str = "") -> bool:
    """Allow only a published founder or contact-page address. Never CX/support or guessed info@."""
    addr = normalize_addr(email)
    if not is_email(addr):
        return False
    if is_cx_or_support(addr):
        return False
    local = local_part(addr)
    if local in BLOCKED_LOCAL:
        return False
    if local in PUBLISHED_ROLE_LOCAL:
        return True
    kind = (inbox_type or "").strip().lower()
    if kind == "named_or_other":
        return True
    # Personal-looking founder address (name or name.name).
    if re.fullmatch(r"[a-z]+(?:[._][a-z]+)+", local) or re.fullmatch(r"[a-z]{2,}", local):
        if local not in outreach_stager.DEFAULT_CX_PREFIXES and local not in BLOCKED_LOCAL:
            return True
    return False


def exclusion_reason(email: str, subject: str = "", campaign: str = "") -> str:
    addr = normalize_addr(email)
    if not addr:
        return "missing address"
    person = local_part(addr).replace(".", " ").replace("_", " ")
    blob = " ".join([addr, subject or "", campaign or "", person]).lower()
    if any(name in blob for name in EXCLUDED_PEOPLE):
        return "excluded person"
    dom = domain_part(addr)
    if dom in EXCLUDED_DOMAINS:
        return f"excluded domain {dom}"
    if any(name in blob for name in ACTIVE_INTERVIEW | NO_GO_COMPANIES):
        return "excluded company"
    if INVESTOR_DOMAINS.search(dom) or (campaign or "").lower() in {"investor-reconnect", "warm-catchup"}:
        return "investor/reconnect needs Rodney"
    if (campaign or "").lower() in {"in-thread-reply", "job-followup"}:
        return "not a first-touch cold send"
    return ""


def _read_tsv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh, delimiter="\t"))


def latest_outcomes_path(queue: Path) -> Path | None:
    state = Path(queue) / "state"
    files = sorted(state.glob("outreach-outcomes-*.tsv")) if state.is_dir() else []
    if files:
        return files[-1]
    for cand in (Path(queue) / "outreach-outcomes.tsv", Path(queue) / "state" / "outreach-outcomes.tsv"):
        if cand.is_file():
            return cand
    return None


def display_name(email: str, subject: str = "", campaign: str = "") -> str:
    addr = normalize_addr(email)
    if addr in PERSON_NAMES:
        return PERSON_NAMES[addr]
    if local_part(addr) in PUBLISHED_ROLE_LOCAL or local_part(addr) == "hello":
        return DOMAIN_NAMES.get(domain_part(addr), domain_part(addr).split(".")[0].title())
    if addr in {k.lower(): v for k, v in PERSON_NAMES.items()}:
        return PERSON_NAMES[addr]
    local = local_part(addr)
    if re.fullmatch(r"[a-z]+(?:[._][a-z]+)+", local):
        return " ".join(part.capitalize() for part in re.split(r"[._]", local))
    if re.fullmatch(r"[a-z]{2,}", local) and local not in PUBLISHED_ROLE_LOCAL:
        return local.capitalize()
    return DOMAIN_NAMES.get(domain_part(addr), domain_part(addr).split(".")[0].title())


def topic_for(campaign: str, subject: str) -> str:
    camp = (campaign or "").lower()
    if camp == "podcast-sponsor" or "sponsoring beat the odds" in (subject or "").lower():
        return "Podcast sponsor follow-up"
    if camp == "recommendation-swap" or "recommendation swap" in (subject or "").lower():
        return "Recommendation swap follow-up"
    return "Follow-up"


def subject_for(campaign: str, original_subject: str, name: str) -> str:
    subject = outreach_sender.subject_form(f"{topic_for(campaign, original_subject)} - {name}", name)
    if EM_EN_DASH.search(subject):
        subject = EM_EN_DASH.sub("-", subject)
    return subject


def body_for(campaign: str, name: str, email: str) -> str:
    camp = (campaign or "").lower()
    first = (name or "").split()[0] if name else "there"
    role_local = local_part(email) in PUBLISHED_ROLE_LOCAL or local_part(email) == "hello"
    hello = f"Hi {name} team," if role_local else f"Hi {first},"
    if camp == "podcast-sponsor" or "sponsoring" in camp:
        mid = (
            "I'm writing again about sponsoring Beat The Odds, the tech and AI podcast I co-host. "
            "I can send audience numbers or a one pager if that would help."
        )
    elif camp == "recommendation-swap" or "recommendation" in camp:
        mid = (
            "I'm writing again about the recommendation swap I emailed last week. "
            "I'm still glad to trade a mention if that works on your end."
        )
    else:
        mid = (
            "I'm writing again about the note I sent last week. "
            "Happy to pick this up whenever the timing is better."
        )
    body = f"{hello}\n\n{mid}\n\nRodney\n{OPT_OUT}\n"
    if EM_EN_DASH.search(body):
        raise ValueError("follow-up body contains an em or en dash")
    return body


def _paths_for(queue: Path, local_names: list[str], fallbacks: list[Path]) -> list[Path]:
    """Prefer files under queue so tests cannot see the live ledger."""
    locals_found = [Path(queue) / name for name in local_names if (Path(queue) / name).is_file()]
    if locals_found:
        return locals_found
    return [path for path in fallbacks if path is not None and path.is_file()]


def _send_rows(queue: Path) -> list[dict[str, str]]:
    rows = []
    for path in _paths_for(
        queue,
        ["send-queue.tsv", "send-queue-holds.tsv"],
        [send_queue.queue_path(), Path(str(send_queue.holds_path()))],
    ):
        for row in _read_tsv(path):
            rows.append(row)
    return rows


def _ledger_and_sent(queue: Path) -> list[dict[str, str]]:
    rows = []
    for path in _paths_for(
        queue,
        ["sent-ledger.tsv", "gmail-sent-index.tsv"],
        [send_queue.ledger_path(), send_queue.index_path()],
    ):
        for row in _read_tsv(path):
            rows.append(row)
    return rows


def has_prior_or_staged_followup(queue: Path, email: str, sent_at: dt.datetime | None, thread_id: str = "") -> str:
    addr = normalize_addr(email)
    for row in _ledger_and_sent(queue):
        to = normalize_addr(row.get("to_norm") or row.get("to") or "")
        if addr not in to and to != addr:
            continue
        status = (row.get("status") or "").strip().lower()
        if status in {"failed", "cancelled", "bounced", "bounce", "undeliverable"}:
            continue
        when = parse_et(row.get("sent_at_et") or "")
        subj = row.get("subject") or ""
        is_fu = bool(FOLLOWUP_HINT.search(subj)) or (TASK_ID in (row.get("task") or ""))
        if is_fu:
            return "prior follow-up in sent-ledger or Gmail Sent"
        if sent_at and when and when > sent_at + dt.timedelta(minutes=5):
            # A later send to the same address is already a follow-up or a new thread contact.
            return "later send already exists for this address"
    for row in _send_rows(queue):
        to = normalize_addr(row.get("to") or "")
        if to != addr:
            continue
        status = (row.get("status") or "").strip().lower()
        if status in {"failed", "cancelled", "sent"} and not FOLLOWUP_HINT.search(row.get("subject") or ""):
            # The original sent row may live in send-queue.tsv; ignore unless it is a follow-up.
            if not FOLLOWUP_HINT.search(row.get("subject") or "") and TASK_ID not in (row.get("task") or ""):
                continue
        if status in {"queued", "held-draft", "held", "draft"} or FOLLOWUP_HINT.search(row.get("subject") or "") or TASK_ID in (row.get("task") or ""):
            return "follow-up already staged"
    return ""


def bounced_set(queue: Path) -> set[str]:
    out: set[str] = set()
    for path in (Path(queue) / "bounced-addresses.tsv", Path(queue) / "state" / "bounced-addresses.tsv"):
        for row in _read_tsv(path):
            addr = normalize_addr(row.get("email") or row.get("email_norm") or row.get("to") or "")
            if addr:
                out.add(addr)
    return out


def iter_cold_outcomes(queue: Path) -> list[dict[str, str]]:
    path = latest_outcomes_path(queue)
    if path is None:
        return []
    return _read_tsv(path)


def eligible_followups(queue: Path, now: dt.datetime | None = None) -> tuple[list[dict], list[dict]]:
    """Return (eligible, skipped) cold threads that are due for a first follow-up."""
    now = now_et(now)
    bounced = bounced_set(queue)
    eligible: list[dict] = []
    skipped: list[dict] = []
    seen: set[str] = set()
    for row in iter_cold_outcomes(queue):
        addr = normalize_addr(row.get("to") or "")
        rec = {
            "to": addr,
            "sent_at_et": row.get("sent_at_et") or "",
            "subject": row.get("subject") or "",
            "campaign": row.get("campaign") or "",
            "inbox_type": row.get("inbox_type") or "",
            "thread_id": row.get("thread_id") or "",
            "task": row.get("task") or "",
            "outcome": row.get("outcome") or "",
            "reason": "",
        }
        if (row.get("is_cold") or "").strip().lower() not in {"yes", "true", "1"}:
            rec["reason"] = "not cold"
            skipped.append(rec)
            continue
        if (row.get("outcome") or "").strip().lower() != "no_reply":
            rec["reason"] = f"outcome is {row.get('outcome') or 'blank'}"
            skipped.append(rec)
            continue
        if (row.get("ledger_status") or "").strip().lower() in {"bounced", "bounce"}:
            rec["reason"] = "bounced in ledger"
            skipped.append(rec)
            continue
        if addr in bounced:
            rec["reason"] = "on bounce list"
            skipped.append(rec)
            continue
        why = exclusion_reason(addr, rec["subject"], rec["campaign"])
        if why:
            rec["reason"] = why
            skipped.append(rec)
            continue
        if not is_published_contact_or_founder(addr, rec["inbox_type"]):
            rec["reason"] = "not a published founder or contact-page address (or CX/support/guessed)"
            skipped.append(rec)
            continue
        sent = parse_et(rec["sent_at_et"])
        if sent is None:
            rec["reason"] = "unparseable sent_at"
            skipped.append(rec)
            continue
        due = followup_due_at(sent)
        rec["due_at_et"] = send_queue.fmt_et(due)
        if now < due:
            rec["reason"] = "not yet due"
            skipped.append(rec)
            continue
        if addr in seen:
            rec["reason"] = "duplicate thread already listed"
            skipped.append(rec)
            continue
        prior = has_prior_or_staged_followup(queue, addr, sent, rec["thread_id"])
        if prior:
            rec["reason"] = prior
            skipped.append(rec)
            continue
        rec["name"] = display_name(addr, rec["subject"], rec["campaign"])
        rec["followup_subject"] = subject_for(rec["campaign"], rec["subject"], rec["name"])
        rec["followup_body"] = body_for(rec["campaign"], rec["name"], addr)
        rec["company"] = DOMAIN_NAMES.get(domain_part(addr), rec["name"])
        lint = consulting_copy.lint_bad_outreach_copy(
            rec["followup_subject"], rec["followup_body"], company=str(rec["company"])
        )
        if lint:
            rec["reason"] = "copy lint: " + "; ".join(lint)
            skipped.append(rec)
            continue
        if " - " not in rec["followup_subject"] or EM_EN_DASH.search(rec["followup_subject"]):
            rec["reason"] = "subject is not Topic - Name"
            skipped.append(rec)
            continue
        if OPT_OUT not in rec["followup_body"]:
            rec["reason"] = "missing commercial footer"
            skipped.append(rec)
            continue
        seen.add(addr)
        eligible.append(rec)
    eligible.sort(key=lambda r: (r.get("sent_at_et") or "", r.get("to") or ""))
    return eligible, skipped


def slot_times(start: dt.datetime, count: int) -> list[dt.datetime]:
    """Spread `count` send times starting on start's date (t1428u-t1432u scatter window)."""
    import send_scatter
    start = now_et(start)
    if count <= 0:
        return []
    out = send_scatter.assign_times(
        min(count, DAILY_CAP),
        start.date(),
        seed=f"cold-followup-{start.date().isoformat()}",
    )
    leftover = count - len(out)
    day = start.date()
    while leftover > 0:
        day = day + dt.timedelta(days=1)
        batch = send_scatter.assign_times(
            min(leftover, DAILY_CAP),
            day,
            seed=f"cold-followup-{day.isoformat()}",
        )
        out.extend(batch)
        leftover -= len(batch)
    return out


def stage_followups(
    queue: Path,
    now: dt.datetime | None = None,
    *,
    release_start: dt.datetime | None = None,
    dry_run: bool = False,
) -> dict:
    """Stage eligible follow-ups as held-drafts. Never sends mail."""
    eligible, skipped = eligible_followups(queue, now=now)
    start = now_et(release_start or DEFAULT_RELEASE)
    slots = slot_times(start, len(eligible))
    staged: list[dict] = []
    errors: list[dict] = []
    for rec, when in zip(eligible, slots):
        stamp = send_queue.fmt_et(when)
        item = {
            "to": rec["to"],
            "subject": rec["followup_subject"],
            "body": rec["followup_body"],
            "task": TASK_ID,
            "send_at_et": stamp,
            "release_at_et": stamp,
            "hold_reason": HOLD_REASON,
            "name": rec["name"],
            "campaign": rec["campaign"],
        }
        if dry_run:
            item["status"] = "dry-run"
            staged.append(item)
            continue
        rc = send_queue.cmd_draft(
            to=rec["to"],
            subject=rec["followup_subject"],
            body=rec["followup_body"],
            task=TASK_ID,
            commercial=True,
            name=rec.get("name") or "",
            company=str(rec.get("company") or ""),
            send_at=stamp,
            hold_reason=HOLD_REASON,
            release_at=stamp,
        )
        item["status"] = "held-draft" if rc == 0 else f"draft-error-{rc}"
        if rc == 0:
            staged.append(item)
        else:
            item["reason"] = f"send_queue.cmd_draft exited {rc}"
            errors.append(item)
    return {"staged": staged, "skipped": skipped, "errors": errors, "dry_run": dry_run}


def past_due_without_followup(queue: Path, now: dt.datetime | None = None) -> list[dict]:
    """Flag no-reply cold threads past their follow-up due date with no staged follow-up.

    Used as the recurring guard so a missed Monday staging cannot stay silent.
    """
    now = now_et(now)
    eligible, skipped = eligible_followups(queue, now=now)
    # eligible already excludes staged/prior follow-ups, CX, exclusions, and not-yet-due.
    flagged = []
    for rec in eligible:
        flagged.append({
            "to": rec["to"],
            "sent_at_et": rec["sent_at_et"],
            "due_at_et": rec["due_at_et"],
            "subject": rec["subject"],
            "campaign": rec["campaign"],
            "status": "missing-staged-followup",
        })
    return flagged


def flag_missing(queue: Path, now: dt.datetime | None = None, *, write: bool = True) -> list[dict]:
    flagged = past_due_without_followup(queue, now=now)
    if write:
        dest_dir = Path(queue) / "dispatch"
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / "missing-cold-followups.md"
        stamp = now_et(now).strftime("%Y-%m-%d %H:%M ET")
        lines = [
            f"# Missing cold follow-ups ({stamp})",
            "",
            "No-reply cold threads past the 5-day follow-up due date with no staged follow-up.",
            "",
        ]
        if not flagged:
            lines.append("None.")
        else:
            lines.append(f"{len(flagged)} thread(s) need a follow-up staged:")
            lines.append("")
            for rec in flagged:
                lines.append(
                    f"- {rec['to']} sent {rec['sent_at_et']}, due {rec['due_at_et']} "
                    f"({rec.get('campaign') or 'untagged'}): {rec.get('subject') or ''}"
                )
            lines.append("")
        dest.write_text("\n".join(lines) + "\n", encoding="utf-8")
        events = Path(queue) / "events.log"
        events.parent.mkdir(parents=True, exist_ok=True)
        with events.open("a", encoding="utf-8") as fh:
            fh.write(f"{stamp}\tcold-followup-guard\tmissing={len(flagged)}\n")
    return flagged


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Stage or guard cold follow-ups. Never sends mail.")
    parser.add_argument("command", choices=["stage", "guard", "list"])
    parser.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--release-at", default="", help="First release stamp, default Mon Nov 30 06:01 ET")
    args = parser.parse_args(argv)
    queue = Path(args.queue)
    if args.command == "guard":
        flagged = flag_missing(queue, write=True)
        print(f"missing-followups\t{len(flagged)}")
        for rec in flagged[:20]:
            print(f"{rec['to']}\t{rec['sent_at_et']}\tdue {rec['due_at_et']}")
        return 0
    if args.command == "list":
        eligible, skipped = eligible_followups(queue)
        print(f"eligible\t{len(eligible)}\tskipped\t{len(skipped)}")
        for rec in eligible:
            print(f"{rec['to']}\t{rec['followup_subject']}\tdue {rec['due_at_et']}")
        return 0
    release = parse_et(args.release_at) if args.release_at else DEFAULT_RELEASE
    report = stage_followups(queue, release_start=release, dry_run=args.dry_run)
    print(f"staged\t{len(report['staged'])}\terrors\t{len(report['errors'])}\tskipped\t{len(report['skipped'])}")
    for rec in report["staged"][:10]:
        print(f"{rec['status']}\t{rec['send_at_et']}\t{rec['to']}\t{rec['subject']}")
    for rec in report["errors"]:
        print(f"ERROR\t{rec.get('to')}\t{rec.get('reason')}", file=sys.stderr)
    return 1 if report["errors"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
