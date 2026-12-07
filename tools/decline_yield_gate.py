#!/usr/bin/env python3
"""Zero-yield gate for supply-decline themes (PM-098, Nov 25 2026 9:2x PM ET overnight preflight).

Problem: 10 of 15 EMPTY finishes between 21:03 and 21:18 ET were econ-decline job-discovery rounds. Each one
really screened hundreds to thousands of ATS requisitions and found zero qualifying roles (today: 6 VERIFIED of
62+ job-discovery rounds). The generators (claude_feed DECLINE_THEMES and headless_guard supply-decline
templates) kept minting new rounds of that exhausted theme, so Codex slots produced verified zeros.

Rule: a decline theme with at least MIN_N terminal attempts in the last HOURS and a VERIFIED share at or below
MAX_OK_RATE is skipped by the generators until its yield recovers (the window rolls). At most half the themes
can be gated at once, so the gate can never starve the queue. Disable with DECLINE_YIELD_GATE=0. Zero model calls.
"""
from __future__ import annotations

import csv
import datetime as dt
import os
from pathlib import Path

TERMINAL = {"VERIFIED", "EMPTY", "VERIFY_FAILED", "RUN_FAILED"}
HOURS = 24
MIN_N = 10
MAX_OK_RATE = 0.15


def theme_stats(queue, keys, hours=HOURS, now=None) -> dict:
    now = now or dt.datetime.now().astimezone()
    cut = now - dt.timedelta(hours=hours)
    stats = {k: [0, 0] for k in keys}
    path = Path(queue) / "dispatch" / "attempts.tsv"
    try:
        fh = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return stats
    with fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            stage = row.get("stage") or ""
            if stage not in TERMINAL:
                continue
            try:
                started = dt.datetime.fromisoformat(row.get("started") or "")
            except ValueError:
                continue
            if started.tzinfo is None:
                started = started.astimezone()
            if started < cut or started > now:
                continue
            name = (row.get("folder") or "").rstrip("/").rsplit("/", 1)[-1]
            if "econ-decline" not in name:
                continue
            for k in keys:
                if f"-{k}-" in name:
                    stats[k][0] += 1
                    if stage == "VERIFIED":
                        stats[k][1] += 1
    return stats


