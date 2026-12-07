#!/usr/bin/env python3
"""Shared scheduling module: Rodney's scheduling-judgment rule, enforced in code (Rodney, voice, Dec 4 2026).

Rule (rules/SCHEDULING_JUDGMENT_RULE.md): the manager bot uses its own judgment to schedule personal errands
(a haircut, an appointment) without asking Rodney for a time. It picks a sensible slot around his meetings and
location, preferring the end of a day when he is already out near the errand. His live calendar is the HARD STOP:
nothing may overlap an event, the calendar is re-checked from the live source right before commit, and a stale
snapshot fails closed.

Every booking path calls this module:
  assert_no_conflict(start, end, ...)   hard refuse on any overlap (raises CalendarConflict / CalendarStale)
  pick_slot(duration_min, ...)          rank candidate slots, return the best conflict-free one
  commit_booking(start, end, title, commit_fn, ...)   re-check, then commit, then log a clearance
  conflicts(start, end, ...)            list of overlapping events (no raise); used by meeting_slots, offered_slots
  travel_conflicts(start, end, location, events)  real drive time (tools/travel_time.py, Apple Maps) to the stops before and
                                        after; assert_no_conflict(location=...) raises TravelConflict instead of guessing a buffer
  clearance_valid(start, end, ...)      True if commit_booking cleared this slot recently (guards use it)
Sources of Rodney's day: state/calendar-busy.json (live Google Calendar web read by tools/calendar_refresh.py),
state/upcoming-meetings.json (locations and join type), MEETINGS.tsv, email-sla-calendar.json, and open offers in
state/offered_slots.tsv. Never writes the calendar, never sends anything. CLI: scheduling.py pick --minutes 60
[--location "Example City"] ; scheduling.py check --start ISO --end ISO.
"""
from __future__ import annotations

import argparse, datetime as dt, json, os, re, sys
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
HERE = Path(__file__).resolve().parent
DEFAULT_QUEUE = Path(os.environ.get("AQ_ROOT", HERE.parent))
MAX_AGE_MIN = 15          # a calendar snapshot older than this must be refreshed before commit
CLEARANCE_TTL_MIN = 15
INTERVIEW_RX = re.compile(r"\b(interview|recruiter screen|phone screen|hiring manager|onsite|panel)\b", re.I)
VIDEO_RX = re.compile(r"(meet\.google|zoom\.us|teams\.microsoft|webex|whereby)", re.I)
GENERIC = {"street", "avenue", "road", "north", "south", "east", "west", "color", "december", "january", "november", "tomato", "michigan", "suite", "drive"}


class CalendarConflict(Exception):
    def __init__(self, conflicts, start=None, end=None):
        self.conflicts, self.start, self.end = conflicts, start, end
        super().__init__("calendar conflict: " + "; ".join(f"{c.title} {c.start:%a %b %d %H:%M}-{c.end:%H:%M}" for c in conflicts))


class CalendarStale(Exception):
    pass


class TravelConflict(Exception):
    """No overlap, but the gap to a neighboring in-person stop is shorter than the real drive time (or the drive time
    could not be verified and the conservative fallback does not fit). Dec 4 2026: a 20 to 25 min guess for a 30 min drive."""
    def __init__(self, items, start=None, end=None):
        self.items, self.start, self.end = items, start, end
        super().__init__("travel conflict: " + "; ".join(
            f"{i['neighbor']} ({i['direction']}): gap {i['gap_min']} min < drive {i['needed_min']} min{'' if i['verified'] else ' (UNVERIFIED fallback)'}"
            for i in items))


@dataclass
class Event:
    start: dt.datetime
    end: dt.datetime
    title: str = "busy"
    location: str = ""
    source: str = "calendar"
    in_person: bool = False
    remote: bool = False


@dataclass
class Slot:
    start: dt.datetime
    end: dt.datetime
    score: float = 0.0
    reasons: list = field(default_factory=list)

    def as_dict(self):
        return {"start": self.start.isoformat(), "end": self.end.isoformat(), "score": round(self.score, 1), "reasons": self.reasons}


