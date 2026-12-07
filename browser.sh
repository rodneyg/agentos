#!/bin/bash
# Browser-only job runner. Does not use the Mini screen, mouse, keyboard,
# or Rodney's everyday Chrome. Usage:
#   ~/agent-queue/browser.sh <task-dir>
#   ~/agent-queue/browser.sh <task-dir> --cmd "shell command"
# Serializes on ~/agent-browser/browser.lock because one Chrome profile
# can only be used by one process at a time. Headless by default.
# Does not enable computer-use. Jobs that need Muse, a native file picker,
# or another desktop app should still use ~/agent-queue/screen.sh.
# Headless browser work may run while ~/agent-queue/PAUSED is set, because
# it does not take the Mini. Instagram Reels jobs are refused until
# check-logins.sh reports Meta is signed in.

set -euo pipefail
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
B="${AGENT_BROWSER_HOME:-$HOME/agent-browser}"
# shellcheck disable=SC1091
source "$B/env.sh"
DIR="$1"; shift
if [ -d "$DIR" ]; then touch "$DIR/.metadata_never_index" 2>/dev/null || true; fi

# Dec 4 2026: also mark ./repo and node_modules. Parent markers are not
# enough; mdworker was seen reading a fresh npm install anyway.
if [ -d "$DIR/repo" ]; then
  touch "$DIR/repo/.metadata_never_index" 2>/dev/null || true
  if [ -d "$DIR/repo/node_modules" ]; then
    touch "$DIR/repo/node_modules/.metadata_never_index" 2>/dev/null || true
  fi
fi
if [ -d "$DIR/node_modules" ]; then
  touch "$DIR/node_modules/.metadata_never_index" 2>/dev/null || true
