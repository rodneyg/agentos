#!/usr/bin/env python3
"""Self-heal runner (Dec 6 2026, Rodney t2382u: "fix everything that is broken automatically ... build a system and
verify that it fixes broken things").

One pass, every 5 minutes (launchd com.exampleowner.agentqueue.self-heal):
  detect  each failure class in config/self_heal_playbook.json
  repair  the next rung of that class's ladder (retry with backoff, then switch route)
  verify  re-run the same detector (now, or on the next pass for slow signals) and log fixed / not fixed
  escalate only real human gates (sign-ins, deletions beyond temp/log, money, legal): one line in
          state/APPROVAL_STACK.md + one Slack #needs-rodney post, deduped for 24 h. Everything else is routed
          to the code path that owns it, with the evidence that was observed.
Every step is one JSON line in state/self_heal/events-YYYYMMDD.jsonl; state/self_heal/summary.json feeds the
Mission Control Broken section (repair rate = fixed automatically / (fixed + escalated + routed), 24 h).

Builds on, never duplicates: mc_guard.py (Tailscale + serve route), chrome_reaper.py (shared CFT browser on 9460,
leaked browsers), disk_cleanup.py / disk_hygiene.py, self_recovery.py (failed and stalled tickets), the dispatcher /
guardian / watchdog LaunchAgents. Does not edit dispatcher code. Never deletes Rodney's files (only temp, log, and its
own test ballast), never prints secrets, and records evidence instead of guessing causes.

Usage: self_heal.py [--dry-run] [--only a,b] [--no-slack] [--root DIR] [--disk-alarm-gib N] [--simulate CLASS]
                    [--verbose] [--seed-escalations]
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import plistlib
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/Detroit")
HOME = Path.home()
Q = Path(os.environ.get("AQ_ROOT") or HOME / "agent-queue")
SH = Q / "state" / "self_heal"
LA = HOME / "Library" / "LaunchAgents"
UID = os.getuid()
TS = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
PY = "/usr/bin/python3"
# The Tailscale app CLI treats a caller with neither TERM nor SHLVL as a GUI launch and fails with "The Tailscale GUI
# failed to start (CLIError 3)"; verified Dec 6 2026 10:12 ET by bisecting the env (base env fails, +TERM or +SHLVL works).
# launchd gives a python job neither, so set TERM for this process and its children (mc_guard.py).
os.environ.setdefault("TERM", "dumb")
ARGS = None
PB = {}
# ---------------------------------------------------------------- HARD TEST GUARD (Rodney t2384u, Dec 6 2026 10:20 ET)
# A fault-test run (SELF_HEAL_TEST=1, set by tools/self_heal_faulttest.py) may only touch test fixtures: LaunchAgents
# named com.exampleowner.selfheal-test.*, a Mission Control copy on a spare port (never 8799), a test lane folder and
# ballast under agent-queue/tmp/self-heal-test, and a --root copy of the morning-report folder. Tailscale, the CDP
# browser, Rodney's Chrome, running tickets, live alerts, the approval stack and Slack are dry-run or blocked. Every
# mutating helper calls guard(); a violation raises GuardError and nothing runs. In live mode the guard still refuses
# to unload Mission Control, to stop Tailscale, or to touch everyday Google Chrome.
TEST = os.environ.get("SELF_HEAL_TEST") == "1"
TEST_PREFIX = "com.exampleowner.selfheal-test."
TEST_DIR = Q / "tmp" / "self-heal-test"
LIVE_PORTS = {8799, 8798, 9460, 443, 80}
NEVER_UNLOAD = {"com.exampleowner.missioncontrol"}


class GuardError(RuntimeError):
    pass


def guard(action, target):
    t = str(target)
    if TEST:
        ok = False
        if action in ("bootstrap", "bootout", "kickstart"):
            ok = t.startswith(TEST_PREFIX)
        elif action in ("http", "port"):
            ok = int(t) not in LIVE_PORTS
        elif action in ("path-write", "path-delete"):
            ok = os.path.realpath(t).startswith(os.path.realpath(str(TEST_DIR)) + os.sep)
        if not ok:
            raise GuardError("test guard blocked %s on %s (test runs may only touch self-heal test fixtures)" % (action, t))
        return
    if action == "bootout" and t in NEVER_UNLOAD:
        raise GuardError("guard: never unload %s (user-facing)" % t)
    if action in ("tailscale-down", "chrome-everyday"):
        raise GuardError("guard: %s is never allowed" % action)


def test_blocked(what):
    """Live-only repairs (Tailscale, CDP browser, process throttling, self_recovery, alerts, cleanup tools) in test mode."""
    if TEST:
        raise GuardError("test guard: %s is live-only; simulate it with --simulate/--dry-run" % what)

STATE = {}
RUN_ID = ""
SIM_USED = set()


# ------------------------------------------------------------------ basics
def now():
    return time.time()


def et(ts=None):
    return dt.datetime.fromtimestamp(ts if ts is not None else time.time(), ET)


def stamp(ts=None):
    return et(ts).strftime("%Y-%m-%d %H:%M:%S ET")


def run(cmd, t=30, env=None, cwd=None):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=t, env=env, cwd=cwd)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except Exception as e:  # noqa: BLE001
        return 99, "%s: %s" % (type(e).__name__, e)


def log(kind, cls, key, **kw):
    rec = {"ts": stamp(), "epoch": round(now(), 3), "run": RUN_ID, "kind": kind, "cls": cls, "key": key}
    rec.update(kw)
    if ARGS.dry_run:
        rec["dry_run"] = True
    if cls in SIM_USED:
        rec["simulated"] = True
    SH.mkdir(parents=True, exist_ok=True)
    with open(SH / ("events-%s.jsonl" % et().strftime("%Y%m%d")), "a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    if ARGS.verbose:
        print(json.dumps(rec, default=str))


def cfg(cls):
    return (PB.get("classes") or {}).get(cls) or {}


def issue(cls, key, text, evidence, **data):
    return {"cls": cls, "key": key, "text": text, "evidence": str(evidence)[:600], "data": data}


def tail_text(p, n=4000):
    try:
        with open(p, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            f.seek(max(0, size - n))
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


def last_line(p):
    lines = [l for l in tail_text(p, 3000).splitlines() if l.strip()]
    return lines[-1][:300] if lines else ""


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (ValueError, OSError):
        return False


def http_ok(url, t=4):
    try:
        with urllib.request.urlopen(url, timeout=t) as r:
            return r.status == 200, r.read(2000).decode("utf-8", "replace")
    except Exception as e:  # noqa: BLE001
        return False, "%s: %s" % (type(e).__name__, str(e)[:120])


# ------------------------------------------------------------------ launchd helpers
def la_list():
    rc, out = run(["/bin/launchctl", "list"], 15)
    res = {}
    for line in out.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        pid, status, label = parts
        res[label] = (None if pid == "-" else int(pid), int(status) if re.fullmatch(r"-?\d+", status) else 0)
    return res


def plist_path(label):
    if label.startswith(TEST_PREFIX):  # test fixtures never live in ~/Library/LaunchAgents
        return TEST_DIR / "agents" / (label + ".plist")
    return LA / (label + ".plist")


def plist_data(label):
    try:
        with open(plist_path(label), "rb") as f:
            return plistlib.load(f)
    except Exception:  # noqa: BLE001
        return {}


def la_bootstrap(label):
    guard("bootstrap", label)
    return run(["/bin/launchctl", "bootstrap", "gui/%d" % UID, str(plist_path(label))], 20)


def la_bootout(label):
    guard("bootout", label)
    return run(["/bin/launchctl", "bootout", "gui/%d/%s" % (UID, label)], 20)


def la_kick(label, kill=False):
    guard("kickstart", label)
    cmd = ["/bin/launchctl", "kickstart"] + (["-k"] if kill else []) + ["gui/%d/%s" % (UID, label)]
    return run(cmd, 20)


def job_log_evidence(label):
    d = plist_data(label)
    for k in ("StandardErrorPath", "StandardOutPath"):
        p = d.get(k)
        if p and os.path.isfile(p):
            ln = last_line(p)
            if ln:
                return "%s: %s" % (os.path.basename(p), ln)
    return "no log line found (exit status from launchctl only)"


# ------------------------------------------------------------------ events.log heartbeat
def last_events(ids):
    """Latest timestamp per (id, event) pair from the tail of events.log."""
    want = {(a, b) for a, b in ids}
    found = {}
    txt = tail_text((TEST_DIR / "events.log") if TEST else (Q / "events.log"), 6_000_000)
    for line in txt.splitlines():
        p = line.split("\t")
        if len(p) >= 3 and (p[1], p[2]) in want:
            found[(p[1], p[2])] = p[0]
    out = {}
    for k, v in found.items():
        try:
            out[k] = dt.datetime.strptime(v.replace(" ET", ""), "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET).timestamp()
        except ValueError:
            pass
    return out


def events_since(ts, event_pat):
    txt = tail_text((TEST_DIR / "events.log") if TEST else (Q / "events.log"), 800_000)
    hits = []
    for line in txt.splitlines():
        p = line.split("\t")
        if len(p) >= 3 and re.search(event_pat, p[2]):
            try:
                t = dt.datetime.strptime(p[0].replace(" ET", ""), "%Y-%m-%d %H:%M:%S").replace(tzinfo=ET).timestamp()
            except ValueError:
                continue
            if t >= ts - 1:
                hits.append(line[:200])
    return hits


# ================================================================== detectors / repairs
# Each class: det_<cls>() -> [issue]; rep_<cls>(issue, rung) -> (acted: bool, detail: str)


# ---- Mission Control server
MC_LABEL = os.environ.get("SELF_HEAL_MC_LABEL") if TEST else "com.exampleowner.missioncontrol"
MC_PORT = int(os.environ.get("SELF_HEAL_MC_PORT", "0")) if TEST else 8799


def mc_healthy():
    if TEST:
        guard("port", MC_PORT)
        guard("kickstart", MC_LABEL or "")
    ok, body = http_ok("http://127.0.0.1:%d/healthz" % MC_PORT, 4)
    if ok:
        try:
            return json.loads(body).get("ok") is not False, body[:120]
        except ValueError:
            return True, body[:120]
    return False, body


def det_mc_down():
    ok, ev = mc_healthy()
    if ok:
        return []
    time.sleep(3)
    ok, ev = mc_healthy()
    if ok:
        return []
    loaded = MC_LABEL in la_list()
    return [issue("mc_down", "mc_down", "Mission Control page is down", "healthz: %s; launchd loaded=%s" % (ev, loaded), loaded=loaded)]


def rep_mc_down(iss, rung):
    if MC_LABEL not in la_list():
        rc, o = la_bootstrap(MC_LABEL)
        return rc == 0, "launchctl bootstrap rc=%s %s" % (rc, o[:120])
    rc, o = la_kick(MC_LABEL, kill=True)
    return rc == 0, "launchctl kickstart -k rc=%s %s" % (rc, o[:120])


# ---- Tailscale + serve route (repair delegated to mc_guard.py)
def det_tailscale():
    rc, out = run([TS, "status"], 12)
    low = out.lower()
    if rc != 0 or "stopped" in low or "logged out" in low or "needslogin" in low:
        return [issue("tailscale", "tailscale_down", "Tailscale is down, so the iPhone link to Mission Control fails",
                      "tailscale status rc=%s: %s" % (rc, out.splitlines()[0][:160] if out else ""), raw=out[:300])]
    rc2, so = run([TS, "serve", "status"], 12)
    if rc2 != 0 or "127.0.0.1:8799" not in so:
        return [issue("tailscale", "tailscale_serve", "Tailscale serve route for Mission Control is missing",
                      "tailscale serve status rc=%s, 127.0.0.1:8799 present=%s" % (rc2, "127.0.0.1:8799" in so))]
    return []


def rep_tailscale(iss, rung):
    if TEST and "tailscale" not in SIM_USED:
        test_blocked("Tailscale repair")
    cmd = [PY, str(Q / "tools" / "mc_guard.py")] + (["--dry-run"] if ARGS.dry_run or "tailscale" in SIM_USED else [])
    rc, o = run(cmd, 90)
    return rc == 0, "mc_guard.py rc=%s %s" % (rc, o.replace("\n", " | ")[:200])


# ---- core loop LaunchAgents (dispatcher, guardian, watchdog, self-recovery)
def det_core_loop():
    jobs = (cfg("core_loop").get("test_jobs") if TEST else cfg("core_loop").get("jobs")) or {}
    listing = la_list()
    ev_ts = last_events([(j["event_id"], j["event"]) for j in jobs.values() if "event_id" in j])
    out = []
    t = now()
    for name, j in jobs.items():
        label = (TEST_PREFIX + name) if TEST else "com.exampleowner.agentqueue." + name
        if not plist_path(label).is_file():
            continue
        if label not in listing:
            out.append(issue("core_loop", "core:" + name, "The %s background job is not loaded" % name,
                             "launchctl list has no %s" % label, label=label, name=name, unloaded=True))
            continue
        if "file" in j:
            try:
                last = os.path.getmtime(Q / j["file"])
            except OSError:
                last = 0
        else:
            last = ev_ts.get((j["event_id"], j["event"]), 0)
        age = t - last if last else 10 ** 9
        if age > j["max_age_s"]:
            out.append(issue("core_loop", "core:" + name, "The %s background job stopped finishing passes" % name,
                             "last pass %s (%d s ago, limit %d s)" % (stamp(last) if last else "never seen", min(age, 10 ** 7), j["max_age_s"]),
                             label=label, name=name, unloaded=False, last=last))
    return out


def rep_core_loop(iss, rung):
    label = iss["data"]["label"]
    if iss["data"].get("unloaded") or label not in la_list():
        rc, o = la_bootstrap(label)
        return rc == 0, "bootstrap rc=%s %s" % (rc, o[:120])
    if rung == "reload":
        la_bootout(label)
        time.sleep(2)
        rc, o = la_bootstrap(label)
        return rc == 0, "bootout+bootstrap rc=%s %s" % (rc, o[:120])
    rc, o = la_kick(label, kill=True)
    return rc == 0, "kickstart -k rc=%s %s" % (rc, o[:120])


def verify_wait_core_loop(iss, t0, wait):
    """Wait for a fresh pass event (dispatcher passes every 60 s). Slow jobs fall back to next-run verify."""
    name = iss["data"]["name"]
    j = ((cfg("core_loop").get("test_jobs") if TEST else cfg("core_loop").get("jobs")) or {}).get(name) or {}
    if "event_id" not in j:
        return None
    end = t0 + wait
    while now() < end:
        ts = last_events([(j["event_id"], j["event"])]).get((j["event_id"], j["event"]), 0)
        if ts >= t0 - 1:
            return True
        time.sleep(5)
    return None  # not seen yet -> verify next run


# ---- generic LaunchAgents
def _baseline():
    p = SH / "baseline_loaded.json"
    try:
        return set(json.loads(p.read_text()))
    except Exception:  # noqa: BLE001
        return None


def _save_baseline(s):
    if not ARGS.dry_run:
        (SH / "baseline_loaded.json").write_text(json.dumps(sorted(s), indent=0))


def det_launchagent():
    c = cfg("launchagent")
    owned = tuple(c.get("owned_elsewhere") or [])
    verdict = set(c.get("verdict_jobs") or [])
    listing = la_list()
    ours = {l for l in listing if (l.startswith(TEST_PREFIX) if TEST else (l.startswith("com.exampleowner.") and not l.startswith(TEST_PREFIX)))}
    base = _baseline()
    if base is None:
        base = set(ours)
    # protect new jobs from now on; forget jobs whose plist was renamed away on purpose (disabled)
    base = {l for l in (base | ours) if plist_path(l).is_file() and (l.startswith(TEST_PREFIX) == TEST)}
    _save_baseline(base)
    out = []
    for label in sorted(base):
        short = label.replace("com.exampleowner.", "")
        if short in owned:
            continue
        if label not in listing:
            out.append(issue("launchagent", "la-unloaded:" + short, "Background job %s was unloaded" % short,
                             "in baseline, missing from launchctl list", label=label, mode="unloaded"))
            continue
        pid, status = listing[label]
        if pid is not None:
            continue
        ka = plist_data(label).get("KeepAlive")
        if ka is True:
            out.append(issue("launchagent", "la-down:" + short, "Always-on job %s is not running" % short,
                             "KeepAlive job has no pid; last exit %s" % status, label=label, mode="down"))
            continue
        if status not in (0, -9, -15) and not (ka and status in (-9, -15)):
            ev = job_log_evidence(label)
            if short in verdict:
                out.append(issue("launchagent", "la-verdict:" + short, "%s reports a failed check" % short,
                                 "exit %s; %s" % (status, ev), label=label, mode="verdict", status=status, route_now=True))
            else:
                out.append(issue("launchagent", "la-failed:" + short, "Scheduled job %s failed its last run" % short,
                                 "exit %s; %s" % (status, ev), label=label, mode="failed", status=status))
    return out


def rep_launchagent(iss, rung):
    d = iss["data"]
    label, mode = d["label"], d["mode"]
    if mode == "verdict":
        return False, "not restarted: exit 1 is the job's own check verdict, a restart repeats it (route to code/data fix)"
    if mode == "unloaded":
        rc, o = la_bootstrap(label)
        return rc == 0, "bootstrap rc=%s %s" % (rc, o[:120])
    if mode == "failed":
        hist = STATE.setdefault("la_retries", {}).setdefault(label, [])
        hist[:] = [x for x in hist if now() - x < 86400]
        if len(hist) >= int(cfg("launchagent").get("max_retries_24h", 2)):
            return False, "retry cap reached (%d in 24 h)" % len(hist)
        hist.append(now())
    if rung == "reload":
        la_bootout(label)
        time.sleep(2)
        rc, o = la_bootstrap(label)
        if rc == 0 and mode == "failed":
            la_kick(label)
        return rc == 0, "bootout+bootstrap rc=%s %s" % (rc, o[:120])
    rc, o = la_kick(label, kill=(mode == "down"))
    return rc == 0, "kickstart rc=%s %s" % (rc, o[:120])


def verify_wait_launchagent(iss, t0, wait):
    d = iss["data"]
    if d["mode"] != "failed":
        time.sleep(4)
        return None  # plain re-detect
    end = t0 + wait
    while now() < end:
        pid, status = la_list().get(d["label"], (None, None))
        if pid is None and status is not None and now() - t0 > 3:
            return status == 0
        time.sleep(5)
    return None


# ---- CDP browser (shared CFT on 9460)
def det_cdp():
    port = cfg("cdp").get("port", 9460)
    url = "http://127.0.0.1:%d/json/version" % port
    ok, ev = http_ok(url, 4)
    if ok:
        return []
    time.sleep(3)
    ok, ev = http_ok(url, 6)
    if ok:
        return []
    return [issue("cdp", "cdp_down", "Agent browser (CDP %d) is not answering" % port, "GET %s: %s" % (url, ev))]


def rep_cdp(iss, rung):
    if TEST and "cdp" not in SIM_USED:
        test_blocked("CDP browser restart")
    if ARGS.dry_run or "cdp" in SIM_USED:
        return True, "dry-run: would start shared CFT via chrome_reaper._start_shared_cft (profiles/agent-parallel.sh headless)"
    sys.path.insert(0, str(Q / "tools"))
    try:
        import chrome_reaper  # noqa: E402
        n = chrome_reaper._start_shared_cft(Q)
        return bool(n), "chrome_reaper._start_shared_cft started=%s" % n
    except Exception as e:  # noqa: BLE001
        return False, "chrome_reaper start failed: %s" % type(e).__name__


# ---- disk
def free_gib():
    s = os.statvfs("/")
    return s.f_bavail * s.f_frsize / 2 ** 30


def disk_alarm():
    if ARGS.disk_alarm_gib is not None:
        return ARGS.disk_alarm_gib
    try:  # fault tests only: a time-boxed threshold override, so the real disk is never filled to trip the alarm
        o = json.loads((SH / "test_overrides.json").read_text())
        if o.get("disk_alarm_gib") and now() < float(o.get("until", 0)):
            return float(o["disk_alarm_gib"])
    except Exception:  # noqa: BLE001
        pass
    return float(cfg("disk_low").get("alarm_gib", 55))


def det_disk_low():
    f, a = free_gib(), disk_alarm()
    if f >= a:
        return []
    return [issue("disk_low", "disk_low", "Mini disk is low: %.1f GB free" % f, "statvfs / free=%.2f GiB < alarm %.1f" % (f, a), free=f)]


def _rm(p):
    if ARGS.dry_run:
        return 0
    try:
        sz = p.stat().st_size if p.is_file() else sum(x.stat().st_size for x in p.rglob("*") if x.is_file())
    except OSError:
        sz = 0
    if p.is_dir() and not p.is_symlink():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
    return sz


def _truncate_big_logs(limit_mb, keep_mb):
    freed, done = 0, []
    roots = [Q, Q / "tools", Q / "state", Q / "dispatch", HOME / "mission-control" / "logs"]
    for r in roots:
        try:
            ents = list(r.iterdir())
        except OSError:
            continue
        for p in ents:
            if not p.is_file() or not p.name.endswith(".log") or p.name == "events.log":
                continue
            try:
                sz = p.stat().st_size
            except OSError:
                continue
            if sz > limit_mb * 2 ** 20:
                if not ARGS.dry_run:
                    keep = tail_text(p, keep_mb * 2 ** 20)
                    with open(p, "w") as f:  # keep the tail on the same path; writers keep appending
                        f.write(keep)
                freed += sz - keep_mb * 2 ** 20
                done.append("%s %.0fMB" % (p.name, sz / 2 ** 20))
    return freed, done


def rep_disk_low(iss, rung):
    before = free_gib()
    notes = []
    if rung == "safe_cleanup":
        n = 0
        ball = Q / "tmp" / "self-heal-test"
        if ball.is_dir():
            for p in ball.glob("ballast-*"):
                guard("path-delete", p) if TEST else None
                _rm(p)
                n += 1
        notes.append("own test ballast removed=%d" % n)
        if TEST:
            after = free_gib()
            return True, "test: freed %.2f GB (%.1f -> %.1f GB free) by removing ballast only" % (after - before, before, after)
        old = 0
        for p in (Q / "tmp").iterdir() if (Q / "tmp").is_dir() else []:
            if p.name in ("known-good-run", "self-heal-test"):
                continue
            try:
                if now() - p.stat().st_mtime > 48 * 3600:
                    _rm(p)
                    old += 1
            except OSError:
                pass
        notes.append("agent-queue/tmp entries >48h removed=%d" % old)
        for p in Path("/private/tmp").glob("agentos-restore-*"):
            try:
                if p.owner() == os.environ.get("USER", p.owner()) and now() - p.stat().st_mtime > 6 * 3600:
                    _rm(p)
                    notes.append("removed restore scratch %s" % p.name)
            except OSError:
                pass
        c = cfg("disk_low")
        fr, done = _truncate_big_logs(int(c.get("log_truncate_mb", 200)), int(c.get("log_keep_mb", 20)))
        notes.append("big logs trimmed to tail: %s" % (", ".join(done) or "none"))
        if not ARGS.dry_run and free_gib() < disk_alarm():
            rc, o = run([PY, str(Q / "tools" / "disk_cleanup.py")], 600)
            notes.append("disk_cleanup.py rc=%s" % rc)
    else:
        test_blocked("deep disk cleanup")
        if not ARGS.dry_run:
            rc, o = run([PY, str(Q / "tools" / "disk_hygiene.py"), "cron"], 600)
            notes.append("disk_hygiene.py cron rc=%s" % rc)
            rc, o = run([PY, str(Q / "tools" / "disk_writers.py"), "--top", "5"], 60)
            notes.append("top writers: %s" % o.replace("\n", " | ")[:300])
    after = free_gib()
    return True, "freed %.2f GB (%.1f -> %.1f GB free); %s" % (after - before, before, after, "; ".join(notes))


# ---- swap and load
def swap_used_gib():
    rc, out = run(["/usr/sbin/sysctl", "-n", "vm.swapusage"], 5)
    m = re.search(r"used = ([\d.]+)M", out)
    return float(m.group(1)) / 1024 if m else 0.0


def _top_procs(by="pcpu", n=5):
    rc, out = run(["/bin/ps", "-axo", "pid=,pcpu=,rss=,nice=,command="], 10)
    rows = []
    for line in out.splitlines():
        p = line.split(None, 4)
        if len(p) < 5:
            continue
        try:
            rows.append({"pid": int(p[0]), "pcpu": float(p[1]), "rss_mb": int(p[2]) // 1024, "nice": int(p[3]), "cmd": p[4]})
        except ValueError:
            continue
    rows.sort(key=lambda r: -r["pcpu" if by == "pcpu" else "rss_mb"])
    return rows[:n] if n else rows


def _short(cmd):
    first = cmd.split(" --")[0]
    return os.path.basename(first)[:60]


def det_swap_load():
    c = cfg("swap_load")
    l1, l5, l15 = os.getloadavg()
    sw = swap_used_gib()
    out = []
    if l5 > float(c.get("load5_max", 12)):
        top = ", ".join("%s %.0f%%" % (_short(r["cmd"]), r["pcpu"]) for r in _top_procs("pcpu", 4))
        out.append(issue("swap_load", "load_high", "Mini load is high: %.1f (5 min avg)" % l5, "load %.1f/%.1f/%.1f; top CPU: %s" % (l1, l5, l15, top), load5=l5))
    if sw > float(c.get("swap_max_gib", 2.0)):
        top = ", ".join("%s %dMB" % (_short(r["cmd"]), r["rss_mb"]) for r in _top_procs("rss", 4))
        out.append(issue("swap_load", "swap_high", "Mini swap is high: %.1f GB" % sw, "vm.swapusage used=%.2f GiB; top memory: %s" % (sw, top), swap=sw))
    return out


PROTECT = re.compile(r"mission-control/server\.py|Tailscale|/Applications/Grok|WindowServer|/Applications/Google Chrome\.app|self_heal\.py|launchd|kernel_task|loginwindow|Finder")
AGENT = re.compile(r"agent-queue|codex|claude|gemini|antigravity|node |python3?\b|Chrome for Testing")


def rep_swap_load(iss, rung):
    test_blocked("process throttling / browser reaping")
    if rung == "throttle":
        hits = []
        for r in _top_procs("pcpu", 0):
            if r["pcpu"] < 25 or r["nice"] >= 10 or PROTECT.search(r["cmd"]) or not AGENT.search(r["cmd"]):
                continue
            if not ARGS.dry_run:
                run(["/usr/bin/renice", "15", "-p", str(r["pid"])], 5)
                run(["/usr/sbin/taskpolicy", "-b", "-p", str(r["pid"])], 5)
            hits.append("%s(pid %d, %.0f%%)" % (_short(r["cmd"]), r["pid"], r["pcpu"]))
            if len(hits) >= 6:
                break
        return True, "background-throttled agent processes: %s" % (", ".join(hits) or "none above 25% CPU")
    if ARGS.dry_run:
        return True, "dry-run: would run chrome_reaper.py (reaps leaked automation browsers and over-cap tabs)"
    rc, o = run([PY, str(Q / "tools" / "chrome_reaper.py"), "--queue", str(Q)], 240)
    return rc == 0, "chrome_reaper.py rc=%s %s" % (rc, o.replace("\n", " | ")[-200:])


# ---- orphaned lane pid files (runner died before cleanup)
def det_orphaned_pid():
    c = cfg("orphaned_pid")
    out = []
    for lane in (["lane"] if TEST else c.get("lanes") or []):
        d = (TEST_DIR / lane) if TEST else Q / lane
        if not d.is_dir():
            continue
        for p in d.glob("*.pid"):
            try:
                pid = (p.read_text().strip().splitlines() or [""])[0].strip()
                age = now() - p.stat().st_mtime
            except OSError:
                continue
            if pid and not pid_alive(pid) and age > float(c.get("min_age_s", 21600)):
                out.append(issue("orphaned_pid", "orphan:%s/%s" % (lane, p.stem[:60]), "Orphaned %s ticket pid file %s" % (lane, p.stem[:40]),
                                 "pid %s not running, file %.1f h old" % (pid, age / 3600), path=str(p)))
    return out


def rep_orphaned_pid(iss, rung):
    p = Path(iss["data"]["path"])
    dest = p.parent / ".orphaned"
    guard("path-write", p) if TEST else None
    if ARGS.dry_run:
        return True, "dry-run: would move %s to %s/" % (p.name, dest.name)
    dest.mkdir(exist_ok=True)
    try:
        p.rename(dest / ("%s.%s" % (p.name, et().strftime("%Y%m%d-%H%M%S"))))
        return True, "moved %s to %s/%s (kept, not deleted)" % (p.name, p.parent.name, dest.name)
    except OSError as e:
        return False, "move failed: %s" % e


# ---- stuck tickets (alive runner, no file activity) -> self_recovery ladder
def _newest_mtime(d):
    best = 0
    try:
        for e in os.scandir(d):
            try:
                best = max(best, e.stat(follow_symlinks=False).st_mtime)
            except OSError:
                pass
    except OSError:
        pass
    return best


def det_stuck_ticket():
    c = cfg("stuck_ticket")
    out = []
    for lane in cfg("orphaned_pid").get("lanes") or []:
        for p in (Q / lane).glob("*.pid") if (Q / lane).is_dir() else []:
            try:
                pid = (p.read_text().strip().splitlines() or [""])[0].strip()
                age = now() - p.stat().st_mtime
            except OSError:
                continue
            if not pid or not pid_alive(pid) or age < float(c.get("alive_min_s", 14400)):
                continue
            tdir = HOME / p.stem
            quiet = now() - _newest_mtime(tdir) if tdir.is_dir() else 0
            if quiet > float(c.get("quiet_min_s", 7200)):
                out.append(issue("stuck_ticket", "stuck:%s" % p.stem[:60], "Ticket %s is stuck" % p.stem[:40],
                                 "%s runner pid %s alive %.1f h, no file change in %.1f h" % (lane, pid, age / 3600, quiet / 3600), pid=pid, path=str(p)))
    return out


def rep_stuck_ticket(iss, rung):
    test_blocked("self_recovery on running tickets")
    cmd = [PY, str(Q / "tools" / "self_recovery.py"), "--queue", str(Q)] + (["--dry-run"] if ARGS.dry_run else [])
    rc, o = run(cmd, 240)
    return rc == 0, "self_recovery.py pass rc=%s %s" % (rc, o.replace("\n", " | ")[-200:])


# ---- lane idle while work waits
def det_lane_idle():
    c = cfg("lane_idle")
    seen = STATE.setdefault("lane_idle_seen", {})
    if (Q / "PAUSED").exists() or not (Q / "DISPATCH_ON").exists():
        seen.clear()
        return []
    try:
        view = json.loads((Q / "state" / "capacity-view.json").read_text())
    except Exception:  # noqa: BLE001
        return []
    age = now() - float(view.get("epoch") or 0)
    if age > float(c.get("max_view_age_s", 1800)):
        return []
    out, cur = [], set()
    for a in view.get("agents") or []:
        name = a.get("agent")
        if name == "screen" and (Q / "MEETING_SCREEN_HOLD").exists():
            continue
        if a.get("provider") == "available" and (a.get("free") or 0) > 0 and (a.get("executable_now") or 0) > 0 and (a.get("live") or 0) == 0:
            cur.add(name)
            n = seen.get(name, 0) + (0 if "lane_idle" in SIM_USED else 1)
            seen[name] = n
            if n >= int(c.get("consecutive", 2)) or "lane_idle" in SIM_USED:
                out.append(issue("lane_idle", "idle:" + name, "%s lane is idle with work waiting" % name,
                                 "capacity-view %s: free %s, executable_now %s, live 0 (%d passes)" % (view.get("when"), a.get("free"), a.get("executable_now"), n), lane=name))
    for k in list(seen):
        if k not in cur:
            seen.pop(k)
    return out


def rep_lane_idle(iss, rung):
    test_blocked("dispatcher/guardian kick")
    label = "com.exampleowner.agentqueue." + ("dispatcher" if rung == "kick_dispatcher" else "guardian")
    if ARGS.dry_run:
        return True, "dry-run: would kickstart %s" % label
    rc, o = la_kick(label)
    return rc == 0, "kickstart %s rc=%s" % (label.split(".")[-1], rc)


def verify_wait_lane_idle(iss, t0, wait):
    end = t0 + wait
    while now() < end:
        if events_since(t0, r"^dispatch-launched$"):
            return True
        time.sleep(10)
    return None


# ---- quota / backoff flags
def det_quota():
    out = []
    flag = Q / "ALERT-GEMINI-QUOTA.flag"
    if flag.exists():
        sys.path.insert(0, str(Q / "tools"))
        try:
            import gemini_quota  # noqa: E402
            blocked, reset, why = gemini_quota.is_blocked(Q)
        except Exception as e:  # noqa: BLE001
            blocked, reset, why = True, None, "gemini_quota check failed: %s" % type(e).__name__
        if not blocked:
            out.append(issue("quota", "quota:gemini-stale", "Gemini quota alert is stale (reset passed)", "ALERT-GEMINI-QUOTA.flag present; gemini_quota.is_blocked=False (%s)" % why))
    return out


def rep_quota(iss, rung):
    test_blocked("clearing a live alert")
    if ARGS.dry_run:
        return True, "dry-run: would clear ALERT-GEMINI-QUOTA via raise_alert.clear_alert"
    sys.path.insert(0, str(Q / "tools"))
    try:
        import raise_alert  # noqa: E402
        raise_alert.clear_alert(Q, "GEMINI-QUOTA")
        return True, "raise_alert.clear_alert(GEMINI-QUOTA)"
    except Exception as e:  # noqa: BLE001
        return False, "clear_alert failed: %s" % type(e).__name__


# ---- morning report delivery
def mr_root():
    return Path(ARGS.root) if ARGS.root else Q


def det_morning_report():
    c = cfg("morning_report")
    hh, mm = [int(x) for x in c.get("due_hhmm", "07:15").split(":")]
    n = et()
    if (n.hour, n.minute) < (hh, mm) and not ARGS.root:
        return []
    d = mr_root() / "state" / "morning-report"
    today = n.strftime("%Y%m%d")
    if list(d.glob("card-delivered-%s-*" % today)):
        return []
    return [issue("morning_report", "morning_report", "Today's morning report was not delivered",
                  "no %s/card-delivered-%s-* after %s ET" % (d, today, c.get("due_hhmm")), dir=str(d), today=today)]


def rep_morning_report(iss, rung):
    d = Path(iss["data"]["dir"])
    if TEST and mr_root() == Q:
        test_blocked("rebuilding the live morning report")
    if mr_root() != Q:
        guard("path-write", d) if TEST else None
        # copy under test: prove the detect -> repair -> verify plumbing without building a Doc or posting
        url = ""
        for line in tail_text(Q / "reports" / "morning-report-latest-url.txt", 2000).splitlines():
            if line.startswith("url: "):
                url = line[5:].strip()
        m = d / ("card-delivered-%s-%s" % (iss["data"]["today"], et().strftime("%H%M%S")))
        m.write_text(json.dumps({"delivered_at": stamp(), "url": url, "channel": "test-copy", "by": "self_heal"}) + "\n")
        return True, "test copy: wrote %s (no Doc build, no Slack post)" % m.name
    if ARGS.dry_run:
        return True, "dry-run: would run morning_report_doc.py (build Doc + deliver card)"
    logf = open(SH / "morning-report-rebuild.log", "a")
    subprocess.Popen([PY, str(Q / "tools" / "morning_report_doc.py")], stdout=logf, stderr=logf, cwd=str(Q), start_new_session=True)
    return True, "started morning_report_doc.py detached (log state/self_heal/morning-report-rebuild.log)"


# ---- empty-result ticket exits (fix owned by another worker; this calls whatever hook lands)
def _completed(window):
    p = Q / "dispatch" / "task_states.tsv"
    rows = {}
    for line in tail_text(p, 1_500_000).splitlines():
        f = line.split("\t")
        if len(f) < 21 or not f[4] or f[0] == "key":
            continue
        rows[f[1]] = (f[4], f[6], f[20][:80])
    done = sorted(rows.items(), key=lambda kv: kv[1][0])
    return done[-window:]


def det_empty_result():
    c = cfg("empty_result")
    w = int(c.get("window", 20))
    last = _completed(w)
    if len(last) < w:
        return []
    empty = [k for k, v in last if v[1] == "EMPTY"]
    passed = [k for k, v in last if v[1] == "PASS"]
    share = len(empty) / float(len(last))
    STATE["empty_rate"] = {"window": len(last), "empty": len(empty), "pass": len(passed), "at": stamp()}
    if share <= float(c.get("max_empty_share", 0.15)):
        return []
    return [issue("empty_result", "empty_result", "%d of the last %d tickets ended with an empty result" % (len(empty), len(last)),
                  "dispatch/task_states.tsv last %d: EMPTY %d, PASS %d; e.g. %s" % (len(last), len(empty), len(passed), "; ".join(dict(last)[k][2] for k in empty[:2])),
                  empty=empty[:10])]


def rep_empty_result(iss, rung):
    test_blocked("empty-result fix hook")
    for h in cfg("empty_result").get("hooks") or []:
        p = Q / h
        if p.is_file():
            if ARGS.dry_run:
                return True, "dry-run: would run %s --apply" % h
            rc, o = run([PY, str(p), "--apply"], 300, cwd=str(Q))
            return rc == 0, "%s --apply rc=%s %s" % (h, rc, o.replace("\n", " | ")[-200:])
    return False, "no fix hook on disk yet (%s); routed to the empty-result worker" % ", ".join(cfg("empty_result").get("hooks") or [])


# ---- stale ALERT flags (the condition they report has since recovered, per the owning job's own log)
def det_stale_alert():
    out = []
    for chk in cfg("stale_alert").get("checks") or []:
        flag = Q / ("ALERT-%s.flag" % chk["alert"])
        lg = Q / chk["log"]
        if not flag.exists() or not lg.exists():
            continue
        if lg.stat().st_mtime <= flag.stat().st_mtime:
            continue
        lines = [l for l in tail_text(lg, 200000).splitlines() if re.search(chk["last_pattern"], l)]
        if lines and re.search(chk["ok_pattern"], lines[-1]):
            out.append(issue("stale_alert", "stale:" + chk["alert"].lower(), "ALERT-%s is stale" % chk["alert"],
                             "flag set %s; %s since then ends with: %s" % (stamp(flag.stat().st_mtime), lg.name, lines[-1][:160]), alert=chk["alert"]))
    return out


def rep_stale_alert(iss, rung):
    test_blocked("clearing a live alert")
    sys.path.insert(0, str(Q / "tools"))
    try:
        import raise_alert  # noqa: E402
        raise_alert.clear_alert(Q, iss["data"]["alert"])
        return True, "raise_alert.clear_alert(%s) (flag renamed, not deleted)" % iss["data"]["alert"]
    except Exception as e:  # noqa: BLE001
        return False, "clear_alert failed: %s" % type(e).__name__


# ---- expired sign-ins (human gate)
def det_signin():
    out = []
    stale = {c["alert"] for c in cfg("stale_alert").get("checks") or []}
    for f in sorted(Q.glob("ALERT-*LOGIN*.flag")):
        kind = f.name[len("ALERT-"):-len(".flag")]
        txt = tail_text(Q / ("ALERT-%s.txt" % kind), 600).strip().splitlines()
        body = " ".join(txt)
        if kind in stale or re.search(r"login worked|signed in ok", body, re.I):
            continue  # not a sign-in problem per the alert's own text; stale_alert / launchagent cover it
        out.append(issue("signin", "signin:" + kind.lower(), "%s needs a fresh sign-in" % kind.replace("-LOGIN", "").title(),
                         "%s present: %s" % (f.name, (txt[-1] if txt else "")[:200]), stack_match=kind.replace("-LOGIN", "")))
    if (Q / "state" / "AGY_AUTH_EXPIRED").exists():
        out.append(issue("signin", "signin:antigravity", "Antigravity (Gemini lane) sign-in expired", "state/AGY_AUTH_EXPIRED present", stack_match="Antigravity"))
    return out


def rep_signin(iss, rung):
    return False, "human-only gate"


# ================================================================== simulate (dry-run fault tests)
def maybe_simulate(cls, found):
    if ARGS.simulate != cls or cls in SIM_USED:
        return found
    SIM_USED.add(cls)
    fake = {"tailscale": issue("tailscale", "tailscale_down", "Tailscale is down (SIMULATED)", "simulated: tailscale status reported Stopped"),
            "cdp": issue("cdp", "cdp_down", "Agent browser (CDP 9460) is not answering (SIMULATED)", "simulated: GET /json/version refused")}.get(cls)
    return found + [fake] if fake else found


# ================================================================== escalation
def escalate_human(iss, why):
    if TEST:
        log("escalate", iss["cls"], iss["key"], text=iss["text"], why=why, stack="test: not written", slack="test: not posted")
        return
    esc = STATE.setdefault("escalated", {})
    last = esc.get(iss["key"], 0)
    if now() - last < 86400:
        log("escalate-skip", iss["cls"], iss["key"], why="already escalated %s" % stamp(last))
        return
    stack = Q / "state" / "APPROVAL_STACK.md"
    txt = stack.read_text() if stack.exists() else "# Approval stack\n"
    match = iss["data"].get("stack_match") or iss["text"][:30]
    in_stack = re.search(re.escape(match), txt, re.I) is not None
    line = "- %s (self-heal, added %s): %s; evidence: %s; one-tap: %s" % (
        iss["text"], et().strftime("%Y-%m-%d %-I:%M %p ET"), why, iss["evidence"][:200],
        {"signin": "sign in on the Mini in regular Chrome, then the loop re-checks within 5 min",
         "disk_low": "approve deleting the largest non-temp folders listed in the evidence"}.get(iss["cls"], "reply with the call"))
    if not in_stack and not ARGS.dry_run:
        bak = stack.with_name(stack.name + ".bak-%s-selfheal" % et().strftime("%Y%m%d"))
        if stack.exists() and not bak.exists():
            shutil.copy2(stack, bak)
        with open(stack, "a") as f:
            f.write(("" if txt.endswith("\n") else "\n") + line + "\n")
    posted = "skipped"
    if not ARGS.no_slack and not ARGS.dry_run and not ARGS.seed_escalations:
        rc, o = run([PY, str(Q / "tools" / "slack_post.py"), "needs-rodney",
                     "Needs you: %s. %s. Everything else on the Broken list is being repaired automatically." % (iss["text"], why)], 60)
        posted = "rc=%s" % rc
    if not ARGS.dry_run:
        esc[iss["key"]] = now()
    log("escalate", iss["cls"], iss["key"], text=iss["text"], why=why, stack="already listed" if in_stack else "added", slack=posted)


# ================================================================== engine
ORDER = ["mc_down", "tailscale", "core_loop", "launchagent", "cdp", "disk_low", "swap_load", "orphaned_pid",
         "stuck_ticket", "lane_idle", "quota", "stale_alert", "morning_report", "empty_result", "signin"]


def detect(cls):
    try:
        found = globals()["det_" + cls]()
    except GuardError as e:
        log("guard-blocked", cls, cls, detail=str(e))
        return None
    except Exception as e:  # noqa: BLE001
        log("detector-error", cls, cls, error="%s: %s" % (type(e).__name__, str(e)[:200]))
        return None
    return maybe_simulate(cls, found)


def handle(cls, iss, all_issues):
    c = cfg(cls)
    st = STATE.setdefault("issues", {}).setdefault(iss["key"], {"cls": cls, "first_seen": now(), "attempts": 0, "next_try": 0, "status": "open"})
    st["text"], st["evidence"], st["last_seen"] = iss["text"], iss["evidence"], now()
    if st.get("pending_verify"):
        st["pending_verify"] = False
        log("verify", cls, iss["key"], ok=False, how="next pass re-detect", evidence=iss["evidence"])
    if st["status"] in ("escalated", "routed") and now() < st["next_try"]:
        return
    if now() < st["next_try"]:
        log("backoff", cls, iss["key"], until=stamp(st["next_try"]))
        return
    rungs = c.get("rungs") or []
    if st["status"] in ("escalated", "routed"):
        st["attempts"], st["status"] = 0, "open"  # long backoff over: try the ladder again
    if st["attempts"] < len(rungs) and not iss["data"].get("route_now"):
        rung = rungs[st["attempts"]]
        log("detect", cls, iss["key"], text=iss["text"], evidence=iss["evidence"], rung=rung, attempt=st["attempts"] + 1)
        t0 = now()
        try:
            if ARGS.dry_run and cls not in SIM_USED:
                acted, detail = True, "dry-run: would run rung %s" % rung
            else:
                acted, detail = globals()["rep_" + cls](iss, rung)
        except GuardError as e:
            acted, detail = False, "GUARD BLOCKED: %s" % e
            log("guard-blocked", cls, iss["key"], detail=str(e))
        except Exception as e:  # noqa: BLE001
            acted, detail = False, "repair error %s: %s" % (type(e).__name__, str(e)[:160])
        log("repair", cls, iss["key"], rung=rung, acted=acted, detail=detail, secs=round(now() - t0, 1))
        st["attempts"] += 1
        bo = c.get("backoff_s") or [0]
        st["next_try"] = now() + bo[min(st["attempts"], len(bo) - 1)]
        if c.get("verify") == "next_run" and not ARGS.dry_run and not ARGS.root:
            st["pending_verify"] = True
            st["repaired_at"] = t0
            log("verify-pending", cls, iss["key"], how="re-detect on next pass")
            return
        res = None
        vw = globals().get("verify_wait_" + cls)
        wait = float(c.get("verify_wait_s", 0))
        if vw:
            res = vw(iss, t0, wait)
        elif wait:
            end = t0 + wait
            while now() < end:
                time.sleep(3)
                again = detect(cls)
                if again is not None and iss["key"] not in {x["key"] for x in again}:
                    res = True
                    break
        if res is None:
            again = detect(cls)
            res = again is not None and iss["key"] not in {x["key"] for x in again}
            if again is not None and not res and vw and c.get("verify") == "now" and cls in ("core_loop", "lane_idle", "launchagent"):
                # slow job: fresh pass not seen inside the wait; confirm on the next pass instead of calling it failed
                st["pending_verify"] = True
                st["repaired_at"] = t0
                log("verify-pending", cls, iss["key"], how="no fresh signal within %ds; re-detect next pass" % wait)
                return
        log("verify", cls, iss["key"], ok=bool(res), secs_since_repair=round(now() - t0, 1), how="re-detect")
        if res:
            log("fixed", cls, iss["key"], text=iss["text"], detail=detail, repair_secs=round(now() - t0, 1),
                detect_to_fixed_secs=round(now() - st["first_seen"], 1))
            STATE["issues"].pop(iss["key"], None)
            return
        if st["attempts"] < len(rungs):
            return
    # ladder exhausted (or human-only class)
    final = c.get("final", "route")
    if final == "route" and c.get("human_if") and re.search(c["human_if"], iss["evidence"] + str(iss["data"].get("raw", "")), re.I):
        final = "human"
    if final == "human":
        escalate_human(iss, "automatic repair is not possible: %s" % ({"signin": "only Rodney can sign in",
                                                                         "disk_low": "the remaining space needs deleting non-temp files"}.get(cls, "a human gate")))
        st["status"] = "escalated"
    else:
        log("routed", cls, iss["key"], text=iss["text"], route=iss["data"].get("route") or c.get("route", "owning job"), evidence=iss["evidence"])
        st["status"] = "routed"
    st["next_try"] = now() + 6 * 3600


def summarize():
    t = now()
    fixed = esc = routed = 0
    recent_fixes = []
    tw = []
    try:
        tw = json.loads((SH / "test_windows.json").read_text())
    except Exception:  # noqa: BLE001
        pass
    for day in (et(t - 86400).strftime("%Y%m%d"), et(t).strftime("%Y%m%d")):
        p = SH / ("events-%s.jsonl" % day)
        if not p.exists():
            continue
        for line in p.read_text().splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if t - r.get("epoch", 0) > 86400 or r.get("dry_run") or r.get("simulated") or r.get("retracted"):
                continue
            if any(a <= r["epoch"] <= b for a, b in tw):
                continue
            if r["kind"] == "fixed":
                fixed += 1
                recent_fixes.append({"ts": r["ts"], "text": r.get("text"), "secs": r.get("repair_secs")})
            elif r["kind"] == "escalate":
                esc += 1
            elif r["kind"] == "routed":
                routed += 1
    open_items = [{"key": k, "cls": v["cls"], "text": v.get("text"), "status": v.get("status"), "evidence": v.get("evidence"),
                   "since": stamp(v.get("first_seen"))} for k, v in sorted((STATE.get("issues") or {}).items())]
    denom = fixed + esc + routed
    s = {"at": stamp(t), "epoch": t, "run": RUN_ID, "fixed_24h": fixed, "escalated_24h": esc, "routed_24h": routed,
         "repair_rate_24h": (round(100.0 * fixed / denom) if denom else None), "open": open_items,
         "recent_fixes": recent_fixes[-5:], "empty_rate": STATE.get("empty_rate"), "classes": ORDER}
    if not ARGS.dry_run and not ARGS.root:
        tmp = SH / "summary.json.tmp"
        tmp.write_text(json.dumps(s, indent=1))
        tmp.replace(SH / "summary.json")
    return s


def main():
    global ARGS, PB, STATE, RUN_ID
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--only")
    ap.add_argument("--no-slack", action="store_true")
    ap.add_argument("--root")
    ap.add_argument("--disk-alarm-gib", type=float)
    ap.add_argument("--simulate")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--seed-escalations", action="store_true", help="record human gates already known (stack line, no Slack)")
    ARGS = ap.parse_args()
    RUN_ID = et().strftime("%Y%m%d-%H%M%S")
    global SH
    if TEST:
        SH = Q / "state" / "self_heal" / "tests" / "state"
        ARGS.no_slack = True
        if not ARGS.only:
            print("test mode requires --only")
            return 2
    SH.mkdir(parents=True, exist_ok=True)
    lock = open(SH / "run.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("self_heal: another pass is running")
        return 0
    PB = json.loads((Q / "config" / "self_heal_playbook.json").read_text())
    sp = SH / "state.json"
    try:
        STATE = json.loads(sp.read_text())
    except Exception:  # noqa: BLE001
        STATE = {}
    only = set(ARGS.only.split(",")) if ARGS.only else None
    t0 = now()
    seen_keys = set()
    counts = {}
    for cls in ORDER:
        if only and cls not in only:
            continue
        found = detect(cls)
        if found is None:
            continue
        counts[cls] = len(found)
        for iss in found:
            seen_keys.add(iss["key"])
            handle(cls, iss, found)
    # issues that went away
    for k, v in list((STATE.get("issues") or {}).items()):
        if (only and v["cls"] not in only) or k in seen_keys:
            continue
        if v.get("pending_verify") or v.get("attempts", 0) > 0:
            log("verify", v["cls"], k, ok=True, how="re-detect" + (" next pass" if v.get("pending_verify") else ""))
            log("fixed", v["cls"], k, text=v.get("text"), repair_secs=round(now() - v.get("repaired_at", v.get("last_seen", now())), 1),
                detect_to_fixed_secs=round(now() - v.get("first_seen", now()), 1), detail="healthy on re-check")
        else:
            log("cleared", v["cls"], k, text=v.get("text"), how="healthy before any repair")
        STATE["issues"].pop(k, None)
    s = summarize()
    log("pass", "runner", "pass", secs=round(now() - t0, 1), issues=sum(counts.values()), by_class=counts,
        fixed_24h=s["fixed_24h"], escalated_24h=s["escalated_24h"], routed_24h=s["routed_24h"], repair_rate_24h=s["repair_rate_24h"])
    if not ARGS.dry_run and not ARGS.root:
        tmp = sp.with_suffix(".tmp")
        tmp.write_text(json.dumps(STATE, indent=1, default=str))
        tmp.replace(sp)
    if ARGS.verbose:
        print(json.dumps({"open": s["open"], "repair_rate_24h": s["repair_rate_24h"]}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
