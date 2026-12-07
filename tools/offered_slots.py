#!/usr/bin/env python3
"""Offered-slot ledger, calendar recheck, promise tracker and reply watch (Rodney t1260u/t1261u/t1268u, Nov 25 2026).

Incident: Nov 23 Person-30 was offered Mon 11/30 3pm, Tue 12/1 11am/2pm, Wed 12/2 12pm. Company-10 was then booked
Mon 11/30 3pm. The conflict was flagged Nov 24 and a corrected-times message promised, but never sent. Instinct's
LinkedIn sweep also offered Tue 12/1 2pm to other people. Nothing recorded who had been offered which time.

Durable records (local files are the source of truth; Google is a mirror):
  state/offered_slots.tsv   one row per offered slot: offer_id person thread channel agent slot_start slot_end
                            offered_at expires_at status note   (status: held|offered|picked|booked|released|conflict)
  state/promises.tsv        promise_id made_at owner text due_at status evidence   (status: open|done|cancelled)
  state/scheduling-actions.tsv   one row per generated action (correction draft, booking request, nudge), deduped
  drafts/scheduling/<id>.md      the drafts themselves (never sent from here)

HARD PRE-SEND GATE (Rodney t1278u, Nov 25 2026 9:10 AM, "this is a big failure": the same slots went to several
people and offered slots clashed with booked calls, Company-07 and Company-10 Mon 11/30). Every outgoing message that
proposes times, from any agent, passes gate() before it is sent, and the offer is appended atomically under a lock:
  (1) no proposed slot is open (held/offered/picked/booked) in the ledger for someone else
  (2) no slot overlaps the live Google Calendar snapshot (state/calendar-busy.json, must be under 6 h old)
  (3) every slot is on a meeting business day (no weekend, holiday, or day after a major holiday) and at least
      MIN_LEAD_BD business days out (default 2; a slot further than MAX_LEAD_BD is a warning, not a block)
Wired in: tools/outreach_sender.py gmail() (every Mini email send), tools/imsg_send.sh (every Instinct/Dots
handoff), and the CLI for Grok email cards:  offered_slots.py gate --person P --thread T --channel C --agent A
--text-file F   (exit 0 = cleared and recorded, exit 3 = BLOCKED with reasons, nothing recorded).

Commands (no network, never sends, never writes the calendar):
  reserve --person P --thread T --channel C --agent A --slot "2026-12-01 11:00" [--slot ...] [--minutes 30] [--status held]
      checks every slot against the calendar snapshot (state/calendar-busy.json) and every open offer to anyone else;
      exit 3 and prints the clash when any slot is taken (nothing is written), else writes the rows.
  mark --offer ID|--person P --status offered|released|booked [--slot ...]
  pick --person P --slot S        the person chose S: recheck, write a booking request for the Chief of Staff
  promise add --owner O --text T [--due-hours 2] | promise done --id ID --evidence E
  check [--now ISO] [--no-alert]  monitor cycle: overlaps, double offers, stale calendar, overdue promises,
                                  replies on offered threads, unanswered offers -> nudge for next permitted day
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import holidays  # noqa: E402

ET = holidays.ET
# Rodney t1417s7094 (Nov 26 2026 9:07 AM ET): offered meeting times are stated in Eastern.
OFFER_ZONE_LABEL = "ET"
QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
SLOTS_COLS = ["offer_id", "person", "thread", "channel", "agent", "slot_start", "slot_end", "offered_at",
              "expires_at", "status", "note"]
PROM_COLS = ["promise_id", "made_at", "owner", "text", "due_at", "status", "evidence"]
ACT_COLS = ["action_id", "created_at", "kind", "offer_id", "person", "detail", "draft", "status"]
OPEN = {"held", "offered", "picked"}
OFFER_TTL_DAYS = 7
CAL_STALE_H = 6
CAL_REFRESH_AGE_SEC = int(os.environ.get("OFFER_CAL_REFRESH_SEC", "300"))
NUDGE_AFTER_H = 48
PROMISE_DUE_H = 2
MIN_LEAD_BD = int(os.environ.get("OFFER_MIN_LEAD_BD", "2"))
MAX_LEAD_BD = int(os.environ.get("OFFER_MAX_LEAD_BD", "3"))
CLASH_STATUSES = OPEN | {"booked"}
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def now_et(v=None) -> dt.datetime:
    if v is None:
        env = os.environ.get("AQ_SCHED_NOW")
        if env:
            v = env
        else:
            return dt.datetime.now(ET)
    if isinstance(v, dt.datetime):
        return v if v.tzinfo else v.replace(tzinfo=ET)
    t = dt.datetime.fromisoformat(str(v).replace(" ET", ""))
    return t if t.tzinfo else t.replace(tzinfo=ET)


def fmt(t: dt.datetime) -> str:
    return t.astimezone(ET).strftime("%Y-%m-%d %H:%M")


def parse(s: str) -> dt.datetime:
    return now_et(s)


def human(t: dt.datetime) -> str:
    t = t.astimezone(ET)
    h = t.strftime("%I").lstrip("0")
    m = "" if t.minute == 0 else t.strftime(":%M")
    return f"{t.strftime('%a')} {t.month}/{t.day} at {h}{m}{t.strftime('%p').lower()} {OFFER_ZONE_LABEL}"


def _p(queue, rel):
    return Path(queue) / rel


LEGACY_STATUS = {"HELD": "held", "OFFERED": "offered", "BOOKED": "booked"}


def _legacy_rows(raw: list[dict]) -> list[dict]:
    """The first hand-kept ledger (who, channel, thread, slots; offered_at, status, one row per person) becomes
    one row per slot. CLASH/HOLIDAY/PENDING statuses were already being corrected, so they are released."""
    out = []
    for r in raw:
        who = (r.get("who") or "").strip()
        raw_st = (r.get("status") or "").strip().upper()
        st = LEGACY_STATUS.get(raw_st) or ("held" if raw_st.startswith("HELD") else "released")
        for slot in (r.get("slots") or "").split(";"):
            slot = slot.replace("ET", "").strip()
            if not slot:
                continue
            t = parse(slot)
            out.append({"offer_id": _id(who.lower(), fmt(t)), "person": who, "thread": r.get("thread", ""),
                        "channel": r.get("channel", ""), "agent": "legacy", "slot_start": fmt(t),
                        "slot_end": fmt(t + dt.timedelta(minutes=30)), "offered_at": (r.get("offered_at") or "").replace(" ET", ""),
                        "expires_at": "", "status": st, "note": f"migrated from legacy ledger status {r.get('status')}"})
    return out


def read(path: Path, cols) -> list[dict]:
    if not path.is_file():
        return []
    with path.open(newline="", encoding="utf-8") as fh:
        raw = list(csv.DictReader(fh, delimiter="\t"))
    if raw and "who" in raw[0] and "slots" in raw[0] and cols is SLOTS_COLS:
        return _legacy_rows(raw)
    return [dict({c: "" for c in cols}, **r) for r in raw]


class _Lock:
    """Exclusive lock around read-check-append so two agents can never take the same slot at once."""
    def __init__(self, queue):
        self.path = _p(queue, "state/offered_slots.lock")

    def __enter__(self):
        import fcntl
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.fh = open(self.path, "a+")
        fcntl.flock(self.fh, fcntl.LOCK_EX)
        return self

    def __exit__(self, *exc):
        import fcntl
        fcntl.flock(self.fh, fcntl.LOCK_UN)
        self.fh.close()


def _ids(text: str) -> set[str]:
    text = (text or "").lower()
    return set(EMAIL_RE.findall(text))


def same_person(row: dict, person: str, thread: str = "") -> bool:
    a, b = (row.get("person") or "").strip().lower(), (person or "").strip().lower()
    if a and a == b:
        return True
    if thread and row.get("thread") and row["thread"] == thread:
        return True
    ea, eb = _ids(a), _ids(b)
    if ea & eb:
        return True
    name_a = re.sub(r"\s*[(<].*$", "", a).strip()
    name_b = re.sub(r"\s*[(<].*$", "", b).strip()
    return bool(name_a) and name_a == name_b and len(name_a.split()) >= 2


def write(path: Path, cols, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=cols, delimiter="\t", extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow(r)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)


def calendar(queue) -> tuple[list[tuple[dt.datetime, dt.datetime, str]], dt.datetime | None]:
    try:
        data = json.loads(_p(queue, "state/calendar-busy.json").read_text())
    except (OSError, ValueError):
        return [], None
    busy = []
    for b in data.get("busy") or []:
        try:
            busy.append((parse(b["start"]), parse(b["end"]), str(b.get("summary") or "busy")))
        except (KeyError, ValueError):
            continue
    try:
        fetched = parse(data.get("fetched_at"))
    except (TypeError, ValueError):
        fetched = None
    return busy, fetched


def _default_calendar_refresh(queue, now):
    try:
        import calendar_refresh
        calendar_refresh.refresh(queue, alert=False, now=now)
    except Exception:  # noqa: BLE001
        return False
    return True


def ensure_fresh_calendar(queue, now=None, max_age_sec=CAL_REFRESH_AGE_SEC, refresh_fn=None):
    """Recheck live calendar immediately when snapshot is missing or older than max_age_sec (default 5 min)."""
    now = now or now_et()
    busy, fetched = calendar(queue)
    age = None if fetched is None else (now - fetched).total_seconds()
    if fetched is not None and age <= max_age_sec:
        return busy, fetched, False
    ran = False
    if refresh_fn is not None:
        refresh_fn(queue, now)
        ran = True
    elif os.environ.get("AQ_TEST_NO_IMSG") != "1" and os.environ.get("AQ_CALENDAR_NO_AUTO_REFRESH") != "1":
        ran = _default_calendar_refresh(queue, now)
    if ran:
        busy, fetched = calendar(queue)
    return busy, fetched, ran


def overlaps(a0, a1, b0, b1, buf_before=10, buf_after=5) -> bool:
    return a0 < b1 + dt.timedelta(minutes=buf_after) and b0 < a1 + dt.timedelta(minutes=buf_before)


def open_offers(rows, now, statuses=None):
    out = []
    for r in rows:
        if r["status"] not in (statuses or OPEN):
            continue
        try:
            if r["expires_at"] and parse(r["expires_at"]) < now:
                continue
            if parse(r["slot_end"]) < now:
                continue
        except ValueError:
            continue
        out.append(r)
    return out


def clashes(queue, person, start, end, rows=None, now=None, thread=""):
    """Reasons a slot cannot be offered to `person`: calendar busy, or open offer to someone else."""
    now = now or now_et()
    why = []
    busy, _ = calendar(queue)
    for b0, b1, name in busy:
        if overlaps(start, end, b0, b1):
            why.append(f"calendar: {name} {fmt(b0)}")
    try:  # COS-168: the shared scheduling module is the hard stop for every booking path
        import scheduling as _sch
        for c in _sch.conflicts(start, end, queue, now):
            if not any(c.title in w for w in why):
                why.append(f"calendar (scheduling.py hard stop): {c.title} {fmt(c.start)}")
    except Exception:  # noqa: BLE001
        pass
    rows = read(_p(queue, "state/offered_slots.tsv"), SLOTS_COLS) if rows is None else rows
    for r in open_offers(rows, now, CLASH_STATUSES):
        if same_person(r, person, thread):
            continue
        # Same 10/5 minute buffer as calendar events (PM-021): back-to-back offers to different people are blocked.
        if overlaps(start, end, parse(r["slot_start"]), parse(r["slot_end"])):
            why.append(f"offered to {r['person']} ({r['channel']}, {r['status']})")
    return why


def busy_for_slots(queue, now=None):
    """For tools/meeting_slots.py: every open offered slot, so no agent offers a held time again."""
    now = now or now_et()
    return [(parse(r["slot_start"]), parse(r["slot_end"]))
            for r in open_offers(read(_p(queue, "state/offered_slots.tsv"), SLOTS_COLS), now)]


def _id(*parts) -> str:
    return hashlib.sha1("|".join(parts).encode()).hexdigest()[:10]


def business_days_out(day: dt.date, today: dt.date) -> int:
    n, d = 0, today
    while d < day:
        d += dt.timedelta(days=1)
        if holidays.is_business_day(d):
            n += 1
    return n


def slot_problems(queue, person, thread, st, minutes, rows, now, enforce=True):
    why = clashes(queue, person, st, st + dt.timedelta(minutes=minutes), rows, now, thread=thread)
    if not holidays.is_business_day(st.date()):
        why.append("not a meeting business day (weekend, holiday or day after a major holiday)")
    if st <= now:
        why.append("slot is in the past")
    elif enforce:
        bd = business_days_out(st.date(), now.date())
        if bd < MIN_LEAD_BD:
            why.append(f"only {bd} business day(s) out; offers must be at least {MIN_LEAD_BD} business days out")
    return why


def reserve(queue, person, thread, channel, agent, slots, minutes=30, status="held", now=None, note="",
            enforce=True, record_anyway=False, refresh_fn=None):
    """The gate. Under one lock: check every slot, then append them all, or nothing. record_anyway records a
    message that ALREADY went out (so later offers see it) and returns its problems as findings."""
    now = now or now_et()
    path = _p(queue, "state/offered_slots.tsv")
    warnings = []
    with _Lock(queue):
        rows = read(path, SLOTS_COLS)
        problems = {}
        if enforce and status != "booked":
            busy, fetched, _ = ensure_fresh_calendar(queue, now=now, refresh_fn=refresh_fn)
        else:
            busy, fetched = calendar(queue)
        stale = fetched is None or (now - fetched).total_seconds() > CAL_STALE_H * 3600
        for s in slots:
            st = parse(s)
            # a booked call is already on the calendar; recording it must not "clash" with itself
            why = [] if status == "booked" else slot_problems(queue, person, thread, st, minutes, rows, now, enforce)
            if stale and enforce and status != "booked":
                why.append(f"calendar snapshot is stale (fetched {fmt(fetched) if fetched else 'never'}); refresh before offering")
            if enforce and business_days_out(st.date(), now.date()) > MAX_LEAD_BD + 5:
                warnings.append(f"{fmt(st)} is {business_days_out(st.date(), now.date())} business days out (target {MIN_LEAD_BD}-{MAX_LEAD_BD})")
            if why:
                problems[fmt(st)] = why
        # two slots in the same message overlapping each other is fine; a slot offered twice to one person is a no-op
        if problems and not record_anyway:
            _gate_log(queue, "BLOCKED", person, channel, agent, slots, problems, now)
            return False, problems
        exp = fmt(now + dt.timedelta(days=OFFER_TTL_DAYS))
        prior = [r["person"] for r in rows if same_person(r, person, thread)]
        if prior and len(max(prior, key=len)) > len(person):
            person = max(prior, key=len)  # keep the fuller "Name <email>" label for the same person
        for s in slots:
            st = parse(s)
            oid = _id(person.lower(), fmt(st))
            rows = [r for r in rows if r["offer_id"] != oid and not (r["slot_start"] == fmt(st) and same_person(r, person, thread))]
            rows.append({"offer_id": oid, "person": person, "thread": thread, "channel": channel, "agent": agent,
                         "slot_start": fmt(st), "slot_end": fmt(st + dt.timedelta(minutes=minutes)),
                         "offered_at": fmt(now), "expires_at": "" if status == "booked" else exp, "status": status,
                         "note": "; ".join(x for x in (note, ("RECORDED-WITH-PROBLEMS: " + "; ".join(problems.get(fmt(st), []))) if problems.get(fmt(st)) else "") if x)})
        write(path, SLOTS_COLS, rows)
    _gate_log(queue, "RECORDED-WITH-PROBLEMS" if problems else "CLEARED", person, channel, agent, slots, problems, now)
    return True, ({"warnings": warnings} if warnings and not problems else problems)


def _gate_log(queue, verdict, person, channel, agent, slots, problems, now):
    p = _p(queue, "logs/offered-slots-gate.tsv")
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a", encoding="utf-8") as fh:
        fh.write("\t".join([fmt(now), verdict, person, channel, agent, ", ".join(fmt(parse(x)) for x in slots),
                            json.dumps(problems)[:600]]) + "\n")


# ---------------------------------------------------------------- reading proposed times out of a message
MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
WDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_WD = r"(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?"
_MON = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?"
# Optional explicit year so "Dec 4 2026 8:09 PM ET" is 2026-12-04, not next year's Dec 4.
DATE_RE = re.compile(
    rf"(?i)\b(?:(?P<wd>{_WD}),?\s+)?"
    rf"(?:(?P<mon>{_MON})\s+(?P<d1>\d{{1,2}})(?:st|nd|rd|th)?(?:(?:,|\s)+(?P<year>20\d{{2}}))?"
    rf"|(?P<m2>\d{{1,2}})/(?P<d2>\d{{1,2}})(?:/(?P<y2>20\d{{2}}))?(?!\d))"
)
# Provenance or standing-rule dates are not meeting proposals: "phone updated Dec 4 2026 8:09 PM ET".
_PLAYBOOK_DATE_PREFIX_RE = re.compile(
    r"(?i)(?:updated|earliest start|location rule|follow linkedin|"
    r"employment\s*\(|privacy\s*\(\s*rodney\b[^\n]{0,40})$"
)
WD_ONLY_RE = re.compile(rf"(?i)\b(?P<wd>(?:monday|tuesday|wednesday|thursday|friday|mon|tue|tues|wed|thu|thur|thurs|fri))\b\.?(?!\s+(?:{_MON}|\d{{1,2}}/))")
TIME_RE = re.compile(r"(?i)(?<![\d/:$])\b(\d{1,2})(?::(\d{2}))?\s*(am|pm|a\.m\.|p\.m\.)?(?![\d/%]|\s*(?:min|hour|hr|day|week|k\b|people))")


def _resolve_date(m, now):
    if m.group("mon"):
        mon, day = MONTHS[m.group("mon")[:3].lower()], int(m.group("d1"))
    else:
        mon, day = int(m.group("m2")), int(m.group("d2"))
    if not (1 <= mon <= 12 and 1 <= day <= 31):
        return None
    explicit = m.groupdict().get("year") or m.groupdict().get("y2")
    if explicit:
        year = int(explicit)
    else:
        # No year in the text: wrap to next year once the month/day has already passed.
        year = now.year if (mon, day) >= (now.month, now.day) else now.year + 1
    try:
        return dt.date(year, mon, day)
    except ValueError:
        return None


def _is_playbook_or_profile_date(text, start):
    """True when the date sits in standing-rule or profile prose, not a meeting offer."""
    prefix = text[max(0, start - 48):start]
    return bool(_PLAYBOOK_DATE_PREFIX_RE.search(prefix))


def extract_slots(text: str, now=None) -> list[str]:
    """Proposed meeting times in an outgoing message, as 'YYYY-MM-DD HH:MM' ET. Handles the forms agents use:
    'Wed Dec 9 at 3pm or 4pm ET', 'Mon 12/7 at 12pm, 1pm, or 2pm', 'Thu 12/3 1, 2pm', 'Tuesday at 11:30am'.
    A time needs am/pm, or a later am/pm in the same list. Bare hours infer am for 8-11 and pm for 12-7."""
    now = now_et(now)
    text = text or ""
    anchors = []
    for m in DATE_RE.finditer(text):
        if m.group("mon") or m.group("m2"):
            if _is_playbook_or_profile_date(text, m.start()):
                continue
            d = _resolve_date(m, now)
            if d:
                anchors.append((m.start(), m.end(), d))
    for m in WD_ONLY_RE.finditer(text):
        if any(a0 <= m.start() < a1 for a0, a1, _ in anchors):
            continue
        wd = WDAYS[m.group("wd")[:3].lower()]
        d = now.date() + dt.timedelta(days=(wd - now.weekday()) % 7 or 7)
        anchors.append((m.start(), m.end(), d))
    anchors.sort()
    out = []
    for i, (a0, a1, d) in enumerate(anchors):
        seg_end = anchors[i + 1][0] if i + 1 < len(anchors) else len(text)
        seg = text[a1:seg_end]
        # stop a segment at the end of its sentence
        cut = re.search(r"[.?!]\s|\n\s*\n", seg)
        if cut:
            seg = seg[:cut.start() + 1]
        toks = list(TIME_RE.finditer(seg))
        if not toks or not any(t.group(3) for t in toks):
            continue
        for j, t in enumerate(toks):
            h, mi, ap = int(t.group(1)), int(t.group(2) or 0), (t.group(3) or "").lower().replace(".", "")
            if not ap:
                later = next((x.group(3) for x in toks[j + 1:] if x.group(3)), None)
                if not later:
                    continue
                ap = "am" if 8 <= h <= 11 else "pm"
            if not (1 <= h <= 12) or mi > 59:
                continue
            h24 = (h % 12) + (12 if ap == "pm" else 0)
            out.append(f"{d.isoformat()} {h24:02d}:{mi:02d}")
    seen, uniq = set(), []
    for x in out:
        if x not in seen:
            seen.add(x)
            uniq.append(x)
    return uniq


def gate(queue, person, thread, channel, agent, text="", slots=None, now=None, record_sent=False, minutes=30, status="offered", refresh_fn=None):
    """Pre-send gate for one outgoing message to one person. Returns (ok, slots, problems). No times -> ok."""
    now = now_et(now)
    if (text or "").strip() and not record_sent:  # Dec 5 2026: human voice rule (tools/voice_lint.py), before any slot work; not after the send already happened
        try:
            import voice_lint
            vl_errs = voice_lint.errors_for(text, channel=channel, to_name=person)
        except Exception as e:  # noqa: BLE001
            vl_errs = [f"voice_lint unavailable, failing closed: {type(e).__name__}"]
        if vl_errs:
            return False, [], {"voice-lint": vl_errs}
    slots = list(slots or []) or extract_slots(text, now)
    if not slots:
        return True, [], {}
    try:  # Rodney t1392u: one shared policy entry point for scheduling actions
        import policy
        bad = {}
        for s in slots:
            st = parse(s)
            d = policy.check({"kind": "schedule", "queue": str(queue), "name": person, "slot_start": st.isoformat(),
                              "caller": "offered_slots"}, log=False)
            if not d.allowed:
                bad[fmt(st)] = [f"policy {d.verdict}: {d.reason}"]
        if bad:
            return False, slots, bad
    except Exception:  # noqa: BLE001 - reserve() below still enforces calendar and ledger
        pass
    ok, problems = reserve(queue, person, thread, channel, agent, slots, minutes, status, now,
                           note="pre-send gate" if not record_sent else "recorded after send",
                           enforce=True, record_anyway=record_sent, refresh_fn=refresh_fn)
    return ok, slots, problems


def gate_handoff(queue, text, now=None, refresh_fn=None):
    """Instinct/Dots handoffs can carry messages for several people. Every proposed time in the handoff must
    already be cleared in the ledger (gate/reserve first) for a person named in the handoff, and still be free on
    the calendar. Returns (ok, problems)."""
    now = now_et(now)
    slots = extract_slots(text, now)
    if not slots:
        return True, {}
    with _Lock(queue):
        rows = open_offers(read(_p(queue, "state/offered_slots.tsv"), SLOTS_COLS), now, CLASH_STATUSES)
        low = (text or "").lower()
        busy, fetched, _ = ensure_fresh_calendar(queue, now=now, refresh_fn=refresh_fn)
        problems = {}
        def _named(label):
            label = re.sub(r"\s*[(<].*$", "", label or "").strip().lower()
            toks = [label] + [w for w in re.findall(r"[a-z]{3,}", label) if w not in {"rodney", "call", "chat", "intro", "with", "and", "the"}]
            return any(t and re.search(r"\b" + re.escape(t) + r"\b", low) for t in toks)

        for s in slots:
            st = parse(s)
            if st <= now:
                continue  # a time already past is a reference, not a proposal
            if any(r["slot_start"] == fmt(st) and r["status"] == "booked" and _named(r["person"]) for r in rows):
                continue  # mentions a call already booked with this person
            if any(b0 <= st < b1 and _named(name) for b0, b1, name in busy):
                continue  # mentions an existing calendar event with a person named here
            mine = [r for r in rows if r["slot_start"] == fmt(st)
                    and any(tok and tok in low for tok in [re.sub(r"\s*[(<].*$", "", r["person"]).strip().lower(),
                                                           re.sub(r"\s*[(<].*$", "", r["person"]).strip().split(" ")[0].lower()])]
            why = []
            if not mine:
                why.append("not cleared in state/offered_slots.tsv for anyone named in this handoff; run offered_slots.py gate first")
            elif len({r["person"].lower() for r in mine}) > 1:
                why.append("held for more than one person named here: " + ", ".join(sorted({r["person"] for r in mine})))
            for b0, b1, name in busy:
                if overlaps(st, st + dt.timedelta(minutes=30), b0, b1):
                    why.append(f"calendar: {name} {fmt(b0)}")
            if fetched is None or (now - fetched).total_seconds() > CAL_STALE_H * 3600:
                why.append("calendar snapshot is stale; refresh before offering")
            if why:
                problems[fmt(st)] = why
        _gate_log(queue, "HANDOFF-BLOCKED" if problems else "HANDOFF-CLEARED", "(handoff)", "imsg", "handoff", slots, problems, now)
        return not problems, problems


def _mark_unlocked(queue, status, person=None, offer=None, slots=None, note=""):
    path = _p(queue, "state/offered_slots.tsv")
    rows = read(path, SLOTS_COLS)
    want = {fmt(parse(s)) for s in (slots or [])}
    n = 0
    for r in rows:
        if offer and r["offer_id"] != offer:
            continue
        if person and r["person"].lower() != person.lower():
            continue
        if want and r["slot_start"] not in want:
            continue
        if r["status"] in ("released", "booked") and status not in ("booked",):
            continue
        r["status"] = status
        if note:
            r["note"] = (r["note"] + "; " + note).strip("; ")
        n += 1
    write(path, SLOTS_COLS, rows)
    return n


def mark(queue, status, person=None, offer=None, slots=None, note=""):
    with _Lock(queue):
        return _mark_unlocked(queue, status, person=person, offer=offer, slots=slots, note=note)


def pick(queue, person, slot, minutes=30, now=None, refresh_fn=None):
    """Atomically recheck live calendar + ledger under _Lock and mark the slot picked for person."""
    now = now or now_et()
    st = parse(slot)
    en = st + dt.timedelta(minutes=minutes)
    with _Lock(queue):
        busy, fetched, _ = ensure_fresh_calendar(queue, now=now, refresh_fn=refresh_fn)
        path = _p(queue, "state/offered_slots.tsv")
        rows = read(path, SLOTS_COLS)
        why = clashes(queue, person, st, en, rows=rows, now=now)
        if fetched is None or (now - fetched).total_seconds() > CAL_STALE_H * 3600:
            why.append(f"calendar snapshot is stale (fetched {fmt(fetched) if fetched else 'never'}); refresh before booking")
        if why:
            return False, why
        n = _mark_unlocked(queue, "picked", person=person, slots=[fmt(st)])
        if n == 0:
            oid = _id(person.lower(), fmt(st))
            rows.append({"offer_id": oid, "person": person, "thread": "", "channel": "pick", "agent": "scheduler",
                         "slot_start": fmt(st), "slot_end": fmt(en), "offered_at": fmt(now),
                         "expires_at": fmt(now + dt.timedelta(days=OFFER_TTL_DAYS)), "status": "picked",
                         "note": "picked atomically"})
            write(path, SLOTS_COLS, rows)
        _action(queue, "booking-request", _id(person, fmt(st)), person, f"book {fmt(st)}",
                f"Book {person} at {human(st)} now (calendar rechecked clear at {fmt(now)}); link the thread.\n"
                "HARD RULE (t1797u): a person-to-person meeting is not booked until "
                "tools/calendar_invite_guard.py confirm_invite (or offered_slots.confirm_booked) passes: "
                "verified external attendee emails on the event, sendUpdates=all, and post-create "
                "read-back of the live attendees list (and a Meet/Zoom or phone link for a remote call). "
                "An email in the title or description is not an invite.\n",
                now)
        return True, []



def confirm_booked(queue, person, slot, live_event, expected_attendees, send_updates="all",
                   title="", description="", attendees=None, note=""):
    """Mark a picked slot booked only after calendar_invite_guard confirm_invite passes (t1797u)."""
    import calendar_invite_guard as cig
    expected = list(expected_attendees or [])
    payload_attendees = attendees if attendees is not None else expected
    ev = live_event or {}
    verdict = cig.confirm_invite(
        title=title or ev.get("summary") or ev.get("title") or "",
        description=description or ev.get("description") or "",
        attendees=payload_attendees,
        send_updates=send_updates,
        expected_attendees=expected,
        live_event=live_event,
    )
    if not verdict.ok:
        return False, verdict
    slot_key = fmt(parse(slot))
    extra = note or ("invite verified: " + ",".join(expected))
    mark(queue, "booked", person=person, slots=[slot_key], note=extra)
    return True, verdict


def _action(queue, kind, offer_id, person, detail, draft_text, now):
    path = _p(queue, "state/scheduling-actions.tsv")
    rows = read(path, ACT_COLS)
    aid = _id(kind, offer_id, person)
    if any(r["action_id"] == aid for r in rows):
        return None  # already generated once: never twice
    dpath = _p(queue, f"drafts/scheduling/{aid}-{kind}.md")
    dpath.parent.mkdir(parents=True, exist_ok=True)
    dpath.write_text(draft_text, encoding="utf-8")
    rows.append({"action_id": aid, "created_at": fmt(now), "kind": kind, "offer_id": offer_id, "person": person,
                 "detail": detail[:300], "draft": str(dpath.relative_to(queue)), "status": "open"})
    write(path, ACT_COLS, rows)
    return aid


def fresh_slots(queue, person, now, n=3):
    try:
        import meeting_slots
        got = meeting_slots.free_slots(queue, now=now)
    except Exception:  # noqa: BLE001
        got = []
    out = []
    for s in got:
        st = s if isinstance(s, dt.datetime) else parse(str(s))
        if not clashes(queue, person, st, st + dt.timedelta(minutes=30), now=now):
            out.append(st)
        if len(out) >= n:
            break
    return out


def promise_add(queue, owner, text, due_hours=PROMISE_DUE_H, now=None):
    now = now or now_et()
    path = _p(queue, "state/promises.tsv")
    rows = read(path, PROM_COLS)
    pid = _id(owner.lower(), text.strip().lower())
    if not any(r["promise_id"] == pid for r in rows):
        rows.append({"promise_id": pid, "made_at": fmt(now), "owner": owner, "text": text,
                     "due_at": fmt(now + dt.timedelta(hours=due_hours)), "status": "open", "evidence": ""})
        write(path, PROM_COLS, rows)
    return pid


def promise_done(queue, pid, evidence):
    path = _p(queue, "state/promises.tsv")
    rows = read(path, PROM_COLS)
    for r in rows:
        if r["promise_id"] == pid:
            r["status"], r["evidence"] = "done", evidence
    write(path, PROM_COLS, rows)


def reconcile_promises(queue, rows, busy, now=None):
    """t1919u: "Send corrected times to P" promises stayed open for a week (16 overdue on Dec 2) after the person had
    booked another time or every offered slot had passed. Close each one with evidence; never count a draft as sent.
      booked  -> done: P has a booked/picked offer, or a calendar event naming P starts after the promise was made
      expired -> cancelled: no open offer to P remains (all expired, released or in the past); the email and
                 LinkedIn reply SLAs still own any reply from P, so nothing is dropped
      duplicate -> cancelled: an older open promise for the same person when a newer one exists"""
    now = now or now_et()
    path = _p(queue, "state/promises.tsv")
    proms = read(path, PROM_COLS)
    changed = []
    live = open_offers(rows, now)
    latest: dict[str, str] = {}
    for pr in proms:
        m = re.match(r"Send corrected times to (.+?) \(([0-9a-f]+)\)$", pr.get("text") or "")
        if pr["status"] == "open" and m:
            who = m.group(1).strip().lower()
            latest[who] = max(latest.get(who, ""), pr["made_at"])
    for pr in proms:
        if pr["status"] != "open":
            continue
        m = re.match(r"Send corrected times to (.+?) \(([0-9a-f]+)\)$", pr.get("text") or "")
        if not m:
            continue
        person = m.group(1).strip()
        name = re.sub(r"\s*[(<].*$", "", person).strip().lower()
        made = parse(pr["made_at"]) if pr.get("made_at") else None
        booked = [r for r in rows if r["status"] in ("booked", "picked") and same_person(r, person)]
        ev = None
        if name and len(name) > 2 and made is not None:
            toks = [t for t in re.split(r"[\s&,]+", name) if len(t) > 2]
            for b0, b1, title in busy:
                tl = (title or "").lower()
                if b0 >= made and toks and all(t in tl for t in toks[:2]):
                    ev = (b0, title)
                    break
        if booked or ev:
            pr["status"] = "done"
            pr["evidence"] = (f"booked {booked[0]['slot_start']} ({booked[0]['offer_id']})" if booked
                              else f"calendar event '{ev[1]}' {fmt(ev[0])}") + " (t1919u reconcile)"
        elif latest.get(person.lower(), "") > pr["made_at"]:
            pr["status"] = "cancelled"
            pr["evidence"] = "superseded by a newer correction promise for the same person (t1919u reconcile)"
        elif not any(same_person(r, person) for r in live):
            pr["status"] = "cancelled"
            pr["evidence"] = ("no open offer remains (all expired, released or past); reply SLA still watches "
                              "this person (t1919u reconcile)")
        else:
            continue
        changed.append((pr["promise_id"], person, pr["status"], pr["evidence"]))
    if changed:
        write(path, PROM_COLS, proms)
    return changed


def _replies(queue):
    """email-reply-sla.tsv rows by thread id with last_from_them (the reply watch input; already maintained by
    tools/email_reply_sla.py from Gmail). LinkedIn: linkedin-reply-sla.tsv by conversation_key."""
    out = {}
    for rel, key in (("email-reply-sla.tsv", "thread_id"), ("linkedin-reply-sla.tsv", "conversation_key")):
        p = _p(queue, rel)
        if not p.is_file():
            continue
        with p.open(newline="", encoding="utf-8", errors="replace") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                k = (r.get(key) or "").strip()
                if k:
                    out[k] = r
    return out


_QUOTE_RE = re.compile(r"\bOn (Mon|Tue|Wed|Thu|Fri|Sat|Sun)[a-z]*,? .{0,80}?\bwrote:|\bOn \d{1,2}/\d{1,2}/\d{2,4}.{0,80}?wrote:|"
                       r"-{3,} ?Forwarded message|^>", re.S | re.M)
_NOT_OFFER_RE = re.compile(r"[^.?!\n]*\b(reschedul\w*|cancel\w*|can't make|cannot make|moved?)\b[^.?!\n]*[.?!]?", re.I)


def new_text_only(text: str) -> str:
    """The part of a sent message Rodney wrote, without the quoted reply chain and without the sentence naming
    the time being cancelled or rescheduled ('I need to reschedule our 4:00 PM ET call today')."""
    t = _QUOTE_RE.split(text or "", maxsplit=1)[0]
    return _NOT_OFFER_RE.sub(" ", t)


def ingest_sent_offers(queue, now=None, days=1, dry_run=False):
    """t1919u: offers that left by hand or by another agent never reached this ledger (Rodney's Dec 2 10:24 AM
    reschedule to Haris at Forge), so the reply watch could not see them. Read Gmail Sent rows from the last few
    days, extract proposed times, and record them as already sent (record_anyway). Idempotent per thread+slot."""
    now = now or now_et()
    data = {}
    try:
        data = json.loads(_p(queue, "funnels/inputs/gmail-days.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = read(_p(queue, "state/offered_slots.tsv"), SLOTS_COLS)
    have = {(r["thread"], r["slot_start"]) for r in rows}
    ledger_person = {}
    sla = _p(queue, "email-reply-sla.tsv")
    if sla.is_file():
        with sla.open(newline="", encoding="utf-8", errors="replace") as fh:
            for r in csv.DictReader(fh, delimiter="\t"):
                if r.get("thread_id") and r.get("email"):
                    ledger_person[r["thread_id"]] = f"{r.get('person') or ''} <{r['email']}>".strip()
    added = []
    cutoff = (now - dt.timedelta(days=days)).date().isoformat()
    # Latest sent message per thread only, sent within `days` (the list scrape repeats a thread's snippet on
    # several day rows, so older rows can carry offers that were later replaced).
    latest: dict[str, tuple] = {}
    for day, ent in sorted((data.get("days") or {}).items()):
        if day < cutoff:
            continue
        for row in (ent.get("sent") or {}).get("rows") or []:
            tid = row.get("id") or ""
            at = parse_sent_date(row.get("date") or "", now)
            if tid and at and now - at <= dt.timedelta(days=days) and (tid not in latest or at > latest[tid][0]):
                latest[tid] = (at, row)
    for tid, (at, row) in sorted(latest.items()):
        if True:
            text = new_text_only(row.get("snippet") or "")
            if not tid or not text.strip():
                continue
            sent_at = at
            slots = [x for x in extract_slots(text, now=sent_at or now) if (tid, x) not in have]
            slots = [x for x in slots if now < parse(x) < now + dt.timedelta(days=60)]
            if not slots:
                continue
            to = [str(x.get("email") or "") for x in row.get("senders") or [] if isinstance(x, dict)
                  and str(x.get("email") or "").lower() != "owner@example.com"]
            if not to:
                continue
            person = ledger_person.get(tid) or to[-1]
            if not dry_run:
                reserve(queue, person, tid, "gmail", "gmail-sent-ingest", slots, status="offered", now=now,
                        note="ingested from Gmail Sent (t1919u)", enforce=False, record_anyway=True)
            have.update((tid, x) for x in slots)
            added.append((person, tid, slots))
    return added


def parse_sent_date(text, now):
    """'Wed, Dec 2, 2026, 10:24 AM' -> aware ET datetime."""
    t = re.sub(r"[\u202f\xa0]", " ", text or "").strip()
    for f in ("%a, %b %d, %Y, %I:%M %p", "%b %d, %Y, %I:%M %p"):
        try:
            return dt.datetime.strptime(t, f).replace(tzinfo=now.tzinfo)
        except ValueError:
            continue
    return None


def check(queue, now=None, alert=True):
    now = now or now_et()
    findings = []
    try:
        # t1919u: OFF by default. The Gmail list scrape repeats thread snippets across days and can surface an
        # unsent draft (Beat Ventures thread 1a00000000000001), so ingested offers were wrong on Dec 2. Enable only
        # with OFFERED_SLOTS_INGEST=1 once Sent is read per message.
        for person, tid, slots in (ingest_sent_offers(queue, now) if os.environ.get("OFFERED_SLOTS_INGEST") == "1" else []):
            findings.append(("SENT-OFFER-INGESTED", f"{person} thread {tid}: {', '.join(slots)}"))
    except Exception as exc:  # noqa: BLE001
        findings.append(("SENT-OFFER-INGEST-ERROR", type(exc).__name__))
    rows = read(_p(queue, "state/offered_slots.tsv"), SLOTS_COLS)
    busy, fetched = calendar(queue)
    live = open_offers(rows, now)
    # 1) calendar overlap on any open offer -> correction draft for Rodney (only that item escalates)
    by_person: dict[str, list[dict]] = {}
    for r in live:
        st, en = parse(r["slot_start"]), parse(r["slot_end"])
        for b0, b1, name in busy:
            if overlaps(st, en, b0, b1):
                r["status"] = "conflict"
                r["note"] = (r["note"] + f"; clashes with {name}").strip("; ")
                by_person.setdefault(r["person"], []).append(r)
                findings.append(("CONFLICT", f"{r['person']} offered {fmt(st)} clashes with {name}"))
    # 2) the same slot open for two different people
    seen = {}
    for r in live:
        k = r["slot_start"]
        if k in seen and not same_person(seen[k], r["person"], r["thread"]) and r["status"] != "conflict":
            findings.append(("DOUBLE-OFFER", f"{fmt(parse(k))} offered to {seen[k]['person']} and {r['person']}"))
            if r["status"] == "held" or r["offered_at"] >= seen[k]["offered_at"]:
                r["status"] = "conflict"
                by_person.setdefault(r["person"], []).append(r)
        else:
            seen.setdefault(k, r)
    write(_p(queue, "state/offered_slots.tsv"), SLOTS_COLS, rows)
    for person, bad in by_person.items():
        keep = [r for r in open_offers(rows, now) if r["person"] == person and r["status"] != "conflict"]
        alts = [s for s in fresh_slots(queue, person, now) if fmt(s) not in {r["slot_start"] for r in keep}]
        # Times already offered that still work come first; fresh alternatives only fill up to three.
        times = sorted(sorted(parse(r["slot_start"]) for r in keep)[:3] + sorted(alts)[:max(0, 3 - len(keep))])
        lines = ", ".join(human(t) for t in times[:-1]) + (f" or {human(times[-1])}" if times else "")
        body = (f"To: {person} (thread {bad[0]['thread']}, {bad[0]['channel']})\n"
                f"Subject: Re: our call\n\n"
                f"Here are the times that work for me: {lines}. Would one of those work for you?\n\nRodney\n\n"
                # Rodney t1269u: list only what works; never say an earlier time "doesn't work".
                f"Internal note (not part of the message): replaces "
                f"{', '.join(human(parse(r['slot_start'])) for r in bad)}.\n"
                "Status: DRAFT for Rodney. Not sent. Earliest permitted send: "
                + fmt(holidays.next_send_time(now)) + " ET.\n")
        aid = _action(queue, "correction", bad[0]["offer_id"], person,
                      f"{len(bad)} offered slot(s) unavailable", body, now)
        if aid:
            promise_add(queue, "Chief of Staff", f"Send corrected times to {person} ({aid})", now=now)
    # 3) stale calendar snapshot: offers cannot be rechecked
    if fetched is None or (now - fetched).total_seconds() > CAL_STALE_H * 3600:
        findings.append(("CALENDAR-STALE", f"state/calendar-busy.json fetched {fmt(fetched) if fetched else 'never'};"
                         f" refresh from Google Calendar before offering any time"))
    # 4) reply watch: a reply on a thread with an open offer -> recheck and request booking; no reply -> nudge once
    replies = _replies(queue)
    for thread in sorted({r["thread"] for r in live if r["status"] == "offered"}):
        offers = [r for r in live if r["thread"] == thread and r["status"] == "offered"]
        rep = replies.get(thread) or {}
        last = (rep.get("last_from_them") or "").replace(" ET", "")
        first_offer = min(r["offered_at"] for r in offers)
        if last and last[:16] > first_offer:
            body = (f"{offers[0]['person']} replied on thread {thread} after the offer. Read the reply; if a slot was "
                    f"picked, recheck the live calendar and book it at once with the thread linked. Open slots: "
                    + ", ".join(human(parse(r['slot_start'])) for r in offers) + "\n")
            if _action(queue, "booking-request", thread, offers[0]["person"], "reply on offered thread", body, now):
                findings.append(("REPLY", f"{offers[0]['person']} replied on an offered thread; booking request open"))
        elif (now - parse(first_offer)).total_seconds() > NUDGE_AFTER_H * 3600:
            when = holidays.next_send_time(now)
            body = (f"To: {offers[0]['person']} (thread {thread})\nSend no earlier than {fmt(when)} ET\n\n"
                    f"Just checking whether one of these still works: "
                    + ", ".join(human(parse(r['slot_start'])) for r in offers) + ". Happy to find another time.\n\nRodney\n")
            if _action(queue, "nudge", thread, offers[0]["person"], f"scheduled for {fmt(when)}", body, now):
                findings.append(("NUDGE", f"nudge draft for {offers[0]['person']} scheduled {fmt(when)}"))
    # 5) overdue promises (t1919u: close booked/expired/duplicate ones with evidence first)
    for pid, person, st, why in reconcile_promises(queue, rows, busy, now):
        findings.append(("PROMISE-CLOSED", f"{pid} {person}: {st} ({why})"))
    for pr in read(_p(queue, "state/promises.tsv"), PROM_COLS):
        if pr["status"] == "open" and pr["due_at"] and parse(pr["due_at"]) < now:
            findings.append(("PROMISE-OVERDUE", f"{pr['owner']}: {pr['text']} (due {pr['due_at']})"))
    urgent = [f for f in findings if f[0] in ("CONFLICT", "DOUBLE-OFFER", "PROMISE-OVERDUE", "CALENDAR-STALE", "REPLY")]
    if alert and urgent:
        reason = "; ".join(f"{k}: {v}" for k, v in urgent)[:900]
        try:
            subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "raise_alert.py"), "--queue", str(queue),
                            "--kind", "SCHEDULING", "--reason", reason, "--cooldown", "7200"],
                           stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
        except (OSError, subprocess.SubprocessError):
            pass
    elif alert and not urgent and _p(queue, "ALERT-SCHEDULING.flag").exists():
        subprocess.run([sys.executable, str(Path(__file__).resolve().parent / "raise_alert.py"), "--queue", str(queue),
                        "--kind", "SCHEDULING", "--reason", "recovered", "--clear", "--no-imsg"],
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=60)
    out = {"at": fmt(now), "open_offers": len(open_offers(rows, now)), "findings": findings}
    _p(queue, "state/scheduling-check.json").write_text(json.dumps(out, indent=1) + "\n")
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--queue", default=str(QUEUE))
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("reserve")
    for a in ("--person", "--thread", "--channel", "--agent"):
        r.add_argument(a, required=True)
    r.add_argument("--slot", action="append", required=True)
    r.add_argument("--minutes", type=int, default=30)
    r.add_argument("--status", default="held", choices=["held", "offered"])
    r.add_argument("--note", default="")
    m = sub.add_parser("mark")
    m.add_argument("--status", required=True, choices=["offered", "released", "booked", "picked"])
    m.add_argument("--person")
    m.add_argument("--offer")
    m.add_argument("--slot", action="append")
    m.add_argument("--note", default="")
    pk = sub.add_parser("pick")
    pk.add_argument("--person", required=True)
    pk.add_argument("--slot", required=True)
    pr = sub.add_parser("promise")
    pr.add_argument("op", choices=["add", "done"])
    pr.add_argument("--owner", default="Chief of Staff")
    pr.add_argument("--text", default="")
    pr.add_argument("--due-hours", type=float, default=PROMISE_DUE_H)
    pr.add_argument("--id", default="")
    pr.add_argument("--evidence", default="")
    g = sub.add_parser("gate")
    for a_ in ("--person", "--channel", "--agent"):
        g.add_argument(a_, required=True)
    g.add_argument("--thread", default="")
    g.add_argument("--text", default="")
    g.add_argument("--text-file")
    g.add_argument("--slot", action="append")
    g.add_argument("--now")
    g.add_argument("--record-sent", action="store_true", help="the message already went out: record it, report problems")
    g.add_argument("--status", default="offered", choices=["offered", "held", "booked"])
    g.add_argument("--minutes", type=int, default=30)
    gh = sub.add_parser("gate-handoff")
    gh.add_argument("--text-file", required=True)
    gh.add_argument("--now")
    ex = sub.add_parser("extract")
    ex.add_argument("--text", required=True)
    ex.add_argument("--now")
    c = sub.add_parser("check")
    c.add_argument("--now")
    c.add_argument("--no-alert", action="store_true")
    a = ap.parse_args(argv)
    q = Path(a.queue)
    if a.cmd == "reserve":
        ok, problems = reserve(q, a.person, a.thread, a.channel, a.agent, a.slot, a.minutes, a.status, note=a.note)
        print(json.dumps({"ok": ok, "problems": problems}, indent=1))
        return 0 if ok else 3
    if a.cmd == "gate":
        text = Path(a.text_file).read_text(errors="replace") if a.text_file else a.text
        ok, slots, problems = gate(q, a.person, a.thread, a.channel, a.agent, text, a.slot, now_et(a.now) if a.now else None,
                                   record_sent=a.record_sent or a.status == "booked", minutes=a.minutes, status=a.status)
        real = {k: v for k, v in problems.items() if k != "warnings"}
        verdict = "BLOCKED" if not ok else ("RECORDED-WITH-PROBLEMS" if real else ("CLEARED-WITH-WARNINGS" if problems else "CLEARED"))
        print(json.dumps({"ok": ok, "verdict": verdict, "slots": slots, "problems": problems}, indent=1))
        return 0 if ok else 3
    if a.cmd == "gate-handoff":
        ok, problems = gate_handoff(q, Path(a.text_file).read_text(errors="replace"), now_et(a.now) if a.now else None)
        print(json.dumps({"ok": ok, "problems": problems}, indent=1))
        return 0 if ok else 3
    if a.cmd == "extract":
        print(json.dumps(extract_slots(a.text, now_et(a.now) if a.now else None)))
        return 0
    if a.cmd == "mark":
        print(mark(q, a.status, a.person, a.offer, a.slot, a.note))
        return 0
    if a.cmd == "pick":
        ok, why = pick(q, a.person, a.slot)
        if not ok:
            print(json.dumps({"ok": False, "why": why}))
            return 3
        print(json.dumps({"ok": True, "book": fmt(parse(a.slot))}))
        return 0
    if a.cmd == "promise":
        if a.op == "add":
            print(promise_add(q, a.owner, a.text, a.due_hours))
        else:
            promise_done(q, a.id, a.evidence)
        return 0
    out = check(q, now_et(a.now) if a.now else None, alert=not a.no_alert)
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
