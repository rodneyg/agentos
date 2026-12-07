#!/usr/bin/env python3
"""Zero-AI calendar to MEETINGS.tsv sync (replaces the paused Grok routine meeting-pause-sync-for-the-mini).

Reads state/upcoming-meetings.json (written by calendar_local_sync.py from Google Calendar,
with join_type / pauses_computer already classified). Adds a row to MEETINGS.tsv only for
upcoming video/computer-link meetings that are not already covered. Phone-only calls,
in-person street-address events, all-day events, transparent holds, and personal blocks
are never added (COS-269). If an upcoming active TSV row matches a non-video classified
event, it is commented out, not deleted.

meeting_guard.sh (launchd, every 2 minutes) does the pausing and resuming; this script
never pauses anything itself.

  meeting_pause_sync.py [--dry-run] [--queue Q] [--days 14] [--now ISO]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mini_watch_common import ET, log_event, now_et, queue_root  # noqa: E402

STALE_H = 6.0
MAX_HOURS = 4.0


def parse(value: str) -> dt.datetime:
    d = dt.datetime.fromisoformat(value.strip())
    return d if d.tzinfo else d.replace(tzinfo=ET)


def existing_rows(path: Path):
    rows = []
    if not path.is_file():
        return rows
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not raw.strip() or raw.startswith("#"):
            continue
        parts = raw.split("\t")
        if len(parts) < 3 or parts[0].strip() in ("start_iso", "start"):
            continue
        try:
            rows.append((parse(parts[0]), parse(parts[1]), parts[2].strip(), raw))
        except ValueError:
            continue
    return rows


def load_upcoming(path: Path, now: dt.datetime):
    snap = json.loads(path.read_text(encoding="utf-8"))
    fetched_raw = snap.get("fetched_at")
    if not fetched_raw:
        raise ValueError("missing fetched_at")
    fetched = parse(fetched_raw)
    meetings = []
    for m in snap.get("meetings") or []:
        try:
            s, e = parse(m["start"]), parse(m["end"])
        except (KeyError, ValueError, TypeError):
            continue
        title = " ".join(str(m.get("title") or "").split())
        if not title:
            continue
        meetings.append({
            "start": s,
            "end": e,
            "title": title,
            "join_type": m.get("join_type") or "other",
            "pauses_computer": bool(m.get("pauses_computer")),
            "join_url": m.get("join_url") or None,
        })
    return fetched, meetings


def is_video(m: dict) -> bool:
    return bool(m.get("pauses_computer")) or m.get("join_type") == "video"


def overlaps(s: dt.datetime, e: dt.datetime, hs: dt.datetime, he: dt.datetime) -> bool:
    return s < he and hs < e


def title_note(m: dict) -> str:
    title = m["title"]
    url = m.get("join_url")
    if url and url not in title:
        return f"{title} ({url})"
    return title


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(queue_root()))
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--days", type=int, default=14)
    ap.add_argument("--now", default="")
    args = ap.parse_args(argv)
    q = Path(args.queue)
    now = parse(args.now) if args.now else now_et()
    snap_path = q / "state" / "upcoming-meetings.json"
    tsv = q / "MEETINGS.tsv"
    actor = "meeting-pause-sync"
    try:
        fetched, meetings = load_upcoming(snap_path, now)
    except Exception as exc:  # noqa: BLE001
        log_event(q, actor, "skip", f"no usable upcoming-meetings snapshot ({type(exc).__name__})", args.dry_run)
        return 0
    age_h = (now - fetched).total_seconds() / 3600.0
    if age_h > STALE_H:
        log_event(q, actor, "skip", f"upcoming-meetings snapshot stale age_h={age_h:.1f}", args.dry_run)
        return 0
    horizon = now + dt.timedelta(days=args.days)
    have = existing_rows(tsv)
    adds = []
    comments = []  # (raw_line, reason, title)
    covered = [(hs, he) for hs, he, _title, _raw in have]

    upcoming = [m for m in meetings if m["end"] > now and m["start"] <= horizon]
    non_video_upcoming = [m for m in upcoming if not is_video(m)]
    video_upcoming = [
        m for m in upcoming
        if is_video(m) and (m["end"] - m["start"]).total_seconds() <= MAX_HOURS * 3600
    ]

    for hs, he, title, raw in have:
        if he <= now:
            continue
        match = next((m for m in non_video_upcoming if overlaps(hs, he, m["start"], m["end"]) and (
            title.lower() in m["title"].lower() or m["title"].lower() in title.lower()
        )), None)
        if not match:
            continue
        # Keep the row if this same window also covers a video meeting.
        if any(overlaps(hs, he, m["start"], m["end"]) for m in video_upcoming):
            continue
        comments.append((raw, "COS-269 non-video, do not pause the Mini", title))

    comment_raws = {raw for raw, _reason, _title in comments}
    covered = [(hs, he) for hs, he, _title, raw in have if raw not in comment_raws]
    for m in video_upcoming:
        s, e = m["start"], m["end"]
        if any(overlaps(s, e, hs, he) for hs, he in covered):
            continue
        covered.append((s, e))
        adds.append((s, e, title_note(m)))
    adds.sort()

    if (adds or comments) and not args.dry_run:
        text = tsv.read_text(encoding="utf-8", errors="replace") if tsv.is_file() else ""
        if tsv.is_file():
            bak = tsv.with_name("MEETINGS.tsv.bak-" + now.strftime("%Y%m%d") + "-minisync")
            if not bak.exists():
                shutil.copy2(tsv, bak)
        if comments:
            comment_map = {raw: reason for raw, reason, _title in comments}
            new_lines = []
            for line in text.splitlines():
                reason = comment_map.get(line)
                if reason:
                    new_lines.append(f"# {reason}")
                    new_lines.append("# " + line)
                else:
                    new_lines.append(line)
            text = "\n".join(new_lines)
            if text and not text.endswith("\n"):
                text += "\n"
        if text and not text.endswith("\n"):
            text += "\n"
        for s, e, title in adds:
            text += f"{s.isoformat(timespec='seconds')}\t{e.isoformat(timespec='seconds')}\t{title}\n"
        fd, tmp = tempfile.mkstemp(dir=str(q), prefix=".MEETINGS.", suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, tsv)
    for raw, reason, title in comments:
        print(("WOULD COMMENT " if args.dry_run else "COMMENTED ") + f"{title} ({reason})")
    for s, e, title in adds:
        print(("WOULD ADD " if args.dry_run else "ADDED ") + f"{s.isoformat(timespec='minutes')} {title}")
    log_event(
        q,
        actor,
        "sync",
        f"calendar_age_h={age_h:.1f} existing_rows={len(have)} added={len(adds)} commented={len(comments)}",
        args.dry_run,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
