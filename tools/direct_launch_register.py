#!/usr/bin/env python3
"""Register a lane runner that was started outside the dispatcher (t1669u, Nov 27 2026).

Jobs ran headless.sh by hand. The dispatcher never knew about it, so no ledger row, no
dispatch-launched line, no VERIFY.sh run, no VERIFIED.md and no attempts.tsv row. Every lane runner
(headless, claude, gemini, screen, cloud, browser-parallel, handoff, outreach) now calls this first:

  direct_launch_register.py <task-dir> <runner-name> <pid>

If the dispatcher already launched this runner (ledger row with this pid, a live ledger row for the same
folder, a claimed marker for this attempt key, or CLOUD_PARENT / BP_LANE set) it does nothing. Otherwise it
writes the claimed marker, the dispatch/launched.tsv row and the events.log dispatch-launched line, exactly
like dispatch_pass.launch(). The dispatcher's own verify() pass then waits for the pid to exit and runs the
same finish() path: VERIFY.sh, VERIFIED.md, attempts.tsv, outcomes.tsv, requeue. Never blocks the runner.
"""
from __future__ import annotations
import csv, datetime as dt, os, re, sys
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
ID = re.compile(r"^(T-\d+)")


def _alive(pid) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def _ledger_rows(path: Path, last: int = 4000):
    if not path.is_file():
        return []
    with path.open(newline="", errors="replace") as f:
        rows = list(csv.reader(f, delimiter="\t"))
    return rows[-last:]


def register(queue, task_dir, runner, pid, env=None):
    env = os.environ if env is None else env
    queue = Path(queue)
    task = Path(os.path.realpath(task_dir))
    if env.get("CLOUD_PARENT") == "1" or env.get("BP_LANE") == "1":
        return "skipped: parent lane already registered"
    m = ID.match(task.name)
    if not m:
        return "skipped: folder has no T-id"
    state = queue / "dispatch"
    ledger = state / "launched.tsv"
    rows = _ledger_rows(ledger)
    for r in rows:
        if len(r) >= 4 and os.path.realpath(r[1]) == str(task) and (str(r[3]) == str(pid) or _alive(r[3])):
            return "skipped: dispatcher launch"
    key = m.group(1)
    try:
        sys.path.insert(0, str(queue / "tools"))
        import attempts
        key = attempts.attempt_key(key, task)
    except Exception:
        pass
    claimed = state / "claimed" / key
    if claimed.exists():
        return "skipped: claimed marker exists for " + key
    claimed.parent.mkdir(parents=True, exist_ok=True)
    claimed.mkdir()
    try:
        import control_guard
        control_guard.record(claimed, task)
    except Exception:
        pass
    launched = dt.datetime.now().astimezone().isoformat(timespec="seconds")
    with ledger.open("a", newline="") as f:
        csv.writer(f, delimiter="\t", lineterminator="\n").writerow([key, str(task), launched, str(pid)])
        f.flush(); os.fsync(f.fileno())
    ts = dt.datetime.now(ET).strftime("%Y-%m-%d %H:%M:%S ET")
    with (queue / "events.log").open("a") as f:
        f.write(f"{ts}\t{key}\tdispatch-launched\t{task.name} pid={pid} at={launched} runner={runner} direct launch registered by runner; dispatcher verify and finish will close it\n")
    return "registered " + key


def main(argv):
    if len(argv) < 4:
        print("usage: direct_launch_register.py TASKDIR RUNNER PID", file=sys.stderr)
        return 2
    queue = os.environ.get("AGENT_QUEUE") or str(Path.home() / "agent-queue")
    try:
        print(register(queue, argv[1], argv[2], argv[3]))
    except Exception as e:  # never block a runner
        print(f"direct_launch_register error: {type(e).__name__}: {e}", file=sys.stderr)
    # t1807u Reflexion: every lane runner calls this before it builds its prompt, so this is the one point that
    # also covers direct launches (claude.sh, handoffs, outreach) the dispatcher's launch() never sees.
    # Idempotent: the TASK.md section is replaced, metrics are deduped by key. Never blocks the runner.
    try:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import postmortem
        hits = postmortem.preaction(argv[1], queue=queue)
        if hits:
            print("lessons retrieved: " + ",".join(str(h.get("id")) for h in hits))
    except Exception as e:  # noqa: BLE001
        print(f"preaction error: {type(e).__name__}: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
