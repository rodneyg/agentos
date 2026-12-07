#!/usr/bin/env python3
"""Classify calendar events as video, phone, or other, and decide Mini computer-use pause.

COS-269 / t2028u t2029u (Dec 3 2026): automatic pause only for meetings with a video
or computer meeting link. Phone-only calls do not pause the Mini. Canonical rule:
rules/PRE_MEETING_PROTOCOL.md.

  python3 meeting_classify.py classify --event-json EVENT.json
  python3 meeting_classify.py active --queue Q [--now ISO] [--meetings FILE] [--upcoming FILE]
  python3 meeting_classify.py build-upcoming --queue Q [--now ISO] [--events-json FILE] [--no-write]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")

# Hosts that mean the person will join on a computer or phone screen, so the Mini
# should get out of the way.
VIDEO_HOST_RE = re.compile(
    r"(?:https?://)?(?:[a-z0-9-]+\.)*(?:"
    r"meet\.google\.com|hangouts\.google\.com|"
    r"zoom\.us|zoom\.com|"
    r"teams\.microsoft\.com|teams\.live\.com|"
    r"webex\.com|"
    r"whereby\.com|"
    r"riverside\.fm|riverside\.com|"
    r"loom\.com|"
    r"around\.co|"
    r"gather\.town|"
    r"cal\.com/video|"
    r"meet\.jit\.si|"
    r"bluejeans\.com|"
    r"gotomeeting\.com|goto\.com|"
    r"chime\.aws|"
    r"skype\.com|meet\.skype\.com|"
    r"streamyard\.com|squadcast\.fm|zencastr\.com|restream\.io"
    r")\b",
    re.I,
)

VIDEO_URL_RE = re.compile(
    r"https?://(?:[a-z0-9-]+\.)*(?:"
    r"meet\.google\.com|hangouts\.google\.com|"
    r"zoom\.us|zoom\.com|"
    r"teams\.microsoft\.com|teams\.live\.com|"
    r"webex\.com|"
    r"whereby\.com|"
    r"riverside\.fm|riverside\.com|"
    r"loom\.com|"
    r"around\.co|"
    r"gather\.town|"
    r"cal\.com/video|"
    r"meet\.jit\.si|"
    r"bluejeans\.com|"
    r"gotomeeting\.com|goto\.com|"
    r"chime\.aws|"
    r"skype\.com|"
    r"streamyard\.com|squadcast\.fm|zencastr\.com|restream\.io"
    r")[^\s<>\"']*",
    re.I,
)

PHONE_WORDS_RE = re.compile(
    r"\b(phone\s+call|phone\s+screen|phone\s+interview|telephone|"
    r"dial[\s-]?in|dial[\s-]?in\s+number|"
    r"will\s+call|calling\s+you|calls?\s+\+?\d|calls?\s+rodney|"
    r"voice\s+call)\b",
    re.I,
)

PHONE_NUM_RE = re.compile(
    r"(?:tel:|\+\d{1,3}[\s.\-()]*\d{2,}[\d\s.\-()]{5,}|\b\d{3}[\s.\-]\d{3}[\s.\-]\d{4}\b)",
    re.I,
)

MEETING_RE = re.compile(
    r"\b(call|chat|interview|intro|sync|standup|1:1|1/1|meeting|screen)\b|"
    r"\s<>\s|\s//\s",
    re.I,
)

IN_PERSON_RE = re.compile(
    r"\b(in[\s-]?person|on[\s-]?site|office|gym|clinic|barber|grooming|"
    r"social club|"
    r"road|rd\.|street|st\.|ave\.|drive|dr\.)\b",
    re.I,
)

SOLO_RE = re.compile(
    r"\b(gym|focus|hold|ooo|out of office|block|bills|personal|"
    r"haircut|shape up|reservation)\b",
    re.I,
)

CALLER_RE = re.compile(
    r"(?P<name>[A-Z][A-Za-z.'\-]+(?:\s+[A-Z][A-Za-z.'\-]+){0,3})\s+calls?\s+(?P<phone>"
    r"\+?\d[\d\s.\-()]{7,}\d)",
)

HTML_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")

# COS-304 (Dec 4 2026, t2171u): recordings, podcasts and calls pause screen work even
# with no join link. Matched on title/description, case-insensitive, word boundary.
RECORDING_RE = re.compile(
    r"\b(podcast|recording|record|bto|beat\s+the\s+odds|pod|interview|live|stream|call)\b",
    re.I,
)


def recording_match(*texts: str) -> bool:
    return bool(RECORDING_RE.search("\n".join(t or "" for t in texts)))


LEAD = dt.timedelta(minutes=10)
TRAIL = dt.timedelta(minutes=5)
HEADS_UP = dt.timedelta(minutes=20)


def _strip_html(text: str) -> str:
    t = HTML_RE.sub(" ", text or "")
    t = t.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    return WS_RE.sub(" ", t).strip()


def _as_dt(value: Any) -> dt.datetime | None:
    if value is None:
        return None
    if isinstance(value, dt.datetime):
        d = value
    elif isinstance(value, dict):
        raw = value.get("dateTime") or value.get("date")
        if not raw:
            return None
        if len(str(raw)) == 10:
            d = dt.datetime.fromisoformat(str(raw) + "T00:00:00")
        else:
            d = dt.datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
    else:
        s = str(value).replace("Z", "+00:00")
        if len(s) == 10:
            d = dt.datetime.fromisoformat(s + "T00:00:00")
        else:
            d = dt.datetime.fromisoformat(s)
    if d.tzinfo is None:
        d = d.replace(tzinfo=ET)
    return d.astimezone(ET)


def _fmt_et(value: dt.datetime | None) -> str:
    if not value:
        return ""
    local = value.astimezone(ET)
    hour = local.strftime("%I").lstrip("0") or "0"
    return f"{hour}{local.strftime(':%M %p')} ET"


def blob_parts(event: dict | None = None, **extra: str) -> str:
    ev = event or {}
    parts: list[str] = []
    for key in ("summary", "title", "location", "description", "hangoutLink", "hangout_link",
                "googleMeetUrl", "google_meet_url", "join_url", "url", "notes"):
        val = ev.get(key)
        if val:
            parts.append(_strip_html(str(val)))
    conf = ev.get("conferenceData") or ev.get("conference_data") or {}
    for ep in conf.get("entryPoints") or conf.get("entry_points") or []:
        if isinstance(ep, dict):
            parts.append(str(ep.get("uri") or ""))
            parts.append(str(ep.get("label") or ""))
        else:
            parts.append(str(ep))
    for v in extra.values():
        if v:
            parts.append(_strip_html(str(v)))
    return "\n".join(p for p in parts if p)


def extract_join_url(text: str, event: dict | None = None) -> str:
    ev = event or {}
    conf = ev.get("conferenceData") or ev.get("conference_data") or {}
    for ep in conf.get("entryPoints") or conf.get("entry_points") or []:
        if not isinstance(ep, dict):
            continue
        typ = (ep.get("entryPointType") or ep.get("entry_point_type") or "").lower()
        uri = str(ep.get("uri") or "").strip()
        if typ == "video" and uri.startswith("http") and VIDEO_HOST_RE.search(uri):
            return uri
    hang = ev.get("hangoutLink") or ev.get("hangout_link") or ev.get("googleMeetUrl") or ev.get("google_meet_url")
    if hang and VIDEO_HOST_RE.search(str(hang)):
        return str(hang).strip()
    blob = " ".join([
        str(ev.get("location") or ""),
        str(ev.get("description") or ""),
        str(ev.get("hangoutLink") or ev.get("hangout_link") or ""),
        text or "",
    ])
    m = VIDEO_URL_RE.search(blob)
    if m:
        return m.group(0).rstrip(').,;]>"\'')
    return ""


def extract_phone(text: str, event: dict | None = None) -> str:
    ev = event or {}
    conf = ev.get("conferenceData") or ev.get("conference_data") or {}
    # Prefer an explicit phone written for a phone-only call over a Zoom dial-in
    # when a video URL already exists; callers can still see both fields.
    m = CALLER_RE.search(text or "")
    if m:
        return re.sub(r"\s+", " ", m.group("phone")).strip()
    for ep in conf.get("entryPoints") or conf.get("entry_points") or []:
        if isinstance(ep, dict) and (ep.get("entryPointType") or "").lower() == "phone":
            label = str(ep.get("label") or "").strip()
            uri = str(ep.get("uri") or "").strip()
            if label:
                return label
            if uri.startswith("tel:"):
                return uri[4:]
    m = PHONE_NUM_RE.search(text or "")
    if not m:
        return ""
    return re.sub(r"\s+", " ", m.group(0)).strip()


def extract_caller(text: str, event: dict | None = None) -> str:
    m = CALLER_RE.search(text or "")
    if m:
        return m.group("name").strip()
    ev = event or {}
    creator = ev.get("creator") or {}
    org = ev.get("organizer") or {}
    for obj in (creator, org):
        if isinstance(obj, dict):
            name = (obj.get("displayName") or obj.get("display_name") or "").strip()
            if name and "calendar" not in name.lower() and "recruiting" not in name.lower():
                return name
    return ""


def is_person_meeting(title: str, text: str) -> bool:
    blob = f"{title or ''}\n{text or ''}"
    if SOLO_RE.search(title or "") and not MEETING_RE.search(title or ""):
        return False
    return bool(MEETING_RE.search(blob))


def classify_event(event: dict | None = None, title: str = "", location: str = "",
                   description: str = "", annotation: str = "") -> dict:
    """Return a classification dict. annotation is extra text (for example a MEETINGS.tsv title)."""
    ev = dict(event or {})
    title = title or ev.get("summary") or ev.get("title") or ""
    location = location or ev.get("location") or ""
    description = description or ev.get("description") or ev.get("notes") or ""
    extra = annotation or ev.get("annotation") or ""
    text = blob_parts(ev, title=title, location=location, description=description, annotation=extra)
    join_url = extract_join_url(text, ev)
    phone = extract_phone(text, ev)
    caller = extract_caller(text, ev)

    if join_url:
        join_type = "video"
        reason = "video meeting URL present"
    elif (PHONE_WORDS_RE.search(text) or phone) and not IN_PERSON_RE.search(f"{title}\n{location}"):
        join_type = "phone"
        reason = "phone call indicators, no video URL"
    elif is_person_meeting(title, text) and not IN_PERSON_RE.search(f"{title}\n{location}"):
        # Linkless person-to-person call (Company-13 interview with no conference data).
        join_type = "phone"
        reason = "linkless person-to-person meeting, no video URL"
    else:
        join_type = "other"
        reason = "not a remote computer meeting"

    pauses = join_type == "video"
    if not pauses and recording_match(title, description, extra):
        pauses = True
        reason = "recording/podcast/call keyword (COS-304), pauses screen work"

    start = _as_dt(ev.get("start") or ev.get("start_iso"))
    end = _as_dt(ev.get("end") or ev.get("end_iso"))
    return {
        "id": ev.get("id") or ev.get("event_id") or "",
        "title": " ".join(str(title).split()),
        "start": start.isoformat(timespec="seconds") if start else "",
        "end": end.isoformat(timespec="seconds") if end else "",
        "start_et": _fmt_et(start),
        "end_et": _fmt_et(end),
        "join_type": join_type,
        "join_url": join_url or None,
        "phone": phone or None,
        "caller": caller or None,
        "pauses_computer": pauses,
        "location": location or None,
        "reason": reason,
        "calendar": ev.get("calendar") or ev.get("organizer", {}).get("email") if isinstance(ev.get("organizer"), dict) else ev.get("calendar"),
    }


def parse_meetings_tsv(path: Path) -> list[dict]:
    rows = []
    if not path.is_file():
        return rows
    for lineno, raw in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = raw.split("\t")
        if len(parts) < 3:
            continue
        start_s, end_s = parts[0].strip(), parts[1].strip()
        rest = [p.strip() for p in parts[2:]]
        title = rest[0] if rest else ""
        if start_s.lower() in {"start_iso", "start"}:
            continue
        if re.search(r"\b(CANCELL?ED|DECLINED_BY_GUEST|SUPERSEDED)\b", title):
            continue
        join_type = rest[1] if len(rest) > 1 and rest[1] in {"video", "phone", "other"} else ""
        join_url = rest[2] if len(rest) > 2 else ""
        phone = rest[3] if len(rest) > 3 else ""
        caller = rest[4] if len(rest) > 4 else ""
        ev = {
            "id": f"tsv:{lineno}",
            "summary": title,
            "title": title,
            "start": start_s,
            "end": end_s,
            "join_url": join_url or None,
            "annotation": title,
        }
        classified = classify_event(ev, title=title, annotation=title)
        if join_type:
            classified["join_type"] = join_type
            classified["pauses_computer"] = join_type == "video" or recording_match(title)
        if join_url:
            classified["join_url"] = join_url
            classified["join_type"] = "video"
            classified["pauses_computer"] = True
        if phone:
            classified["phone"] = phone
        if caller:
            classified["caller"] = caller
        classified["source"] = "MEETINGS.tsv"
        rows.append(classified)
    return rows


def _overlap(a_start: str, a_end: str, b_start: str, b_end: str) -> bool:
    try:
        a0, a1 = _as_dt(a_start), _as_dt(a_end)
        b0, b1 = _as_dt(b_start), _as_dt(b_end)
    except (TypeError, ValueError):
        return False
    if not all((a0, a1, b0, b1)):
        return False
    return a0 < b1 and b0 < a1


def _title_similar(a: str, b: str) -> bool:
    def toks(s: str) -> set[str]:
        return {t for t in re.split(r"[^a-z0-9]+", (s or "").lower()) if len(t) > 2 and t not in {"with", "and", "the", "for", "call"}}
    ta, tb = toks(a), toks(b)
    if not ta or not tb:
        return False
    return bool(ta & tb)


def merge_annotations(events: list[dict], tsv_rows: list[dict]) -> list[dict]:
    """Attach phone/caller text from MEETINGS.tsv onto overlapping calendar events."""
    out = []
    used = set()
    for ev in events:
        note = ""
        for i, row in enumerate(tsv_rows):
            if i in used:
                continue
            if _overlap(ev.get("start") or "", ev.get("end") or "", row.get("start") or "", row.get("end") or "") and _title_similar(ev.get("title") or ev.get("summary") or "", row.get("title") or ""):
                note = row.get("title") or ""
                # Prefer calendar video URL; fill phone/caller from the TSV note.
                ev = dict(ev)
                ev["annotation"] = note
                used.add(i)
                break
        classified = classify_event(ev, title=ev.get("summary") or ev.get("title") or "", annotation=note)
        out.append(classified)
    # TSV-only rows that did not match a calendar event stay in the list if still useful.
    for i, row in enumerate(tsv_rows):
        if i not in used:
            out.append(row)
    return out


def preserve_join_details(new_meetings: list[dict], previous_meetings: list[dict]) -> list[dict]:
    """Keep a known video URL or phone number when a later fetch is weaker."""
    index: dict[str, dict] = {}
    for m in previous_meetings or []:
        for key in (
            m.get("id") or "",
            f"{m.get('start')}|{(m.get('title') or '').lower()}",
            m.get("start") or "",
        ):
            if key:
                index[key] = m
    out = []
    for m in new_meetings:
        m = dict(m)
        prev = None
        for key in (
            m.get("id") or "",
            f"{m.get('start')}|{(m.get('title') or '').lower()}",
            m.get("start") or "",
        ):
            if key and key in index:
                prev = index[key]
                break
        if prev:
            if not m.get("join_url") and prev.get("join_url"):
                m["join_url"] = prev["join_url"]
                m["join_type"] = "video"
                m["pauses_computer"] = True
                m["reason"] = "kept previously known video URL"
            if not m.get("phone") and prev.get("phone"):
                m["phone"] = prev["phone"]
            if not m.get("caller") and prev.get("caller"):
                m["caller"] = prev["caller"]
        out.append(m)
    return out


def load_upcoming(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, ValueError):
        return []
    if isinstance(data, dict):
        return list(data.get("meetings") or data.get("events") or [])
    if isinstance(data, list):
        return data
    return []


def write_upcoming(path: Path, meetings: list[dict], source: str, fetched_at: dt.datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "source": source,
        "fetched_at": fetched_at.astimezone(ET).isoformat(timespec="seconds"),
        "timezone": "America/Detroit",
        "meetings": meetings,
    }
    tmp = path.with_name(".upcoming-meetings.tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def parse_now(value: str | None) -> dt.datetime:
    if value:
        now = dt.datetime.fromisoformat(value)
        if now.tzinfo is None:
            now = now.replace(tzinfo=ET)
        return now.astimezone(ET)
    return dt.datetime.now(ET)


def active_windows(meetings: list[dict], now: dt.datetime, lead: dt.timedelta = LEAD,
                   trail: dt.timedelta = TRAIL, video_only: bool = True) -> list[dict]:
    """Meetings whose [start-lead, end+trail] contains now."""
    hits = []
    for m in meetings:
        try:
            start, end = _as_dt(m.get("start")), _as_dt(m.get("end"))
        except (TypeError, ValueError):
            continue
        if not start or not end:
            continue
        if video_only and not m.get("pauses_computer") and m.get("join_type") != "video" \
                and not recording_match(m.get("title") or "", m.get("description") or ""):
            continue
        window_start, window_end = start - lead, end + trail
        if window_start <= now <= window_end:
            row = dict(m)
            row["window_start"] = window_start.isoformat(timespec="seconds")
            row["window_end"] = window_end.isoformat(timespec="seconds")
            hits.append(row)
    hits.sort(key=lambda r: r.get("window_end") or "")
    return hits


def in_window_any(meetings: list[dict], now: dt.datetime, lead: dt.timedelta = LEAD,
                  trail: dt.timedelta = TRAIL) -> list[dict]:
    return active_windows(meetings, now, lead, trail, video_only=False)


def collect_meetings(queue: Path, upcoming_path: Path | None = None, meetings_tsv: Path | None = None) -> list[dict]:
    upcoming_path = upcoming_path or (queue / "state" / "upcoming-meetings.json")
    meetings_tsv = meetings_tsv or (queue / "MEETINGS.tsv")
    rows = load_upcoming(upcoming_path)
    if not rows:
        rows = parse_meetings_tsv(meetings_tsv)
    return rows


def fmt_active_line(row: dict) -> str:
    return "\t".join([
        row.get("join_type") or "",
        row.get("start") or "",
        row.get("end") or "",
        (row.get("title") or "").replace("\t", " "),
        row.get("window_start") or "",
        row.get("window_end") or "",
        row.get("join_url") or "",
        row.get("phone") or "",
        row.get("caller") or "",
    ])


def cmd_classify(args: argparse.Namespace) -> int:
    if args.event_json:
        ev = json.loads(Path(args.event_json).read_text(encoding="utf-8"))
    else:
        ev = json.loads(sys.stdin.read() or "{}")
    print(json.dumps(classify_event(ev, annotation=args.annotation or ""), indent=2))
    return 0


def cmd_active(args: argparse.Namespace) -> int:
    queue = Path(args.queue)
    now = parse_now(args.now or None)
    meetings = collect_meetings(queue, Path(args.upcoming) if args.upcoming else None,
                                Path(args.meetings) if args.meetings else None)
    video = active_windows(meetings, now, video_only=True)
    any_hits = in_window_any(meetings, now)
    if video:
        # Prefer the one that ends last if two video windows overlap.
        best = max(video, key=lambda r: r.get("window_end") or "")
        sys.stdout.write("VIDEO\t" + fmt_active_line(best) + "\n")
        return 0
    if any_hits:
        # Report the current phone/other meeting so the guard can refuse to pause
        # and can end a leftover hold.
        best = max(any_hits, key=lambda r: r.get("window_end") or "")
        sys.stdout.write("NOPAUSE\t" + fmt_active_line(best) + "\n")
        return 0
    return 1


def cmd_build_upcoming(args: argparse.Namespace) -> int:
    queue = Path(args.queue)
    now = parse_now(args.now or None)
    events = []
    if args.events_json:
        data = json.loads(Path(args.events_json).read_text(encoding="utf-8"))
        events = data.get("events", data) if isinstance(data, dict) else data
    tsv_rows = parse_meetings_tsv(Path(args.meetings) if args.meetings else queue / "MEETINGS.tsv")
    meetings = merge_annotations(events, tsv_rows) if events else tsv_rows
    # Keep a compact upcoming window (from 12 hours ago through 14 days out).
    kept = []
    lo = now - dt.timedelta(hours=12)
    hi = now + dt.timedelta(days=14)
    for m in meetings:
        start, end = _as_dt(m.get("start")), _as_dt(m.get("end"))
        if not start or not end:
            continue
        if end < lo or start > hi:
            continue
        kept.append(m)
    kept.sort(key=lambda m: m.get("start") or "")
    dest = Path(args.out) if args.out else queue / "state" / "upcoming-meetings.json"
    if not args.no_write:
        write_upcoming(dest, kept, args.source or "meeting_classify.build-upcoming", now)
    print(json.dumps({"ok": True, "count": len(kept), "path": str(dest)}, indent=2))
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Classify meetings and compute video-only pause windows")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("classify")
    c.add_argument("--event-json")
    c.add_argument("--annotation", default="")
    c.set_defaults(func=cmd_classify)
    a = sub.add_parser("active")
    a.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    a.add_argument("--now", default="")
    a.add_argument("--meetings", default="")
    a.add_argument("--upcoming", default="")
    a.set_defaults(func=cmd_active)
    b = sub.add_parser("build-upcoming")
    b.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    b.add_argument("--now", default="")
    b.add_argument("--events-json", default="")
    b.add_argument("--meetings", default="")
    b.add_argument("--out", default="")
    b.add_argument("--source", default="")
    b.add_argument("--no-write", action="store_true")
    b.set_defaults(func=cmd_build_upcoming)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
