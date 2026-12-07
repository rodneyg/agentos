#!/usr/bin/env python3
"""Progressive overload experiment runner (rules/PROGRESSIVE_OVERLOAD_RULE.md).

Cycle 1 (Dec 4 2026): CLOUD_CAP 6->7 and CLAUDE_CAP 3->4 raised at 19:26 ET.
Run by launchd every 5 minutes (com.exampleowner.agentqueue.overload-cycle1).

  overload_experiment.py init       one time: baseline + state file + pending delegation row
  overload_experiment.py sample     one sample (launchd); also finalizes at window end or early stop
  overload_experiment.py finalize   force the end-of-window summary and logs
  overload_experiment.py selftest   rollback logic test in a temp dir (touches nothing real)

Never deletes files. Never touches Spotlight. Rollback = copy the .bak file back over the cap file.
"""
import csv, datetime as dt, json, os, re, shutil, subprocess, sys, time
from pathlib import Path

QUEUE = Path(os.environ.get("AQ_OVERLOAD_QUEUE") or os.environ.get("AGENT_QUEUE") or Path.home() / "agent-queue")
CYCLE = "cycle1"
STATE_JSON = QUEUE / "state" / f"overload_{CYCLE}.json"
SAMPLES = QUEUE / "state" / f"overload_{CYCLE}.tsv"
SUMMARY = QUEUE / "state" / f"overload_{CYCLE}_summary.md"
EVENTS = QUEUE / "events.log"

# Raised lanes: cap file -> (previous value, backup file, raised value, lane name)
LANES = {
    "cloud":  {"file": "CLOUD_CAP",  "bak": "CLOUD_CAP.bak-20261204-1926",  "prev": 6, "raised": 7},
    "claude": {"file": "CLAUDE_CAP", "bak": "CLAUDE_CAP.bak-20261204-1926", "prev": 3, "raised": 4},
}
# Held lanes (not raised in cycle 1): recorded for context only.
HELD = {"local codex CAP": 16, "BP_CAP": 4, "GEMINI_CAP": 2, "SCREEN": 1, "MEETING_CAP": 4}
PARENT_BASELINE = ("19:23 ET: CPU 34% user 27.5% sys 38.5% idle; load 38.45 on 12 cores; 300 MB unused, 8 GB compressed, "
                   "system free 51%; disk 54 GB free; cloud 6/6; claude 0/3; 10 local codex exec; ticket 1 inbox 1; "
                   "Spotlight (mds/mdworker) about 250% CPU")
WINDOW_END_HHMM = (21, 30)
SAMPLE_MIN = 5

MEM_FREE_FLOOR = 15.0
SWAP_GROWTH_MB = 2048.0
FAIL_MULT = 2.0
FAIL_MIN_FINISHED = 5     # finished tasks in window before a failure rate counts
FAIL_MIN_RATE = 0.25      # and the rate must be at least this, in addition to 2x baseline
FAIL_STATUS = {"FAILED", "MISSING", "MISSING_FOLDER", "timeout"}

COLS = ["ts_et", "elapsed_min", "spotlight_phase", "spotlight_cpu_pct", "cpu_user", "cpu_sys", "cpu_idle",
        "load1", "load5", "mem_free_pct", "swap_used_mb", "swap_growth_mb", "disk_free_gb",
        "headless_run", "headless_cap", "codex_procs", "claude_run", "claude_cap_file", "claude_cap_eff",
        "cloud_run", "cloud_cap", "gemini_run", "gemini_cap", "screen_run", "bp_run", "bp_cap_eff",
        "ready_tickets", "done_ok", "done_fail", "ok_headless", "fail_headless", "ok_claude", "fail_claude",
        "ok_cloud", "fail_cloud", "stall_events", "run_failed_events", "oom_events", "pause_state",
        "harm", "action"]


def now_et():
    return dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M:%S")


def sh(cmd, timeout=60):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout
    except Exception:
        return ""


def read_int(path, default=None):
    try:
        digits = "".join(ch for ch in Path(path).read_text().splitlines()[0] if ch.isdigit())
        return int(digits) if digits else default
    except (OSError, IndexError):
        return default


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (ValueError, OSError):
        return False


def count_pid_dir(name):
    d = QUEUE / name
    n = 0
    if d.is_dir():
        for p in d.glob("*.pid"):
            try:
                if pid_alive(p.read_text().split()[0]):
                    n += 1
            except (OSError, IndexError):
                pass
    return n


def cpu_and_load():
    out = sh(["/usr/bin/top", "-l", "2", "-n", "0", "-s", "1"], 30)
    m = None
    for m in re.finditer(r"CPU usage: ([\d.]+)% user, ([\d.]+)% sys, ([\d.]+)% idle", out):
        pass
    user, sysc, idle = (float(m.group(i)) for i in (1, 2, 3)) if m else (None, None, None)
    l1, l5, _ = os.getloadavg()
    return user, sysc, idle, l1, l5


def mem_free_pct():
    m = re.search(r"free percentage: (\d+)%", sh(["/usr/bin/memory_pressure", "-Q"], 20))
    return float(m.group(1)) if m else None


