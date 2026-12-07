#!/usr/bin/env python3
"""Controlled Reflexion trial on the production dispatcher (Rodney t1809u, Dec 1 2026).

Harmless tickets (write one proof file; no network, browser, sends or purchases) run through the real
dispatch -> runner -> VERIFY.sh -> verify_gate -> attempts -> postmortem loop. One ticket carries an injected,
documented fault: its VERIFY.sh fails whenever it runs on the lane named in DRILL_FAULT_LANE, the way a real
approach fails under one agent and works under another. Nothing else is simulated.

  reflexion_drill.py stage seed      claude lane, no fault: gives the task family one verified outcome on Claude
  reflexion_drill.py stage recover   headless lane, fault on headless: attempts 1-2 fail identically, attempts.py
                                     must change strategy (lane) on its own and attempt 3 must verify
  reflexion_drill.py stage reuse     headless lane, fault on headless: the lesson learned from `recover` must be
                                     retrieved before acting and route attempt 1 to the proven lane
  reflexion_drill.py status          drill tickets, their lanes, stages and events
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

Q = Path(os.environ.get("AQ_ROOT") or (Path.home() / "agent-queue"))
APPROVAL = ("Approved by: Example Owner (t1809u, Dec 1 2026: exercise safe, controlled failures through the actual "
            "production routing and recovery paths; standing authority to fix learning/recovery gaps)")
VERIFY = """#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
test -f RESULT.md
head -1 RESULT.md | grep -qE '^STATUS: (SUCCESS|BLOCKED|FAILED)$'
grep -Fxq '## How we verified' RESULT.md
lane=$(head -1 LANE 2>/dev/null | tr -d '[:space:]')
if [ -f DRILL_FAULT_LANE ] && [ "$lane" = "$(head -1 DRILL_FAULT_LANE | tr -d '[:space:]')" ]; then
  echo "FAIL controlled Reflexion trial: injected fault for lane $lane (t1809u)"
  exit 1
fi
if ! head -1 RESULT.md | grep -q '^STATUS: SUCCESS$'; then echo "NOT-COMPLETED"; exit 1; fi
test -s evidence/proof.txt
grep -q 'reflexion drill proof' evidence/proof.txt
echo PASS
"""
SLUGS = {"seed": "reflexion-drill-recover-seed", "recover": "reflexion-drill-recover-lane", "reuse": "reflexion-drill-recover-reuse"}


def _tid() -> str:
    r = subprocess.run([sys.executable, str(Q / "tools" / "task_ids.py"), "--allocate", "1"], capture_output=True, text=True, timeout=60)
    m = re.search(r"T-(\d+)", r.stdout)
    if not m:
        raise SystemExit(f"task id allocation failed: {r.stdout} {r.stderr}")
    return f"T-{m.group(1)}"


def stage(kind: str) -> Path:
    tid = _tid()
    d = Q / "ready" / f"{tid}-{SLUGS[kind]}"
    (d / "evidence").mkdir(parents=True)
    (d / "TASK.md").write_text(
        f"# {tid} Reflexion drill ({kind}): controlled failure and recovery trial\n\n"
        f"Board row: {tid} on the Agent Task Board.\n\n"
        "Purpose: prove on the production dispatcher that the Mini retrieves lessons, changes strategy after an identical "
        "failure and completes verified work without escalating (Rodney t1809u, Dec 1 2026).\n\n"
        "Steps:\n1. Write the output of `date` and the line \"reflexion drill proof\" into evidence/proof.txt.\n"
        "2. Write RESULT.md. First line exactly `STATUS: SUCCESS`. Then one line saying evidence/proof.txt was written, "
        "a `## ATTEMPTS` section with one line, and a section headed exactly `## How we verified` naming two checks: "
        "the file exists, and it contains \"reflexion drill proof\".\n\n"
        "Rules: do nothing else. No network, no browser, no sends, no purchases, no Board or sheet edits. "
        "Plain text, no em dashes or en dashes.\n", encoding="utf-8")
    import datetime as _dt
    from zoneinfo import ZoneInfo as _Z
    (d / "APPROVED").write_text(f"{APPROVAL}\nApproved at: {_dt.datetime.now(_Z('America/Detroit')):%Y-%m-%d %H:%M}\nBoard row: {tid}\n", encoding="utf-8")
    lane = "claude" if kind == "seed" else "headless"
    for name, value in (("LANE", lane), ("EFFORT", "low"), ("ESTIMATE_MIN", "5"), ("TIMEOUT_MIN", "15"), ("VALUE", "A")):
        (d / name).write_text(value + "\n", encoding="utf-8")
    if kind == "seed":
        (d / "LANE_PIN").write_text("drill seed must run on claude\n", encoding="utf-8")
        (d / "CLAUDE_ONLY").write_text("drill seed: the trial needs one verified Claude outcome\n", encoding="utf-8")
    else:
        (d / "DRILL_FAULT_LANE").write_text("headless\n", encoding="utf-8")
    (d / "VERIFY.sh").write_text(VERIFY, encoding="utf-8")
    (d / "VERIFY.sh").chmod(0o755)
    try:
        sys.path.insert(0, str(Q / "tools"))
        import grok_budget
        grok_budget.stamp_provenance(d, "reflexion_drill.py controlled trial (t1809u)")
    except Exception:  # noqa: BLE001
        pass
    with (Q / "events.log").open("a", encoding="utf-8") as fh:
        import datetime as dt
        from zoneinfo import ZoneInfo
        fh.write(f"{dt.datetime.now(ZoneInfo('America/Detroit')):%Y-%m-%d %H:%M:%S} ET\t{tid}\treflexion-drill-staged\t{d.name} lane={lane} "
                 f"fault={'none' if kind == 'seed' else 'headless'}\n")
    return d


def status() -> list[dict]:
    out = []
    home = Q.parent
    for base in (Q / "ready", home, Q / "completed", Q / "failed", Q / "needs-attention"):
        if not base.is_dir():
            continue
        for d in base.glob("T-*-reflexion-drill-*"):
            tid = re.match(r"(T-\d+)", d.name).group(1)
            ev = subprocess.run(["grep", "-F", tid, str(Q / "events.log")], capture_output=True, text=True).stdout.splitlines()
            out.append({"folder": str(d), "lane": (d / "LANE").read_text().strip() if (d / "LANE").exists() else "",
                        "events": [l.split("\t", 3)[2] + " " + (l.split("\t", 3)[3][:140] if l.count("\t") >= 3 else "") for l in ev][-14:]})
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("stage")
    s.add_argument("kind", choices=sorted(SLUGS))
    sub.add_parser("status")
    a = ap.parse_args(argv)
    if a.cmd == "stage":
        print(stage(a.kind))
    else:
        print(json.dumps(status(), indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
