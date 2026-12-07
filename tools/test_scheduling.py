#!/usr/bin/env python3
"""COS-168 tests for tools/scheduling.py: a conflict is refused, end of day while out is preferred, and the
re-check right before commit catches a late-added event. Plus wiring: offered_slots, meeting_slots,
calendar_invite_guard and the capability route all go through the module. Exit 0 only if everything passes."""
import datetime as dt, json, os, sys, tempfile
from pathlib import Path
os.environ["AQ_CALENDAR_NO_AUTO_REFRESH"] = "1"
os.environ["AQ_TRAVEL_LOOKUP"] = "off"   # hermetic: real Apple Maps lookups are tested in test_travel_scheduling.py with fakes
T = Path(__file__).resolve().parent
sys.path.insert(0, str(T))
import scheduling as S
ET = S.ET
bad = []
def check(n, ok, x=""):
    print(("PASS " if ok else "FAIL ") + n + ("" if ok else " " + str(x)))
    if not ok: bad.append(n)

def d(day, hh, mm=0): return dt.datetime(2026, 12, day, hh, mm, tzinfo=ET)
NOW = d(7, 8)  # Monday 8:00 AM ET

def make_queue(fetched=None, extra=()):
    q = Path(tempfile.mkdtemp(prefix="sched-test-"))
    (q / "state").mkdir()
    busy = [
        {"start": d(8, 5, 30).isoformat(), "end": d(8, 6, 30).isoformat(), "summary": "[In person] Gym"},
        {"start": d(8, 10).isoformat(), "end": d(8, 11).isoformat(), "summary": "Weekly sync (meet.google.com/x)"},
        {"start": d(8, 15).isoformat(), "end": d(8, 17).isoformat(), "summary": "[In person] Founder meetup"},
    ] + list(extra)
    (q / "state" / "calendar-busy.json").write_text(json.dumps({"fetched_at": (fetched or NOW).isoformat(), "busy": busy}))
    (q / "state" / "upcoming-meetings.json").write_text(json.dumps({"meetings": [
        {"title": "[In person] Gym", "start": d(8, 5, 30).isoformat(), "end": d(8, 6, 30).isoformat(), "location": "Example Gym, 123 Example Street, Example City, MI 00000"},
        {"title": "Weekly sync (meet.google.com/x)", "start": d(8, 10).isoformat(), "end": d(8, 11).isoformat(), "location": "", "join_url": "https://meet.google.com/x", "join_type": "video"},
        {"title": "[In person] Founder meetup", "start": d(8, 15).isoformat(), "end": d(8, 17).isoformat(), "location": "Bamboo, Example City, MI 48067"}]}))
    return q

# 1. a conflict is refused (and adjacency is allowed)
q = make_queue()
try:
    S.assert_no_conflict(d(8, 10, 30), d(8, 11, 30), q, now=NOW, refresh_fn=lambda *a: None); check("overlap with a meeting is refused", False)
except S.CalendarConflict as e:
    check("overlap with a meeting is refused", any("Weekly sync" in c.title for c in e.conflicts))
try:
    S.assert_no_conflict(d(8, 11), d(8, 12), q, now=NOW, refresh_fn=lambda *a: None); check("back-to-back with a meeting is allowed (no overlap)", True)
except S.CalendarConflict as e:
    check("back-to-back with a meeting is allowed (no overlap)", False, e)
try:
    S.assert_no_conflict(d(8, 11), d(8, 12), q, now=NOW, buffer_min=15, refresh_fn=lambda *a: None); check("buffer makes back-to-back a conflict", False)
except S.CalendarConflict:
    check("buffer makes back-to-back a conflict", True)
r = S.pick_slot(60, q, earliest=d(8, 0), days=0, now=NOW, top=200, refresh_fn=lambda *a: None, errand_location="Example City")
check("pick_slot never returns an overlapping slot", r["candidates"] and all(not S.conflicts(c.start, c.end, q, NOW) for c in r["candidates"]))

# 2. end of day while out is preferred
best = r["best"]
check("end of day while out is preferred (best starts at or after 5:15 PM)", best is not None and best.start >= d(8, 17, 15), best and best.as_dict())
mid = [c for c in r["candidates"] if c.start.hour < 16]
check("every midday candidate scores below the best", best is not None and mid and all(c.score < best.score for c in mid))
check("reasons say why (end of day, already out)", best is not None and any("end of day" in x for x in best.reasons) and any("already out" in x for x in best.reasons), best and best.reasons)
qi = make_queue(extra=[{"start": d(8, 18).isoformat(), "end": d(8, 19).isoformat(), "summary": "Phone screen with Acme recruiter"}])
ri = S.pick_slot(60, qi, earliest=d(8, 0), days=0, now=NOW, top=200, refresh_fn=lambda *a: None)
check("no candidate within 60 min of an interview", all(not (c.end > d(8, 17) and c.start < d(8, 20)) for c in ri["candidates"]))

