#!/usr/bin/env python3
"""One-off: if MON-1130-DOCOMOMO-PROPOSAL is not sent by Mon 6:30 AM ET, alert Slack #needs-rodney.

  python3 tools/mon1130_docomomo_deadline_alert.py --dry-run
  python3 tools/mon1130_docomomo_deadline_alert.py

Never sends email. --dry-run prints the Slack command and sanitized text, and does not post.
"""
from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path

AQ = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
sys.path.insert(0, str(AQ / "tools"))
TASK = "MON-1130-DOCOMOMO-PROPOSAL"
CHANNEL = "needs-rodney"


def load_row() -> dict[str, str] | None:
    path = Path(os.environ.get("SEND_QUEUE_PATH") or (AQ / "send-queue.tsv"))
    with path.open(newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f, delimiter="\t"):
            if (row.get("task") or "").strip() == TASK:
                return row
    return None


def message_for(row: dict[str, str] | None) -> str:
    if row is None:
        return (
            "Docomomo US/MN website proposal (MON-1130-DOCOMOMO-PROPOSAL) is missing from the send queue "
            "at the Mon 6:30 AM ET check. RFP closes Tue Dec 1 11:59 PM CST. A Tuesday 6:00/9:00 AM ET "
            "fallback is scheduled. Please confirm the Mac is awake and the Gmail web session is signed in."
        )
    status = (row.get("status") or "").strip()
    send_at = row.get("send_at_et") or "unknown"
    subject = row.get("subject") or "unknown"
    return (
        f"Docomomo US/MN website proposal was not marked sent by Mon 6:30 AM ET. "
        f"Queue status is {status!r}, scheduled {send_at} ET, subject {subject!r}. "
        "RFP closes Tue Dec 1 11:59 PM CST. A Tuesday 6:00 and 9:00 AM ET fallback is scheduled. "
        "Please confirm the Mac stayed awake and the Gmail web session is still signed in."
    )


def already_sent(row: dict[str, str] | None) -> bool:
    if row is None:
        return False
    return (row.get("status") or "").strip().casefold() == "sent"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="Print the Slack command; do not post.")
    parser.add_argument("--queue", default="", help="Override agent-queue root.")
    args = parser.parse_args(argv)
    global AQ
    if args.queue:
        AQ = Path(args.queue)
        sys.path.insert(0, str(AQ / "tools"))
    row = load_row()
    if already_sent(row):
        print("ok already sent; no alert")
        return 0
    text = message_for(row)
    import slack_post
    cleaned = slack_post.sanitize(text)
    cmd = [
        sys.executable,
        str(AQ / "tools" / "slack_post.py"),
        CHANNEL,
        cleaned,
        "--now",
        "--urgent",
    ]
    print("would-run:" if args.dry_run else "running:", " ".join(cmd[:-1] + [repr(cleaned)]))
    if args.dry_run:
        print("dry-run sanitized text:", cleaned)
        return 0
    rc = slack_post.main([CHANNEL, cleaned, "--now", "--urgent"])
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
