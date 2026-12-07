#!/usr/bin/env python3
"""Measure Chrome pressure so screen.sh / dispatch can defer new browser jobs.

Rodney (Nov 20 2026, 4:47 PM ET): Mini load was high because a ton of Chrome
tabs were up. Heavy means tab count over TAB_CAP (25) or Chrome RSS over
RSS_HEAVY_MB (8 GB), as defined in chrome_reaper.py. When Chrome is heavy this helper asks chrome_reaper.py to clean idle and
duplicate tabs first, then re-measures. Callers should defer new browser
work only if it is still heavy after that pass.

Kept as a wrapper so screen.sh (Nov 20 4:54 PM ET wait hook) keeps working.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import chrome_reaper as cr  # noqa: E402


def chrome_process_count() -> int:
    # Retained for debugging; not used for the heavy decision.
    import subprocess
    try:
        proc = subprocess.run(
            ["pgrep", "-f", "Google Chrome"],
            capture_output=True,
            text=True,
            timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return 0
    return len([ln for ln in (proc.stdout or "").splitlines() if ln.strip()])


def is_heavy(queue=None, metrics=None, relieve=True) -> tuple:
    queue = Path(queue or (Path.home() / "agent-queue"))
    if metrics is None:
        if relieve:
            payload = cr.relieve_if_heavy(queue)
            metrics = payload.get("metrics") or cr.snapshot_metrics(queue)
        else:
            metrics = cr.snapshot_metrics(queue)
    heavy = bool(metrics.get("heavy"))
    return heavy, metrics


def maybe_flag(queue: Path, metrics: dict) -> None:
    cr.write_state(queue, {
        "tabs": metrics.get("tabs", 0),
        "user_tabs": metrics.get("user_tabs", 0),
        "cft_tabs": metrics.get("cft_tabs", 0),
        "renderers": metrics.get("renderers", 0),
        "rss_mb": metrics.get("rss_mb", 0),
        "heavy": bool(metrics.get("heavy")),
    })


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--queue", default=str(Path.home() / "agent-queue"))
    ap.add_argument("--limit", type=int, default=None, help="ignored; caps live in chrome_reaper")
    ap.add_argument("--count", type=int, default=None, help="unused (compat)")
    args = ap.parse_args(argv)
    heavy, metrics = is_heavy(args.queue)
    print(
        f"chrome_tabs={metrics.get('tabs')} cap={cr.TAB_CAP} "
        f"rss_mb={metrics.get('rss_mb')} rss_cap={cr.RSS_HEAVY_MB} "
        f"heavy={int(heavy)}"
    )
    return 0 if not heavy else 1


if __name__ == "__main__":
    raise SystemExit(main())
