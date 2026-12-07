#!/usr/bin/env python3
"""US federal holiday contact gate (Rodney, Nov 24, 2026).

On observed US federal holidays, keep working aggressively but do not initiate
person-to-person contact. Research, discovery, qualifying, preparing applications,
drafting outreach, building products, and system work all continue. Person-to-person
emails, LinkedIn messages, DMs, meeting requests, and follow-ups are queued for the
next non-holiday business day, at a sensible hour in the recipient's local time zone.

Exceptions: genuinely urgent or time-sensitive items, and replies to someone who
contacted us and needs an answer. Job applications and automated submissions continue
when they do not personally interrupt anyone.

Major holidays also close person outreach the following calendar day and any
weekend that follows. Thanksgiving Thursday therefore queues to Monday, not
Friday (Rodney t1266u/t1267u, Nov 25 2026). Research and applications continue.

This module is the scheduler. Send paths (send_queue.py, outreach_sender.py) and
Instinct/Dots person-contact handoffs must call contact_gate before initiating
contact. Application, scripted-submission, and internal paths are left open.

Environment: AQ_CONTACT_AS_OF is an ISO timestamp used by tests and dry-run proofs
to evaluate the gate as of a given instant. It does not send anything.
"""
from __future__ import annotations

import argparse
import os
import re
import sys
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
# SEND_HOUR is kept as a name for older callers. New scheduled sends use
# tools/send_scatter.py (6:00-7:30 AM ET, never on the hour or quarter hour).
SEND_HOUR = 6
AS_OF_ENV = "AQ_CONTACT_AS_OF"

# Standing instruction for Instinct and Dots. No local file paths, no em or en dashes.
STANDING_INSTRUCTION = (
    "US federal holidays (Rodney, Nov 24, 2026): keep working on research, applications, "
    "drafts, and internal work. Do not initiate person-to-person emails, LinkedIn messages, "
    "DMs, meeting requests, or follow-ups on an observed US federal holiday. Queue those "
    "for the next non-holiday business day at a sensible hour in the recipient's local time "
    "zone. The day after a major holiday and any following weekend are no-outreach days "
    "(Thanksgiving Thursday queues to Monday, not Friday). "
    "Exceptions: genuinely urgent or time-sensitive matters, and replies to someone who "
    "contacted us and needs an answer. Job applications and automated submissions may "
    "continue when they do not personally interrupt anyone. "
    + "Writing rule (Rodney, Nov 26, 2026): anything you write to a person under Rodney's name opens with the concrete reason for writing, in plain words, short and specific, no compliments. Never open with 'your post on X caught my eye', 'I came across your', 'I was impressed by' or 'I hope this finds you well', never summarize the person's own content back to them, and never send a job ask to an individual engineer at a company Rodney applied to. Recruiters and hiring managers for a stated open role are fine. No em or en dashes."
)

LOCAL_PATH_RE = re.compile(r"(/Users/|/private/|/tmp/|~/|file://|agent-queue/)")
DASH_RE = re.compile("[\u2013\u2014]")
REPLY_SUBJECT_RE = re.compile(r"^\s*(re|fwd?)\s*:", re.I)

# First-touch person contact. These are deferred on an observed holiday.
CONTACT_KINDS = frozenset({
    "email",
    "outreach",
    "follow-up",
    "followup",
    "linkedin",
    "linkedin-message",
    "dm",
    "meeting",
    "meeting-request",
    "meeting_request",
})

# Never blocked by this gate.
OPEN_KINDS = frozenset({
    "application",
    "apply",
    "automated-submission",
    "automated_submission",
    "submission",
    "internal",
    "research",
    "draft",
    "system",
})

