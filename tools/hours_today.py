#!/usr/bin/env python3
"""Zero-AI 12-hour productive-work check for the Mini queue (Rodney standing rule, Nov 20 2026).

Method
- DONE: every task run that started and finished today (ET) in screen.log, bp.log or cloud.log
  (headless, cloud, browser-parallel, claude, and screen lanes). A run's hours = done - start. Overlapping
  runs of the same task are merged so a task is never counted twice. Hours count only when the
  task folder's RESULT.md first line is STATUS: SUCCESS. BLOCKED/FAILED hours are shown, not counted.
  Lanes run in parallel, so hours are machine-hours (summed across tasks).
- PROJECTED: done + expected productive hours from now to midnight ET. Queued work = running tasks
  (remaining ESTIMATE_MIN) + ready/ tasks without RESULT.md (NOT_BEFORE before midnight) + screen
  tickets. Queued estimates are calibrated by today's actual-runtime / ESTIMATE_MIN ratio and
  today's success rate, then capped per lane at slots x hours left (minus PAUSE_WINDOWS).
- GOAL METRIC is wall-clock: hours of the ET day during which at least one lane was running a task
  that ended SUCCESS (union of intervals). Machine-hours (summed across parallel lanes) are printed too.
  Projection adds the longest lane drain time (calibrated queued hours x success rate / slots).
- Final line: ON_TRACK if projected >= goal, else OFF_TRACK.
Usage: hours_today.py [--goal 12] [--queue-root DIR] [--date YYYY-MM-DD]
"""
import argparse, datetime as dt, os, re
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument("--goal", type=float, default=12.0)
p.add_argument("--queue-root", default=str(Path.home() / "agent-queue"))
p.add_argument("--date", default=None)
p.add_argument("--metric", choices=("wall", "machine"), default="wall", help="which projection decides ON_TRACK (default wall-clock)")
a = p.parse_args()
Q = Path(a.queue_root); HOME = Path.home()
now = dt.datetime.now()
day = dt.date.fromisoformat(a.date) if a.date else now.date()
midnight = dt.datetime.combine(day + dt.timedelta(days=1), dt.time())
if day != now.date():
    now = midnight


def read(path, limit=None):
    try:
        with open(path, errors="replace") as f:
            return f.read() if limit is None else f.read(limit)
    except OSError:
        return ""


def num(path, default):
    m = re.search(r"\d+(\.\d+)?", read(path, 200))
    return float(m[0]) if m else default


LINE = re.compile(r"^([A-Z][a-z]{2} [A-Z][a-z]{2} +\d+ \d\d:\d\d:\d\d) [A-Z]{3,4} (\d{4}) (.*)$")
EVT = re.compile(r"^(?:(headless|cloud|bp|claude) )?(start|done)\b[^/]*(/\S+)")
runs = {}    # task basename -> [(lane, start, end)]
open_ = {}   # (lane, base) -> start
paths = {}
for log in ("screen.log", "bp.log", "cloud.log"):
    for line in read(Q / log).splitlines():
        m = LINE.match(line)
        if not m:
            continue
        try:
            t = dt.datetime.strptime(f"{' '.join(m[1].split())} {m[2]}", "%a %b %d %H:%M:%S %Y")
        except ValueError:
            continue
        e = EVT.match(m[3])
        if not e:
            continue
        lane = {"bp": "browser-parallel", None: "screen"}.get(e[1], e[1])
        path = e[3].rstrip(")")
        base = os.path.basename(path.rstrip("/"))
        paths[base] = path
        key = (lane, base)
        if e[2] == "start":
            open_[key] = t
        else:
            s = open_.pop(key, None)
            if s and s.date() == day and t >= s:
                runs.setdefault(base, []).append((lane, s, t))


def _result_files(folder):
    folder = Path(folder)
    files = []
    if (folder / "RESULT.md").is_file():
        files.append(folder / "RESULT.md")
    try:
        files.extend(sorted(folder.glob("attempt-*/RESULT.md"), key=lambda p: p.parent.name))
    except OSError:
        pass
    return files


def status(base):
    # MO-16 (Nov 29): after requeue(), RESULT.md lives under attempt-N/, so a live folder with no
    # RESULT would be counted as "no RESULT" and today's wall hours would shrink as tickets were retried.
    found = []
    for d in (paths.get(base), HOME / base, Q / "ready" / base, Q / "completed" / base,
              Q / "superseded" / base, Q / "parked" / base):
        if not d:
            continue
        d = Path(d)
        for f in _result_files(d):
            txt = read(f, 200).strip()
            m = re.match(r"STATUS:\s*(\w+)", txt) if txt else None
            if m:
                found.append(_verify_view(d, m[1].upper()))
    if "SUCCESS" in found:
        return "SUCCESS"
    return found[-1] if found else "MISSING"


