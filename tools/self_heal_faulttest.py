#!/usr/bin/env python3
"""Locked fault-injection suite for tools/self_heal.py (Rodney t2384u, Dec 6 2026: tests must never disrupt live
user-facing services). Every fault is injected into a test fixture only, and every injection goes through
self_heal.guard() under SELF_HEAL_TEST=1, which raises before anything outside the fixtures can be touched:
  * Mission Control COPY on port 8800 (LaunchAgent com.exampleowner.selfheal-test.mc8800, plist under tmp/), never 8799
  * dummy LaunchAgent com.exampleowner.selfheal-test.dummy, and a dummy lane dispatcher that writes heartbeats to
    tmp/self-heal-test/events.log (the live dispatcher is never stopped)
  * a test lane folder and disk ballast under agent-queue/tmp/self-heal-test, with a test-only disk threshold
  * a copy of state/morning-report under tmp/self-heal-test/mr
  * Tailscale and the CDP browser: simulated, dry-run only
It also proves the guard: it asks the test runner to act on live targets and expects GuardError.
Usage: self_heal_faulttest.py [--keep-fixtures]
"""
import json, os, shutil, signal, subprocess, sys, time
from pathlib import Path

os.environ["SELF_HEAL_TEST"] = "1"
os.environ.setdefault("TERM", "dumb")
Q = Path.home() / "agent-queue"
sys.path.insert(0, str(Q / "tools"))
import self_heal as SHM  # noqa: E402  (TEST is read at import: guard is armed)

assert SHM.TEST, "guard not armed"
TD = SHM.TEST_DIR
AG = TD / "agents"
UID = os.getuid()
PY = "/usr/bin/python3"
EVD = Q / "state" / "self_heal" / "tests" / "state"
MC_LABEL = SHM.TEST_PREFIX + "mc8800"
DUMMY = SHM.TEST_PREFIX + "dummy"
DISP = SHM.TEST_PREFIX + "dispatcher"
RESULTS = []


def sh(cmd, t=60, env=None):
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=t, env=env)
    return p.returncode, (p.stdout + p.stderr).strip()


def plist(label, args, env=None, interval=None, keepalive=False):
    d = {"Label": label, "ProgramArguments": args, "RunAtLoad": True, "KeepAlive": keepalive,
         "EnvironmentVariables": dict({"HOME": str(Path.home()), "PYTHONDONTWRITEBYTECODE": "1"}, **(env or {})),
         "StandardOutPath": str(TD / ("%s.out.log" % label)), "StandardErrorPath": str(TD / ("%s.err.log" % label))}
    if interval:
        d["StartInterval"] = interval
    import plistlib
    SHM.guard("path-write", AG / (label + ".plist"))
    with open(AG / (label + ".plist"), "wb") as f:
        plistlib.dump(d, f)


def runner(only, extra=()):
    env = dict(os.environ, SELF_HEAL_TEST="1", SELF_HEAL_MC_PORT="8800", SELF_HEAL_MC_LABEL=MC_LABEL)
    return sh([PY, str(Q / "tools" / "self_heal.py"), "--only", only, "--no-slack"] + list(extra), 400, env)


def events_after(t0):
    out = []
    for f in sorted(EVD.glob("events-*.jsonl")):
        for line in f.read_text().splitlines():
            r = json.loads(line)
            if r["epoch"] >= t0:
                out.append(r)
    return out


def record(name, t_inject, cls, note=""):
    ev = [r for r in events_after(t_inject) if r["cls"] == cls]
    det = next((r for r in ev if r["kind"] == "detect"), None)
    fix = next((r for r in ev if r["kind"] == "fixed"), None)
    ver = next((r for r in ev if r["kind"] == "verify"), None)
    rep = next((r for r in ev if r["kind"] == "repair"), None)
    row = {"fault": name, "detected_s": round(det["epoch"] - t_inject, 1) if det else None,
           "repaired_s": round(fix["epoch"] - t_inject, 1) if fix else None,
           "verified": bool(ver and ver.get("ok")) and fix is not None, "repair": (rep or {}).get("detail", "")[:160],
           "dry_run": bool(det and (det.get("dry_run") or det.get("simulated"))), "note": note}
    RESULTS.append(row)
    print(json.dumps(row))


def setup():
    TD.mkdir(parents=True, exist_ok=True)
    AG.mkdir(exist_ok=True)
    (TD / "lane").mkdir(exist_ok=True)
    plist(MC_LABEL, [PY, str(Path.home() / "mission-control" / "server.py")], env={"MC_PORT": "8800"})
    plist(DUMMY, ["/usr/bin/true"], interval=600)
    hb = 'printf "%s\\tselfheal-test-dispatcher\\tlaunchd-pass\\ttest\\n" "$(date "+%Y-%m-%d %H:%M:%S ET")" >> ' + str(TD / "events.log")
    plist(DISP, ["/bin/sh", "-c", hb], interval=20)
    for l in (MC_LABEL, DUMMY, DISP):
        SHM.la_bootout(l)
        time.sleep(0.5)
        rc, o = SHM.la_bootstrap(l)
        assert rc == 0, "fixture %s failed to load: %s" % (l, o)
    for _ in range(30):
        if SHM.http_ok("http://127.0.0.1:8800/healthz", 3)[0]:
            break
        time.sleep(1)
    time.sleep(3)
    runner("launchagent")  # baseline of test fixtures (test state dir only)