def now_et():
    return dt.datetime.now(ET)


def _q(queue):
    return Path(queue) if queue else DEFAULT_QUEUE


def _parse(v):
    if isinstance(v, dt.datetime):
        return v if v.tzinfo else v.replace(tzinfo=ET)
    if not v:
        return None
    s = str(v).strip().replace("Z", "+00:00")
    try:
        d = dt.datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=ET)


def _jload(p):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


# ------------------------------------------------------------------ calendar
def load_events(queue=None, now=None, include_offers=True):
    """All known commitments of Rodney's, merged. Returns (events, fetched_at of the live snapshot or None)."""
    q = _q(queue)
    now = now or now_et()
    events, fetched = [], None
    busy = _jload(q / "state" / "calendar-busy.json") or {}
    fetched = _parse(busy.get("fetched_at"))
    for b in busy.get("busy") or []:
        s, e = _parse(b.get("start")), _parse(b.get("end"))
        if s and e and e > s:
            t = str(b.get("summary") or "busy")
            events.append(Event(s, e, t, "", "calendar", in_person=t.lower().startswith("[in person]")))
    meetings = (_jload(q / "state" / "upcoming-meetings.json") or {}).get("meetings") or []
    for m in meetings:
        s, e = _parse(m.get("start")), _parse(m.get("end"))
        if not (s and e):
            continue
        loc = str(m.get("location") or "")
        title = str(m.get("title") or "busy")
        remote = bool(m.get("join_url")) or str(m.get("join_type") or "") in ("video", "zoom", "meet", "teams") or bool(VIDEO_RX.search(title + " " + loc))
        inp = (title.lower().startswith("[in person]") or bool(loc.strip())) and not remote
        match = next((x for x in events if abs((x.start - s).total_seconds()) < 60 and abs((x.end - e).total_seconds()) < 60), None)
        if match:
            match.location, match.in_person, match.remote = loc, inp or match.in_person, remote
            if len(title) > len(match.title):
                match.title = title
        else:
            events.append(Event(s, e, title, loc, "meetings", in_person=inp, remote=remote))
    try:
        for raw in (q / "MEETINGS.tsv").read_text(encoding="utf-8").splitlines():
            if not raw.strip() or raw.lstrip().startswith("#"):
                continue
            p = raw.split("\t")
            s, e = (_parse(p[0]), _parse(p[1])) if len(p) > 1 else (None, None)
            if s and e and e > s and not any(abs((x.start - s).total_seconds()) < 60 for x in events):
                events.append(Event(s, e, (p[2].strip() if len(p) > 2 else "meeting"), "", "MEETINGS.tsv"))
    except OSError:
        pass
    for ev in _jload(q / "email-sla-calendar.json") or []:
        if isinstance(ev, dict):
            s, e = _parse(ev.get("start")), _parse(ev.get("end"))
            if s and e and e > s:
                events.append(Event(s, e, str(ev.get("title") or "held for email thread"), "", "email-sla"))
    try:  # open offers to other people hold the time too
        if not include_offers:
            raise ImportError
        import offered_slots as _o
        rows = _o.read(q / "state" / "offered_slots.tsv", _o.SLOTS_COLS)
        for r in _o.open_offers(rows, now, _o.CLASH_STATUSES):
            events.append(Event(_o.parse(r["slot_start"]), _o.parse(r["slot_end"]), "offered to " + str(r.get("person", "?")), "", "offer"))
    except Exception:  # noqa: BLE001
        pass
    return events, fetched


def refresh_calendar(queue=None, now=None, refresh_fn=None):
    """Re-read the live calendar. refresh_fn(queue, now) is injectable (tests); default is tools/calendar_refresh.py."""
    q, now = _q(queue), now or now_et()
    try:
        if refresh_fn is not None:
            refresh_fn(q, now)
            return True
        if os.environ.get("AQ_CALENDAR_NO_AUTO_REFRESH") == "1":
            return False
        sys.path.insert(0, str(HERE))
        import calendar_refresh
        calendar_refresh.refresh(q, alert=False, now=now)
        return True
    except Exception:  # noqa: BLE001
        return False