def _verify_view(folder, status):
    # Attempt lifecycle (Nov 20 2026): SUCCESS whose dispatcher verify failed is VERIFY_FAILED, never done.
    try:
        import attempts
        return attempts.verified_status(folder, status)
    except Exception:
        return status


def est_min(d, default=30.0):
    return num(Path(d) / "ESTIMATE_CALIBRATED", num(Path(d) / "ESTIMATE_MIN", default))


by = {}; lane_done = {}; est_sum = act_sum = 0.0; n_succ = 0
lane_est = {}; lane_act = {}; succ_iv = []
for base, rs in runs.items():
    rs.sort(key=lambda r: r[1]); merged = []
    for lane, s, e in rs:
        if merged and s <= merged[-1][2]:
            merged[-1][2] = max(merged[-1][2], e)
        else:
            merged.append([lane, s, e])
    h = sum((e - s).total_seconds() for _, s, e in merged) / 3600
    st = status(base)
    by[st] = by.get(st, 0) + h
    d = paths.get(base)
    if st in ("SUCCESS", "BLOCKED", "FAILED") and d and (Path(d) / "ESTIMATE_MIN").exists():
        ln = merged[0][0]
        lane_est[ln] = lane_est.get(ln, 0) + est_min(d) / 60; lane_act[ln] = lane_act.get(ln, 0) + h
        est_sum += est_min(d) / 60; act_sum += h
    if st == "SUCCESS":
        n_succ += 1
        lane_done[merged[0][0]] = lane_done.get(merged[0][0], 0) + h
        d = paths.get(base)
        succ_iv += [(s, e) for _, s, e in merged]
done = by.get("SUCCESS", 0.0)
judged = done + by.get("BLOCKED", 0.0) + by.get("FAILED", 0.0)
succ_rate = done / judged if judged else 0.7
ratio = min(1.0, act_sum / est_sum) if est_sum else 0.5
def lane_ratio(lane):
    e = lane_est.get(lane, 0)
    return min(1.0, lane_act[lane] / e) if e >= 1 else ratio
succ_iv.sort(); wall = 0.0; cur = None
for s, e in succ_iv:
    if cur and s <= cur[1]:
        cur[1] = max(cur[1], e)
    else:
        if cur:
            wall += (cur[1] - cur[0]).total_seconds()
        cur = [s, e]
if cur:
    wall += (cur[1] - cur[0]).total_seconds()
wall /= 3600

pauses = []  # PAUSE_WINDOWS lines: "YYYY-MM-DD HH:MM HH:MM [label]"
for line in read(Q / "PAUSE_WINDOWS").splitlines():
    m = re.match(r"(\d{4}-\d\d-\d\d)\s+(\d\d:\d\d)\s+(\d\d:\d\d)", line.strip())
    if m and m[1] == day.isoformat():
        s = dt.datetime.fromisoformat(f"{m[1]} {m[2]}"); e = dt.datetime.fromisoformat(f"{m[1]} {m[3]}")
        pauses.append((max(s, now), min(e, midnight)))
paused_h = sum(max(0.0, (e - s).total_seconds()) for s, e in pauses) / 3600
left_h = max(0.0, (midnight - now).total_seconds() / 3600 - paused_h)

state = {}
for line in read(Q / "dispatch" / "capacity.state").splitlines():
    if "=" in line:
        k, v = line.split("=", 1); state[k.strip()] = v.strip()


def fnum(v, d):
    try:
        return float(v)
    except (TypeError, ValueError):
        return d


def cap_file(name, default):
    raw = read(Q / name).splitlines()
    return fnum(raw[0] if raw else "", default)


slots = {"headless": fnum(state.get("HEADLESS_CAP"), 8), "cloud": fnum(state.get("CLOUD_CAP"), 6),
         "browser-parallel": fnum(state.get("BP_EFFECTIVE_CAP"), 1),
         "claude": fnum(state.get("CLAUDE_CAP"), cap_file("CLAUDE_CAP", 2)), "screen": 1.0}
queued = {k: 0.0 for k in slots}; counts = {k: 0 for k in slots}; seen = set()
jobs = {k: [] for k in slots}  # (earliest start, calibrated hours)


