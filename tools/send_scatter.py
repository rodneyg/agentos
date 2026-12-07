#!/usr/bin/env python3
"""Scheduled-email send times (Rodney t1428u-t1432u, Nov 26 2026).

Scheduled emails go out earlier in the morning at a random-looking minute, never
exactly on the hour or a quarter hour. The default window is 6:00 to 7:30 AM ET
on the send day. Each email gets its own minute. 6:52 AM is reserved for the
Person-03 email (handled separately). The rolling hourly cap is 33 inside that window (just enough for 48 sends)
and 20 everywhere else. Meeting-pause windows still apply. Window, reserved
minutes and caps live in config/policy_rules.json (scheduled_send), not hard-coded dates.

This module only chooses times. It does not send mail.
"""
from __future__ import annotations

import os
import random
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")

DEFAULT = {
    "tz": "America/Detroit",
    "start_hour": 6,
    "start_minute": 0,
    "end_hour": 7,
    "end_minute": 30,
    "forbidden_minutes": [0, 15, 30, 45],
    "reserved": [{"hour": 6, "minute": 52, "note": "Person-03, Mon Nov 30 6:52 AM ET"}],
    "hourly_cap": 20,
    "window_hourly_cap": 33,
    "day_end_hour": 17,
}

MEETING_BEFORE_MIN = 10
MEETING_AFTER_MIN = 5


def _rules(rules: dict | None = None) -> dict:
    cfg = dict(DEFAULT)
    cfg["forbidden_minutes"] = list(DEFAULT["forbidden_minutes"])
    cfg["reserved"] = [dict(x) for x in DEFAULT["reserved"]]
    if rules is None:
        try:
            import policy
            rules = policy.load_rules()
        except Exception:  # noqa: BLE001
            rules = {}
    raw = (rules or {}).get("scheduled_send") if isinstance(rules, dict) else None
    if isinstance(raw, dict):
        for key in ("tz", "start_hour", "start_minute", "end_hour", "end_minute",
                    "hourly_cap", "window_hourly_cap", "day_end_hour"):
            if raw.get(key) is not None:
                cfg[key] = raw[key] if key == "tz" else int(raw[key])
        if raw.get("forbidden_minutes") is not None:
            cfg["forbidden_minutes"] = [int(x) for x in raw["forbidden_minutes"]]
        if raw.get("reserved") is not None:
            cfg["reserved"] = list(raw["reserved"])
    # OUTREACH_HOURLY_CAP still sets the cap outside the scatter window only.
    env_cap = os.environ.get("OUTREACH_HOURLY_CAP")
    if env_cap:
        try:
            cfg["hourly_cap"] = int(env_cap)
        except ValueError:
            pass
    return cfg


def tz(rules: dict | None = None) -> ZoneInfo:
    name = str(_rules(rules).get("tz") or "America/Detroit")
    try:
        return ZoneInfo(name)
    except Exception:
        return ET


def forbidden_minutes(rules: dict | None = None) -> set[int]:
    return {int(x) for x in _rules(rules)["forbidden_minutes"]}


def reserved_hm(rules: dict | None = None) -> set[tuple[int, int]]:
    out: set[tuple[int, int]] = set()
    for row in _rules(rules).get("reserved") or []:
        if isinstance(row, dict) and row.get("hour") is not None:
            out.add((int(row["hour"]), int(row["minute"])))
        elif isinstance(row, str) and ":" in row:
            h, m = row.split(":", 1)
            out.add((int(h), int(m)))
    return out


def preferred_bounds(rules: dict | None = None) -> tuple[time, time]:
    c = _rules(rules)
    return (time(int(c["start_hour"]), int(c["start_minute"])),
            time(int(c["end_hour"]), int(c["end_minute"])))


def is_forbidden_minute(t: datetime, rules: dict | None = None) -> bool:
    local = t.astimezone(tz(rules))
    if local.minute in forbidden_minutes(rules):
        return True
    if (local.hour, local.minute) in reserved_hm(rules):
        return True
    return False


def in_preferred_window(t: datetime, rules: dict | None = None) -> bool:
    local = t.astimezone(tz(rules))
    start, end = preferred_bounds(rules)
    hm = (local.hour, local.minute)
    return (start.hour, start.minute) <= hm <= (end.hour, end.minute)


def outside_hourly_cap(rules: dict | None = None) -> int:
    """Rolling per-hour cap outside 6:00-7:30 AM ET (default 20)."""
    return int(_rules(rules)["hourly_cap"])