def find_conflicts(start, end, events, buffer_min=0, ignore=None):
    start, end = _parse(start), _parse(end)
    b = dt.timedelta(minutes=buffer_min)
    out = []
    for e in events:
        if ignore and (e.title in ignore or e.source in ignore):
            continue
        if start < e.end + b and e.start < end + b:
            out.append(e)
    return out


def conflicts(start, end, queue=None, now=None, buffer_min=0, events=None):
    """Overlapping events from the merged calendar (no refresh, no raise). Shared by meeting_slots and offered_slots."""
    if events is None:
        events, _ = load_events(queue, now, include_offers=False)
    return find_conflicts(start, end, events, buffer_min)


def _log(queue, kind, **kw):
    try:
        p = _q(queue) / "state" / "scheduling-decisions.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now_et().isoformat(timespec="seconds"), "kind": kind, **kw}, default=str) + "\n")
    except OSError:
        pass


def assert_no_conflict(start, end, queue=None, *, recheck=True, buffer_min=0, refresh_fn=None, now=None, events=None,
                       max_age_min=MAX_AGE_MIN, who="", label="", location="", travel_fn=None):
    """HARD STOP. Raise CalendarConflict if [start, end) overlaps any event (plus buffer_min each side).
    With events=None it reads the live calendar; recheck=True refreshes it first, and a snapshot older than max_age_min
    after the refresh raises CalendarStale (fail closed). Pass events= for an offline check (pure function)."""
    start, end, now = _parse(start), _parse(end), now or now_et()
    if not (start and end) or end <= start:
        raise ValueError("assert_no_conflict needs a start before an end")
    stale = None
    if events is None:
        if recheck:
            refresh_calendar(queue, now, refresh_fn)
        events, fetched = load_events(queue, now)
        age = None if fetched is None else (now - fetched).total_seconds() / 60
        if age is None or age > max_age_min:
            stale = f"calendar snapshot is stale (fetched {fetched.isoformat(timespec='minutes') if fetched else 'never'}); refresh before booking"
    hits = find_conflicts(start, end, events, buffer_min)
    if hits:
        _log(queue, "REFUSED-CONFLICT", who=who, label=label, start=start, end=end, conflicts=[h.title for h in hits])
        raise CalendarConflict(hits, start, end)
    if stale:
        _log(queue, "REFUSED-STALE", who=who, label=label, start=start, end=end)
        raise CalendarStale(stale)
    # Real travel time to the neighboring in-person stops (only when the caller knows where this will happen).
    tc = travel_conflicts(start, end, location, events, travel_fn) if location else []
    if tc:
        _log(queue, "REFUSED-TRAVEL", who=who, label=label, start=start, end=end, travel=tc)
        raise TravelConflict(tc, start, end)
    return {"ok": True, "checked_at": now.isoformat(timespec="seconds"), "events_considered": len(events), "rechecked": bool(recheck),
            "travel_checked": bool(location)}


TRAVEL_WINDOW_MIN = 240   # only the stop right before or after, and only when it is within 4 h of the slot
TRAVEL_FALLBACK_MIN = 45  # used only when the lookup fails; always marked unverified, never a lower guess


def _travel_lookup_fn(travel_fn):
    if travel_fn is not None:
        return travel_fn
    if os.environ.get("AQ_TRAVEL_LOOKUP", "on").lower() == "off":
        return None
    sys.path.insert(0, str(HERE))
    import travel_time
    return travel_time.plan_minutes


