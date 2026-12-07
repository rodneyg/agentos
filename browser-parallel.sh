#!/bin/bash
# browser-parallel lane (added Nov 19 2026, Rodney t772u). Usage:
#   nohup ~/agent-queue/browser-parallel.sh <task-dir> >/dev/null 2>&1 &            (Codex via headless.sh)
#   nohup ~/agent-queue/browser-parallel.sh <task-dir> --cmd "node flow.mjs" &       (deterministic script, no Codex)
# For browser work that needs NO real mouse/keyboard and NO Rodney everyday-Chrome session:
# public pages, local pages, logged-out forms, read-only extraction. Each job gets its own
# chrome-headless-shell + throwaway profile + CDP port via tools/bp_browser.mjs. No screen lock.
# Capped by slots in bp-slots/ (cap in BP_CAP, default 4; tested 3, 4 and 6 at once with 0 failures).
# Exclusive-input work (file pickers, uploads, Muse/desktop apps, peekaboo, anything in Rodney's
# Chrome) stays on screen.sh. Signed-in sites: put PROFILE (one line: agent-parallel) in the task dir;
# jobs then use withProfileTab(site, fn) from tools/bp_browser.mjs (own background tab, per-site lock). Rollback: stop using this lane; nothing else depends on it.
Q="${AGENT_QUEUE:-$HOME/agent-queue}"; DIR="$1"; shift
[ -d "$DIR" ] || { echo "no dir $DIR"; exit 2; }
# t1669u: a hand-started runner registers itself (ledger row, dispatch-launched, claimed marker) so the dispatcher verifies and finishes it. No-op for dispatcher launches.
/usr/bin/python3 "${AGENT_QUEUE:-$HOME/agent-queue}/tools/direct_launch_register.py" "$DIR" "$(basename "$0")" $$ >> "${AGENT_QUEUE:-$HOME/agent-queue}/dispatch/direct-launch.log" 2>&1 || true
touch "$DIR/.metadata_never_index" 2>/dev/null || true
# Nov 20 4:54 PM ET: do not start a new browser job while Chrome is already heavy.
if [ -f "$Q/tools/chrome_pressure.py" ] && ! /usr/bin/python3 "$Q/tools/chrome_pressure.py" --queue "$Q" >/dev/null; then
  echo "$(date) browser-parallel chrome-heavy defer $DIR" >> "$Q/screen.log"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') DEFERRED: Chrome is heavy; not launching a new browser job. See CHROME_HEAVY.flag." >> "$DIR/DEFERRED.md"
  exit 75
fi
CAP=$(head -1 "$Q/BP_CAP" 2>/dev/null | tr -dc 0-9); CAP=${CAP:-4}
# t778u: swap growth / memory strain may lower the effective browser cap only.
# BP_CAP file stays the configured max. Headless Codex is not throttled here.
STATE_FILE="$Q/dispatch/capacity.state"
if [ -f "$STATE_FILE" ]; then
  now=$(date +%s)
  mtime=$(stat -f %m "$STATE_FILE" 2>/dev/null || echo 0)
  if [ $((now - mtime)) -le 900 ]; then
    eff=$(awk -F= '/^BP_EFFECTIVE_CAP=/ {print $2; exit}' "$STATE_FILE")
    case "$eff" in
      ''|*[!0-9]*) ;;
      *) if [ "$eff" -lt "$CAP" ]; then CAP=$eff; fi ;;
    esac
  fi
fi
S="$Q/bp-slots"; mkdir -p "$S"; SLOT=""
release(){
  /usr/bin/python3 "$Q/tools/chrome_reaper.py" --queue "$Q" --job-exit "$DIR" --force >> "$Q/handoffs/chrome-cleanup-1120.log" 2>&1 || true
  [ -n "$SLOT" ] && [ "$(cat "$SLOT/pid" 2>/dev/null)" = "$$" ] && rm -rf "$SLOT"
}
trap release EXIT; trap "exit 143" INT TERM
refresh_cap(){
  CAP=$(head -1 "$Q/BP_CAP" 2>/dev/null | tr -dc 0-9); CAP=${CAP:-4}
  if [ -f "$STATE_FILE" ]; then
    now=$(date +%s)
    mtime=$(stat -f %m "$STATE_FILE" 2>/dev/null || echo 0)
    if [ $((now - mtime)) -le 900 ]; then
      eff=$(awk -F= '/^BP_EFFECTIVE_CAP=/ {print $2; exit}' "$STATE_FILE")
      case "$eff" in
        ''|*[!0-9]*) ;;
        *) if [ "$eff" -lt "$CAP" ]; then CAP=$eff; fi ;;
      esac
    fi
  fi
}
while [ -z "$SLOT" ]; do
  refresh_cap
  for d in "$S"/slot*; do [ -d "$d" ] || continue; kill -0 "$(cat "$d/pid" 2>/dev/null)" 2>/dev/null || rm -rf "$d"; done
  if [ -f "$Q/PAUSED" ]; then sleep 20; continue; fi
  # Nov 20 4:58 PM ET: do not take a browser-parallel slot while Chrome is heavy (cap 0).
  if [ "${CAP:-0}" -lt 1 ]; then
    echo "$(date) bp chrome-heavy wait $DIR" >> "$Q/bp.log"
    sleep 20
    continue
  fi
  for i in $(seq 1 "$CAP"); do if mkdir "$S/slot$i" 2>/dev/null; then echo $$ > "$S/slot$i/pid"; echo "$DIR" > "$S/slot$i/task"; SLOT="$S/slot$i"; break; fi; done
  [ -z "$SLOT" ] && sleep 5
done
PROF="${PROFILE:-$(head -1 "$DIR/PROFILE" 2>/dev/null | tr -d '[:space:]')}"
if [ -n "$PROF" ]; then
  [ "$PROF" = "agent-parallel" ] || { echo "$(date) bp refused $DIR (unknown PROFILE $PROF)" >> "$Q/bp.log"; exit 2; }
  export BP_PROFILE=agent-parallel
  /bin/bash "$Q/profiles/agent-parallel.sh" status | grep -q RUNNING || /bin/bash "$Q/profiles/agent-parallel.sh" headless
fi
echo "$(date) bp start $DIR ($(basename "$SLOT") of $CAP)" >> "$Q/bp.log"
# Hard timeout (Rodney t775u): default 20 min, TIMEOUT_MIN override cap 180.
# Sets JOB_TIMEOUT_APPLIED so a nested headless.sh does not start a second watchdog.
run_bp_job() {
  if [ -f "$Q/tools/run_with_timeout.py" ]; then
    /usr/bin/python3 "$Q/tools/run_with_timeout.py" --dir "$DIR" --default-min 20 --lane browser-parallel --queue "$Q" "$@"
  else
    local cwd=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --cwd) cwd="$2"; shift 2 ;;
        --) shift; break ;;
        *) break ;;
      esac
    done
    if [ -n "$cwd" ]; then (cd "$cwd" && "$@"); else "$@"; fi
  fi
}
if [ "$1" = "--cmd" ]; then
  run_bp_job --cwd "$DIR" -- env BP_LANE=1 bash -c "$2"
  rc=$?
else
  run_bp_job -- env BP_LANE=1 /bin/bash "$Q/headless.sh" "$DIR"
  rc=$?
fi
echo "$(date) bp done $DIR (exit $rc)" >> "$Q/bp.log"
exit $rc