def add(d, lane, elapsed_h=0.0):
    d = Path(d)
    if d.name in seen or not d.is_dir() or (d / "RESULT.md").exists():
        return False
    nb = re.search(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d", read(d / "NOT_BEFORE", 100))
    start = now
    if nb:
        try:
            start = max(now, dt.datetime.fromisoformat(nb[0].replace("T", " ")))
        except ValueError:
            pass
        if start >= midnight:
            return False
    seen.add(d.name)
    lane = lane if lane in queued else "headless"
    hrs = max(0.02, est_min(d) / 60 * lane_ratio(lane) - elapsed_h)
    queued[lane] += hrs
    jobs[lane].append((start, hrs))
    counts[lane] += 1
    return True


running = 0
for (lane, base), s in open_.items():   # started, no done line yet, within 8 h
    if 0 <= (now - s).total_seconds() < 8 * 3600 and base in paths:
        running += add(paths[base], lane, (now - s).total_seconds() / 3600)
try:
    ready = sorted((Q / "ready").iterdir())
except OSError:
    ready = []
for d in ready:
    if d.is_dir():
        add(d, read(d / "LANE", 50).strip().lower() or "headless")
try:
    tickets = sorted((Q / "tickets").iterdir())
except OSError:
    tickets = []
for t in tickets:
    lines = read(t, 500).strip().splitlines()
    if lines:
        add(lines[0].strip(), "screen")

proj = {lane: min(queued[lane] * succ_rate, slots[lane] * left_h) for lane in slots}
proj_machine = done + sum(proj.values())
# Wall-clock: simulate each lane (slots, NOT_BEFORE, pause windows), union the busy intervals
# across lanes up to midnight, then weight by today's success rate.
def unpause(t):
    for ps, pe in pauses:
        if ps <= t < pe:
            return pe
    return t
future = []
for lane, js in jobs.items():
    free = [now] * max(1, int(slots[lane]))
    for st0, hrs in sorted(js):
        free.sort()
        st = unpause(max(st0, free[0]))
        en = st + dt.timedelta(hours=hrs)
        for ps, pe in pauses:
            if st < ps < en:
                en += pe - ps
        free[0] = en
        if st < midnight:
            future.append((st, min(en, midnight)))
future.sort(); spans = []
for s0, e0 in future:
    if spans and s0 <= spans[-1][1]:
        spans[-1][1] = max(spans[-1][1], e0)
    else:
        spans.append([s0, e0])
busy = 0.0
for s0, e0 in spans:
    sec = (e0 - s0).total_seconds()
    for ps, pe in pauses:
        sec -= max(0.0, (min(e0, pe) - max(s0, ps)).total_seconds())
    busy += max(0.0, sec)
busy /= 3600
last_busy = max((e for _, e in future), default=now)
projected = wall + min(left_h, busy) * succ_rate
print(f"Hours today {day} ET, as of {now:%H:%M} ET, goal {a.goal:g} h")
print(f"Done (wall-clock hours with SUCCESS work underway, since midnight ET): {wall:.2f} h  <- goal metric")
print(f"Done (VERIFIED machine-hours since midnight ET; RUN_OK with a failed verify is excluded): {done:.2f} h from {n_succ} tasks "
      f"[not counted: blocked {by.get('BLOCKED', 0):.2f} h, failed {by.get('FAILED', 0):.2f} h, "
      f"no RESULT {by.get('MISSING', 0) + by.get('UNKNOWN', 0):.2f} h]")
print("Done by lane: " + (", ".join(f"{k} {v:.2f} h" for k, v in sorted(lane_done.items())) or "none"))
print("Calibration actual/estimate by lane: " + ", ".join(f"{l} {lane_ratio(l):.2f}" for l in slots))
print(f"Calibration: overall actual/estimate {ratio:.2f}, success rate {succ_rate:.0%}, "
      f"usable hours left {left_h:.2f} (pause windows {paused_h:.2f} h)")
for lane in slots:
    print(f"  {lane:16} slots {slots[lane]:g}  queued {counts[lane]} tasks = {queued[lane]:.2f} h calibrated"
          f" -> productive {proj[lane]:.2f} machine-h")
try:
    sys_path_attempts = __import__("attempts")
    print("Attempts: " + sys_path_attempts.status_line(Q, day.isoformat()))
except Exception as exc:
    print("Attempts: unavailable (" + type(exc).__name__ + ")")
print(f"Running now: {running} tasks")
print(f"Future busy span (any lane, simulated): {busy:.2f} h, last queued work ends ~{last_busy:%H:%M} ET")
print(f"Projected machine-hours by midnight: {proj_machine:.2f} h")
print(f"Projected wall-clock productive hours by midnight: {projected:.2f} h  <- goal metric")
# MO-16 (Nov 29): this line used to say "Gap ... now 4.4 h, projected 0.00 h", which was read as
# hours-done shrinking and a 0.00 h projection, even when ON_TRACK (projected hours already exceed the goal,
# so the remaining gap after projection is zero). Spell out remaining-gap vs projected hours.
print(f"Remaining gap to {a.goal:g} h (wall-clock): {max(0.0, a.goal - wall):.2f} h now; "
      f"{max(0.0, a.goal - projected):.2f} h after projection (projected hours {projected:.2f})")
decider = projected if a.metric == "wall" else proj_machine
print(f"Decided on: {a.metric} metric")
print("ON_TRACK" if decider >= a.goal else "OFF_TRACK")
try:
    import sys
    sys.path.insert(0, str(Q / "tools"))
    import headless_guard
    print("Headless guard: " + headless_guard.status_line(Q))
except Exception as exc:
    print("Headless guard: status unavailable (" + type(exc).__name__ + ")")
