#!/bin/bash
# launchd entry for tools/night_watch.py (Nov 25 to 26 2026 unattended night, Rodney pt1402u).
#   run_night_watch.sh check   every 30 min (com.exampleowner.agentqueue.night-watch)
#   run_night_watch.sh final   07:00 ET Nov 26 (com.exampleowner.agentqueue.night-watch-final)
# Outside 2026-11-25 20:55 .. 2026-11-26 07:20 ET it does nothing and unloads both jobs.
set -u
Q="/Users/exampleowner/agent-queue"
MODE="${1:-check}"
NOW="$(date '+%Y%m%d%H%M')"
LOG="$Q/state/night-watch-launchd.log"
if [ "$NOW" -ge 202611252055 ] && [ "$NOW" -le 202611260720 ]; then
  if [ "$MODE" = "final" ]; then
    /usr/bin/python3 "$Q/tools/night_watch.py" check >> "$LOG" 2>&1
    /usr/bin/python3 "$Q/tools/night_watch.py" report --final >> "$LOG" 2>&1
  else
    /usr/bin/python3 "$Q/tools/night_watch.py" check >> "$LOG" 2>&1
  fi
  echo "$(date '+%Y-%m-%d %H:%M:%S %Z') mode=${MODE} rc=$?" >> "$LOG"
fi
if [ "$NOW" -gt 202611260720 ]; then
  launchctl bootout "gui/$(id -u)/com.exampleowner.agentqueue.night-watch" 2>/dev/null || true
  launchctl bootout "gui/$(id -u)/com.exampleowner.agentqueue.night-watch-final" 2>/dev/null || true
fi
exit 0
