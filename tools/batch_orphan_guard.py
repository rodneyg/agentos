#!/usr/bin/env python3
"""Release session-batch members that hold a headless slot but can never run (Dec 5 2026, Rodney t2328u).

Root cause it guards: a requeued ticket kept the BATCH_ID of a finished batch, re-registered as a member, and
waited forever for a .batch_rc no leader would write. 20 of those held all 20 headless slots from ~03:40 to 08:50 ET
Dec 5 while 76+ tickets sat ready and zero Codex processes ran.

An orphan is a live `session_batch.py member <dir>` whose batch already recorded a result for that ticket BEFORE it
registered (or whose batch finished without it) and that has no .batch_rc after GRACE_S. Release = DEFERRED.md
(the dispatcher records DEFERRED and burns no attempt), .batch_rc=75 (the waiting process exits), BATCH_ID renamed
so the next launch runs plain headless or joins a fresh batch. Never kills a process, never deletes a file.

  batch_orphan_guard.py [--dry-run] [--json]
"""
from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
from pathlib import Path

Q = Path(os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
GRACE_S = 300


def _ts(s: str) -> float:
    try:
        return dt.datetime.strptime(str(s).replace(" ET", ""), "%Y-%m-%d %H:%M:%S").timestamp()
    except (ValueError, TypeError):
        return 0.0


def _members():
    out = subprocess.run(["/bin/ps", "-axo", "pid=,etime=,command="], capture_output=True, text=True).stdout
    for line in out.splitlines():
        parts = line.split(None, 2)
        if len(parts) == 3 and "session_batch.py member " in parts[2]:
            d = parts[2].split("session_batch.py member ", 1)[1].strip()
            yield int(parts[0]), Path(d)


def _event(task, ev, detail):
    try:
        with (Q / "events.log").open("a") as f:
            stamp = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S ET")
            f.write(f"{stamp}\t{task}\tev\t{detail}\n".replace("\tev\t", f"\t{ev}\t"))
    except OSError:
        pass


def orphans(q: Path = Q):
    found = []
    for pid, d in _members():
        if (d / ".batch_rc").exists():
            continue
        try:
            bid = (d / "BATCH_ID").read_text().strip()
        except OSError:
            continue
        bd = q / "state" / "batches" / bid
        try:
            st = json.loads((bd / "state.json").read_text())
        except (OSError, ValueError):
            continue
        reg = st.get("registered", {}).get(d.name, {})
        res = st.get("results", {}).get(d.name)
        reg_at = _ts(reg.get("at"))
        if reg.get("pid") not in (pid, str(pid)) or time.time() - reg_at < GRACE_S:
            continue
        why = ""
        if res and _ts(res.get("at")) and _ts(res.get("at")) < reg_at:
            why = f"result rc={res.get('rc')} at {res.get('at')} predates this registration at {reg.get('at')}"
        elif not res and st.get("finished") and _ts(st["finished"]) > reg_at + GRACE_S:
            why = f"batch finished {st['finished']} without running it"
        if why:
            found.append({"pid": pid, "dir": str(d), "bid": bid, "why": why})
    return found


def release(o, q: Path = Q):
    d = Path(o["dir"])
    stamp = dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S ET")
    msg = f"{stamp} orphaned session-batch member released by batch_orphan_guard: {o['bid']}: {o['why']}"
    (d / "DEFERRED.md").write_text(msg + "\n")
    if (d / "BATCH_ID").exists():
        (d / "BATCH_ID").rename(d / f"BATCH_ID.spent-{int(time.time())}")
    tmp = d / ".batch_rc.tmp"
    tmp.write_text("75")
    tmp.replace(d / ".batch_rc")
    _event(d.name, "session-batch-orphan-released", f"pid={o['pid']} {o['bid']}: {o['why']}")


def main(argv=None) -> int:
    a = list(sys.argv[1:] if argv is None else argv)
    found = orphans()
    if "--dry-run" not in a:
        for o in found:
            release(o)
    if "--json" in a:
        print(json.dumps(found, indent=2))
    else:
        print(f"orphans={len(found)} released={0 if '--dry-run' in a else len(found)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