def swap_used_mb():
    m = re.search(r"used = ([\d.]+)M", sh(["/usr/sbin/sysctl", "-n", "vm.swapusage"], 10))
    return float(m.group(1)) if m else None


def spotlight_cpu():
    tot = 0.0
    for line in sh(["/bin/ps", "-A", "-o", "%cpu=,comm="], 20).splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and re.search(r"/(mds|mds_stores|mdworker|mdworker_shared|corespotlightd)\b|Spotlight", parts[1]):
            try:
                tot += float(parts[0])
            except ValueError:
                pass
    return round(tot, 1)


def lane_counts():
    """Running counts per lane. Uses capacity_view for headless/gemini/cloud/screen, pid dirs for claude."""
    out = {"headless_run": None, "headless_cap": None, "gemini_run": None, "gemini_cap": None,
           "screen_run": None, "cloud_run": None, "cloud_cap": None}
    try:
        j = json.loads(sh([sys.executable, str(QUEUE / "tools" / "capacity_view.py"), "--queue", str(QUEUE), "--json"], 60))
        for a in j.get("agents", []):
            n = a.get("agent")
            if n == "codex":
                out["headless_run"] = a.get("live")
            elif n == "gemini":
                out["gemini_run"], out["gemini_cap"] = a.get("live"), a.get("slots")
            elif n == "cloud":
                out["cloud_run"], out["cloud_cap"] = a.get("live"), a.get("slots")
            elif n == "screen":
                out["screen_run"] = a.get("live")
    except Exception:
        pass
    if out["cloud_run"] is None:
        out["cloud_run"] = count_pid_dir("cloud")
    if out["cloud_cap"] is None:
        out["cloud_cap"] = read_int(QUEUE / "CLOUD_CAP", 6)
    out["claude_run"] = count_pid_dir("claude")
    out["claude_cap_file"] = read_int(QUEUE / "CLAUDE_CAP")
    try:
        sys.path.insert(0, str(QUEUE / "tools"))
        import claude_machine_guard as cmg
        out["claude_cap_eff"] = int(cmg.effective_cap(QUEUE))
    except Exception:
        out["claude_cap_eff"] = None
    cs = {}
    try:
        for line in (QUEUE / "dispatch" / "capacity.state").read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                cs[k] = v
    except OSError:
        pass
    out["headless_cap"] = cs.get("HEADLESS_CAP")
    out["bp_cap_eff"] = cs.get("BP_EFFECTIVE_CAP")
    bp = QUEUE / "bp-slots"
    n = 0
    if bp.is_dir():
        for e in bp.iterdir():
            try:
                if pid_alive((e / "pid").read_text().split()[0]):
                    n += 1
            except (OSError, IndexError):
                pass
    out["bp_run"] = n
    return out


def codex_procs():
    return len([l for l in sh(["/usr/bin/pgrep", "-f", "codex exec"], 10).splitlines() if l.strip()])


def ready_tickets():
    d = QUEUE / "ready"
    try:
        return sum(1 for p in d.iterdir() if p.is_dir())
    except OSError:
        return None


def parse_ts(s):
    try:
        return dt.datetime.fromisoformat(s).timestamp()
    except ValueError:
        return None


def outcomes_between(t0, t1):
    """Finished tickets with end time in (t0, t1], by lane. Lane comes from the ticket folder LANE file."""
    ledger_dirs = {}
    try:
        with (QUEUE / "dispatch" / "launched.tsv").open() as f:
            lines = f.readlines()[-3000:]
        for row in csv.reader(lines, delimiter="\t"):
            if len(row) >= 2:
                ledger_dirs[row[0]] = row[1]
    except OSError:
        pass
    res = {}
    try:
        with (QUEUE / "dispatch" / "outcomes.tsv").open() as f:
            lines = f.readlines()[-3000:]
    except OSError:
        return res
    for row in csv.reader(lines, delimiter="\t"):
        if len(row) < 7:
            continue
        end = parse_ts(row[2])
        if end is None or not (t0 < end <= t1):
            continue
        d = ledger_dirs.get(row[0])
        lane = "headless"
        if d:
            try:
                lane = (Path(d) / "LANE").read_text().strip().lower() or "headless"
            except OSError:
                pass
        if row[3] in ("DEFERRED", "DEFERRED_QUOTA", "YIELDED"):
            continue  # not a finished attempt
        bad = row[3] in FAIL_STATUS or row[6] == "FAIL"
        r = res.setdefault(lane, {"ok": 0, "fail": 0})
        r["fail" if bad else "ok"] += 1
    return res


def events_since(pos):
    """Return (new_pos, stall_events, run_failed_events, claude_or_codex_exit_failures)."""
    stall = failed = 0
    try:
        size = EVENTS.stat().st_size
        if pos is None or pos > size:
            pos = size
        with EVENTS.open("rb") as f:
            f.seek(pos)
            data = f.read(size - pos).decode("utf-8", "replace")
        for line in data.splitlines():
            if "ALERT-STALL" in line:
                stall += 1
            m = re.search(r"\bpass\b.*\bstalled=(\d+) dead=(\d+)|\bpass\b.*\bdead=(\d+) stalled=(\d+)", line)
            if m and "\twatchdog\tpass\t" in line:
                s = re.search(r"stalled=(\d+)", line)
                d = re.search(r"dead=(\d+)", line)
                if (s and int(s.group(1)) > 0) or (d and int(d.group(1)) > 0):
                    stall += 1
            if "RUN_FAILED" in line and "attempt-recorded" in line:
                failed += 1
        return size, stall, failed
    except OSError:
        return pos, 0, 0


