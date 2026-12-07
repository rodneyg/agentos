#!/usr/bin/env python3
"""Pass rate of completed tickets from dispatch/outcomes.tsv since a cut.
Completed = final verdict PASS/FAIL/EMPTY/TIMEOUT/BLOCKED/PR_OPEN_UNVERIFIED/YIELD. DEFERRED rows are
re-checks of tickets still waiting (receipt, CI) and are not completions. One row per attempt key (last wins).
Usage: pass_rate_since.py 2026-12-06T10:05 [--first N]"""
import sys, os, collections
cut = sys.argv[1] if len(sys.argv) > 1 else "2026-12-06T10:05"
first = int(sys.argv[sys.argv.index("--first")+1]) if "--first" in sys.argv else None
rows = {}
for line in open(os.path.expanduser("~/agent-queue/dispatch/outcomes.tsv"), encoding="utf-8", errors="replace"):
    r = line.rstrip("\n").split("\t")
    if len(r) < 7 or r[2] < cut:
        continue
    v = r[6].strip().upper()
    if v == "DEFERRED":
        continue
    rows[r[0]] = (r[2], v)
done = sorted(rows.items(), key=lambda kv: kv[1][0])
if first:
    done = done[:first]
c = collections.Counter(v for _, (_, v) in done)
n = len(done); p = c.get("PASS", 0)
print(f"since {cut}: completed={n} PASS={p} rate={(100.0*p/n if n else 0):.1f}% breakdown={dict(c)}")
for k, (t, v) in done[-25:]:
    print(" ", t[:19], v, k)
