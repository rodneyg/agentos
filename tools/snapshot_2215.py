#!/usr/bin/env python3
"""Write a 10:15 PM ET utilization snapshot for the autonomy proof. No iMessage."""
from __future__ import annotations
import datetime as dt, os, subprocess
from pathlib import Path
ET = dt.timezone(dt.timedelta(hours=-5))
Q = Path("/Users/exampleowner/agent-queue")
out = Q / "reports" / "batch-2215-2026-11-20.md"

def now():
    return dt.datetime.now(tz=ET)

def main():
    when = now()
    lines = [f"# 10:15 PM ET batch check", f"Generated: {when.strftime('%Y-%m-%d %H:%M:%S ET')}", ""]
    ps = subprocess.check_output(["ps","-ax","-o","pid,etime,command"], text=True, errors="replace")
    runners=[]
    for line in ps.splitlines():
        if any(x in line for x in ("/headless.sh","/cloud.sh","/screen.sh","/browser-parallel.sh","/gemini.sh")) and "snapshot_2215" not in line:
            runners.append(line.strip())
    lines.append(f"## Live runners ({len(runners)})")
    lines.extend("- "+r[:240] for r in runners)
    util = Q/"dispatch"/"utilization.csv"
    if util.exists():
        rows=util.read_text().splitlines()
        lines.append("\n## utilization.csv last 8 rows")
        lines.extend(rows[:1]+rows[-8:])
    top=subprocess.check_output(["python3", str(Q/"tools"/"overnight_topup.py"), "--status"], text=True, errors="replace")
    lines.append("\n## coverage\n"+top)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("\n".join(lines)+"\n")
    print("wrote", out)

if __name__ == "__main__":
    main()