def stall_flag_changed(t0):
    try:
        return (QUEUE / "ALERT-STALL.flag").stat().st_mtime > t0
    except OSError:
        return False


def oom_events(minutes, t0):
    n = 0
    pred = ('process == "kernel" AND (eventMessage CONTAINS[c] "jetsam" OR eventMessage CONTAINS[c] "memorystatus" '
            'OR eventMessage CONTAINS[c] "low swap" OR eventMessage CONTAINS[c] "out of memory")')
    out = sh(["/usr/bin/log", "show", "--last", f"{minutes}m", "--style", "compact", "--predicate", pred], 90)
    for line in out.splitlines():
        low = line.lower()
        if "idle" in low or low.startswith("timestamp"):
            continue
        if re.search(r"(kill|exceed|low swap|out of memory)", low):
            n += 1
    diag = Path.home() / "Library" / "Logs" / "DiagnosticReports"
    try:
        for p in diag.iterdir():
            if "jetsam" in p.name.lower() and p.stat().st_mtime > t0:
                n += 1
    except OSError:
        pass
    return n


def pause_state():
    for name in ("PAUSED", "MEETING_PAUSE", "MEETING_SCREEN_HOLD"):
        if (QUEUE / name).exists():
            return name
    return ""


def spotlight_landing(t0):
    """First decision_log line after t0 (not ours) that mentions the Spotlight fix. Returns epoch or None."""
    try:
        with (QUEUE / "state" / "decision_log.tsv").open() as f:
            for row in csv.reader(f, delimiter="\t"):
                if len(row) < 3 or "overload" in (row[1] + row[2]).lower() or "progressive" in row[2].lower():
                    continue
                if not re.search(r"spotlight|mdutil|metadata_never_index", " ".join(row[:4]), re.I):
                    continue
                m = re.match(r"(\d{4}-\d{2}-\d{2} \d{2}:\d{2})", row[0])
                if m:
                    ts = dt.datetime.strptime(m.group(1), "%Y-%m-%d %H:%M").astimezone().timestamp()
                    if ts >= t0 - 60:
                        return ts
    except OSError:
        pass
    return None


def load_state():
    return json.loads(STATE_JSON.read_text())


def save_state(st):
    tmp = STATE_JSON.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1))
    tmp.replace(STATE_JSON)


def decision_log(decision, why, undo):
    path = QUEUE / "state" / "decision_log.tsv"
    line = "\t".join([dt.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M"), "Mini (overload experiment)",
                      decision, why, undo]).replace("\n", " ") + "\n"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT)
    try:
        os.write(fd, line.encode())
    finally:
        os.close(fd)


def deleg(*args):
    r = subprocess.run([sys.executable, str(QUEUE / "tools" / "delegation_log.py"), "--queue", str(QUEUE), *args],
                       capture_output=True, text=True, timeout=60)
    return r.returncode, (r.stdout + r.stderr).strip()


def clean(s):
    """No em or en dashes, no tabs or newlines (delegation log rules)."""
    return re.sub(r"[\u2013\u2014]", "-", s).replace("\t", " ").replace("\n", " ")


# ---------------------------------------------------------------- harm and rollback
def evaluate_harm(s, st):
    """Return list of (scope, reason). scope is a lane name or 'global'."""
    harms = []
    if s["mem_free_pct"] is not None and s["mem_free_pct"] < MEM_FREE_FLOOR:
        harms.append(("global", f"memory free {s['mem_free_pct']}% under {MEM_FREE_FLOOR}%"))
    if s["swap_growth_mb"] is not None and s["swap_growth_mb"] > SWAP_GROWTH_MB:
        harms.append(("global", f"swap grew {s['swap_growth_mb']:.0f} MB over baseline (limit {SWAP_GROWTH_MB:.0f})"))
    if s["oom_events"]:
        harms.append(("global", f"{s['oom_events']} OOM or jetsam kill event(s)"))
    if s["stall_events"]:
        harms.append(("global", f"{s['stall_events']} stall alert(s)"))
    cum = st.get("cum_outcomes", {})
    for lane in LANES:
        c = cum.get(lane, {"ok": 0, "fail": 0})
        tot = c["ok"] + c["fail"]
        if tot >= FAIL_MIN_FINISHED:
            rate = c["fail"] / tot
            base = st["baseline"]["fail_rate"].get(lane, st["baseline"]["fail_rate"].get("_all", 0.0))
            if rate >= FAIL_MIN_RATE and rate > FAIL_MULT * base:
                harms.append((lane, f"{lane} failure rate {rate:.0%} ({c['fail']}/{tot}) over {FAIL_MULT:g}x baseline {base:.0%}"))
    return harms


