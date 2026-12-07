#!/bin/bash
# Isolation checks. Must run as agentuser via the job runner, never in Rodney's session.
set -u
if [ "$(id -un)" != "agentuser" ]; then
  echo "ERROR: must run as agentuser, not $(id -un)" >&2
  exit 2
fi
O=/Users/Shared/agentuser/out
mkdir -p "$O"
P=${PHASE:-A}
[ -f /Users/Shared/agentuser/phase ] && P=$(cat /Users/Shared/agentuser/phase)
G=~/agent-queue/tools/desktop_guard.py
echo "phase=$P user=$(id -un) uid=$(id -u) console=$(stat -f %Su /dev/console)"

# --- TCC probe (best-effort; Full Disk Access may block this) ---
TCC="$HOME/Library/Application Support/com.apple.TCC/TCC.db"
if [ -r "$TCC" ]; then
  /usr/bin/sqlite3 "$TCC" "SELECT client, service, auth_value FROM access WHERE service IN ('kTCCServiceAccessibility','kTCCServiceScreenCapture','kTCCServiceAppleEvents','kTCCServiceListenEvent','kTCCServicePostEvent') OR client LIKE '%bash%' OR client LIKE '%osascript%' OR client LIKE '%screencapture%' OR client LIKE '%System Events%';" > "$O/mini-tcc-$P.txt" 2> "$O/mini-tcc-$P.err" || true
else
  echo "tcc_db_unreadable" > "$O/mini-tcc-$P.err"
fi

run_to() {
  # usage: run_to SECONDS outfile -- cmd...
  local secs="$1" out="$2"; shift 2
  [ "$1" = "--" ] && shift
  /usr/bin/python3 - "$secs" "$out" "$@" << 'PY'
import subprocess, sys, pathlib
secs=float(sys.argv[1]); out=pathlib.Path(sys.argv[2]); cmd=sys.argv[3:]
try:
    r=subprocess.run(cmd, capture_output=True, text=True, timeout=secs)
    pathlib.Path(str(out)+".rc").write_text(str(r.returncode)+"\n")
    (out).write_text((r.stdout or "")+(("\n"+r.stderr) if r.stderr else ""))
    sys.exit(r.returncode)
except subprocess.TimeoutExpired:
    pathlib.Path(str(out)+".rc").write_text("timeout\n")
    out.write_text("TIMEOUT after %ss\n"%secs)
    sys.exit(124)
PY
}

/usr/bin/python3 "$G" snapshot --json > "$O/mini-snap-before-$P.json" 2>&1 || true
MARKER="marker-agentuser-$P-$$"
printf '%s' "$MARKER" | pbcopy
echo "clip_marker=$MARKER" > "$O/mini-clip-marker-$P.txt"
/usr/bin/python3 "$G" snapshot --json > "$O/mini-snap-after-clip-$P.json" 2>&1 || true

# Display / window probe in this session (no click, no focus steal of Rodney's session)
/usr/bin/python3 - "$O/mini-displays-$P.txt" << 'PY' 2> "$O/mini-displays-$P.err" || true
import sys, json
out=sys.argv[1]
info={"main": None, "displays": [], "windows": []}
try:
    import Quartz
    info["main"]=int(Quartz.CGMainDisplayID())
    err, ids, count = Quartz.CGGetActiveDisplayList(16, None, None)
    info["displays"]=[int(x) for x in (ids or [])]
    wins=Quartz.CGWindowListCopyWindowInfo(Quartz.kCGWindowListOptionOnScreenOnly, Quartz.kCGNullWindowID) or []
    for w in wins[:40]:
        info["windows"].append({
            "id": w.get("kCGWindowNumber"),
            "owner": w.get("kCGWindowOwnerName"),
            "name": w.get("kCGWindowName"),
            "layer": w.get("kCGWindowLayer"),
            "bounds": dict(w.get("kCGWindowBounds") or {}),
        })
except Exception as e:
    info["error"]=repr(e)
open(out,"w").write(json.dumps(info, indent=2))
PY

# Screenshot: default, then each display id if the probe found any
run_to 10 "$O/mini-screencapture-$P.err" -- /usr/sbin/screencapture -x "$O/mini-screen-$P.png" || true
if [ ! -s "$O/mini-screen-$P.png" ]; then
  # try -D 1,2,3 in case the virtual display is not the default
  for d in 1 2 3 4; do
    run_to 8 "$O/mini-screencapture-$P-D$d.err" -- /usr/sbin/screencapture -x -D "$d" "$O/mini-screen-$P-D$d.png" || true
    [ -s "$O/mini-screen-$P-D$d.png" ] && break
  done
fi

HTML="$O/agentuser-test-$P.html"
cat > "$HTML" << 'HTML'
<html><body style="background:#eef;font-family:sans-serif;padding:40px">
<h1>agentuser isolation test</h1>
<input id="f" autofocus style="font-size:40px;width:90%" value="">
<p>Type should appear in this field only.</p>
</body></html>
HTML
# Reuse the throwaway profile. -g avoids activating other sessions' apps.
open -g -a "Google Chrome" --args --user-data-dir=/Users/agentuser/chrome-test --no-first-run --new-window "file://$HTML" > "$O/mini-chrome-$P.err" 2>&1 || true
sleep 5

run_to 12 "$O/mini-keystroke-$P.err" -- /usr/bin/osascript -e 'tell application "System Events" to keystroke "typed-in-agentuser"' || true
run_to 12 "$O/mini-click-$P.err" -- /usr/bin/osascript -e 'tell application "System Events" to click at {400, 300}' || true
sleep 1
run_to 10 "$O/mini-screencapture-$P-after.err" -- /usr/sbin/screencapture -x "$O/mini-screen-$P-after-input.png" || true
/usr/bin/python3 "$G" snapshot --json > "$O/mini-snap-end-$P.json" 2>&1 || true
echo done-$P
exit 0