# Actual (pre-observed) holiday names, used when building the observed map.
_FIXED = (
    (1, 1, "New Year's Day"),
    (6, 19, "Juneteenth National Independence Day"),
    (7, 4, "Independence Day"),
    (11, 11, "Veterans Day"),
    (12, 25, "Christmas Day"),
)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    d = date(year, month, 1)
    first = d + timedelta(days=(weekday - d.weekday()) % 7)
    return first + timedelta(weeks=n - 1)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    if month == 12:
        d = date(year + 1, 1, 1) - timedelta(days=1)
    else:
        d = date(year, month + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _observe(d: date) -> date:
    """Saturday holidays are observed Friday; Sunday holidays are observed Monday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def _raw_holidays(year: int) -> list[tuple[date, str]]:
    items = [
        (date(year, month, day), name) for month, day, name in _FIXED
    ]
    items.append((_nth_weekday(year, 1, 0, 3), "Birthday of Martin Luther King, Jr."))
    items.append((_nth_weekday(year, 2, 0, 3), "Washington's Birthday"))
    items.append((_last_weekday(year, 5, 0), "Memorial Day"))
    items.append((_nth_weekday(year, 9, 0, 1), "Labor Day"))
    items.append((_nth_weekday(year, 10, 0, 2), "Columbus Day"))
    items.append((_nth_weekday(year, 11, 3, 4), "Thanksgiving Day"))
    return items


def observed_holidays(year: int) -> dict[date, str]:
    """Observed-date map for a year, including a New Year's Day shifted from the next year."""
    out: dict[date, str] = {}
    for y in (year - 1, year, year + 1):
        for actual, name in _raw_holidays(y):
            observed = _observe(actual)
            if observed.year == year:
                out[observed] = name
    return out


def holiday_name(d: date) -> str | None:
    return observed_holidays(d.year).get(d)


def is_holiday(d: date) -> bool:
    return d in observed_holidays(d.year)


# The six broadly observed major US holidays. Observed and actual dates both
# extend the blackout so Saturday holidays observed Friday cannot reopen Sunday.
MAJOR_HOLIDAYS = frozenset({"New Year's Day", "Memorial Day", "Independence Day",
                            "Labor Day", "Thanksgiving Day", "Christmas Day"})


def outreach_blackout(d: date) -> str | None:
    """Holiday + the day after a major holiday + the weekend that follows it.

    Keep is_holiday literal for callers reporting the federal calendar. This
    separate reusable contact-calendar rule is also used by the send scheduler.
    """
    name = holiday_name(d)
    if name:
        return name
    for days_back in range(1, 5):
        h = d - timedelta(days=days_back)
        names = [n for y in (h.year - 1, h.year, h.year + 1)
                 for actual, n in _raw_holidays(y) if actual == h or _observe(actual) == h]
        if not any(n in MAJOR_HOLIDAYS for n in names):
            continue
        # Always the next calendar day. Only a contiguous following weekend
        # is added, not unrelated days after a Monday or Tuesday holiday.
        after = h + timedelta(days=1)
        if d == after or (after.weekday() >= 4 and all(
                (after + timedelta(days=i)).weekday() >= 5
                for i in range(1, days_back))):
            return "major-holiday recovery: " + next(n for n in names if n in MAJOR_HOLIDAYS)
    return None


def is_business_day(d: date) -> bool:
    return d.weekday() < 5 and not outreach_blackout(d)


def next_business_day(d: date) -> date:
    """Next normal outreach business day, including major-holiday recovery."""
    nxt = d + timedelta(days=1)
    while not is_business_day(nxt):
        nxt += timedelta(days=1)
    return nxt


def is_reply_contact(subject: str = "", body: str = "", flagged: bool = False) -> bool:
    if flagged:
        return True
    return bool(REPLY_SUBJECT_RE.match(subject or ""))


def _parse_dt(value: str, default_tz=ET) -> datetime:
    text = (value or "").strip()
    if text.endswith(" ET"):
        text = text[:-3].strip()
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=default_tz)
    return dt


def now_as_of(when=None, default_tz=ET) -> datetime:
    if when is not None:
        if isinstance(when, datetime):
            return when if when.tzinfo else when.replace(tzinfo=default_tz)
        if isinstance(when, date) and not isinstance(when, datetime):
            return datetime.combine(when, time(12, 0), tzinfo=default_tz)
        return _parse_dt(str(when), default_tz)
    env = os.environ.get(AS_OF_ENV)
    if env:
        return _parse_dt(env, default_tz)
    return datetime.now(default_tz)


def resolve_tz(recipient_tz=None) -> ZoneInfo:
    if recipient_tz is None or recipient_tz == "":
        return ET
    if isinstance(recipient_tz, ZoneInfo):
        return recipient_tz
    try:
        return ZoneInfo(str(recipient_tz))
    except Exception:
        return ET


def _first_business_day_after_holiday(d: date) -> bool:
    if not is_business_day(d):
        return False
    prev = d - timedelta(days=1)
    while prev.weekday() >= 5:
        prev -= timedelta(days=1)
    return bool(outreach_blackout(prev))