def zero_yield_keys(queue, keys, hours=HOURS, min_n=MIN_N, max_ok_rate=MAX_OK_RATE, now=None) -> set:
    if os.environ.get("DECLINE_YIELD_GATE") == "0" or queue is None:
        return set()
    keys = list(dict.fromkeys(keys))
    stats = theme_stats(queue, keys, hours=hours, now=now)
    low = [(ok / n, k) for k, (n, ok) in stats.items() if n >= min_n and ok / n <= max_ok_rate]
    low.sort()
    return {k for _rate, k in low[: max(len(keys) // 2, 0)]}


def gated(kind: str, zero: set) -> bool:
    return any(kind == k or kind.endswith("-" + k) for k in zero)


# t1760u: econ-scout dated slices were 28.6% of Monday's STAGE-touched tickets and
# mostly EMPTY. The decline gate above only counted econ-decline folders, so scout
# themes kept minting. After MIN_SCOUT empty-heavy attempts in HOURS, skip that theme.
MIN_SCOUT = 2
MAX_SCOUT_OK_RATE = 0.15
SCOUT_PREFIX = "econ-scout-"


def _folder_name(row: dict) -> str:
    return (row.get("folder") or "").rstrip("/").rsplit("/", 1)[-1]


def scout_theme_of(name: str) -> str:
    """Return the scout theme key from a folder or slug, or ''."""
    base = (name or "").rstrip("/").rsplit("/", 1)[-1]
    if SCOUT_PREFIX not in base:
        return ""
    rest = base[base.index(SCOUT_PREFIX) + len(SCOUT_PREFIX):]
    # slugs: econ-scout-<theme>-consult-leads-slice-YYYYMMDD[-sNN]
    marker = "-consult-leads-slice-"
    if marker in rest:
        return rest.split(marker, 1)[0]
    # older standing slugs: econ-scout-<theme>-...
    for suffix in ("-consult-leads", "-buyer-leads", "-qualify", "-roles-qualify"):
        if rest.endswith(suffix) or suffix in rest:
            return rest.split(suffix, 1)[0]
    return rest.split("-slice-", 1)[0]


def scout_theme_stats(queue, keys, hours=HOURS, now=None) -> dict:
    now = now or dt.datetime.now().astimezone()
    cut = now - dt.timedelta(hours=hours)
    keys = list(keys)
    stats = {k: [0, 0] for k in keys}
    recent = {k: [] for k in keys}  # (started, stage) newest last
    path = Path(queue) / "dispatch" / "attempts.tsv"
    try:
        fh = path.open(encoding="utf-8", errors="replace")
    except OSError:
        return stats
    with fh:
        for row in csv.DictReader(fh, delimiter="\t"):
            stage = row.get("stage") or ""
            if stage not in TERMINAL:
                continue
            try:
                started = dt.datetime.fromisoformat(row.get("started") or "")
            except ValueError:
                continue
            if started.tzinfo is None:
                started = started.astimezone()
            if started < cut or started > now:
                continue
            theme = scout_theme_of(_folder_name(row))
            if theme and theme in stats:
                stats[theme][0] += 1
                if stage == "VERIFIED":
                    stats[theme][1] += 1
                recent[theme].append((started, stage))
    stats["_recent"] = recent
    return stats


SCOUT_MISS_STREAK = 2
SCOUT_MISS_HOURS = 8


def scout_zero_yield_keys(queue, keys, hours=HOURS, min_n=MIN_SCOUT, max_ok_rate=MAX_SCOUT_OK_RATE, now=None) -> set:
    """Themes with enough recent terminal scout attempts and a low VERIFIED share.

    Also backs off a theme when its last SCOUT_MISS_STREAK attempts in
    SCOUT_MISS_HOURS were not VERIFIED, so a 30-minute refill does not mint
    s01/s02 after back-to-back empty completions. Unlike the decline gate, this
    may gate every exhausted scout theme. Disable with DECLINE_YIELD_GATE=0.
    """
    if os.environ.get("DECLINE_YIELD_GATE") == "0" or queue is None:
        return set()
    keys = list(dict.fromkeys(keys))
    now = now or dt.datetime.now().astimezone()
    stats = scout_theme_stats(queue, keys, hours=hours, now=now)
    recent = stats.pop("_recent", {})
    gated = {k for k, (n, ok) in stats.items() if n >= min_n and (ok / n) <= max_ok_rate}
    miss_cut = now - dt.timedelta(hours=SCOUT_MISS_HOURS)
    for k, evs in recent.items():
        evs = [(ts, st) for ts, st in evs if ts >= miss_cut]
        evs.sort()
        tail = evs[-SCOUT_MISS_STREAK:]
        if len(tail) >= SCOUT_MISS_STREAK and all(st != "VERIFIED" for _ts, st in tail):
            gated.add(k)
    _count_prevented(queue, gated, now)
    return gated


def _count_prevented(queue, gated, now) -> None:
    """t1774u behavior 7: each theme the gate stops is a prevented repeat of the zero-result scouting
    incident (PM lesson 'repeated zero-result scouting'). Counted once per theme per day. Never raises."""
    if not gated or os.environ.get("PM_LEARNING_METRICS") == "0":
        return
    try:
        import sys as _sys
        _sys.path.insert(0, str(Path(__file__).resolve().parent))
        import postmortem
        day = now.strftime("%Y-%m-%d")
        for k in sorted(gated):
            postmortem.bump_metric("prevented_recurrences", key=f"scout-gate:{k}:{day}",
                                   detail=f"scout theme {k} gated (zero-yield / miss streak)", queue=queue)
    except Exception:
        pass


if __name__ == "__main__":
    import sys
    q = Path(sys.argv[1]) if len(sys.argv) > 1 else Path.home() / "agent-queue"
    ks = sys.argv[2:] or ["job-discovery", "funding-news-careers", "lead-discovery", "conversion-analysis"]
    for k, (n, ok) in theme_stats(q, ks).items():
        print(f"{k}\tterminal={n}\tverified={ok}")
    print("gated:", sorted(zero_yield_keys(q, ks)))