def rollback_lane(lane, reason):
    cfg = LANES[lane]
    cap, bak = QUEUE / cfg["file"], QUEUE / cfg["bak"]
    if not bak.exists():
        return False, f"backup {bak.name} missing"
    cur = cap.read_text() if cap.exists() else ""
    if cur.strip().splitlines()[:1] == bak.read_text().strip().splitlines()[:1]:
        return False, "already at previous value"
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    if cap.exists():
        shutil.copy2(cap, QUEUE / f"{cfg['file']}.rolledback-{stamp}")
    shutil.copy2(bak, cap)
    decision_log(f"Progressive overload cycle 1 AUTO ROLLBACK: {cfg['file']} {cfg['raised']} -> {cfg['prev']}",
                 clean(reason), f"cp {cfg['file']}.rolledback-{stamp} {cfg['file']} to re-apply the raised value")
    return True, f"restored {cfg['file']} to {cfg['prev']}"


def apply_rollbacks(harms, s, st):
    actions = []
    for scope, reason in harms:
        targets = []
        if scope in LANES:
            targets = [scope]
        else:  # global harm: only lanes actually using the extra headroom are attributable
            for lane, cfg in LANES.items():
                running = s.get(f"{lane}_run") or 0
                if running > cfg["prev"] and lane not in st["rolled_back"]:
                    targets.append(lane)
            if not targets:
                actions.append(f"no rollback: {reason} but no raised lane is above its previous cap")
        for lane in targets:
            if lane in st["rolled_back"]:
                continue
            ok, msg = rollback_lane(lane, reason)
            if ok:
                st["rolled_back"][lane] = {"at": now_et(), "reason": clean(reason)}
            actions.append(f"{lane}: {msg} ({reason})")
    return actions


# ---------------------------------------------------------------- commands
def cmd_init():
    if STATE_JSON.exists():
        print("already initialised", STATE_JSON)
        return
    t = time.time()
    end = dt.datetime.now().astimezone().replace(hour=WINDOW_END_HHMM[0], minute=WINDOW_END_HHMM[1], second=0, microsecond=0).timestamp()
    t_change = dt.datetime.now().astimezone().replace(hour=19, minute=26, second=0, microsecond=0).timestamp()
    pre = outcomes_between(t_change - 3 * 3600, t_change)
    fr, allok, allfail = {}, 0, 0
    for lane, c in pre.items():
        tot = c["ok"] + c["fail"]
        fr[lane] = c["fail"] / tot if tot else 0.0
        allok += c["ok"]; allfail += c["fail"]
    fr["_all"] = allfail / (allok + allfail) if allok + allfail else 0.0
    pre_rate_per_h = {lane: (c["ok"] + c["fail"]) / 3.0 for lane, c in pre.items()}
    cpu = cpu_and_load()
    st = {
        "cycle": 1, "start_epoch": t, "start_et": now_et(), "change_epoch": t_change, "end_epoch": end,
        "end_et": dt.datetime.fromtimestamp(end).strftime("%Y-%m-%d %H:%M"),
        "lanes": LANES, "held_lanes": HELD, "parent_baseline_1923": PARENT_BASELINE,
        "baseline": {"swap_used_mb": swap_used_mb(), "mem_free_pct": mem_free_pct(), "cpu_idle": cpu[2],
                     "load1": cpu[3], "disk_free_gb": round(shutil.disk_usage(str(QUEUE)).free / 1e9, 1),
                     "spotlight_cpu_pct": spotlight_cpu(), "fail_rate": fr,
                     "pre_outcomes_3h": pre, "pre_finished_per_hour": pre_rate_per_h},
        "events_pos": EVENTS.stat().st_size if EVENTS.exists() else 0,
        "last_sample_epoch": t, "last_oom_check_epoch": t, "cum_outcomes": {}, "rolled_back": {},
        "spotlight_epoch": None, "samples": 0, "done": False, "pending_delegation_id": None,
    }
    code, out = deleg("add", "--task", "Progressive overload cycle 1",
                      "--task-type", "ops/capacity", "--bot", "Mini", "--tool", "tools/overload_experiment.py via launchd",
                      "--delegated-by", "Chief of Staff (Rodney voice call Dec 4 2026 7:28 PM ET)",
                      "--evidence", "state/overload_cycle1.tsv; rules/PROGRESSIVE_OVERLOAD_RULE.md; cap backups *.bak-20261204-1926",
                      "--learned", "Cycle 1 started. 2 hour window until 21:30 ET: CLOUD_CAP 6 to 7, CLAUDE_CAP 3 to 4, auto rollback armed.")
    m = re.search(r"D-\d{4}", out)
    st["pending_delegation_id"] = m.group(0) if m else None
    st["delegation_add_output"] = out
    save_state(st)
    decision_log("Progressive overload cycle 1 started: observe CLOUD_CAP 6 to 7 and CLAUDE_CAP 3 to 4 until 21:30 ET",
                 "Rodney voice call Dec 4 7:28 PM ET: formal experiment with auto rollback; Spotlight indexing is a confounder, fix tracked separately",
                 "rollback is automatic on harm; manual: cp CLOUD_CAP.bak-20261204-1926 CLOUD_CAP and cp CLAUDE_CAP.bak-20261204-1926 CLAUDE_CAP")
    print("init ok", st["pending_delegation_id"], out)