fi
CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex
LOCKDIR="$B/browser.lock"
TICKETS="$B/tickets"
mkdir -p "$TICKETS" "$B/logs"
T="$TICKETS/$(date +%s%N 2>/dev/null || date +%s)-$$"
echo "$DIR" > "$T"
cleanup(){
  /usr/bin/python3 "$Q/tools/chrome_reaper.py" --queue "$Q" --job-exit "$DIR" --force >> "$Q/handoffs/chrome-cleanup-1120.log" 2>&1 || true
  rm -f "$T"
  [ "$(cat $LOCKDIR/pid 2>/dev/null)" = "$$" ] && rm -rf "$LOCKDIR"
}
trap cleanup EXIT; trap "exit 143" INT TERM
while true; do
  for f in "$TICKETS"/*; do [ -e "$f" ] || continue; p=${f##*-}; kill -0 "$p" 2>/dev/null || rm -f "$f"; done
  if [ -d "$LOCKDIR" ] && ! kill -0 "$(cat "$LOCKDIR/pid" 2>/dev/null)" 2>/dev/null; then rm -rf "$LOCKDIR"; fi
  if [ "$(ls "$TICKETS" 2>/dev/null | sort | head -1)" = "$(basename "$T")" ] && mkdir "$LOCKDIR" 2>/dev/null; then
    echo $$ > "$LOCKDIR/pid"
    echo "$DIR" > "$LOCKDIR/task"
    echo "browser.sh" > "$LOCKDIR/owner"
    break
  fi
  sleep 10
done
echo "$(date) start $DIR" >> "$B/logs/browser.log"

meta_signed_in() {
  # Reads the last check-logins JSON if it is fresh (under 30 minutes),
  # otherwise runs a new headless check. Returns 0 if Meta is signed in.
  local json="$B/logs/logins.json"
  local now age
  now=$(date +%s)
  if [ -f "$json" ]; then
    age=$(( now - $(stat -f '%m' "$json") ))
  else
    age=99999
  fi
  if [ "$age" -gt 1800 ]; then
    # Release our browser lock while the check runs, because the check
    # also takes the same profile lock. Re-acquire after.
    return 2
  fi
  /usr/bin/python3 - "$json" <<'PY'
import json, sys
p=sys.argv[1]
data=json.load(open(p))
meta=next((s for s in data.get("sites",[]) if s.get("id")=="meta"), None)
sys.exit(0 if meta and meta.get("signed_in") else 1)
PY
}

if [[ "$DIR" == *ig-reels-ep-* ]]; then
  # A first-time or stale check needs the profile, so we cannot hold
  # browser.lock and also run check-logins. For Reels, require a recent
  # successful check file rather than nesting launches.
  json="$B/logs/logins.json"
  ok=1
  if [ -f "$json" ]; then
    age=$(( $(date +%s) - $(stat -f '%m' "$json") ))
    if [ "$age" -le 1800 ]; then
      if /usr/bin/python3 - "$json" <<'PY'
import json, sys
data=json.load(open(sys.argv[1]))
meta=next((s for s in data.get("sites",[]) if s.get("id")=="meta"), None)
sys.exit(0 if meta and meta.get("signed_in") else 1)
PY
      then
        ok=0
      else
        ok=1
      fi
    else
      ok=1
    fi
  fi
  if [ "$ok" -ne 0 ]; then
    echo "$(date) refused $DIR (Meta not signed in or login check is stale/missing; run ~/agent-browser/check-logins.sh)" >> "$B/logs/browser.log"
    echo "Refusing to start $DIR on the browser lane. Meta is not signed in on the agent profile, or ~/agent-browser/logs/logins.json is missing or older than 30 minutes. Run ~/agent-browser/signin.sh, then ~/agent-browser/check-logins.sh."
    exit 2
  fi
fi

# Model routing (t1446u): cheaper model is the default. See tools/codex_model.py.
ROUTE=(); RM=gpt-6-luna; RE=low
if [ -f "$Q/tools/codex_model.py" ]; then
  eval "$(/usr/bin/python3 "$Q/tools/codex_model.py" --dir "$DIR" --print-shell)"
  case "${ROUTE_MODEL:-}" in gpt-6-luna|gpt-6.1-terra|gpt-6.2-sol|gpt-6.2-astra) RM="$ROUTE_MODEL" ;; esac
  case "${ROUTE_EFFORT:-}" in low|medium|high|xhigh) RE="$ROUTE_EFFORT" ;; esac
fi
ROUTE=(-m "$RM" -c "model_reasoning_effort=\"$RE\"")
# Board integrity (Dec 4 2026): stage the Board start/done update like claude.sh (board_task_update.py --event).
_board_update() { case "$(basename "$DIR")" in T-*) [ -f "$Q/tools/board_task_update.py" ] && /usr/bin/python3 "$Q/tools/board_task_update.py" --queue "$Q" --task "$DIR" --event "$1" --lane browser >/dev/null 2>&1 || true ;; esac; return 0; }
[ "${1:-}" != "--cmd" ] && _board_update start
if [ "${1:-}" = "--cmd" ]; then
  bash -c "$2"
else
  cd "$DIR" 
  "$CODEX" exec \
    --disable computer_use \
    --disable in_app_local_automation \
    --skip-git-repo-check \
    -s danger-full-access \
    -c approval_policy='"never"' \
    -c 'plugins."unified-computer-use@openai-bundled".enabled=false' \
    -c 'plugins."computer-use@openai-bundled".enabled=false' \
    "${ROUTE[@]}" \
    -C "$DIR" \
    "Read $HOME/agent-queue/TASK_RULES.md (if it exists) and TASK.md in this folder and do exactly what they say. Before debugging, run tools/postmortem.sh search <component/symptom> and read matching entries; append or update an entry when you find or resolve a bottleneck.  This is a browser-lane job. Use only the agent browser at $HOME/agent-browser through Playwright or CDP (require('$HOME/agent-browser/lib/launch.js').withBrowser). Do not use computer-use, the mouse, the keyboard, or Rodney's everyday Chrome. Do not open or focus windows. Run headless unless TASK.md requires a headed background window, and even then never steal focus. Never print secrets. Do not click Publish now unless TASK.md says to." \
    > "$DIR/codex.log" 2>&1
fi
_rc=$?
echo "$(date) done $DIR (exit $_rc)" >> "$B/logs/browser.log"
[ "${1:-}" != "--cmd" ] && _board_update done
exit 0
