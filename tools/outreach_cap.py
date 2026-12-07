#!/usr/bin/env python3
"""Configurable daily cap for economic outreach (Rodney t1153u-t1155u: the old fixed 25 was self-imposed).
Order: env OUTREACH_DAILY_CAP, then state/outreach-cap.json {"cap": N}, then DEFAULT_CAP.
Ceiling HARD_CEILING keeps one Gmail account inside safe limits (Gmail allows 500 recipients/day; cold mail is
kept well below that for sender reputation)."""
import json
import os
from pathlib import Path

DEFAULT_CAP = 80
HARD_CEILING = 150


def daily_cap(queue=None) -> int:
    q = Path(queue or os.environ.get("AQ_ROOT") or Path(__file__).resolve().parent.parent)
    val = os.environ.get("OUTREACH_DAILY_CAP")
    if not val:
        try:
            val = json.loads((q / "state" / "outreach-cap.json").read_text()).get("cap")
        except Exception:
            val = None
    try:
        n = int(val)
    except (TypeError, ValueError):
        n = DEFAULT_CAP
    return max(1, min(n, HARD_CEILING))