def cmd_sample(force_final=False):
    if not STATE_JSON.exists():
        print("not initialised")
        return
    st = load_state()
    if st.get("done"):
        return
    t = time.time()
    first = not SAMPLES.exists()
    if st["spotlight_epoch"] is None:
        st["spotlight_epoch"] = spotlight_landing(st["start_epoch"])
    user, sysc, idle, l1, l5 = cpu_and_load()
    mem = mem_free_pct()
    swap = swap_used_mb()
    lanes = lane_counts()
    out = outcomes_between(st["last_sample_epoch"], t)
    for lane, c in out.items():
        cum = st["cum_outcomes"].setdefault(lane, {"ok": 0, "fail": 0})
        cum["ok"] += c["ok"]; cum["fail"] += c["fail"]
    pos, stall, rfail = events_since(st["events_pos"])
    if stall_flag_changed(st["start_epoch"]) and not st.get("stall_flag_seen"):
        stall += 1
        st["stall_flag_seen"] = True
    mins = max(1, int((t - st["last_oom_check_epoch"]) / 60) + 1)
    oom = oom_events(mins, st["last_oom_check_epoch"])
    s = {
        "ts_et": now_et(), "elapsed_min": round((t - st["start_epoch"]) / 60, 1),
        "spotlight_phase": "post_fix" if st["spotlight_epoch"] and t >= st["spotlight_epoch"] else "pre_fix",
        "spotlight_cpu_pct": spotlight_cpu(), "cpu_user": user, "cpu_sys": sysc, "cpu_idle": idle,
        "load1": round(l1, 2), "load5": round(l5, 2), "mem_free_pct": mem, "swap_used_mb": swap,
        "swap_growth_mb": round(swap - st["baseline"]["swap_used_mb"], 1) if swap is not None and st["baseline"]["swap_used_mb"] is not None else None,
        "disk_free_gb": round(shutil.disk_usage(str(QUEUE)).free / 1e9, 1),
        **lanes, "codex_procs": codex_procs(), "ready_tickets": ready_tickets(),
        "done_ok": sum(c["ok"] for c in out.values()), "done_fail": sum(c["fail"] for c in out.values()),
        "ok_headless": out.get("headless", {}).get("ok", 0), "fail_headless": out.get("headless", {}).get("fail", 0),
        "ok_claude": out.get("claude", {}).get("ok", 0), "fail_claude": out.get("claude", {}).get("fail", 0),
        "ok_cloud": out.get("cloud", {}).get("ok", 0), "fail_cloud": out.get("cloud", {}).get("fail", 0),
        "stall_events": stall, "run_failed_events": rfail, "oom_events": oom, "pause_state": pause_state(),
        "harm": "", "action": "",
    }
    # cap drift note (someone else changed a raised cap)
    notes = []
    for lane, cfg in LANES.items():
        cur = read_int(QUEUE / cfg["file"])
        want = cfg["prev"] if lane in st["rolled_back"] else cfg["raised"]
        if cur != want:
            notes.append(f"cap drift {cfg['file']}={cur} expected {want}")
    harms = evaluate_harm(s, st)
    if harms and s["mem_free_pct"] is not None and s["mem_free_pct"] < MEM_FREE_FLOOR and len(harms) == 1:
        time.sleep(20)  # confirm a lone memory reading before acting
        again = mem_free_pct()
        if again is not None and again >= MEM_FREE_FLOOR:
            harms = []
            notes.append(f"memory reading {mem}% cleared on recheck ({again}%)")
            s["mem_free_pct"] = again
    if harms:
        s["harm"] = " | ".join(f"{sc}: {r}" for sc, r in harms)
        acts = apply_rollbacks(harms, s, st)
        notes += acts
    s["action"] = clean(" | ".join(notes))
    s["harm"] = clean(s["harm"])
    SAMPLES.parent.mkdir(exist_ok=True)
    with SAMPLES.open("a", newline="") as f:
        w = csv.writer(f, delimiter="\t", lineterminator="\n")
        if first:
            w.writerow(COLS)
        w.writerow(["" if s.get(c) is None else s.get(c) for c in COLS])
    st["events_pos"], st["last_sample_epoch"], st["last_oom_check_epoch"] = pos, t, t
    st["samples"] += 1
    stop = None
    if s["pause_state"]:
        stop = f"early stop: {s['pause_state']} present"
    elif t >= st["end_epoch"] - 60:
        stop = "window complete"
    elif force_final:
        stop = "forced finalize"
    save_state(st)
    if stop:
        finalize(st, stop)


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def stats(rows, col):
    v = [num(r[col]) for r in rows if num(r[col]) is not None]
    return (min(v), sum(v) / len(v), max(v)) if v else (None, None, None)


def fmt(x, d=1):
    return "n/a" if x is None else f"{x:.{d}f}"