def travel_conflicts(start, end, location, events, travel_fn=None):
    """Real travel-time check against the in-person stop just before and just after [start, end) at `location`.
    travel_fn(origin, dest, depart_dt) -> planning minutes or None. A failed lookup uses TRAVEL_FALLBACK_MIN and is
    reported verified=False, so an unverifiable drive is treated conservatively and surfaced, never guessed low.
    Returns a list of dicts (empty = fine). A neighbor with no location is skipped: say so in the caller's assumptions."""
    start, end = _parse(start), _parse(end)
    if not (location or "").strip():
        return []
    fn = _travel_lookup_fn(travel_fn)
    if fn is None:
        return []
    inp = [e for e in events if e.in_person and (e.location or "").strip()]
    prev = [e for e in inp if e.end <= start and (start - e.end).total_seconds() / 60 <= TRAVEL_WINDOW_MIN]
    nxt = [e for e in inp if e.start >= end and (e.start - end).total_seconds() / 60 <= TRAVEL_WINDOW_MIN]
    out = []
    stops = []
    if prev:
        ev = max(prev, key=lambda e: e.end)
        stops.append(("before", ev, ev.location, location, ev.end, (start - ev.end).total_seconds() / 60))
    if nxt:
        ev = min(nxt, key=lambda e: e.start)
        stops.append(("after", ev, location, ev.location, end, (ev.start - end).total_seconds() / 60))
    for direction, ev, origin, dest, depart, gap in stops:
        if origin.strip().lower() == dest.strip().lower():
            continue
        try:
            needed = fn(origin, dest, depart)
        except Exception:  # noqa: BLE001
            needed = None
        verified = needed is not None
        needed = needed if verified else TRAVEL_FALLBACK_MIN
        if gap < needed:
            out.append({"neighbor": ev.title[:50], "direction": direction, "gap_min": int(gap), "needed_min": int(needed), "verified": verified})
    return out


# ------------------------------------------------------------------ judgment
def _tokens(loc):
    zips = set(re.findall(r"\b\d{5}\b", loc or ""))
    words = {w for w in re.findall(r"[a-z]{5,}", (loc or "").lower()) if w not in GENERIC}
    return zips, words


def is_near(a, b):
    """Cheap proximity: same zip, or a shared place word (city, venue). A maps distance hook can replace it."""
    if not a or not b:
        return False
    za, wa = _tokens(a)
    zb, wb = _tokens(b)
    return bool((za & zb) or (wa & wb) or a.lower() in b.lower() or b.lower() in a.lower())


def _score(slot, day_events, errand_location, now):
    s = 50.0
    why = []
    inp = sorted([e for e in day_events if e.in_person and "(optional)" not in e.title.lower()], key=lambda e: e.start)
    prev = [e for e in inp if e.end <= slot.start]
    nxt = [e for e in inp if e.start >= slot.end]
    if prev:
        gap = (slot.start - prev[-1].end).total_seconds() / 60
        bonus = 35 if gap <= 30 else 25 if gap <= 60 else 15 if gap <= 90 else 0
        if bonus:
            s += bonus
            why.append(f"already out: in-person '{prev[-1].title[:40]}' ends {gap:.0f} min before")
        if errand_location and gap <= 120 and is_near(errand_location, prev[-1].location):
            s += 30
            why.append("near where he already is")
    if nxt:
        gap = (nxt[0].start - slot.end).total_seconds() / 60
        if gap <= 60:
            s += 10
            why.append(f"on the way to '{nxt[0].title[:40]}'")
        if errand_location and is_near(errand_location, nxt[0].location):
            s += 15
            why.append("near his next in-person stop")
    h = slot.start.hour + slot.start.minute / 60
    if h >= 16:
        s += 25
        why.append("end of day")
        if prev:
            s += 20
            why.append("he is already out at that hour")
    elif 10 <= h < 15 and slot.start.weekday() < 5 and not prev and not nxt:
        s -= 10
        why.append("splits the work day")
    if h < 9.5:
        s -= 5
    if slot.end.hour + slot.end.minute / 60 > 19:
        s -= 10
    s -= 2 * max(0, (slot.start.date() - now.date()).days)
    slot.score, slot.reasons = s, why
    return slot


