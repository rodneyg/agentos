#!/usr/bin/env python3
"""Continue process trees recorded by pause.sh. Used by resume.sh."""
import os, sys, signal, subprocess, pathlib

q, screen_sh, flag, log, stamp = sys.argv[1:6]
text = pathlib.Path(flag).read_text()
recorded = []
current_pid = None
current_task = None
current_tree = []
for line in text.splitlines():
    if line.startswith("pid="):
        if current_pid is not None:
            recorded.append((current_pid, current_task, current_tree))
        current_pid = int(line.split("=", 1)[1])
        current_task = None
        current_tree = [current_pid]
    elif line.startswith("task="):
        current_task = line.split("=", 1)[1] or None
    elif line.startswith("tree="):
        raw = line.split("=", 1)[1].strip()
        current_tree = [int(x) for x in raw.split(",") if x]
if current_pid is not None:
    recorded.append((current_pid, current_task, current_tree))

out = subprocess.check_output(["ps", "-axo", "pid=,ppid=,stat=,command="], text=True)
rows = []
by_ppid = {}
info = {}
for line in out.splitlines():
    parts = line.strip().split(None, 3)
    if len(parts) < 4:
        continue
    pid, ppid, stat, cmd = int(parts[0]), int(parts[1]), parts[2], parts[3]
    rows.append((pid, ppid, stat, cmd))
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
    return len(tokens) >= 2 and tokens[0].endswith("bash") and tokens[1] == screen_sh

self_pids = {os.getpid(), os.getppid()}
to_cont = []
for pid, task, tree in recorded:
    to_cont.extend(tree)
for pid, ppid, stat, cmd in rows:
    if pid in self_pids:
        continue
    if is_screen_sh(cmd):
        to_cont.append(pid)
        to_cont.extend(descendants(pid))

seen = set()
ordered = []
for pid in reversed(to_cont):
    if pid in seen or pid in self_pids:
        continue
    seen.add(pid)
    ordered.append(pid)

continued, missing = [], []
for pid in ordered:
    if pid not in info:
        missing.append(pid)
        continue
    try:
        os.kill(pid, signal.SIGCONT)
        continued.append(pid)
    except ProcessLookupError:
        missing.append(pid)
    except PermissionError as e:
        print(f"resume.sh: permission error SIGCONT {pid}: {e}", file=sys.stderr)

print(f"CONTINUED={','.join(map(str, continued))}")
print(f"MISSING={','.join(map(str, missing))}")
for pid, task, tree in recorded:
    print(f"JOB root={pid} task={task} tree={','.join(map(str, tree))}")
