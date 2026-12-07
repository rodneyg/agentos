#!/usr/bin/env python3
"""COS-269: frequent local calendar sync and upcoming-meetings.json writer.

Runs every 5 minutes via com.exampleowner.agentqueue.calendar-refresh.
Reads Google Calendar through tools/calendar_fetch.mjs (isolated agent-parallel
profile), classifies each event with tools/meeting_classify.py, writes
state/upcoming-meetings.json, and sends a once-per-event heads-up about 20
minutes before start.

  calendar_local_sync.py [--queue Q] [--weeks 2] [--from-json FETCH.json]
                         [--events-json EVENTS.json] [--no-fetch] [--no-notify]
                         [--now ISO]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
QUEUE = Path(os.environ.get("AQ_ROOT") or os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")

sys.path.insert(0, str(Path(__file__).resolve().parent))
import calendar_refresh as calendar_refresh  # noqa: E402
import meeting_classify as mc  # noqa: E402


def _node() -> str:
    homebrew = Path("/opt/homebrew/bin/node")
    return str(homebrew) if homebrew.exists() else "node"


def fetch_web(queue: Path, weeks: int, details: bool, run=subprocess.run) -> dict:
    fd, out = tempfile.mkstemp(prefix="cal-sync-", suffix=".json", dir=str(queue / "state"))
    os.close(fd)
    out_path = Path(out)
    try:
        args = [_node(), str(Path(__file__).resolve().parent / "calendar_fetch.mjs"), str(out_path), str(weeks)]
        if details:
            args.append("details")
        proc = run(args, capture_output=True, text=True, timeout=300)
        raw = json.loads(out_path.read_text() or "{}")
        raw.setdefault("fetch_exit", proc.returncode)
        if proc.stderr:
            raw.setdefault("fetch_stderr", proc.stderr[-500:])
        return raw
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"{type(e).__name__}: {e}"[:300], "labels": [], "events": []}
    finally:
        # Keep the last raw fetch for debugging; move aside rather than delete.
        keep = queue / "state" / "calendar-fetch-last-raw.json"
        try:
            if out_path.exists():
                out_path.replace(keep)
        except OSError:
            try:
                if out_path.exists():
                    keep.write_bytes(out_path.read_bytes())
            except OSError:
                pass


def events_from_fetch(raw: dict) -> list[dict]:
    events = []
    web_events = raw.get("events") or []
    if web_events:
        for ev in web_events:
            label = ev.get("label") or ev.get("ariaLabel") or ""
            parsed = calendar_refresh.parse_label_rich(label) if label else None
            if not parsed:
                continue
            start, end, title, loc = parsed
            loc = ev.get("location") or loc
            desc = ev.get("details") or ev.get("description") or ""
            events.append({
                "id": ev.get("id") or ev.get("eventid") or "",
                "summary": title,
                "title": title,
                "start": start.isoformat(timespec="seconds"),
                "end": end.isoformat(timespec="seconds"),
                "location": loc,
                "description": desc,
            })
        return events
    for lab in raw.get("labels") or []:
        parsed = calendar_refresh.parse_label_rich(lab)
        if not parsed:
            continue
        start, end, title, loc = parsed
        events.append({
            "id": "",
            "summary": title,
            "title": title,
            "start": start.isoformat(timespec="seconds"),
            "end": end.isoformat(timespec="seconds"),
            "location": loc,
            "description": "",
        })
    return events


def events_from_api_json(data) -> list[dict]:
    items = data.get("events", data) if isinstance(data, dict) else data
    out = []
    for ev in items or []:
        if not isinstance(ev, dict):
            continue
        out.append(ev)
    return out


def maybe_refresh_busy(queue: Path, raw: dict, now: dt.datetime, alert: bool) -> dict | None:
    if not raw.get("ok"):
        return None
    labels = raw.get("labels") or []
    if not labels:
        return None
    return calendar_refresh.refresh(queue, weeks=4, fetch_json=None, alert=alert, now=now) if False else calendar_refresh.refresh.__wrapped__ if hasattr(calendar_refresh.refresh, "__wrapped__") else _busy_from_labels(queue, labels, now, alert)


def _busy_from_labels(queue: Path, labels: list, now: dt.datetime, alert: bool) -> dict:
    snap = calendar_refresh.build(labels, now)
    if snap["busy"] or not labels:
        if not snap["busy"] and (calendar_refresh.age_h(queue, now) or 0) < 24:
            return {"ok": False, "error": "calendar read returned 0 events; keeping the previous snapshot"}
        calendar_refresh.write_snapshot(queue, snap)
        # Stamp last run the same way the 50-minute tick does when present.
        last = queue / "state" / "calendar-refresh-last.json"
        try:
            last.write_text(json.dumps({"last_run": now.timestamp(), "via": "calendar_local_sync"}), encoding="utf-8")
        except OSError:
            pass
        return {"ok": True, "events": len(snap["busy"])}
    return {"ok": False, "error": "labels present but none parsed"}


def heads_up_message(meeting: dict) -> str:
    title = meeting.get("title") or "Meeting"
    start_et = meeting.get("start_et") or ""
    end_et = meeting.get("end_et") or ""
    when = f"{start_et} to {end_et}".strip()
    typ = meeting.get("join_type")
    if typ == "video":
        url = meeting.get("join_url") or "join link missing from the calendar event"
        lines = [
            f"Upcoming meeting: {title}",
            f"When: {when}",
            "How to join: video meeting.",
            f"Join link: {url}",
            "The Mini will pause computer use 10 minutes before this meeting and resume after it ends.",
        ]
        if meeting.get("phone"):
            lines.append(f"Phone backup: {meeting['phone']}")
        return "\n".join(lines)
    if typ == "phone":
        who = meeting.get("caller")
        phone = meeting.get("phone")
        if who and phone:
            how = f"This is a phone call. {who} calls {phone}."
        elif phone:
            how = f"This is a phone call. Phone number: {phone}."
        elif who:
            how = f"This is a phone call. {who} is the other party. No number was on the calendar event."
        else:
            how = "This is a phone call. No video link is on the calendar event."
        return "\n".join([
            f"Upcoming meeting: {title}",
            f"When: {when}",
            how,
            "The Mini will keep running. Phone calls do not pause computer use.",
        ])
    return "\n".join([
        f"Upcoming event: {title}",
        f"When: {when}",
        "This is not a video meeting, so the Mini will keep running.",
    ])


def notify_upcoming(queue: Path, meetings: list[dict], now: dt.datetime, notify: bool) -> list[dict]:
    """Once per event, about 20 minutes before start, write a heads-up and optionally notify."""
    sent_path = queue / "state" / "pre-meeting-heads-up-sent.json"
    try:
        sent = json.loads(sent_path.read_text(encoding="utf-8")) if sent_path.exists() else {}
    except (OSError, json.JSONDecodeError, ValueError):
        sent = {}
    if not isinstance(sent, dict):
        sent = {}
    results = []
    dest_dir = queue / "state" / "pre-meeting-heads-up"
    dest_dir.mkdir(parents=True, exist_ok=True)
    for m in meetings:
        typ = m.get("join_type")
        if typ not in {"video", "phone"}:
            continue
        start = mc._as_dt(m.get("start"))
        end = mc._as_dt(m.get("end"))
        if not start or not end or end <= now:
            continue
        # Fire once in the [start-20min, start) window (also allow a late heads-up
        # in the first 2 minutes after start if we just learned about it).
        window_open = start - mc.HEADS_UP
        if now < window_open or now > start + dt.timedelta(minutes=2):
            continue
        key = m.get("id") or f"{m.get('start')}|{m.get('title')}"
        if sent.get(key):
            results.append({"id": key, "status": "already-sent"})
            continue
        body = heads_up_message(m)
        stamp = now.strftime("%Y%m%d-%H%M%S")
        safe = "".join(c if c.isalnum() or c in "-_." else "-" for c in (m.get("title") or "meeting"))[:60]
        note = dest_dir / f"{stamp}-{safe}.txt"
        note.write_text(body + "\n", encoding="utf-8")
        latest = queue / "state" / "pre-meeting-heads-up.md"
        latest.write_text(body + "\n", encoding="utf-8")
        status = {"id": key, "status": "written", "path": str(note)}
        if notify and not os.environ.get("AQ_TEST_NO_IMSG"):
            status["notification"] = _notify_mac(title="Upcoming meeting", body=body.split("\n")[0] + " " + (body.split("\n")[2] if len(body.split("\n")) > 2 else ""))
            status["imsg"] = _notify_imsg(queue, body)
        sent[key] = {
            "at": now.isoformat(timespec="seconds"),
            "title": m.get("title"),
            "join_type": typ,
        }
        results.append(status)
    sent_path.write_text(json.dumps(sent, indent=2) + "\n", encoding="utf-8")
    return results


def _notify_mac(title: str, body: str) -> str:
    # Local notification only; never a banner that types into an app.
    if not _desktop_idle():
        return "queued:desktop-active"
    script = f'display notification {json.dumps(body[:180])} with title {json.dumps(title[:80])} sound name "Glass"'
    try:
        r = subprocess.run(["/usr/bin/osascript", "-e", script], capture_output=True, text=True, timeout=15)
        return f"osascript:{r.returncode}"
    except Exception as e:  # noqa: BLE001
        return f"error:{type(e).__name__}"


def _notify_imsg(queue: Path, body: str) -> str:
    if not _desktop_idle():
        return "queued:desktop-active"
    script = queue / "tools" / "imsg_send.sh"
    if not script.is_file():
        return "no-imsg-script"
    fd, tmp = tempfile.mkstemp(prefix="pre-meeting-", suffix=".txt", dir=str(queue / "state"))
    os.close(fd)
    path = Path(tmp)
    path.write_text(body + "\n", encoding="utf-8")
    try:
        r = subprocess.run(["/bin/bash", str(script), "+15555550103", str(path)],
                           capture_output=True, text=True, timeout=60)
        return (r.stdout or r.stderr or "").strip()[:200] or f"rc={r.returncode}"
    except Exception as e:  # noqa: BLE001
        return f"error:{type(e).__name__}"
    finally:
        archived = queue / "state" / "pre-meeting-heads-up"
        archived.mkdir(parents=True, exist_ok=True)
        dest = archived / (path.name)
        try:
            path.replace(dest)
        except OSError:
            pass


def _desktop_idle() -> bool:
    """Only issue computer notifications when the shared desktop guard allows them."""
    guard = QUEUE / "tools" / "desktop_guard.py"
    try:
        return subprocess.run(
            [sys.executable, str(guard), "check", "--json"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def sync(queue: Path, weeks: int = 2, details: bool = True, fetch_json: str | None = None,
         events_json: str | None = None, do_fetch: bool = True, notify: bool = True,
         now: dt.datetime | None = None, alert: bool = False) -> dict:
    now = now or dt.datetime.now(ET)
    raw = {"ok": False, "labels": [], "events": []}
    api_events: list[dict] = []
    source = "tools/calendar_local_sync.py"
    if events_json:
        data = json.loads(Path(events_json).read_text(encoding="utf-8"))
        api_events = events_from_api_json(data)
        source = f"events-json {events_json}"
        raw = {"ok": True, "events": api_events, "labels": []}
    elif fetch_json:
        raw = json.loads(Path(fetch_json).read_text(encoding="utf-8"))
        source = f"fetch-json {fetch_json}"
    elif do_fetch:
        raw = fetch_web(queue, weeks, details)
        source = "Google Calendar web via the Mini agent-parallel profile (tools/calendar_fetch.mjs, calendar_local_sync.py)"
    else:
        # Re-classify from the last busy snapshot plus TSV notes.
        source = "existing calendar-busy.json plus MEETINGS.tsv (no live fetch)"
        busy_path = queue / "state" / "calendar-busy.json"
        if busy_path.is_file():
            busy = json.loads(busy_path.read_text(encoding="utf-8"))
            api_events = [
                {"summary": b.get("summary"), "start": b.get("start"), "end": b.get("end"),
                 "location": b.get("location") or "", "description": b.get("description") or ""}
                for b in busy.get("busy") or []
            ]
            raw = {"ok": True, "events": api_events}

    if api_events:
        events = api_events
    else:
        events = events_from_fetch(raw)

    tsv_rows = mc.parse_meetings_tsv(queue / "MEETINGS.tsv")
    meetings = mc.merge_annotations(events, tsv_rows) if events else tsv_rows
    lo = now - dt.timedelta(hours=12)
    hi = now + dt.timedelta(days=14)
    kept = []
    for m in meetings:
        start, end = mc._as_dt(m.get("start")), mc._as_dt(m.get("end"))
        if not start or not end:
            continue
        if end < lo or start > hi:
            continue
        kept.append(m)
    kept.sort(key=lambda m: m.get("start") or "")
    dest = queue / "state" / "upcoming-meetings.json"
    kept = mc.preserve_join_details(kept, mc.load_upcoming(dest))
    mc.write_upcoming(dest, kept, source, now)

    busy_result = None
    if raw.get("labels"):
        busy_result = _busy_from_labels(queue, raw.get("labels") or [], now, alert)

    notices = notify_upcoming(queue, kept, now, notify=notify)
    result = {
        "ok": True,
        "at": now.isoformat(timespec="seconds"),
        "source": source,
        "fetch_ok": bool(raw.get("ok")),
        "fetch_error": raw.get("error") or "",
        "meetings": len(kept),
        "video": sum(1 for m in kept if m.get("join_type") == "video"),
        "phone": sum(1 for m in kept if m.get("join_type") == "phone"),
        "other": sum(1 for m in kept if m.get("join_type") == "other"),
        "upcoming_path": str(dest),
        "notices": notices,
        "busy": busy_result,
    }
    log = queue / "logs" / "calendar-local-sync.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(result) + "\n")
    return result


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(QUEUE))
    ap.add_argument("--weeks", type=int, default=2)
    ap.add_argument("--from-json")
    ap.add_argument("--events-json")
    ap.add_argument("--no-fetch", action="store_true")
    ap.add_argument("--no-notify", action="store_true")
    ap.add_argument("--no-details", action="store_true")
    ap.add_argument("--alert", action="store_true")
    ap.add_argument("--now", default="")
    args = ap.parse_args(argv)
    now = mc.parse_now(args.now or None) if args.now else dt.datetime.now(ET)
    r = sync(
        Path(args.queue),
        weeks=args.weeks,
        details=not args.no_details,
        fetch_json=args.from_json,
        events_json=args.events_json,
        do_fetch=not args.no_fetch and not args.events_json and not args.from_json,
        notify=not args.no_notify,
        now=now,
        alert=args.alert,
    )
    print(json.dumps(r, indent=2))
    return 0 if r.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
