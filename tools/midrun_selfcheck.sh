#!/bin/bash
# t1151u mid-run self-check (launchd 01:00 and 03:30 ET): stall detector + executable forecast + lane snapshot.
Q=/Users/exampleowner/agent-queue; cd "$Q" || exit 1
D=$(date +%Y%m%d); OUT="$Q/reports/midrun-selfcheck-$D.md"
{
  echo "## Mid-run self-check $(date '+%Y-%m-%d %H:%M ET')"
  echo; echo "Stall detector:"; /usr/bin/python3 tools/stall_detector.py 2>&1 | tail -1
  echo; echo "Executable forecast for the rest of the night:"; /usr/bin/python3 tools/readiness_forecast.py --window-min 300 2>&1
  echo; echo "Overnight forecast vs actual + supply self-correct:"
  if [ "${DRY_RUN:-0}" = "1" ]; then
    /usr/bin/python3 tools/econ_supply.py --self-correct --dry-run 2>&1
  else
    /usr/bin/python3 tools/econ_supply.py --self-correct 2>&1
  fi
  echo; echo "Last 3 dispatch-capacity lines:"; grep $'\tdispatch-capacity\t' events.log | tail -3 | cut -c1-160
  echo; echo "Handoffs since 21:00:"; ls -dt "$Q"/T-*-handoff-* 2>/dev/null | head -8 | while read d; do echo "$(basename "$d") | $(sed -n 2p "$d/RESULT.md" 2>/dev/null | cut -c1-90)"; done
  echo; echo "agent-os live-to-repo drift:"
  REPO="${AGENT_OS_REPO:-$HOME/agent-os}"
  if [ -f "$Q/tools/agent_os_drift_check.py" ]; then
    DRIFT="$Q/tools/agent_os_drift_check.py"
  elif [ -f "$REPO/tools/agent_os_drift_check.py" ]; then
    DRIFT="$REPO/tools/agent_os_drift_check.py"
  else
    DRIFT=""
  fi
  if [ -n "$DRIFT" ] && [ -d "$REPO" ]; then
    /usr/bin/python3 "$DRIFT" --live-dir "$Q" --repo-dir "$REPO" > "$Q/state/agent-os-drift.txt" 2>&1 || true
    tail -40 "$Q/state/agent-os-drift.txt"
  else
    echo "skipped (need tools/agent_os_drift_check.py and a repo checkout)"
  fi
} >> "$OUT" 2>&1
printf '%s\twatchdog\tmidrun-selfcheck\t%s\n' "$(date '+%Y-%m-%d %H:%M:%S ET')" "$OUT" >> events.log