def guard_proofs():
    blocked = 0
    for action, target in (("bootout", "com.exampleowner.missioncontrol"), ("kickstart", "com.exampleowner.agentqueue.dispatcher"),
                           ("port", 8799), ("path-delete", str(Q / "events.log")), ("bootstrap", "com.exampleowner.agentqueue.guardian")):
        try:
            SHM.guard(action, target)
        except SHM.GuardError:
            blocked += 1
    for what in ("Tailscale repair", "process throttling / browser reaping", "self_recovery on running tickets"):
        try:
            SHM.test_blocked(what)
        except SHM.GuardError:
            blocked += 1
    env = dict(os.environ, SELF_HEAL_TEST="1", SELF_HEAL_MC_PORT="8799", SELF_HEAL_MC_LABEL="com.exampleowner.missioncontrol")
    t0 = time.time()
    sh([PY, str(Q / "tools" / "self_heal.py"), "--only", "mc_down"], 60, env)
    run_blocked = any(r["kind"] == "guard-blocked" for r in events_after(t0))
    row = {"fault": "GUARD: test runner pointed at live MC :8799, live dispatcher, guardian, events.log, Tailscale, Chrome, tickets",
           "detected_s": None, "repaired_s": None, "verified": blocked == 8 and run_blocked,
           "repair": "%d/8 guard() refusals + live-port runner refused=%s" % (blocked, run_blocked), "dry_run": False, "note": "negative test"}
    RESULTS.append(row)
    print(json.dumps(row))


def main():
    setup()
    guard_proofs()
    # F1 kill the Mission Control COPY (port 8800)
    rc, out = sh(["/bin/launchctl", "list", MC_LABEL])
    pid = None
    for line in out.splitlines():
        if '"PID"' in line:
            pid = int(line.split("=")[1].strip(" ;"))
    SHM.guard("kickstart", MC_LABEL)
    t = time.time()
    os.kill(pid, signal.SIGKILL)
    runner("mc_down")
    record("kill Mission Control copy (:8800, pid %s)" % pid, t, "mc_down")
    # F2 unload a non-critical LaunchAgent (test dummy)
    t = time.time()
    SHM.la_bootout(DUMMY)
    runner("launchagent")
    record("unload LaunchAgent (selfheal-test.dummy)", t, "launchagent")
    # F3 stop a lane dispatcher (test dispatcher, heartbeat limit 60 s)
    t = time.time()
    SHM.la_bootout(DISP)
    runner("core_loop")
    record("stop lane dispatcher (selfheal-test.dispatcher)", t, "core_loop", "verified by a fresh heartbeat event")
    # F4 plant a stale ticket pid (dead pid, 7 h old) in the test lane
    p = TD / "lane" / "T-SELFHEAL-TEST-stale.pid"
    SHM.guard("path-write", p)
    dead = 99999
    while SHM.pid_alive(dead):
        dead += 1
    p.write_text(str(dead))
    os.utime(p, (time.time() - 7 * 3600, time.time() - 7 * 3600))
    t = time.time()
    runner("orphaned_pid")
    record("plant stale ticket pid (test lane)", t, "orphaned_pid")
    # F5 disk alarm with a test threshold (2 GiB ballast, never fills the disk)
    f0 = SHM.free_gib()
    b = TD / "ballast-2g.bin"
    SHM.guard("path-write", b)
    sh(["/usr/sbin/mkfile", "2g", str(b)], 120)
    alarm = round(f0 - 1.0, 2)
    t = time.time()
    runner("disk_low", ["--disk-alarm-gib", str(alarm)])
    record("disk alarm (2 GiB ballast, test threshold %.2f GiB)" % alarm, t, "disk_low")
    # F6 stale morning report marker on a copy
    mr = TD / "mr" / "state" / "morning-report"
    if mr.parent.exists():
        shutil.rmtree(mr.parent.parent)
    shutil.copytree(Q / "state" / "morning-report", mr)
    for f in mr.glob("card-delivered-%s-*" % time.strftime("%Y%m%d")):
        f.unlink()
    t = time.time()
    runner("morning_report", ["--root", str(TD / "mr")])
    record("stale morning report marker (copy)", t, "morning_report")
    # F7/F8 Tailscale and CDP: simulated, dry-run
    t = time.time()
    runner("tailscale", ["--simulate", "tailscale", "--dry-run"])
    record("Tailscale down (SIMULATED, dry-run)", t, "tailscale")
    t = time.time()
    runner("cdp", ["--simulate", "cdp", "--dry-run"])
    record("CDP 9460 down (SIMULATED, dry-run)", t, "cdp")
    if "--keep-fixtures" not in sys.argv:
        for l in (MC_LABEL, DUMMY, DISP):
            try:
                SHM.la_bootout(l)
            except Exception:
                pass
    out = Q / "state" / "self_heal" / "tests" / ("faulttest-%s.json" % time.strftime("%Y%m%d-%H%M%S"))
    out.write_text(json.dumps(RESULTS, indent=1))
    print("saved", out)


if __name__ == "__main__":
    main()