def finalize(st, reason):
    with SAMPLES.open() as f:
        rows = list(csv.DictReader(f, delimiter="\t"))
    n = len(rows)
    first, last = rows[0], rows[-1]
    b = st["baseline"]
    hours = max(0.01, (st["last_sample_epoch"] - st["start_epoch"]) / 3600)
    cum = st["cum_outcomes"]
    fin = {k: v["ok"] + v["fail"] for k, v in cum.items()}
    tot_ok = sum(v["ok"] for v in cum.values()); tot_fail = sum(v["fail"] for v in cum.values())
    pre_ph = sum(b["pre_finished_per_hour"].values())
    win_ph = (tot_ok + tot_fail) / hours
    pre_fr = b["fail_rate"].get("_all", 0.0)
    win_fr = tot_fail / (tot_ok + tot_fail) if tot_ok + tot_fail else 0.0
    idle = stats(rows, "cpu_idle"); load = stats(rows, "load1"); mem = stats(rows, "mem_free_pct")
    swp = stats(rows, "swap_growth_mb"); sp = stats(rows, "spotlight_cpu_pct")
    cl = stats(rows, "cloud_run"); cd = stats(rows, "claude_run"); hl = stats(rows, "headless_run")
    stalls = sum(int(float(r["stall_events"] or 0)) for r in rows)
    rfails = sum(int(float(r["run_failed_events"] or 0)) for r in rows)
    ooms = sum(int(float(r["oom_events"] or 0)) for r in rows)
    eff_lt = sum(1 for r in rows if num(r["claude_cap_eff"]) is not None and num(r["claude_cap_file"]) is not None and num(r["claude_cap_eff"]) < num(r["claude_cap_file"]))
    # The decision log line can be written after the time it states, so recompute the phase by timestamp.
    def _is_post(r):
        if not st["spotlight_epoch"]:
            return False
        return dt.datetime.strptime(r["ts_et"], "%Y-%m-%d %H:%M:%S").astimezone().timestamp() >= st["spotlight_epoch"]
    pre_rows = [r for r in rows if not _is_post(r)]
    post_rows = [r for r in rows if _is_post(r)]
    rb = st["rolled_back"]
    harm_rows = [r for r in rows if r["harm"]]

    def phase(rs):
        if not rs:
            return "no samples"
        return f"{len(rs)} samples, idle {fmt(sum(num(r['cpu_idle']) for r in rs if num(r['cpu_idle']) is not None)/len(rs))}%, load1 {fmt(sum(num(r['load1']) for r in rs)/len(rs))}, spotlight {fmt(sum(num(r['spotlight_cpu_pct']) for r in rs)/len(rs))}% CPU"

    # verdict
    pos, neg = [], []
    if not harm_rows and not rb:
        pos.append("No lane needed a rollback and no harm trigger fired (memory, swap, stall, OOM, failure rate).")
    if rb:
        for lane, info in rb.items():
            neg.append(f"{lane} rolled back at {info['at']}: {info['reason']}")
    if ooms == 0:
        pos.append("No OOM or jetsam kills.")
    else:
        neg.append(f"{ooms} OOM or jetsam kill events.")
    if stalls:
        neg.append(f"{stalls} stall or dead-job signals.")
    if mem[0] is not None and mem[0] >= MEM_FREE_FLOOR:
        pos.append(f"Memory free stayed at {fmt(mem[0],0)} to {fmt(mem[2],0)}% (floor {MEM_FREE_FLOOR:g}%).")
    if swp[2] is not None:
        (pos if swp[2] <= SWAP_GROWTH_MB else neg).append(f"Swap growth peaked at {fmt(swp[2],0)} MB (limit {SWAP_GROWTH_MB:.0f}).")
    if cl[2] is not None:
        used_extra = cl[2] > LANES["cloud"]["prev"]
        (pos if used_extra else neg).append(
            f"Cloud lane peaked at {fmt(cl[2],0)} running vs cap 7 (old cap 6): " + ("the extra slot was used." if used_extra else "the extra slot was never used, so the raise changed nothing; the cloud queue, not the cap, is the limit."))
    if cd[2] is not None:
        used_extra = cd[2] > LANES["claude"]["prev"]
        (pos if used_extra else neg).append(
            f"Claude lane peaked at {fmt(cd[2],0)} running vs file cap 4 (old 3); effective cap was below the file cap in {eff_lt} of {n} samples because claude_machine_guard clamps under machine strain" + ("." if used_extra else ", and the extra slot was never used."))
    if win_ph >= pre_ph * 1.1:
        pos.append(f"Finished tickets {fmt(win_ph)}/h in the window vs {fmt(pre_ph)}/h in the 3 h before.")
    else:
        neg.append(f"Throughput did not rise: {fmt(win_ph)}/h finished vs {fmt(pre_ph)}/h in the 3 h before.")
    (pos if win_fr <= max(pre_fr * FAIL_MULT, 0.1) else neg).append(f"Failure rate {win_fr:.0%} in the window vs {pre_fr:.0%} baseline.")
    helped = (cl[2] is not None and cl[2] > LANES["cloud"]["prev"]) or (cd[2] is not None and cd[2] > LANES["claude"]["prev"]) or win_ph >= pre_ph * 1.1
    if rb:
        verdict = "PARTIAL: harm detected and auto rollback fired"
    elif helped and not harm_rows:
        verdict = "WORKED: higher use of the raised lanes with no harm"
    elif not harm_rows:
        verdict = "SAFE BUT NO EFFECT: no harm, but the raised lanes did not use their extra capacity (queue and machine strain are the limit, not the caps)"
    else:
        verdict = "MIXED: harm signals seen without rollback; see samples"

    # cycle 2
    rec = []
    load_ok = sum(1 for r in rows[-6:] if num(r["load1"]) is not None and num(r["load1"]) < 24)
    late_load = fmt(sum(num(r["load1"]) for r in rows[-6:]) / max(1, len(rows[-6:])))
    if not rb and load_ok >= max(1, len(rows[-6:]) // 2 + 1):
        rec.append(f"Local codex CAP 16 to 19 (+3, about 20%; CAP_MAX is 20, base CAP is the constant CAP=16 in dispatch_pass.py so this is a code edit with backup). Load1 was under 24 in {load_ok} of the last {len(rows[-6:])} samples (mean {late_load}).")
    else:
        rec.append(f"Hold local codex CAP at 16: load1 was under 24 in only {load_ok} of the last {len(rows[-6:])} samples (mean {late_load}). Raise to 19 once load1 stays under 24 for 30 minutes.")
    if cl[2] is not None and cl[2] >= LANES["cloud"]["raised"] and "cloud" not in rb:
        rec.append("Cloud 7 to 8 (+1): the raised slot was filled, so demand exists. Step in +1 or +2, not 20% jumps.")
    elif "cloud" not in rb:
        rec.append("Cloud: do not raise again. Fix supply first (feeder, eligible tickets); the cap was not binding.")
    if eff_lt > n // 2:
        rec.append("Claude: do not raise CLAUDE_CAP again. claude_machine_guard clamps the effective cap to 2 under strain, so cycle 2 should target machine load (Spotlight, local codex procs) rather than the file value.")
    elif cd[2] is not None and cd[2] >= LANES["claude"]["raised"] and "claude" not in rb:
        rec.append("Claude 4 to 5 (+1) if the effective cap was 4 and the lane was full.")
    else:
        rec.append("Claude: hold at 4; the lane never filled, so feed it work before raising.")
    rec.append("Gemini 2 and BP_CAP 4: keep (20% rounds to +0 or +1; BP is already strained-throttled by the dispatcher).")
    rec.append("Run cycle 2 only after the Spotlight fix has been in place at least 2 hours, so Spotlight is no longer a confounder.")

    sp_note = (f"Spotlight fix landed (decision log) at {dt.datetime.fromtimestamp(st['spotlight_epoch']).strftime('%H:%M')} ET. "
               f"Before: {phase(pre_rows)}. After: {phase(post_rows)}." if st["spotlight_epoch"]
               else "The Spotlight fix did not land in the decision log during the window, so all samples are pre_fix and Spotlight remained a confounder.")

    md = f"""# Progressive overload cycle 1 summary
Window: {st['start_et']} to {last['ts_et']} ET ({n} samples, {fmt(hours,2)} h). Ended: {reason}.
Change: CLOUD_CAP 6 to 7 and CLAUDE_CAP 3 to 4 at 19:26 ET. Held: {', '.join(f'{k} {v}' for k, v in HELD.items())}.
Verdict: {verdict}

## Before and after
| Metric | Baseline | Window min / mean / max |
|---|---|---|
| CPU idle % | {fmt(b['cpu_idle'])} at start (19:23 parent reading 38.5) | {fmt(idle[0])} / {fmt(idle[1])} / {fmt(idle[2])} |
| Load 1 min | {fmt(b['load1'])} at start (19:23 reading 38.45) | {fmt(load[0])} / {fmt(load[1])} / {fmt(load[2])} |
| Memory free % | {fmt(b['mem_free_pct'],0)} | {fmt(mem[0],0)} / {fmt(mem[1],0)} / {fmt(mem[2],0)} |
| Swap growth MB | 0 (used {fmt(b['swap_used_mb'],0)}) | {fmt(swp[0],0)} / {fmt(swp[1],0)} / {fmt(swp[2],0)} |
| Spotlight CPU % | {fmt(b['spotlight_cpu_pct'])} | {fmt(sp[0])} / {fmt(sp[1])} / {fmt(sp[2])} |
| Cloud running (cap 7, was 6) | 0 to 6 | {fmt(cl[0],0)} / {fmt(cl[1])} / {fmt(cl[2],0)} |
| Claude running (file cap 4, was 3) | 0 | {fmt(cd[0],0)} / {fmt(cd[1])} / {fmt(cd[2],0)} |
| Headless codex running | 6 | {fmt(hl[0],0)} / {fmt(hl[1])} / {fmt(hl[2],0)} |
| Finished tickets per hour | {fmt(pre_ph)} (3 h before) | {fmt(win_ph)} ({tot_ok} ok, {tot_fail} failed; by lane {json.dumps(fin)}) |
| Failure rate | {pre_fr:.0%} | {win_fr:.0%} |
Stall or dead signals {stalls}; RUN_FAILED events {rfails}; OOM or jetsam {ooms}; rollbacks {len(rb)}.

## Spotlight confounder
{sp_note}

## Positives
""" + "\n".join(f"- {x}" for x in pos) + "\n\n## Negatives\n" + ("\n".join(f"- {x}" for x in neg) or "- none") + "\n\n## Recommendation for cycle 2\n" + "\n".join(f"- {x}" for x in rec) + "\n"
    SUMMARY.write_text(md)

    st["done"] = True
    st["verdict"] = verdict
    save_state(st)

    outcome = "success" if verdict.startswith("WORKED") else "partial"
    learned = clean(f"{verdict}. Positives: " + " ".join(pos) + " Negatives: " + (" ".join(neg) or "none") +
                    " Cycle 2: " + " ".join(rec) + f" {sp_note} Full report state/overload_cycle1_summary.md.")
    args = ["update", st["pending_delegation_id"] or "", "--outcome", outcome, "--learned", learned,
            "--evidence", "state/overload_cycle1.tsv, state/overload_cycle1_summary.md, decision_log.tsv"]
    if outcome == "partial":
        args += ["--failure-reason", clean("; ".join(neg)[:600] or verdict)]
    if st["pending_delegation_id"]:
        code, o = deleg(*args)
        st["delegation_update"] = o[:300]
        if code != 0:
            deleg("add", "--task", "Progressive overload cycle 1", "--task-type", "ops/capacity", "--bot", "Mini",
                  "--tool", "tools/overload_experiment.py via launchd", "--delegated-by", "Chief of Staff", "--learned", learned,
                  "--evidence", "state/overload_cycle1_summary.md")
    decision_log(f"Progressive overload cycle 1 finished: {verdict}",
                 clean(f"{reason}; see state/overload_cycle1_summary.md. Next: " + rec[0]),
                 "Caps stay at current values unless rolled back; manual revert cp CLOUD_CAP.bak-20261204-1926 CLOUD_CAP, same for CLAUDE_CAP")
    save_state(st)
    # stop launchd job (plist file is kept)
    subprocess.run(["/bin/launchctl", "bootout", f"gui/{os.getuid()}/com.exampleowner.agentqueue.overload-cycle1"],
                   capture_output=True)
    print(md)


def cmd_selftest():
    import tempfile
    global QUEUE, STATE_JSON, SAMPLES
    tmp = Path(tempfile.mkdtemp(prefix="overload-selftest-"))
    (tmp / "state").mkdir()
    for lane, cfg in LANES.items():
        (tmp / cfg["file"]).write_text(f"{cfg['raised']}\n")
        (tmp / cfg["bak"]).write_text(f"{cfg['prev']}\n")
    (tmp / "state" / "decision_log.tsv").write_text("date_et\tbot\tdecision\twhy\tundo\n")
    QUEUE = tmp
    st = {"baseline": {"fail_rate": {"cloud": 0.05, "_all": 0.05}}, "cum_outcomes": {"cloud": {"ok": 2, "fail": 4}}, "rolled_back": {}}
    s = {"mem_free_pct": 40, "swap_growth_mb": 100, "oom_events": 0, "stall_events": 0, "cloud_run": 5, "claude_run": 2}
    h = evaluate_harm(s, st)
    assert h and h[0][0] == "cloud", h
    acts = apply_rollbacks(h, s, st)
    assert (tmp / "CLOUD_CAP").read_text().strip() == "6", acts
    assert (tmp / "CLAUDE_CAP").read_text().strip() == "4"
    # global harm: memory low, claude running 5 > prev 3 -> claude rolled back; cloud already rolled back
    s2 = {"mem_free_pct": 10, "swap_growth_mb": 3000, "oom_events": 1, "stall_events": 1, "cloud_run": 3, "claude_run": 5}
    st2 = {"baseline": {"fail_rate": {"_all": 0.05}}, "cum_outcomes": {}, "rolled_back": st["rolled_back"]}
    h2 = evaluate_harm(s2, st2)
    assert len(h2) == 4, h2
    apply_rollbacks(h2, s2, st2)
    assert (tmp / "CLAUDE_CAP").read_text().strip() == "3"
    # global harm with no raised lane above prev cap: no rollback
    (tmp / "CLAUDE_CAP").write_text("4\n")
    st3 = {"baseline": {"fail_rate": {"_all": 0.05}}, "cum_outcomes": {}, "rolled_back": {}}
    s3 = dict(s2, claude_run=1, cloud_run=1)
    a3 = apply_rollbacks(evaluate_harm(s3, st3), s3, st3)
    assert (tmp / "CLAUDE_CAP").read_text().strip() == "4" and a3
    print("selftest ok", tmp, "\n".join((tmp / "state" / "decision_log.tsv").read_text().splitlines()[1:]))


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "sample"
    {"init": cmd_init, "sample": cmd_sample, "finalize": lambda: cmd_sample(True), "selftest": cmd_selftest}[cmd]()
