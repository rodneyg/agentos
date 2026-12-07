#!/usr/bin/env python3
"""t1285u: the Mini refreshes state/calendar-busy.json itself (hourly from headless_guard.calendar_tick).

Source: Google Calendar web in the isolated signed-in agent-parallel profile (tools/calendar_fetch.mjs), read only.
Only start, end and title are kept; locations and attendees are dropped (personal data stays out of state/).
Declined and all-day events are not busy. A failed or empty read never overwrites a good snapshot. When the
snapshot is older than STALE_H the scheduling gate already blocks offers; this raises ALERT CALENDAR-STALE.

  calendar_refresh.py [--queue Q] [--weeks 4] [--from-json FETCH.json] [--no-alert]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
QUEUE = Path(os.environ.get("AQ_ROOT") or Path.home() / "agent-queue")
STALE_H = 2.0
MONTHS = {m: i for i, m in enumerate(["january", "february", "march", "april", "may", "june", "july", "august",
                                      "september", "october", "november", "december"], 1)}
LABEL_RE = re.compile(
    r"^(?P<t0>\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\s+to\s+(?P<t1>\d{1,2}(?::\d{2})?\s*(?:am|pm))\s*,\s*(?P<rest>.*?),\s*"
    r"(?P<mon>January|February|March|April|May|June|July|August|September|October|November|December)\s+(?P<day>\d{1,2}),\s*(?P<year>\d{4})\s*$",
    re.I)
OWNER_RE = re.compile(r",\s*Example Owner(?: Jr)?\b.*$", re.I)


def _clock(s: str, pm_hint: str | None) -> tuple[int, int]:
    s = s.strip().lower().replace(" ", "")
    ap = "pm" if s.endswith("pm") else "am" if s.endswith("am") else pm_hint
    s = s[:-2] if s[-2:] in ("am", "pm") else s
    h, _, m = s.partition(":")
    h, m = int(h), int(m or 0)
    return (h % 12) + (12 if ap == "pm" else 0), m


def parse_label(label: str):
    """'1:30pm to 2pm, Person-07 / Example Owner, Example Owner, Accepted, Location: ..., November 29, 2026'
    -> (start, end, title) or None for all-day, declined or unparseable labels."""
    m = LABEL_RE.match(label.strip())
    if not m:
        return None
    rest = m.group("rest")
    if re.search(r"(?i)\bdeclined\b", rest):
        return None
    title = OWNER_RE.sub("", rest).strip() or "busy"
    title = re.sub(r"(?i),?\s*(Location:.*|No location)$", "", title).strip()
    end_ap = "pm" if m.group("t1").lower().endswith("pm") else "am"
    h1, m1 = _clock(m.group("t1"), None)
    t0 = m.group("t0")
    h0, m0 = _clock(t0, None if re.search(r"(?i)[ap]m$", t0) else end_ap)
    if not re.search(r"(?i)[ap]m$", t0) and (h0 * 60 + m0) > (h1 * 60 + m1):
        h0 -= 12  # "11 to 1pm": start is am
    day = dt.date(int(m.group("year")), MONTHS[m.group("mon").lower()], int(m.group("day")))
    start = dt.datetime.combine(day, dt.time(h0, m0), ET)
    end = dt.datetime.combine(day, dt.time(h1, m1), ET)
    if end <= start:
        end += dt.timedelta(days=1)
    return start, end, title[:120]


def parse_label_rich(label: str):
    """Like parse_label, but also keeps the Location: field for join-link classification."""
    m = LABEL_RE.match((label or "").strip())
    if not m:
        return None
    rest = m.group("rest")
    if re.search(r"(?i)\bdeclined\b", rest):
        return None
    loc = ""
    loc_m = re.search(r"(?i),?\s*Location:\s*(.*)$", rest)
    if loc_m:
        loc = loc_m.group(1).strip()
        if re.search(r"(?i)^No location$", loc):
            loc = ""
        rest = rest[:loc_m.start()]
    title = OWNER_RE.sub("", rest).strip() or "busy"
    title = re.sub(r"(?i),?\s*(No location)$", "", title).strip()
    title = re.sub(r"(?i),?\s*(Accepted|Declined|Tentative|Needs action)$", "", title).strip()
    end_ap = "pm" if m.group("t1").lower().endswith("pm") else "am"
    h1, m1 = _clock(m.group("t1"), None)
    t0 = m.group("t0")
    h0, m0 = _clock(t0, None if re.search(r"(?i)[ap]m$", t0) else end_ap)
    if not re.search(r"(?i)[ap]m$", t0) and (h0 * 60 + m0) > (h1 * 60 + m1):
        h0 -= 12
    day = dt.date(int(m.group("year")), MONTHS[m.group("mon").lower()], int(m.group("day")))
    start = dt.datetime.combine(day, dt.time(h0, m0), ET)
    end = dt.datetime.combine(day, dt.time(h1, m1), ET)
    if end <= start:
        end += dt.timedelta(days=1)
    return start, end, title[:120], loc


def build(labels, fetched_at: dt.datetime) -> dict:
    seen, busy = set(), []
    for lab in labels:
        p = parse_label(lab)
        if not p:
            continue
        k = (p[0].isoformat(), p[1].isoformat(), p[2])
        if k in seen:
            continue
        seen.add(k)
        busy.append({"start": p[0].isoformat(), "end": p[1].isoformat(), "summary": p[2]})
    busy.sort(key=lambda b: b["start"])
    return {"source": "Google Calendar web via the Mini agent-parallel profile (tools/calendar_refresh.py)",
            "fetched_at": fetched_at.astimezone(ET).isoformat(timespec="seconds"),
            "range_end": (fetched_at + dt.timedelta(days=28)).astimezone(ET).date().isoformat() + "T23:59:00",
            "busy": busy}


def age_h(queue: Path, now=None) -> float | None:
    try:
        d = json.loads((queue / "state" / "calendar-busy.json").read_text())
        f = dt.datetime.fromisoformat(d["fetched_at"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    now = now or dt.datetime.now(ET)
    return (now - (f if f.tzinfo else f.replace(tzinfo=ET))).total_seconds() / 3600


def write_snapshot(queue: Path, snap: dict) -> None:
    p = queue / "state" / "calendar-busy.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(p.parent), prefix=".calendar-busy.")
    with os.fdopen(fd, "w") as fh:
        json.dump(snap, fh, indent=1)
    os.replace(tmp, p)


def _alert(queue: Path, text: str) -> None:
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import raise_alert
        raise_alert.raise_alert(queue, "CALENDAR-STALE", text, send_imsg=True)  # raise_alert cooldown dedupes
    except Exception:  # noqa: BLE001
        pass


def refresh(queue: Path, weeks=4, fetch_json=None, alert=True, run=subprocess.run, now=None) -> dict:
    now = now or dt.datetime.now(ET)
    if fetch_json is None:
        fd, out = tempfile.mkstemp(prefix="cal-fetch-", suffix=".json")
        os.close(fd)
        node = "/opt/homebrew/bin/node" if Path("/opt/homebrew/bin/node").exists() else "node"
        try:
            run([node, str(Path(__file__).resolve().parent / "calendar_fetch.mjs"), out, str(weeks)],
                capture_output=True, text=True, timeout=300)
            raw = json.loads(Path(out).read_text() or "{}")
        except Exception as e:  # noqa: BLE001
            raw = {"ok": False, "error": f"{type(e).__name__}: {e}"[:200]}
        finally:
            Path(out).unlink(missing_ok=True)
    else:
        raw = json.loads(Path(fetch_json).read_text())
    result = {"at": now.isoformat(timespec="seconds"), "ok": False, "events": 0, "error": raw.get("error", "")}
    if raw.get("ok"):
        snap = build(raw.get("labels") or [], now)
        if snap["busy"] or not (raw.get("labels") or []):
            if not snap["busy"] and (age_h(queue, now) or 0) < 24:
                result["error"] = "calendar read returned 0 events; keeping the previous snapshot"
            else:
                write_snapshot(queue, snap)
                result.update(ok=True, events=len(snap["busy"]), error="")
        else:
            result["error"] = f"{len(raw.get('labels') or [])} labels, none parsed; keeping the previous snapshot"
    age = age_h(queue, now)
    result["age_h"] = None if age is None else round(age, 2)
    if alert and (age is None or age > STALE_H):
        _alert(queue, f"state/calendar-busy.json is {('never written' if age is None else f'{age:.1f} h old')}; "
                      f"Mini calendar refresh failed ({result['error'] or 'unknown'}). Time offers are blocked until it refreshes.")
    log = queue / "logs" / "calendar-refresh.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a") as fh:
        fh.write(json.dumps(result) + "\n")
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(QUEUE))
    ap.add_argument("--weeks", type=int, default=4)
    ap.add_argument("--from-json")
    ap.add_argument("--no-alert", action="store_true")
    a = ap.parse_args(argv)
    r = refresh(Path(a.queue), a.weeks, a.from_json, alert=not a.no_alert)
    print(json.dumps(r))
    return 0 if r["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