def pick_slot(duration_min=60, queue=None, *, earliest=None, days=7, errand_location="", day_window=(9.0, 19.0), now=None,
              events=None, top=3, lead_min=120, buffer_min=15, refresh_fn=None, recheck=True, step_min=15, who="", label="errand", travel_fn=None):
    """Rank conflict-free slots and return {'best': Slot|None, 'candidates': [Slot...], 'checked': {...}}.
    Hard filters: no overlap with any event (buffer_min travel time each side), 60 min clear of interviews, inside day_window,
    after now + lead_min. Preference: end of day when he is already out near the errand. The best slot is re-checked against
    the live calendar before it is returned; a slot that now conflicts is dropped and the next is tried."""
    now = now or now_et()
    live = events is None
    if live and recheck:
        refresh_calendar(queue, now, refresh_fn)
    evs, fetched = load_events(queue, now) if live else (events, now)
    start0 = max(_parse(earliest) or now, now + dt.timedelta(minutes=lead_min))
    interviews = [e for e in evs if INTERVIEW_RX.search(e.title)]
    cands = []
    d0 = start0.date()
    for i in range(days + 1):
        day = d0 + dt.timedelta(days=i)
        t = dt.datetime(day.year, day.month, day.day, int(day_window[0]), int((day_window[0] % 1) * 60), tzinfo=ET)
        stop = dt.datetime(day.year, day.month, day.day, int(day_window[1]), int((day_window[1] % 1) * 60), tzinfo=ET)
        while t + dt.timedelta(minutes=duration_min) <= stop:
            if t >= start0:
                end = t + dt.timedelta(minutes=duration_min)
                if (not find_conflicts(t, end, evs, buffer_min) and not find_conflicts(t, end, interviews, 60)
                        and not (errand_location and travel_conflicts(t, end, errand_location, evs, travel_fn))):
                    day_evs = [e for e in evs if e.start.date() == day or e.end.date() == day]
                    cands.append(_score(Slot(t, end), day_evs, errand_location, now))
            t += dt.timedelta(minutes=step_min)
    cands.sort(key=lambda c: (-c.score, c.start))
    result = {"best": None, "candidates": [], "checked": {}}
    kept = []
    for c in cands:
        if len(kept) >= top:
            break
        try:
            chk = assert_no_conflict(c.start, c.end, queue, recheck=live and recheck, refresh_fn=refresh_fn, now=now, events=None if live else evs, who=who, label=label,
                                     location=errand_location, travel_fn=travel_fn)
        except (CalendarConflict, TravelConflict):
            continue  # a late-added event took this slot; try the next
        except CalendarStale as e:
            result["checked"] = {"ok": False, "error": str(e)}
            return result
        kept.append(c)
        result["checked"] = chk
    result["candidates"] = kept
    result["best"] = kept[0] if kept else None
    _log(queue, "PICK", who=who, label=label, best=(kept[0].as_dict() if kept else None), considered=len(cands))
    return result


def commit_booking(start, end, title, commit_fn, queue=None, *, refresh_fn=None, now=None, events=None, who="", buffer_min=0, location="", travel_fn=None):
    """The only sanctioned way to book: re-check the live calendar immediately before commit, refuse on conflict,
    then call commit_fn(start, end, title), then record a clearance other guards can verify (clearance_valid)."""
    now = now or now_et()
    chk = assert_no_conflict(start, end, queue, recheck=True, refresh_fn=refresh_fn, now=now, events=events, who=who, label=title, buffer_min=buffer_min, location=location, travel_fn=travel_fn)
    res = commit_fn(_parse(start), _parse(end), title)
    try:
        p = _q(queue) / "state" / "scheduling-clearances.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        with open(p, "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": now.isoformat(timespec="seconds"), "start": _parse(start).isoformat(), "end": _parse(end).isoformat(), "title": title, "who": who}) + "\n")
    except OSError:
        pass
    _log(queue, "BOOKED", who=who, label=title, start=_parse(start), end=_parse(end))
    return {"committed": True, "check": chk, "result": res}


