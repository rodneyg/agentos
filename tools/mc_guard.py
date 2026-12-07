#!/usr/bin/env python3
"""Mission Control keep-alive check, called from watchdog.sh (existing watcher).
If the dashboard (127.0.0.1:8799/healthz) is down, kick its LaunchAgent. If Tailscale is stopped or the
8799 serve route is missing, bring Tailscale back and re-apply `tailscale serve --bg 8799`.
Prints one tab-separated event per action (id, event, detail). Rate limited to one repair per 5 min.
Never deletes anything, never touches other serve routes (8443->8798, :10000)."""
import json, os, subprocess, sys, time, urllib.request
TS = "/Applications/Tailscale.app/Contents/MacOS/Tailscale"
LABEL = "com.exampleowner.missioncontrol"
STAMP = os.path.expanduser("~/agent-queue/state/mc_guard.last")
dry = "--dry-run" in sys.argv
os.environ.setdefault("TERM", "dumb")  # Tailscale CLI needs TERM or SHLVL, else it tries to launch the GUI (CLIError 3)


def run(cmd, t=15):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=t)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except Exception as e:
        return 99, str(e)


def ev(event, detail):
    print("mission-control\t%s\t%s" % (event, detail))


def healthy():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8799/healthz", timeout=4) as r:
            return r.status == 200 and json.loads(r.read()).get("ok") is not False
    except Exception:
        return False


def recent():
    try:
        return time.time() - os.path.getmtime(STAMP) < 300
    except OSError:
        return False


def mark():
    if not dry:
        open(STAMP, "w").write(str(time.time()))


problems = []
if not healthy():
    # give a restart in progress a moment before judging
    time.sleep(3)
    if not healthy():
        problems.append("dashboard")
rc, out = run([TS, "status"], 10)
ts_down = rc != 0 or "stopped" in out.lower()
serve_ok = False
if not ts_down:
    rc2, so = run([TS, "serve", "status"], 10)
    serve_ok = rc2 == 0 and "127.0.0.1:8799" in so
    if not serve_ok:
        problems.append("serve-route")
else:
    problems.append("tailscale")
if not problems:
    sys.exit(0)
if recent():
    ev("repair-skipped", "down: %s (repaired <5 min ago)" % ",".join(problems))
    sys.exit(0)
if dry:
    ev("dry-run", "would repair: %s" % ",".join(problems))
    sys.exit(0)
mark()
if "dashboard" in problems:
    rc, o = run(["/bin/launchctl", "kickstart", "-k", "gui/%d/%s" % (os.getuid(), LABEL)])
    if rc != 0:  # Dec 6 2026 self-heal: kickstart cannot start an unloaded job; load it from its plist
        rc, o = run(["/bin/launchctl", "bootstrap", "gui/%d" % os.getuid(), os.path.expanduser("~/Library/LaunchAgents/%s.plist" % LABEL)])
    ev("restart-dashboard", "rc=%s %s" % (rc, o.strip()[:120]))
if "tailscale" in problems:
    run(["/usr/bin/open", "-a", "Tailscale"])
    time.sleep(4)
    rc, o = run([TS, "up"], 30)
    ev("restart-tailscale", "rc=%s %s" % (rc, o.strip()[:120]))
    problems.append("serve-route")
if "serve-route" in problems:
    rc, o = run([TS, "serve", "--bg", "8799"], 30)
    ev("reapply-serve", "rc=%s %s" % (rc, o.strip()[:120]))
