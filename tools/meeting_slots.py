#!/usr/bin/env python3
"""Pick meeting times that follow Rodney's lead-time rule (Nov 24, 2026, 6:37 PM ET).

Default to slots 2 calendar days out, sometimes 3, rarely 1 (if the choice is
1 vs 3, use 3). Never same-day or next-day without strong reasoning. Keep first
offers tight: the window ends about 3 business days out. Skip weekends and
observed US federal holidays (including Thanksgiving Thu Nov 26) and the
Friday after Thanksgiving (Fri Nov 27, a non-meeting day) unless the
person asked for a weekend. Offer a couple of specific times in 10 AM-5 PM ET
that do not clash with Google Calendar free/busy (state/calendar-busy.json),
MEETINGS.tsv, email-sla-calendar.json, or times already offered in other open
threads.

Used by tools/stage_linkedin_instinct_replies.py and tools/email_reply_sla.py.
This module never sends messages and never writes calendar state.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

import holidays

SLOT_MIN = 30
SLOT_DAY_START = (10, 0)
SLOT_DAY_END = (17, 0)
SLOT_MIN_CALENDAR_DAYS = 2
SLOT_MAX_BUSINESS_DAYS = 3
SLOT_PER_DAY = 2
SLOT_SPACING_HOURS = 3
SLOT_BUFFER_BEFORE = 10
SLOT_BUFFER_AFTER = 5
# Non-meeting days only. Thanksgiving and the Friday after (many people are out).
# This does not change tools/holidays.py: Friday remains a business day for
# non-meeting person-to-person work (Thanksgiving queues to Friday, not Monday).
NO_CONTACT_DATES = {dt.date(2026, 11, 26), dt.date(2026, 11, 27)}
BUSY_STALE_HOURS = 36
# Backward-compatible alias: the floor is calendar days, not a raw hour count.
SLOT_LEAD_HOURS = SLOT_MIN_CALENDAR_DAYS * 24
SLOT_HORIZON_DAYS = 10  # safety cap only; the offer window is tighter

_MONTHS = {n: i for i, n in enumerate(
    "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split(), 1
)}
_SLOT_TOKEN = re.compile(
    r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+"
    r"(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+"
    r"(\d{1,2})\s+(\d{1,2}):(\d{2})\s+(AM|PM)",
    re.I,
)
_TASK_DONE_MARK = re.compile(r"\bDONE\b", re.I)
_OPEN_ROOTS = ("held", "ready", "handoffs/backlog", "next-queue", "running")


def _iso(v):
    try:
        t = dt.datetime.fromisoformat(str(v).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=holidays.ET)


def calendar_busy(queue: Path | None) -> tuple[list[tuple[dt.datetime, dt.datetime]], dt.datetime | None]:
    out, fetched = [], None
    if not queue:
        return out, fetched
    queue = Path(queue)
    try:
        data = json.loads((queue / "state" / "calendar-busy.json").read_text())
        fetched = _iso(data.get("fetched_at") or "")
        for b in data.get("busy") or []:
            s, e = _iso(b.get("start")), _iso(b.get("end"))
            if s and e:
                out.append((s, e))
    except (OSError, ValueError, AttributeError):
        pass
    try:
        for ev in json.loads((queue / "email-sla-calendar.json").read_text()) or []:
            s, e = _iso(ev.get("start")), _iso(ev.get("end"))
            if s and e:
                out.append((s, e))
    except (OSError, ValueError, AttributeError, TypeError):
        pass
    try:
        for raw in (queue / "MEETINGS.tsv").read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            p = raw.split("\t")
            if len(p) < 2 or p[0].strip().lower() in {"start_iso", "start"}:
                continue
            s, e = _iso(p[0]), _iso(p[1])
            if s and e:
                out.append((s, e))
    except OSError:
        pass
    return out, fetched


def _task_is_done(folder: Path) -> bool:
    if not folder.is_dir():
        return False
    for fname in ("DONE", "COMPLETED"):
        if (folder / fname).is_file():
            return True
    for fname in ("SENT.txt", "REPLY.md"):
        path = folder / fname
        if path.is_file() and _TASK_DONE_MARK.search(path.read_text(encoding="utf-8", errors="replace")[:8000]):
            return True
    return False


def parse_offered_times(text: str, now: dt.datetime) -> list[tuple[dt.datetime, dt.datetime]]:
    """Parse 'Fri Nov 27 11:00 AM' style times from a prompt or draft."""
    out = []
    now = now.astimezone(holidays.ET)
    for m in _SLOT_TOKEN.finditer(text or ""):
        month = _MONTHS[m.group(2)[:3].title()]
        day = int(m.group(3))
        hour = int(m.group(4))
        minute = int(m.group(5))
        ampm = m.group(6).upper()
        if ampm == "PM" and hour != 12:
            hour += 12
        elif ampm == "AM" and hour == 12:
            hour = 0
        year = now.year
        try:
            cand = dt.date(year, month, day)
        except ValueError:
            continue
        if cand < now.date() - dt.timedelta(days=120):
            year += 1
            try:
                cand = dt.date(year, month, day)
            except ValueError:
                continue
        start = dt.datetime(year, month, day, hour, minute, tzinfo=holidays.ET)
        out.append((start, start + dt.timedelta(minutes=SLOT_MIN)))
    return out


def offered_busy(queue: Path | None, now: dt.datetime) -> list[tuple[dt.datetime, dt.datetime]]:
    """Times already offered in other open reply threads or email drafts."""
    out: list[tuple[dt.datetime, dt.datetime]] = []
    if not queue:
        return out
    queue = Path(queue)
    for rel in _OPEN_ROOTS:
        root = queue / rel
        if not root.is_dir():
            continue
        try:
            folders = list(root.iterdir())
        except OSError:
            continue
        for folder in folders:
            if not folder.is_dir() or _task_is_done(folder):
                continue
            for fname in ("message.txt", "TASK.md"):
                path = folder / fname
                if not path.is_file():
                    continue
                try:
                    text = path.read_text(encoding="utf-8", errors="replace")[:20000]
                except OSError:
                    continue
                out.extend(parse_offered_times(text, now))
    try:  # t1268u: the durable offered-slot ledger (every agent writes it when it offers times)
        import offered_slots as _ofs
        out.extend(_ofs.busy_for_slots(queue, now))
    except Exception:  # noqa: BLE001
        pass
    ledger = queue / "email-reply-sla.tsv"
    if ledger.is_file():
        try:
            rows = ledger.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            rows = []
        header = rows[0].split("\t") if rows else []
        idx = {name: i for i, name in enumerate(header)}
        reply_i, status_i = idx.get("proposed_reply"), idx.get("status")
        if reply_i is not None:
            for line in rows[1:]:
                parts = line.split("\t")
                if reply_i >= len(parts):
                    continue
                status = (parts[status_i] if status_i is not None and status_i < len(parts) else "").strip().lower()
                if status in {"replied", "skipped", "cancelled"}:
                    continue
                out.extend(parse_offered_times(parts[reply_i], now))
    return out


def is_offerable_day(day: dt.date, weekend_ok: bool = False) -> bool:
    if day in NO_CONTACT_DATES:
        return False
    if day.weekday() >= 5 and not weekend_ok:
        return False
    if not weekend_ok and not holidays.is_business_day(day):
        return False
    if weekend_ok and holidays.is_holiday(day) and day.weekday() < 5:
        return False
    return True


def earliest_offer_date(now: dt.datetime, weekend_ok: bool = False) -> dt.date:
    """First offerable date at least SLOT_MIN_CALENDAR_DAYS calendar days out."""
    day = now.astimezone(holidays.ET).date() + dt.timedelta(days=SLOT_MIN_CALENDAR_DAYS)
    for _ in range(14):
        if is_offerable_day(day, weekend_ok=weekend_ok):
            return day
        day += dt.timedelta(days=1)
    return day


def latest_offer_date(now: dt.datetime, weekend_ok: bool = False) -> dt.date:
    """About SLOT_MAX_BUSINESS_DAYS meeting-offerable days after today (tomorrow is 1).

    Days in NO_CONTACT_DATES do not count, so a non-meeting Friday does not
    shrink the window. holidays.is_business_day is intentionally not used here.
    """
    day = now.astimezone(holidays.ET).date()
    seen = 0
    for _ in range(21):
        day += dt.timedelta(days=1)
        if is_offerable_day(day, weekend_ok=weekend_ok):
            seen += 1
            if seen >= SLOT_MAX_BUSINESS_DAYS:
                return day
    return day


def offer_window(now: dt.datetime, weekend_ok: bool = False) -> tuple[dt.date, dt.date]:
    start = earliest_offer_date(now, weekend_ok=weekend_ok)
    stop = latest_offer_date(now, weekend_ok=weekend_ok)
    if start > stop:
        stop = start
    return start, stop


def _sched_conflict(queue, start: dt.datetime, now: dt.datetime) -> bool:
    """COS-168: tools/scheduling.py is the shared hard stop (calendar, MEETINGS.tsv, email-sla, holds)."""
    if not queue:
        return False
    try:
        import scheduling
        return bool(scheduling.conflicts(start, start + dt.timedelta(minutes=SLOT_MIN), queue, now))
    except Exception:  # noqa: BLE001
        return False


def _clashes(start: dt.datetime, busy: list[tuple[dt.datetime, dt.datetime]]) -> bool:
    end = start + dt.timedelta(minutes=SLOT_MIN)
    lo = start - dt.timedelta(minutes=SLOT_BUFFER_AFTER)
    hi = end + dt.timedelta(minutes=SLOT_BUFFER_BEFORE)
    return any(bs < hi and be > lo for bs, be in busy)


def _is_candidate_time(t: dt.datetime, now: dt.datetime, busy: list[tuple[dt.datetime, dt.datetime]]) -> bool:
    """Return whether a candidate passes the time and calendar boundary checks."""
    return t > now and not _clashes(t, busy)


def free_slots(
    queue: Path | None,
    now: dt.datetime | None = None,
    count: int = 4,
    reserved: list | None = None,
    weekend_ok: bool = False,
) -> list[dt.datetime]:
    now = (now or dt.datetime.now(holidays.ET)).astimezone(holidays.ET)
    busy, _ = calendar_busy(queue)
    busy = list(busy)
    busy.extend(offered_busy(queue, now))
    if reserved:
        for item in reserved:
            if isinstance(item, dt.datetime):
                busy.append((item, item + dt.timedelta(minutes=SLOT_MIN)))
            elif isinstance(item, (tuple, list)) and len(item) == 2:
                busy.append((item[0], item[1]))
    start_day, stop_day = offer_window(now, weekend_ok=weekend_ok)
    picked: list[dt.datetime] = []
    day = start_day
    extra_days = 0
    # Stay inside the 2-to-3-day window first. Widen by at most 2 business days
    # only when that window has no open times (calendar packed).
    while day <= stop_day or (len(picked) == 0 and extra_days < 2):
        if day > stop_day:
            day += dt.timedelta(days=1)
            if not holidays.is_business_day(day):
                continue
            extra_days += 1
            if extra_days > 2:
                break
        if is_offerable_day(day, weekend_ok=weekend_ok):
            per_day: list[dt.datetime] = []
            t = dt.datetime(day.year, day.month, day.day, *SLOT_DAY_START, tzinfo=holidays.ET)
            stop = dt.datetime(day.year, day.month, day.day, *SLOT_DAY_END, tzinfo=holidays.ET)
            while t + dt.timedelta(minutes=SLOT_MIN) <= stop and len(per_day) < SLOT_PER_DAY:
                spaced = all(abs((t - x).total_seconds()) >= SLOT_SPACING_HOURS * 3600 for x in per_day)
                if _is_candidate_time(t, now, busy) and spaced and not _sched_conflict(queue, t, now):
                    per_day.append(t)
                t += dt.timedelta(minutes=30)
            picked.extend(per_day)
            if len(picked) >= count:
                break
        day += dt.timedelta(days=1)
        if (day - start_day).days > SLOT_HORIZON_DAYS:
            break
    return picked[:count]


def fmt_slot(t: dt.datetime) -> str:
    return t.strftime("%a %b ") + str(t.day) + " " + t.strftime("%I:%M %p").lstrip("0")


# Older name used by tests and the LinkedIn stager.
_fmt_slot = fmt_slot


def slots_sentence(queue: Path | None, now: dt.datetime | None = None, reserved: list | None = None) -> str:
    now = (now or dt.datetime.now(holidays.ET)).astimezone(holidays.ET)
    slots = free_slots(queue, now, reserved=reserved)
    _, fetched = calendar_busy(queue)
    check = " Check his Google Calendar before confirming any time."
    if fetched is None or (now - fetched).total_seconds() > BUSY_STALE_HOURS * 3600:
        check = " The calendar copy is old: check his Google Calendar free time first and offer only open times."
    lead = (
        " Do not offer same-day or next-day times unless there is a strong reason "
        "and no 2- or 3-day option exists. Skip Thanksgiving Thu Nov 26, Fri Nov 27, and weekends unless they asked."
    )
    if not slots:
        return (
            "to talk, check his Google Calendar and offer two open weekday times in ET, "
            "at least 2 days out and within about 3 business days (not Thanksgiving Thu Nov 26, "
            "and not a weekend unless they asked)."
            + lead + check
        )
    return (
        "to talk, offer these Eastern times (already 2 days out, not a time already "
        "offered in another open thread): "
        + ", ".join(fmt_slot(t) for t in slots)
        + "."
        + lead
        + check
    )


def email_availability_phrase(
    queue: Path | None,
    now: dt.datetime | None = None,
    reserved: list | None = None,
) -> tuple[str, list[dt.datetime]]:
    """Plain phrase for email drafts, plus the slots so the caller can reserve them."""
    now = (now or dt.datetime.now(holidays.ET)).astimezone(holidays.ET)
    slots = free_slots(queue, now, reserved=reserved)
    if not slots:
        return "Happy to find a weekday time in ET, at least 2 days out, that works.", slots
    by_day: dict[dt.date, list[dt.datetime]] = {}
    for t in slots:
        by_day.setdefault(t.date(), []).append(t)
    parts = []
    for day, times in by_day.items():
        # "Fri Nov 27 at 11:00 AM or 2:00 PM"
        day_s = times[0].strftime("%a %b ") + str(times[0].day)
        hours = " or ".join(t.strftime("%I:%M %p").lstrip("0") for t in times)
        parts.append(f"{day_s} at {hours}")
    if len(parts) == 1:
        phrase = f"I'm free Eastern on {parts[0]}."
    else:
        phrase = "I'm free Eastern on " + ", or ".join(parts) + "."
    return phrase, slots


def email_question_phrase(slots: list[dt.datetime]) -> str:
    if not slots:
        return "What weekday times in ET, a couple of days out, work for you?"
    by_day: dict[dt.date, list[dt.datetime]] = {}
    for t in slots:
        by_day.setdefault(t.date(), []).append(t)
    parts = []
    for times in by_day.values():
        day_s = times[0].strftime("%a %b ") + str(times[0].day)
        hours = " or ".join(t.strftime("%I:%M %p").lstrip("0") for t in times)
        parts.append(f"{day_s} at {hours}")
    return "Would " + ", or ".join(parts) + " ET work?"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Print meeting slots for Rodney (no send).")
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--now", default="", help="ISO timestamp in ET, default now")
    ap.add_argument("--count", type=int, default=4)
    args = ap.parse_args(argv)
    if args.now:
        now = _iso(args.now) or dt.datetime.fromisoformat(args.now)
        now = now if now.tzinfo else now.replace(tzinfo=holidays.ET)
    else:
        now = dt.datetime.now(holidays.ET)
    now = now.astimezone(holidays.ET)
    start, stop = offer_window(now)
    print(f"as_of {now.isoformat()}")
    print(f"window {start.isoformat()} to {stop.isoformat()}")
    slots = free_slots(Path(args.queue), now, count=args.count)
    if not slots:
        print("no open slots")
        return 1
    for t in slots:
        print(fmt_slot(t))
    return 0


if __name__ == "__main__":
    sys.exit(main())
