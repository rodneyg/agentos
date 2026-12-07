#!/usr/bin/env python3
"""Daily 7:30 AM ET PR refresh (replaces the paused Grok routine daily-pr-refresh). Zero AI.

Reuses tools/pr_sweep.py, the existing rule set that capacity_guardian already runs every tick:
squash-merge green ready PRs one at a time (never --auto), mark finished green drafts ready, hold
reserved and intentional-hold PRs, and stage deduplicated headless fix tickets in ~/agent-queue for red
or conflicted PRs. This wrapper only forces one sweep at 7:30, writes a clear events.log line, and
raises ALERT-PR-REFRESH (no iMessage, no email) if the sweep reports errors.

What a script cannot do (the old routine used a model for it): resolve merge conflicts by hand. Conflicted
PRs become pr_sweep fix tickets for the headless lane instead.

  daily_pr_refresh.py [--dry-run] [--queue Q]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from mini_watch_common import log_event, queue_root  # noqa: E402


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--queue", default=str(queue_root()))
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)
    q = Path(args.queue)
    cmd = ["/usr/bin/python3", str(q / "tools" / "pr_sweep.py"), "--queue", str(q), "--force"]
    if args.dry_run:
        cmd.append("--dry-run")
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=600, cwd=str(q))
    except subprocess.TimeoutExpired:
        log_event(q, "daily-pr-refresh", "error", "pr_sweep timeout 600s", args.dry_run)
        return 1
    try:
        res = json.loads(proc.stdout)
    except ValueError:
        log_event(q, "daily-pr-refresh", "error", f"pr_sweep rc={proc.returncode} unparseable output", args.dry_run)
        return 1

    def n(key):
        return len(res.get(key) or [])

    detail = (f"action={res.get('action')} merged={n('merged')} readied={n('readied')} queued_fixes={n('queued_fixes')} "
              f"held={n('held')} excluded={n('excluded')} waiting={n('waiting')} errors={n('errors')}")
    if res.get("merged"):
        detail += " merged_prs=" + ",".join(res["merged"])
    if res.get("queued_fixes"):
        detail += " fix_tickets_for=" + ",".join(str(x) for x in res["queued_fixes"])
    print(detail)
    log_event(q, "daily-pr-refresh", "sweep", detail, args.dry_run)
    if res.get("errors") and not args.dry_run:
        subprocess.run(
            ["/usr/bin/python3", str(q / "tools" / "raise_alert.py"), "--queue", str(q), "--kind", "PR-REFRESH", "--no-imsg",
             "--reason", f"daily-pr-refresh: pr_sweep reported {n('errors')} error(s); see events.log at the daily-pr-refresh line"],
            capture_output=True, text=True, timeout=60)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