def window_hourly_cap(rules: dict | None = None) -> int:
    """Rolling per-hour cap inside 6:00-7:30 AM ET.

    33 is the least that fits 48 scheduled sends in that 90-minute window
    (Rodney Nov 26 12:21 PM ET: raise the cap so all 48 go out 6 to 7:30).
    """
    c = _rules(rules)
    return int(c.get("window_hourly_cap") or c["hourly_cap"])


def hourly_cap(t: datetime, rules: dict | None = None) -> int:
    """Cap that applies at instant `t`: window cap inside 6:00-7:30 ET, 20 elsewhere."""
    if in_preferred_window(t, rules):
        return window_hourly_cap(rules)
    return outside_hourly_cap(rules)


def in_scheduled_hours(t: datetime, rules: dict | None = None) -> bool:
    """True from the window start (6:00 AM ET) to 5:00 PM ET, exclusive of 5 PM."""
    c = _rules(rules)
    local = t.astimezone(tz(rules))
    start, _ = preferred_bounds(rules)
    minutes = local.hour * 60 + local.minute
    return (start.hour * 60 + start.minute) <= minutes < int(c["day_end_hour"]) * 60


def _combine(day: date, hh: int, mm: int, zone: ZoneInfo) -> datetime:
    return datetime.combine(day, time(hh, mm), tzinfo=zone)


def iter_valid_slots(day: date, start: time, end: time, *, inclusive_end: bool = True,
                     rules: dict | None = None):
    zone = tz(rules)
    cur = _combine(day, start.hour, start.minute, zone)
    last = _combine(day, end.hour, end.minute, zone)
    step = timedelta(minutes=1)
    while cur < last or (inclusive_end and cur == last):
        if not is_forbidden_minute(cur, rules):
            yield cur
        cur += step


def first_scheduled_open(day: date, rules: dict | None = None) -> datetime:
    """Earliest valid scheduled send on `day` (6:01 AM ET with the default window)."""
    start, end = preferred_bounds(rules)
    for slot in iter_valid_slots(day, start, end, rules=rules):
        return slot
    raise RuntimeError("no valid scheduled-send slot on " + day.isoformat())


def load_meetings(queue: Path | None = None, rules: dict | None = None) -> list[tuple[datetime, datetime]]:
    q = Path(queue or os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
    path = q / "MEETINGS.tsv"
    if not path.exists():
        return []
    before = MEETING_BEFORE_MIN
    after = MEETING_AFTER_MIN
    if isinstance(rules, dict):
        before = int(rules.get("meeting_pause_before_min") or before)
        after = int(rules.get("meeting_pause_after_min") or after)
    out = []
    for i, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines()):
        if i == 0 and "start" in line.lower():
            continue
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        try:
            s = datetime.fromisoformat(parts[0].strip())
            e = datetime.fromisoformat(parts[1].strip())
        except ValueError:
            continue
        if s.tzinfo is None:
            s = s.replace(tzinfo=ET)
        if e.tzinfo is None:
            e = e.replace(tzinfo=ET)
        out.append((s - timedelta(minutes=before), e + timedelta(minutes=after)))
    return out


def in_meeting_pause(t: datetime, meetings: list[tuple[datetime, datetime]] | None) -> bool:
    if not meetings:
        return False
    for start, end in meetings:
        if start <= t <= end:
            return True
    return False


def rolling_hour_count(t: datetime, taken: list[datetime]) -> int:
    """How many already-chosen times fall in the hour ending at `t` (runtime hourly cap)."""
    n = 0
    for s in taken:
        delta = (t - s).total_seconds()
        if 0 < delta <= 3600:
            n += 1
    return n


def _ok(slot: datetime, taken: list[datetime], meetings, cap: int, rules) -> bool:
    if is_forbidden_minute(slot, rules):
        return False
    if any(abs((slot - s).total_seconds()) < 60 for s in taken):
        return False
    if in_meeting_pause(slot, meetings):
        return False
    if rolling_hour_count(slot, taken) >= cap:
        return False
    return True