def _at_hour(day: date, tz: ZoneInfo) -> datetime:
    # t1428u-t1432u: default scheduled open is the first valid scatter slot in ET
    # (6:01 AM), never exactly 6:00 or 9:00.
    try:
        import send_scatter
        return send_scatter.first_scheduled_open(day)
    except Exception:
        return datetime.combine(day, time(SEND_HOUR, 1), tzinfo=ET)


@dataclass(frozen=True)
class GateResult:
    allow: bool
    reason: str
    defer_until: datetime | None = None
    holiday_name: str | None = None
    kind: str = ""

    def skip_reason(self) -> str:
        if self.allow:
            return ""
        if self.defer_until is not None:
            zone = getattr(self.defer_until.tzinfo, "key", None) or str(self.defer_until.tzinfo or "")
            when = self.defer_until.strftime("%Y-%m-%d %H:%M")
            name = f" ({self.holiday_name})" if self.holiday_name else ""
            prefix = "holiday-deferred" if (self.holiday_name or "holiday" in (self.reason or "").lower()) else "deferred"
            return f"{prefix} until {when} {zone}{name}"
        return self.reason


def contact_gate(
    when=None,
    *,
    recipient_tz=None,
    is_reply: bool = False,
    urgent: bool = False,
    kind: str = "email",
) -> GateResult:
    """Return whether a person-contact action may go out at `when`.

    Applications, scripted submissions, and internal work are always allowed.
    Replies and urgent items are allowed even on a holiday.
    """
    now = now_as_of(when)
    kind_norm = (kind or "email").strip().lower()
    tz = resolve_tz(recipient_tz)
    et_date = now.astimezone(ET).date()
    name = outreach_blackout(et_date)

    if kind_norm in OPEN_KINDS:
        return GateResult(True, "application/internal work continues on holidays", kind=kind_norm)

    if is_reply:
        return GateResult(True, "reply exception", holiday_name=name, kind=kind_norm)
    if urgent:
        return GateResult(True, "urgent exception", holiday_name=name, kind=kind_norm)

    if kind_norm not in CONTACT_KINDS and kind_norm not in OPEN_KINDS:
        # Unknown kinds that look like contact (default email path) are gated.
        if kind_norm not in {"email", "outreach"}:
            # Be conservative for unknown person-contact-like kinds, but leave
            # clearly internal names open. Default is contact.
            pass

    if name:
        target = _at_hour(next_business_day(et_date), tz)
        return GateResult(
            False,
            "observed US federal holiday",
            defer_until=target,
            holiday_name=name,
            kind=kind_norm or "email",
        )

    if _first_business_day_after_holiday(et_date):
        earliest = _at_hour(et_date, tz)
        if now.astimezone(tz) < earliest:
            prev = et_date - timedelta(days=1)
            while prev.weekday() >= 5:
                prev -= timedelta(days=1)
            return GateResult(
                False,
                "hold until a sensible hour on the next business day",
                defer_until=earliest,
                holiday_name=holiday_name(prev),
                kind=kind_norm or "email",
            )

    return GateResult(True, "not an observed US federal holiday", kind=kind_norm or "email")


def next_send_time(when=None, *, start_h: int | None = None, end_h: int | None = None, recipient_tz=None) -> datetime:
    """Earliest instant person outreach may go out (t1265u, window updated t1428u-t1432u).

    Default window is 6 AM-5 PM ET. After a closed period the returned time is the first
    valid scheduled slot (6:01 AM ET), never exactly on the hour. Returns `when` itself
    if the window is already open. Used by the dispatcher to schedule a send ticket ONCE
    instead of launching it to defer.
    """
    import send_scatter
    now = now_as_of(when).astimezone(ET)
    # Callers may still pass the pre-t1432u 8 AM or 9 AM floor; those now open at 6:01 ET.
    start_h = OUTREACH_START_H if start_h is None else int(start_h)
    if start_h in (8, 9):
        start_h = OUTREACH_START_H
    end_h = OUTREACH_END_H if end_h is None else int(end_h)
    use_scatter = start_h <= OUTREACH_START_H
    for _ in range(30):
        gate = contact_gate(now, recipient_tz=recipient_tz, kind="outreach")
        if not gate.allow and gate.defer_until is not None:
            now = max(now, gate.defer_until.astimezone(ET))
            continue
        if now.hour < start_h:
            if use_scatter:
                now = send_scatter.first_scheduled_open(now.date())
            else:
                now = now.replace(hour=start_h, minute=0, second=0, microsecond=0)
            continue
        if now.hour >= end_h:
            nxt = (now + timedelta(days=1)).date()
            now = send_scatter.first_scheduled_open(nxt) if use_scatter else datetime.combine(
                nxt, time(start_h, 0), tzinfo=ET)
            continue
        return now
    return now



