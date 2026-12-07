#!/usr/bin/env python3
"""Append a coverage reading to state/coverage_readings.tsv every N seconds (read-only, no Grok).

  python3 tools/coverage_sampler.py --interval 120 --count 45
Columns: time_et, coverage_h (measured minutes / 60 / cap), measured_min, eligible_tasks (ready +
next-queue, not HOLD or RESULT), est_min_eligible, live_jobs, outbox_pending, discovery_events_15m.
"""
import argparse, datetime as dt, os, sys, time
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))
Q = Path(os.environ.get("AQ_ROOT") or TOOLS.parent)


def reading(q=Q):
    import overnight_topup as ot
    import google_outbox as go
    now = ot.now_et()
    mins, n = ot.staged_minutes(q, now)
    cap = ot.lane_capacity(q, None)
    est = 0
    for root in (q / "ready", q / "next-queue"):
        if root.is_dir():
            for f in root.iterdir():
                if f.is_dir() and f.name.startswith(("T-", "OS-")) and not (f / "HOLD").exists() and not (f / "RESULT.md").exists():
                    try:
                        est += int((f / "ESTIMATE_MIN").read_text().strip() or 0)
                    except (OSError, ValueError):
                        pass
    live = 0
    try:
        import capacity_guardian as cg
        snap = cg.snapshot(q)
        live = sum(int((v or {}).get("live") or 0) for v in (snap.get("lanes") or {}).values() if isinstance(v, dict))
    except Exception:
        pass
    disc = 0
    try:
        cutoff = (dt.datetime.now() - dt.timedelta(minutes=15)).strftime("%Y-%m-%d %H:%M:%S")
        for line in (q / "events.log").read_text(errors="replace").splitlines()[-4000:]:
            if line[:19] >= cutoff and ("overnight-topup-staged" in line or "headless-guard-generated" in line):
                disc += 1
    except OSError:
        pass
    return [now.strftime("%Y-%m-%d %H:%M:%S ET"), f"{ot.coverage_hours(mins, cap):.3f}", str(int(mins)), str(n), str(est), str(live), str(len(go.pending(q))), str(disc)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--interval", type=int, default=120)
    ap.add_argument("--count", type=int, default=1)
    a = ap.parse_args()
    path = Q / "state" / "coverage_readings.tsv"
    path.parent.mkdir(exist_ok=True)
    if not path.exists():
        path.write_text("time_et\tcoverage_h\tmeasured_min\teligible_tasks\test_min_eligible\tlive_jobs\toutbox_pending\tstaged_last_15m\n")
    for i in range(a.count):
        with path.open("a") as fh:
            fh.write("\t".join(reading()) + "\n")
        if i + 1 < a.count:
            time.sleep(a.interval)


if __name__ == "__main__":
    main()
