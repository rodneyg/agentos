#!/usr/bin/env python3
"""Record that the PLATFORM side checked a channel (Gmail connector, Slack, X, Calendly, calendar invites).

The Mini cannot call the connectors, so a platform routine (or Grok Bot after a live read) runs this once per pass:

  platform_check_record.py --channel x_dms --waiting 0 --oldest-hours 0 --pending-requests 3 \\
      --note "0 conversations active 72 h; requests counted, never opened"
  platform_check_record.py --channel gmail --waiting 2 --oldest-hours 31 --threads-json /path/threads.json

Channels: gmail, slack, x_dms, calendly, calendar_invites.  --threads-json is a list of
{"who": "...", "gist": "...", "wait_h": 12.5, "category": "optional goal category"} for threads awaiting a reply.
Writes state/platform-checks/<channel>.json by writing a new file and renaming it (never edited in place) and appends
state/platform-checks/history.tsv. The scorecard turns a platform channel RED when this record is older than 2x its interval.
Never writes message bodies: who, a short gist and a wait time only. Sends nothing."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
CHANNELS = ("gmail", "slack", "x_dms", "calendly", "calendar_invites")


def record(queue: Path, channel: str, waiting: int, oldest_h: float, note: str = "", threads: list | None = None,
           pending_requests: int | None = None, now: dt.datetime | None = None) -> dict:
    if channel not in CHANNELS:
        raise ValueError("channel must be one of %s" % ", ".join(CHANNELS))
    now = now or dt.datetime.now(ET)
    rec = {"channel": channel, "checked_at_et": now.strftime("%Y-%m-%d %H:%M ET"), "waiting": int(waiting), "oldest_wait_h": float(oldest_h),
           "note": note[:300], "threads": [{"who": str(t.get("who", ""))[:60], "gist": str(t.get("gist", ""))[:100], "wait_h": float(t.get("wait_h", 0)),
                                           "category": t.get("category", "")} for t in (threads or [])][:50]}
    if pending_requests is not None:
        rec["pending_requests_unopened"] = int(pending_requests)
    d = queue / "state" / "platform-checks"
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / ("%s.json.new.%d" % (channel, os.getpid()))
    tmp.write_text(json.dumps(rec, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, d / (channel + ".json"))
    with open(d / "history.tsv", "a", encoding="utf-8") as fh:
        fh.write("%s\t%s\t%d\t%.1f\t%s\n" % (rec["checked_at_et"], channel, rec["waiting"], rec["oldest_wait_h"], rec["note"].replace("\t", " ")))
    return rec


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--channel", required=True, choices=CHANNELS)
    ap.add_argument("--waiting", type=int, default=0)
    ap.add_argument("--oldest-hours", type=float, default=0.0)
    ap.add_argument("--pending-requests", type=int)
    ap.add_argument("--note", default="")
    ap.add_argument("--threads-json")
    a = ap.parse_args(argv)
    threads = json.loads(Path(a.threads_json).read_text()) if a.threads_json else []
    rec = record(Path(a.queue), a.channel, a.waiting or len(threads), a.oldest_hours, a.note, threads, a.pending_requests)
    print("recorded %s at %s" % (rec["channel"], rec["checked_at_et"]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