def clearance_valid(start, end, queue=None, now=None, ttl_min=CLEARANCE_TTL_MIN):
    now = now or now_et()
    s, e = _parse(start), _parse(end)
    try:
        for line in reversed((_q(queue) / "state" / "scheduling-clearances.jsonl").read_text(encoding="utf-8").splitlines()[-200:]):
            r = json.loads(line)
            if _parse(r["start"]) == s and _parse(r["end"]) == e and (now - _parse(r["ts"])).total_seconds() <= ttl_min * 60:
                return True
    except (OSError, ValueError, KeyError):
        pass
    return False


# --- Haircut cadence (rules/HAIRCUT_RULE.md, Rodney Dec 4 2026) ---------------------------------------------------
# The written rule had no code behind it: the first draft counted a 3 day floor, which would have allowed a Monday
# booking after a Thursday cut. These helpers make the corrected floor testable so no booking path re-derives it.
HAIRCUT_FLOOR_FULL_DAYS = 4      # hard floor: this many FULL calendar days must pass after the cut date
HAIRCUT_OVERDUE_AFTER_DAYS = 5   # more than this many days since the cut: book the soonest open slot
HAIRCUT_IDEAL_DAYS = 7           # weekly is the ideal


def haircut_plan(last_cut, today=None):
    """Dates for the next haircut from the verified last cut date. Pure function, no I/O.
    earliest_allowed = last cut + floor + 1 days (Thu Dec 3 cut: Fri, Sat, Sun, Mon are the four full days, so Tue Dec 8).
    overdue_from = first day on which MORE than 5 days have passed (Thu cut: Wed). book_soonest is True from then on."""
    last = _parse(last_cut) if not isinstance(last_cut, dt.date) or isinstance(last_cut, dt.datetime) else last_cut
    last = last.date() if isinstance(last, dt.datetime) else last
    t = (today or now_et())
    t = t.date() if isinstance(t, dt.datetime) else t
    earliest = last + dt.timedelta(days=HAIRCUT_FLOOR_FULL_DAYS + 1)
    return {
        "last_cut": last.isoformat(),
        "days_since_cut": (t - last).days,
        "earliest_allowed": earliest.isoformat(),
        "weekly_ideal": (last + dt.timedelta(days=HAIRCUT_IDEAL_DAYS)).isoformat(),
        "overdue_from": (last + dt.timedelta(days=HAIRCUT_OVERDUE_AFTER_DAYS + 1)).isoformat(),
        "book_soonest": (t - last).days > HAIRCUT_OVERDUE_AFTER_DAYS,
        "floor_open_today": t >= earliest,
    }


def haircut_slot_allowed(last_cut, slot_start):
    """True only if the slot's calendar day is on or after the 4 full day floor."""
    s = _parse(slot_start)
    return s.date() >= dt.date.fromisoformat(haircut_plan(last_cut, s)["earliest_allowed"])


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("pick")
    p.add_argument("--minutes", type=int, default=60)
    p.add_argument("--location", default="")
    p.add_argument("--days", type=int, default=7)
    c = sub.add_parser("check")
    c.add_argument("--start", required=True)
    c.add_argument("--end", required=True)
    c.add_argument("--location", default="", help="where it happens; enables the real travel-time check to neighboring stops")
    h = sub.add_parser("haircut", help="print the cadence dates for a verified last cut date (no calendar write)")
    h.add_argument("--last-cut", required=True, help="YYYY-MM-DD, verified from email/calendar/Squire first")
    a = ap.parse_args(argv)
    if a.cmd == "haircut":
        print(json.dumps(haircut_plan(a.last_cut), indent=1))
        return 0
    if a.cmd == "pick":
        r = pick_slot(a.minutes, errand_location=a.location, days=a.days, who="cli")
        print(json.dumps({"best": r["best"].as_dict() if r["best"] else None, "candidates": [x.as_dict() for x in r["candidates"]], "checked": r["checked"]}, indent=1))
        return 0 if r["best"] else 1
    try:
        print(json.dumps(assert_no_conflict(a.start, a.end, who="cli", location=a.location)))
        return 0
    except (CalendarConflict, CalendarStale, TravelConflict) as e:
        print("REFUSED: " + str(e))
        return 2


if __name__ == "__main__":
    sys.exit(main())