OUTREACH_START_H = 6
OUTREACH_END_H = 17  # exclusive: last send must start before 5 PM ET


def in_outreach_hours(when=None, recipient_tz=None) -> bool:
    """True from 6:00 AM inclusive to 5:00 PM exclusive, Eastern (Rodney t1428u-t1432u).

    recipient_tz is accepted for compatibility and ignored for the morning floor;
    scheduled first-touch mail is judged in ET.
    """
    del recipient_tz
    try:
        import send_scatter
        return send_scatter.in_scheduled_hours(now_as_of(when))
    except Exception:
        local = now_as_of(when).astimezone(ET)
        return (OUTREACH_START_H * 60) <= (local.hour * 60 + local.minute) < (OUTREACH_END_H * 60)


def next_outreach_open(when=None, recipient_tz=None) -> datetime:
    """Next instant first-touch outreach may go out (blackout plus 6 AM-5 PM ET).

    The returned time is a valid scheduled slot (never :00, :15, :30 or :45, and
    not 6:52 which is reserved). Default open after a blackout is 6:01 AM ET.
    """
    del recipient_tz
    now = now_as_of(when).astimezone(ET)
    import send_scatter
    for _ in range(40):
        gate = contact_gate(now, recipient_tz=ET, kind="outreach")
        if not gate.allow and gate.defer_until is not None:
            now = max(now, gate.defer_until.astimezone(ET))
            continue
        if not gate.allow:
            now = send_scatter.first_scheduled_open((now + timedelta(days=1)).date())
            continue
        if not send_scatter.in_scheduled_hours(now):
            if now.hour * 60 + now.minute < OUTREACH_START_H * 60:
                now = send_scatter.first_scheduled_open(now.date())
            else:
                now = send_scatter.first_scheduled_open((now + timedelta(days=1)).date())
            continue
        return send_scatter.next_open_slot(now)
    return now


def outreach_gate(when=None, *, recipient_tz=None, is_reply: bool = False, urgent: bool = False, kind: str = "email") -> GateResult:
    """Holiday blackout plus 6 AM-5 PM ET for first-touch outreach (t1428u-t1432u).

    Replies, urgent items, and application/internal work stay on contact_gate only.
    """
    gate = contact_gate(when, recipient_tz=recipient_tz, is_reply=is_reply, urgent=urgent, kind=kind)
    if not gate.allow:
        return gate
    kind_norm = (kind or gate.kind or "email").strip().lower()
    if is_reply or urgent or kind_norm in OPEN_KINDS:
        return gate
    if in_outreach_hours(when, recipient_tz):
        return gate
    nxt = next_outreach_open(when, recipient_tz)
    return GateResult(
        False,
        "outside scheduled send hours (6 AM to 5 PM ET)",
        defer_until=nxt,
        holiday_name=gate.holiday_name,
        kind=kind_norm,
    )


def validate_public_text(text: str) -> list[str]:
    """Problems in text that will be sent to Instinct or Dots (paths, dashes)."""
    problems = []
    if DASH_RE.search(text or ""):
        problems.append("contains an em or en dash")
    if LOCAL_PATH_RE.search(text or ""):
        problems.append("contains a local file path")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="US federal holiday contact gate (does not send).")
    ap.add_argument("--as-of", default="", help="ISO timestamp to evaluate (default: now or AQ_CONTACT_AS_OF)")
    ap.add_argument("--tz", default="", help="Recipient IANA time zone (default America/Detroit)")
    ap.add_argument("--reply", action="store_true")
    ap.add_argument("--urgent", action="store_true")
    ap.add_argument("--kind", default="email")
    ap.add_argument("--standing", action="store_true", help="Print the Instinct/Dots standing instruction and exit")
    args = ap.parse_args(argv)
    if args.standing:
        print(STANDING_INSTRUCTION)
        return 0
    result = contact_gate(
        args.as_of or None,
        recipient_tz=args.tz or None,
        is_reply=args.reply,
        urgent=args.urgent,
        kind=args.kind,
    )
    if result.allow:
        print(f"allow: {result.reason}")
        return 0
    print(result.skip_reason())
    return 10


if __name__ == "__main__":
    sys.exit(main())
