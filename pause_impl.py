#!/usr/bin/env python3
"""Stop every running screen.sh job in one queue. Used by pause.sh."""
import os, sys, signal, subprocess, pathlib

q, screen_sh, flag, log, stamp = sys.argv[1:6]

def ps_rows():
    out = subprocess.check_output(["ps", "-axo", "pid=,ppid=,stat=,command="], text=True)
    rows = []
    for line in out.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) < 4:
            continue
        rows.append((int(parts[0]), int(parts[1]), parts[2], parts[3]))
    return rows

rows = ps_rows()
by_ppid = {}
info = {}
for pid, ppid, stat, cmd in rows:
    by_ppid.setdefault(ppid, []).append(pid)
    info[pid] = (ppid, stat, cmd)

def descendants(pid):
    found = []
    def walk(p):
        for c in by_ppid.get(p, []):
            found.append(c)
            walk(c)
    walk(pid)
    return found

def is_screen_sh(cmd):
    tokens = cmd.split()
    if len(tokens) < 2:
        return False
    # /bin/bash /path/to/this-queue/screen.sh <task-dir> ...
    if tokens[0].endswith("bash") and tokens[1] == screen_sh:
        return True
    return False

def task_dir_from_cmd(cmd):
    tokens = cmd.split()
    for i, p in enumerate(tokens):
        if p == screen_sh:
            if i + 1 < len(tokens) and not tokens[i + 1].startswith("-"):
                return tokens[i + 1]
    return None

self_pids = {os.getpid(), os.getppid()}
roots = []
for pid, ppid, stat, cmd in rows:
    if pid in self_pids:
        continue
    if is_screen_sh(cmd):
        roots.append(pid)

root_set = set(roots)
for r in list(root_set):
    for d in descendants(r):
        root_set.discard(d)
roots = sorted(root_set)

jobs = []
all_tree = []
for root in roots:
    tree = [root] + descendants(root)
    # Never stop ourselves if a parent/child relationship is surprising.
    tree = [p for p in tree if p not in self_pids]
    cmd = info[root][2]
    task = task_dir_from_cmd(cmd)
    if not task:
        lock = pathlib.Path(q) / "screen.lock" / "task"
        lock_pid = pathlib.Path(q) / "screen.lock" / "pid"
        try:
            if lock_pid.read_text().strip() == str(root):
                task = lock.read_text().strip()
        except FileNotFoundError:
            pass
    jobs.append((root, task, tree, info[root][1]))
    all_tree.extend(tree)

stopped, already, missing = [], [], []
for pid in all_tree:
    stat = info.get(pid, (None, "", ""))[1]
    try:
        os.kill(pid, signal.SIGSTOP)
        if "T" in stat:
            already.append(pid)
        else:
            stopped.append(pid)
    except ProcessLookupError:
        missing.append(pid)
    except PermissionError as e:
        print(f"pause.sh: permission error SIGSTOP {pid}: {e}", file=sys.stderr)

flag_path = pathlib.Path(flag)
# t1830u (Dec 1 2026): PAUSE_SOURCE marks who paused (manual by default; meeting_guard sets
# PAUSE_SOURCE=meeting_guard). A second pause MERGES into an existing PAUSED instead of
# overwriting it: at 3:56 PM ET a manual pause.sh overwrote the meeting pause and lost the
# records of 3 SIGSTOPped claude.sh trees, which then stayed frozen after resume.sh.
source = (os.environ.get("PAUSE_SOURCE") or "manual").strip() or "manual"
reason = ("meeting_guard scheduled meeting hold" if source == "meeting_guard"
          else "Rodney requested pause so he can use the Mini")
prior_meta, prior_blocks, prior_roots = [], [], set()
existed = flag_path.exists()
if existed:
    cur = None
    for raw in flag_path.read_text(errors="replace").splitlines():
        if raw.startswith("pid="):
            cur = [raw]
            prior_blocks.append(cur)
            try:
                prior_roots.add(int(raw.split("=", 1)[1]))
            except ValueError:
                pass
        elif raw.startswith(("task=", "tree=")) and cur is not None:
            cur.append(raw)
        elif raw.startswith("source="):
            prior_meta.append(raw)
        elif raw.startswith("paused_at="):
            prior_meta.append("prior_" + raw)
        elif raw.startswith("reason="):
            prior_meta.append("prior_" + raw)
lines = [f"paused_at={stamp}", f"reason={reason}"]
sources = [m for m in prior_meta if m.startswith("source=")]
if existed and not sources:
    # Legacy PAUSED without a source line: unknown origin, protect it as manual.
    sources.append("source=manual")
if f"source={source}" not in sources:
    sources.append(f"source={source}")
lines += sources + [m for m in prior_meta if not m.startswith("source=")]
for block in prior_blocks:
    lines += block
for root, task, tree, stat in jobs:
    if root in prior_roots:
        continue
    lines.append(f"pid={root}")
    lines.append(f"task={task or ''}")
    lines.append("tree=" + ",".join(str(p) for p in tree))
flag_path.write_text("\n".join(lines) + "\n")

def append_unique(path, line):
    path.parent.mkdir(parents=True, exist_ok=True)
    existing = path.read_text() if path.exists() else ""
    last = existing.strip().splitlines()[-1] if existing.strip() else ""
    if "Paused by Rodney" in last or "paused at" in last.lower():
        return False
    with path.open("a") as f:
        if existing and not existing.endswith("\n"):
            f.write("\n")
        f.write(line + "\n")
    return True

for root, task, tree, stat in jobs:
    if not task:
        continue
    tdir = pathlib.Path(task)
    note = (
        f"- {stamp} — Paused by Rodney. screen.sh pid {root} and its process tree "
        f"were SIGSTOPped. No further items from this job were completed after the "
        f"last checkpoint above. On resume, re-read this file, TASK.md resume notes, "
        f"and the live UI before doing any more work."
    )
    if append_unique(tdir / "CHECKPOINT.md", note):
        print(f"checkpoint updated: {tdir / 'CHECKPOINT.md'}")
    else:
        print(f"checkpoint already had a pause line: {tdir / 'CHECKPOINT.md'}")

print(f"JOBS={len(jobs)}")
print(f"STOPPED={','.join(map(str, stopped))}")
print(f"ALREADY={','.join(map(str, already))}")
print(f"MISSING={','.join(map(str, missing))}")
for root, task, tree, stat in jobs:
    print(f"JOB root={root} task={task} tree={','.join(map(str, tree))}")
