#!/bin/bash
# Codex Cloud lane (added Nov 19 2026, Rodney t780u/t781u). Usage:
#   nohup ~/agent-queue/cloud.sh <task-dir> >/dev/null 2>&1 &
# Repo-only Vouch and SafeDose work (no Mini browser, no Mini-only files) runs
# on OpenAI's servers via `codex cloud exec`. Mini headless is the fallback
# if submit fails. Hard timeout default: 60 minutes (TIMEOUT_MIN cap 180).
# Lane runner (not the dispatcher). Follow ~/agent-queue/TASK_RULES.md and docs/LESSONS_DIGEST.md.
Q="${AGENT_QUEUE:-$HOME/agent-queue}"; DIR="$1"; shift

# Pin Node 22 for local JS installs (Products, 2026-11-29).
if [ -f "$Q/tools/js_env.sh" ]; then
  # shellcheck disable=SC1091
  . "$Q/tools/js_env.sh"
fi
[ -d "$DIR" ] || { echo "no dir $DIR"; exit 2; }
# t1669u: a hand-started runner registers itself (ledger row, dispatch-launched, claimed marker) so the dispatcher verifies and finishes it. No-op for dispatcher launches.
/usr/bin/python3 "${AGENT_QUEUE:-$HOME/agent-queue}/tools/direct_launch_register.py" "$DIR" "$(basename "$0")" $$ >> "${AGENT_QUEUE:-$HOME/agent-queue}/dispatch/direct-launch.log" 2>&1 || true
touch "$DIR/.metadata_never_index" 2>/dev/null || true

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

why="$(/usr/bin/python3 "$Q/cutoff_check.py" "$DIR" 2>&1)"
if [ $? = 3 ]; then
  echo "$(date) cloud deferred $DIR ($why)" >> "$Q/screen.log"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') DEFERRED by cutoff, not started: $why" >> "$DIR/DEFERRED.md"
  exit 75
fi
mkdir -p "$Q/cloud"
echo $$ > "$Q/cloud/$(basename "$DIR").pid"
echo "$(date) cloud start $DIR" >> "$Q/screen.log"
echo "$(date) cloud start $DIR" >> "$Q/cloud.log"
# Board integrity (Dec 4 2026): stage the Board start/done update like claude.sh (board_task_update.py --event).
_board_update() { case "$(basename "$DIR")" in T-*) [ -f "$Q/tools/board_task_update.py" ] && /usr/bin/python3 "$Q/tools/board_task_update.py" --queue "$Q" --task "$DIR" --event "$1" --lane cloud >/dev/null 2>&1 || true ;; esac; return 0; }
_board_update start
run_cloud_job() {
  if [ -f "$Q/tools/run_with_timeout.py" ]; then
    /usr/bin/python3 "$Q/tools/run_with_timeout.py" --dir "$DIR" --default-min 60 --lane cloud --queue "$Q" "$@"
  else
    local cwd="" out=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --cwd) cwd="$2"; shift 2 ;;
        --stdout) out="$2"; shift 2 ;;
        --) shift; break ;;
        *) break ;;
      esac
    done
    if [ -n "$cwd" ] && [ -n "$out" ]; then (cd "$cwd" && "$@") > "$out" 2>&1
    elif [ -n "$cwd" ]; then (cd "$cwd" && "$@")
    elif [ -n "$out" ]; then "$@" > "$out" 2>&1
    else "$@"; fi
  fi
}
# PR standard (rules/PR_STANDARD_RULE.md, Dec 4 2026): this lane opens its PR in tools/cloud_run.py, which now writes the
# standard title (type(scope): summary), the six-section body, Proof and README lines and the README What's new entry.
# Any follow-up PR work in this lane uses tools/ship_pr.py.
run_cloud_job --cwd "$DIR" --stdout "$DIR/codex.log" -- /usr/bin/python3 "$Q/tools/cloud_run.py" "$DIR"
rc=$?
if [ "$rc" = "79" ]; then
  # Cloud PR failed checks: Mini headless fixes CI on the same branch once (added Nov 19 2026 8 PM ET).
  echo "$(date) cloud ci-fix-headless $DIR" >> "$Q/screen.log"
  echo "$(date) cloud ci-fix-headless $DIR" >> "$Q/cloud.log"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') Cloud PR checks failed; Mini headless CI fix started." >> "$DIR/CHECKPOINT.md"
  export CLOUD_PARENT=1
  /bin/bash "$Q/headless.sh" "$DIR"
  rc=$?
elif [ "$rc" = "78" ]; then
  echo "$(date) cloud fallback-headless $DIR" >> "$Q/screen.log"
  echo "$(date) cloud fallback-headless $DIR" >> "$Q/cloud.log"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') Cloud submit failed; falling back to Mini headless." >> "$DIR/CHECKPOINT.md"
  export CLOUD_PARENT=1
  /bin/bash "$Q/headless.sh" "$DIR"
  rc=$?
fi
echo "$(date) cloud done $DIR (exit $rc)" >> "$Q/screen.log"
echo "$(date) cloud done $DIR (exit $rc)" >> "$Q/cloud.log"
_board_update done
rm -f "$Q/cloud/$(basename "$DIR").pid"
exit $rc