# 3. the re-check catches a late-added event
late = {"start": best.start.isoformat(), "end": best.end.isoformat(), "summary": "Late-added call"}
def add_late():
    f = q / "state" / "calendar-busy.json"; j = json.loads(f.read_text()); j["busy"].append(late); f.write_text(json.dumps(j))
add_late()
called = []
try:
    S.commit_booking(best.start, best.end, "Haircut", lambda *a: called.append(a), q, now=NOW, refresh_fn=lambda *a: None, who="test")
    check("commit_booking refuses a late-added conflicting event", False)
except S.CalendarConflict:
    check("commit_booking refuses a late-added conflicting event", True)
check("commit_fn was never called on conflict", not called)
# refresh that adds an event DURING pick_slot's per-candidate re-check
q2 = make_queue()
calls = []
def refresh_adds_event(queue, now):
    calls.append(1)
    if len(calls) == 2:
        f = Path(queue) / "state" / "calendar-busy.json"; j = json.loads(f.read_text())
        j["busy"].append({"start": best.start.isoformat(), "end": best.end.isoformat(), "summary": "Added while picking"}); f.write_text(json.dumps(j))
r2 = S.pick_slot(60, q2, earliest=d(8, 0), days=0, now=NOW, top=3, refresh_fn=refresh_adds_event, errand_location="Example City")
check("pick_slot drops a slot that gained a conflict during the re-check", r2["best"] is not None and not S.conflicts(r2["best"].start, r2["best"].end, q2, NOW) and r2["best"].start != best.start, r2["best"] and r2["best"].as_dict())
# a clean commit works and leaves a clearance
q3 = make_queue(); ok_calls = []
res = S.commit_booking(best.start, best.end, "Haircut", lambda s, e, t: ok_calls.append(t) or "booked", q3, now=NOW, refresh_fn=lambda *a: None, who="test")
check("clean commit books and records a clearance", res["committed"] and ok_calls == ["Haircut"] and S.clearance_valid(best.start, best.end, q3, now=NOW))
# stale snapshot fails closed
q4 = make_queue(fetched=NOW - dt.timedelta(hours=3))
try:
    S.assert_no_conflict(d(8, 12), d(8, 13), q4, now=NOW, refresh_fn=lambda *a: None); check("stale calendar fails closed", False)
except S.CalendarStale:
    check("stale calendar fails closed", True)

# 4. wiring: every booking path goes through the module
import calendar_invite_guard as cig, offered_slots as ofs, meeting_slots as ms, capability_routes as cr
v = cig.validate_create(title="Haircut", kind="solo", start=d(8, 10, 30), end=d(8, 11, 30), queue=q)
check("calendar_invite_guard.validate_create rejects a conflicting time", (not v.ok) and v.reason == cig.REASON_CALENDAR_CONFLICT, v)
v2 = cig.validate_create(title="Haircut", kind="solo")
check("validate_create without times is flagged scheduling_unchecked", v2.ok and "scheduling_unchecked" in v2.flags, v2)
why = ofs.clashes(q, "someone", d(8, 10, 30), d(8, 11), now=NOW)
check("offered_slots.clashes reports the hard stop", any("Weekly sync" in w for w in why), why)
qm = make_queue(); fs = ms.free_slots(qm, now=NOW)
check("meeting_slots.free_slots avoids the calendar", all(not S.conflicts(t, t + dt.timedelta(minutes=30), qm, NOW) for t in fs))
rt = cr.match("ask Rodney what time works for his haircut")
check("route: asking Rodney for an errand time goes to scheduling.py", bool(rt) and "scheduling.py" in rt["agent"], rt)
check("route: unrelated ask is not routed", cr.match("Fix the failing unit test in Vouch") is None)

# haircut cadence (rules/HAIRCUT_RULE.md): 4 full day hard floor, more than 5 days means book the soonest slot
hp = S.haircut_plan("2026-12-03", dt.date(2026, 12, 4))
check("haircut: Thu Dec 3 cut, earliest allowed is Tue Dec 8", hp["earliest_allowed"] == "2026-12-08", hp)
check("haircut: Monday Dec 7 is below the 4 full day floor", not S.haircut_slot_allowed("2026-12-03", d(7, 17, 45)))
check("haircut: Tuesday Dec 8 meets the floor", S.haircut_slot_allowed("2026-12-03", d(8, 12, 0)))
check("haircut: Sunday Dec 6 is below the floor", not S.haircut_slot_allowed("2026-12-03", d(6, 12, 0)))
check("haircut: weekly ideal is Dec 10", hp["weekly_ideal"] == "2026-12-10", hp)
check("haircut: 5 days since cut is not yet overdue", not S.haircut_plan("2026-12-03", dt.date(2026, 12, 8))["book_soonest"])
check("haircut: 6 days since cut is overdue, book soonest", S.haircut_plan("2026-12-03", dt.date(2026, 12, 9))["book_soonest"])
check("haircut: floor not open on the day after the cut", not S.haircut_plan("2026-12-03", dt.date(2026, 12, 4))["floor_open_today"])
print("scheduling test", "FAIL: " + "; ".join(bad) if bad else "PASS")
sys.exit(1 if bad else 0)
