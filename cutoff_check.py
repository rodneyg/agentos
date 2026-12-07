#!/usr/bin/env python3
"""Exit 0 if a job may start now, 3 if it must be deferred by the CUTOFF window.
Usage: cutoff_check.py <task-dir>
A job may start after no_start_after only if its estimate fits before hard_end.
Estimate comes from <task-dir>/ESTIMATE_MIN (a number) or a line 'Estimate: N min' in TASK.md; default 30.
Between hard_end and quiet_until nothing may start. After quiet_until normal rules apply.
"""
import sys, re, datetime, pathlib
Q = pathlib.Path.home()/"agent-queue"
cfg = {}
p = Q/"CUTOFF"
if not p.exists():
    sys.exit(0)
for line in p.read_text().splitlines():
    if "=" in line and not line.strip().startswith("#"):
        k, v = line.split("=", 1); cfg[k.strip()] = v.strip()
f = lambda k: datetime.datetime.strptime(cfg[k], "%Y-%m-%d %H:%M")
import os
now = datetime.datetime.strptime(os.environ["CUTOFF_NOW"], "%Y-%m-%d %H:%M") if os.environ.get("CUTOFF_NOW") else datetime.datetime.now()
try:
    nsa, he, qu = f("no_start_after"), f("hard_end"), f("quiet_until")
except (KeyError, ValueError) as error:
    print(f"invalid CUTOFF configuration, refusing task start: {error}", file=sys.stderr)
    sys.exit(2)
d = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else None
est = 30
if d:
    e = d/"ESTIMATE_MIN"
    if e.exists():
        try: est = int(float(e.read_text().strip()))
        except Exception: pass
    elif (d/"TASK.md").exists():
        m = re.search(r"Estimate:\s*(\d+)\s*min", (d/"TASK.md").read_text())
        if m: est = int(m.group(1))
if now >= qu or now < nsa - datetime.timedelta(hours=24):
    sys.exit(0)
if now < nsa:
    # Before the cutoff: allow, but warn if it will run past hard_end.
    if now + datetime.timedelta(minutes=est) > he:
        print(f"defer: estimate {est} min would run past hard_end {cfg['hard_end']}")
        sys.exit(3)
    sys.exit(0)
if now + datetime.timedelta(minutes=est) <= he and now < he:
    sys.exit(0)
print(f"defer: after no_start_after {cfg['no_start_after']} and estimate {est} min does not fit before {cfg['hard_end']}")
sys.exit(3)