def assign_times(
    n: int,
    day: date,
    *,
    taken: list[datetime] | None = None,
    meetings: list[tuple[datetime, datetime]] | None = None,
    rules: dict | None = None,
    seed: str | int | None = None,
    queue: Path | None = None,
) -> list[datetime]:
    """Pick `n` distinct valid send times on `day`, preferring 6:00-7:30 AM ET.

    Spills past 7:30 AM (still off quarter-hours, still under the hourly cap, still
    before 5 PM ET) if the preferred window cannot hold every email. Returns times
    in chronological order.
    """
    if n <= 0:
        return []
    c = _rules(rules)
    win_cap = window_hourly_cap(rules)
    out_cap = outside_hourly_cap(rules)
    start, pref_end = preferred_bounds(rules)
    day_end = time(int(c["day_end_hour"]), 0)
    if meetings is None:
        meetings = load_meetings(queue, rules)
    placed = [t.astimezone(tz(rules)) for t in (taken or [])]
    preferred = list(iter_valid_slots(day, start, pref_end, inclusive_end=True, rules=rules))
    overflow = list(iter_valid_slots(day, time(pref_end.hour, pref_end.minute), day_end,
                                     inclusive_end=False, rules=rules))
    # The overflow iterator starts at pref_end (7:30), which is forbidden and skipped.
    # Continue from the minute after the last preferred slot.
    if preferred and overflow and overflow[0] <= preferred[-1]:
        overflow = [s for s in overflow if s > preferred[-1]]
    rng = random.Random(seed)
    chosen: list[datetime] = []

    def _spread(pool: list[datetime], cap: int, remaining: int) -> None:
        """Spread `remaining` times across `pool`, under `cap`, skipping taken minutes."""
        if remaining <= 0 or not pool:
            return
        # Even index picks across currently free (not already taken) slots, then cap-check.
        open_slots = [s for s in pool if not any(abs((s - t).total_seconds()) < 60 for t in placed + chosen)]
        picks: list[datetime] = []
        if open_slots and remaining == 1:
            picks = [open_slots[len(open_slots) // 2]]
        elif open_slots and remaining > 1:
            used = set()
            for i in range(remaining):
                idx = round(i * (len(open_slots) - 1) / (remaining - 1))
                chosen_idx = None
                for d in range(len(open_slots)):
                    for j in (idx - d, idx + d) if d else (idx,):
                        if 0 <= j < len(open_slots) and j not in used:
                            chosen_idx = j
                            break
                    if chosen_idx is not None:
                        break
                if chosen_idx is not None:
                    used.add(chosen_idx)
                    picks.append(open_slots[chosen_idx])
        def _fits(slot: datetime) -> bool:
            if not _ok(slot, placed + chosen, meetings, cap, rules):
                return False
            # Filling an earlier gap must not push an already-chosen later time over the cap.
            tentative = placed + chosen + [slot]
            return all(rolling_hour_count(t, tentative) < cap for t in tentative)

        for slot in sorted(picks):
            if len(chosen) >= n:
                return
            if _fits(slot):
                chosen.append(slot)
        if len(chosen) < n:
            for slot in pool:
                if len(chosen) >= n:
                    return
                if _fits(slot):
                    chosen.append(slot)

    def _place_overflow(pool: list[datetime], cap: int) -> None:
        gap = max(1, 60 // max(1, cap))
        cursor = pool[0] if pool else None
        if chosen:
            cursor = max(cursor, chosen[-1] + timedelta(minutes=gap)) if cursor else chosen[-1] + timedelta(minutes=gap)
        while cursor is not None and len(chosen) < n:
            slot = next((s for s in pool if s >= cursor and _ok(s, placed + chosen, meetings, cap, rules)), None)
            if slot is None:
                return
            chosen.append(slot)
            cursor = slot + timedelta(minutes=gap + rng.choice((0, 1)))

    _spread(preferred, win_cap, n)
    if len(chosen) < n:
        _place_overflow(overflow, out_cap)
    if len(chosen) < n:
        raise RuntimeError(f"could only place {len(chosen)} of {n} scheduled sends on {day.isoformat()}")
    return sorted(chosen)


def next_open_slot(
    when: datetime,
    *,
    taken: list[datetime] | None = None,
    meetings: list[tuple[datetime, datetime]] | None = None,
    rules: dict | None = None,
    queue: Path | None = None,
) -> datetime:
    """Next valid scheduled instant at or after `when` (same or later day, not in a blackout)."""
    c = _rules(rules)
    zone = tz(rules)
    cur = when.astimezone(zone).replace(second=0, microsecond=0)
    if meetings is None:
        meetings = load_meetings(queue, rules)
    taken = [t.astimezone(zone) for t in (taken or [])]
    start, pref_end = preferred_bounds(rules)
    day_end_h = int(c["day_end_hour"])
    for _ in range(14):
        day = cur.date()
        for slot in list(iter_valid_slots(day, start, pref_end, rules=rules)) + list(
            iter_valid_slots(day, time(pref_end.hour, pref_end.minute), time(day_end_h, 0),
                             inclusive_end=False, rules=rules)
        ):
            if slot < cur:
                continue
            if _ok(slot, taken, meetings, hourly_cap(slot, rules), rules):
                return slot
        cur = _combine(day + timedelta(days=1), start.hour, start.minute, zone)
    raise RuntimeError("no scheduled-send slot in the next two weeks")
