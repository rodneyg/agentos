#!/usr/bin/env python3
"""Per-process disk write accounting without sudo (proc_pid_rusage ri_diskio_byteswritten).
Usage: disk_writers.py [--top N]            cumulative bytes written per live process
       disk_writers.py --watch SECS [--top N]  delta over an interval
       disk_writers.py --daemon              sample every 60s, log to state/disk-writers.jsonl;
                                             snapshot top dirs when free disk drops >5 GiB in a sample
"""
import ctypes, ctypes.util, os, sys, time, json, subprocess, shutil
libc = ctypes.CDLL(ctypes.util.find_library("c"))
class RU(ctypes.Structure):
    _fields_ = [("uuid", ctypes.c_uint8*16)] + [(n, ctypes.c_uint64) for n in (
        "user_time","system_time","pkg_idle_wkups","interrupt_wkups","pageins","wired_size",
        "resident_size","phys_footprint","proc_start_abstime","proc_exit_abstime",
        "child_user_time","child_system_time","child_pkg_idle_wkups","child_interrupt_wkups",
        "child_pageins","child_elapsed_abstime","diskio_bytesread","diskio_byteswritten")]
def pids():
    n = libc.proc_listallpids(None, 0)
    buf = (ctypes.c_int * (n*2))()
    n = libc.proc_listallpids(buf, ctypes.sizeof(buf))
    return [p for p in buf[:n] if p > 0]
def name(pid):
    b = ctypes.create_string_buffer(4096)
    if libc.proc_pidpath(pid, b, 4096) > 0: return b.value.decode(errors="replace")
    return "?"
def sample():
    out = {}
    for p in pids():
        r = RU()
        if libc.proc_pid_rusage(p, 2, ctypes.byref(r)) == 0:
            out[p] = r.diskio_byteswritten
    return out
def free_gib():
    return shutil.disk_usage("/System/Volumes/Data").free/2**30
def top(d, n): return sorted(d.items(), key=lambda kv: -kv[1])[:n]
def fmt(rows):
    return [{"pid": p, "gib": round(b/2**30, 3), "path": name(p)} for p, b in rows]
args = sys.argv[1:]
N = int(args[args.index("--top")+1]) if "--top" in args else 15
if "--watch" in args:
    secs = float(args[args.index("--watch")+1]); f0 = free_gib(); a = sample(); time.sleep(secs); b = sample()
    d = {p: b[p]-a.get(p, 0) for p in b}
    print(json.dumps({"interval_s": secs, "free_gib_before": round(f0,2), "free_gib_after": round(free_gib(),2), "top_writers": fmt(top(d, N))}, indent=1))
elif "--daemon" in args:
    log = os.path.expanduser("~/agent-queue/state/disk-writers.jsonl")
    a = sample(); f0 = free_gib()
    while True:
        time.sleep(60); b = sample(); f1 = free_gib()
        d = {p: b[p]-a.get(p, 0) for p in b}
        rec = {"ts": time.strftime("%Y-%m-%d %H:%M:%S"), "free_gib": round(f1,2), "drop_gib": round(f0-f1,2), "top_writers": fmt(top(d, 5))}
        if f0 - f1 > 5:
            rec["spike"] = True
            try: rec["tmp_du"] = subprocess.run("du -sk ~/T-* /private/tmp/* $TMPDIR* ~/Library/Caches/* ~/.colima/_lima/_disks/colima/datadisk 2>/dev/null | sort -nr | head -15", shell=True, capture_output=True, text=True, timeout=50).stdout
            except Exception as e: rec["tmp_du"] = str(e)
        with open(log, "a") as fh: fh.write(json.dumps(rec)+"\n")
        # keep log bounded (~2 MB)
        try:
            if os.path.getsize(log) > 2_000_000:
                lines = open(log).readlines()[-3000:]; open(log, "w").writelines(lines)
        except Exception: pass
        a, f0 = b, f1
else:
    print(json.dumps({"free_gib": round(free_gib(),2), "cumulative_top_writers": fmt(top(sample(), N))}, indent=1))
