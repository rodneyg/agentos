#!/bin/bash
# Gemini headless lane for Rodney's Google AI Pro subscription.
# Official status (Gemini CLI README and Google Developers Blog, June 18, 2026):
# Google AI Pro / Ultra and the free consumer tier moved from Gemini CLI (`gemini`)
# to Antigravity CLI (`agy`). This lane therefore runs `agy -p`, not `gemini -p`.
# Usage: ~/agent-queue/gemini.sh <task-dir>
#        ~/agent-queue/gemini.sh <task-dir> --cmd "shell command"
#
# Honors TIMEOUT_MIN (default 60, cap 180) via tools/run_with_timeout.py, writes
# RESULT.md (model) plus gemini.log / gemini.json, then runs VERIFY.sh when present.
# Never route sends, applications, purchases, or Rodney's signed-in sessions here.
set -euo pipefail
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
DIR="${1:-}"
shift || true
export PATH="$HOME/.local/bin:$PATH"

# Pin Node 22 for local JS installs (Products, 2026-11-29).
if [ -f "$Q/tools/js_env.sh" ]; then
  # shellcheck disable=SC1091
  . "$Q/tools/js_env.sh"
fi
AGY="${AGY_BIN:-$HOME/.local/bin/agy}"

[ -n "$DIR" ] && [ -d "$DIR" ] || { echo "no dir $DIR" >&2; exit 2; }
DIR="$(cd "$DIR" && pwd)"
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

NAME="$(basename "$DIR")"

# Dec 4 2026: every attempt (including 3-second wrapper crashes before agy starts)
# must leave an exit code and the first lines of stderr / gemini.log in this folder.
ATTEMPT_LOG="$DIR/gemini-attempt.log"
WRAPPER_ERR="$DIR/gemini-wrapper.err"
_log_gemini_attempt() {
  local rc="${1:-0}"
  local phase="${2:-exit}"
  {
    echo "----- $(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET') phase=$phase exit=$rc -----"
    echo "dir=$DIR pid=$$"
    if [ -s "$WRAPPER_ERR" ]; then
      echo "wrapper stderr (first 20 lines):"
      sed -n '1,20p' "$WRAPPER_ERR"
    else
      echo "wrapper stderr: (empty)"
    fi
    for _f in gemini.log gemini-continue.log gemini-cmd.log; do
      if [ -s "$DIR/$_f" ]; then
        echo "$_f (first 20 lines):"
        sed -n "1,20p" "$DIR/$_f"
      fi
    done
  } >> "$ATTEMPT_LOG" 2>/dev/null || true
  echo "$(date) gemini $phase $DIR (exit $rc)" >> "$Q/screen.log" 2>/dev/null || true
}
_gemini_err() {
  local rc=$?
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET') ERR exit=$rc line=${BASH_LINENO[0]:-?} cmd: ${BASH_COMMAND:-?}" >> "$WRAPPER_ERR" 2>/dev/null || true
}
_gemini_exit() {
  local rc=$?
  _log_gemini_attempt "$rc" "exit"
  rm -f "$Q/gemini/${NAME}.pid" 2>/dev/null || true
}
trap '_gemini_err' ERR
trap '_gemini_exit' EXIT


if [ ! -x "$AGY" ]; then
  echo "$(date) gemini lane missing agy at $AGY" >> "$Q/screen.log"
  echo "ERROR: Antigravity CLI (agy) is not installed at $AGY." | tee -a "$WRAPPER_ERR" >&2
  if [ ! -s "$DIR/RESULT.md" ]; then
    printf '%s\n' "STATUS: FAILED" "" "Antigravity CLI (agy) is not installed at $AGY." "" "## How we verified" "- Wrapper checked AGY_BIN/$AGY before launch" "- RESULT.md was written by the wrapper on this early exit" > "$DIR/RESULT.md"
  fi
  exit 2
fi

why="$(/usr/bin/python3 "$Q/cutoff_check.py" "$DIR" 2>&1)" || rc=$?
if [ "${rc:-0}" = "3" ]; then
  echo "$(date) gemini deferred $DIR ($why)" >> "$Q/screen.log"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') DEFERRED by cutoff, not started: $why" >> "$DIR/DEFERRED.md"
  exit 75
fi

PBTEXT=""
pb=""
if [ -f "$DIR/PLAYBOOK" ]; then
  pb="$Q/playbooks/$(head -1 "$DIR/PLAYBOOK" | tr -d '[:space:]')"
fi
if [ -n "$pb" ] && [ -f "$pb" ]; then
  PBTEXT="PLAYBOOK ($pb). Read it first. Before you exit, append one Run log entry (date/time ET, outcome, what went wrong, what fixed it, what would make the next run faster) and update Proven steps or Known failures if you found a better way. Never put secrets in it.
----- playbook start -----
$(head -c 14000 "$pb")
----- playbook end -----
"
fi

mkdir -p "$Q/gemini"
echo $$ > "$Q/gemini/${NAME}.pid"

# Read-only extra workspace dir, optional. Prefer a clone inside the task folder.
ADD=()
if [ -f "$DIR/REPO_DIR" ]; then
  rd="$(head -1 "$DIR/REPO_DIR" | tr -d '[:space:]')"
  if [ -d "$rd" ]; then
    ADD+=(--add-dir "$rd")
  fi
elif [ -d "$DIR/repo" ]; then
  ADD+=(--add-dir "$DIR/repo")
fi

# Never spend AI credit overages. Purchases are not allowed.
SETTINGS="$DIR/.agy-settings.json"
if [ ! -f "$SETTINGS" ]; then
  printf '%s\n' '{"useG1Credits": false}' > "$SETTINGS"
fi

# TIMEOUT_MIN: default 60, cap 180, same as headless.sh.
TMIN=60
if [ -f "$DIR/TIMEOUT_MIN" ]; then
  raw="$(head -1 "$DIR/TIMEOUT_MIN" | tr -d '[:space:]')"
  case "$raw" in
    ''|*[!0-9]*) ;;
    *) TMIN="$raw" ;;
  esac
fi
[ "$TMIN" -lt 1 ] && TMIN=60
[ "$TMIN" -gt 180 ] && TMIN=180
# Give agy a slightly shorter print timeout so it can exit before the wrapper kills it.
if [ "$TMIN" -le 2 ]; then PRINT_TO="${TMIN}m"; else PRINT_TO="$((TMIN - 1))m"; fi

PROMPT_TAIL=" PR standard (rules/PR_STANDARD_RULE.md, Rodney Dec 4 2026): open and merge every PR in a Rodney repo with python3 ~/agent-queue/tools/ship_pr.py (title type(scope): summary; body Purpose, Alignment, Problem, Before, Now, Reasoning, then Proof and README lines; README What's new entry); never hand-write gh pr create. Finish and exit as soon as the completion criteria are met. Never poll an external status for more than 5 minutes. Record it as a follow-up and exit. Hard wrapper timeouts kill overruns."
HL_PROMPT="Read $Q/TASK_RULES.md and TASK.md in this folder and do exactly what they say. Before debugging, run tools/postmortem.sh search <component/symptom> and read matching entries; append or update an entry when you find or resolve a bottleneck.  This is a GEMINI/ANTIGRAVITY headless job: no screen, no Chrome GUI, no computer-use, no Messages, no sends, no job applications, no purchases, and no use of Rodney's signed-in website sessions. Isolation: work only in this task folder and a temp dir you create under it with mktemp. You may read a repo at ./repo or a path in REPO_DIR, but do not modify files outside this task folder. Never edit shared files except by appending with a lock (python3 fcntl.flock, or flock if present) for logs and TSVs. No global installs or config changes mid-run. Write RESULT.md in this task folder before you exit. First line of RESULT.md must be exactly STATUS: SUCCESS, STATUS: BLOCKED or STATUS: FAILED. Include counts, evidence paths, and a section headed exactly ## How we verified naming at least two independent checks. Never print secrets, tokens, or API keys. Consequential decisions rule (Rodney t1921u, permanent): never make a consequential change to his employment history or resume, money or payments, legal or IP commitments, relationships, sensitive personal information, or anything irreversible without his explicit approval (a RODNEY_APPROVAL file in this folder citing his message); general autonomy instructions are not approval. Never override a source of truth he designated or turn an assumption or inference into fact; on a conflict, write the evidence in RESULT.md as STATUS: BLOCKED and do not decide it. Ordinary engineering, research and maintenance continue normally. Standing rules (TASK_RULES.md 'Collective agent capability'): keep the capability map current; try at least five materially different approaches, including other agents, before STATUS: BLOCKED and log them in ATTEMPTS.md (an agent-browser passkey or sign-in wall must first be retried in Rodney's regular Chrome or handed to a screen-lane recovery loop; unapproved pay, binding signature, or send still stays with Rodney); chain agents when that gets a better result; treat scores older than 30 days or from before a version update as STALE and never treat a stale failure as a hard no.${PROMPT_TAIL}"
# Agent OS defaults (Rodney, Dec 2 2026, permanent): ambitious output + aggressive 24/7 operation, loaded from code.
if [ -f "$Q/tools/agent_os_defaults.py" ]; then
  _AOS_LINE="$(/usr/bin/python3 "$Q/tools/agent_os_defaults.py" prompt-line 2>/dev/null || true)"
  if [ -n "$_AOS_LINE" ]; then HL_PROMPT="${HL_PROMPT} ${_AOS_LINE}"; fi
fi

echo "$(date) gemini start $DIR timeout_min=$TMIN" >> "$Q/screen.log"
# Board integrity (Dec 4 2026): stage the Board start/done update like claude.sh (board_task_update.py --event).
_board_update() { case "$(basename "$DIR")" in T-*) [ -f "$Q/tools/board_task_update.py" ] && /usr/bin/python3 "$Q/tools/board_task_update.py" --queue "$Q" --task "$DIR" --event "$1" --lane gemini >/dev/null 2>&1 || true ;; esac; return 0; }
[ "${1:-}" != "--cmd" ] && _board_update start

run_gemini_job() {
  local out="$1"; shift
  if [ -f "$Q/tools/run_with_timeout.py" ]; then
    /usr/bin/python3 "$Q/tools/run_with_timeout.py" --dir "$DIR" --default-min "$TMIN" --lane gemini --queue "$Q" --cwd "$DIR" --stdout "$out" "$@"
  else
    (cd "$DIR" && "$@") > "$out" 2>&1
  fi
}

if [ "${1:-}" = "--cmd" ]; then
  run_gemini_job "$DIR/gemini-cmd.log" -- bash -c "$2"
  rc=$?
  echo "$(date) gemini done $DIR (exit $rc cmd)" >> "$Q/screen.log"
  exit "$rc"
fi

# Ensure RESULT.md exists on every exit path except --cmd (Nov 20 4:46 PM ET).
# Quota and runner crashes used to leave no RESULT, so dispatch recorded MISSING
# and kept launching more gemini jobs while the individual quota was exhausted.
write_missing_result() {
  local status="$1" reason="$2"
  if [ -s "$DIR/RESULT.md" ]; then
    return 0
  fi
  if [ "$status" = "BLOCKED" ]; then
    /usr/bin/python3 "$Q/tools/gemini_quota.py" --queue "$Q" --task "$DIR" --write-blocked "$reason"
  else
    /usr/bin/python3 "$Q/tools/gemini_quota.py" --queue "$Q" --task "$DIR" --write-failed "$reason"
  fi
}

record_quota_if_hit() {
  /usr/bin/python3 "$Q/tools/gemini_quota.py" --queue "$Q" --task "$DIR" --check-logs "$@"
}

# COS-43 (Nov 22 2026): an expired Antigravity sign-in makes agy open an OAuth window on Rodney's desktop.
# While state/AGY_AUTH_EXPIRED exists, never call agy (not even after the quota reset).
if [ -f "$Q/state/AGY_AUTH_EXPIRED" ]; then
  echo "$(date) gemini lane refused $DIR (AGY_AUTH_EXPIRED)" >> "$Q/screen.log"
  echo "ERROR: Antigravity sign-in expired; agy not called (state/AGY_AUTH_EXPIRED)." | tee -a "$WRAPPER_ERR" >&2
  exit 6
fi

# Read GEMINI_QUOTA.txt before any agy call. No per-job sign-in/auth probe
# (Rodney, Nov 20 2026 5:54 PM ET): those probes burned 71 checks after
# today's 4:24 PM exhaustion. One auth check per lane at most after a reset,
# never one per ticket, and never a retry/auth loop while quota is blocked.
if ! /usr/bin/python3 "$Q/tools/gemini_quota.py" --queue "$Q" --task "$DIR" --preflight; then
  pre_rc=$?
  echo "$(date) gemini preflight blocked $DIR (exit $pre_rc)" >> "$Q/screen.log"
  echo "ERROR: Gemini lane preflight failed (quota blocked or not clear to start). See GEMINI_QUOTA.txt." | tee -a "$WRAPPER_ERR" >&2
  exit 6
fi

run_once() {
  local logf="$1"
  local prompt="$2"
  # --mode=auto with sandbox matches a personal Google AI Pro account on macOS.
  # --dangerously-skip-permissions prevents a headless hang on tool approval.
  # --settings keeps AI credit overages off.
  run_gemini_job "$logf" -- "$AGY" -p "$prompt" \
    --output-format json \
    --print-timeout "$PRINT_TO" \
    --mode=auto \
    --sandbox \
    --dangerously-skip-permissions \
    --settings "$SETTINGS" \
    ${ADD[@]+"${ADD[@]}"}  # bash 3.2 + set -u: empty array is "unbound" (T-1517 crash, Nov 20 3:44 PM)
}

MAIN_PROMPT="${PBTEXT}${HL_PROMPT}"
# set +e: a non-zero agy exit used to abort the script under set -e before
# RESULT.md or the continuation pass could be written (MISSING in dispatch).
set +e
run_once "$DIR/gemini.log" "$MAIN_PROMPT"
rc=$?
set -e
_log_gemini_attempt "$rc" "main"
cp -f "$DIR/gemini.log" "$DIR/gemini.json" 2>/dev/null || true

if record_quota_if_hit "$DIR/gemini.log"; then
  echo "$(date) gemini quota exhausted after main $DIR" >> "$Q/screen.log"
  exit 6
fi

if [ ! -s "$DIR/RESULT.md" ] && [ ! -f "$DIR/TIMEOUT.md" ] && [ ! -f "$DIR/CONTINUED" ]; then
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET')" > "$DIR/CONTINUED"
  echo "$(date) gemini continue $DIR (no RESULT.md after exit $rc)" >> "$Q/screen.log"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') Runner exited without RESULT.md; continuation pass started." >> "$DIR/CHECKPOINT.md"
  CONT_PROMPT="You already started this task and stopped before finishing. Do not stop to report progress. Read CHECKPOINT.md, continue from the last completed step, finish the task, and write RESULT.md (first line exactly STATUS: SUCCESS, STATUS: BLOCKED or STATUS: FAILED) before you end your turn. ${HL_PROMPT}"
  set +e
  run_once "$DIR/gemini-continue.log" "$CONT_PROMPT"
  rc=$?
  set -e
  _log_gemini_attempt "$rc" "continue"
fi

if record_quota_if_hit "$DIR/gemini.log" "$DIR/gemini-continue.log"; then
  echo "$(date) gemini quota exhausted after continue $DIR" >> "$Q/screen.log"
  exit 6
fi

# Lane-local VERIFY.sh (dispatch also runs this if the job is on the board).
if [ -s "$DIR/RESULT.md" ] && [ -f "$DIR/VERIFY.sh" ]; then
  set +e
  (
    cd "$DIR"
    /bin/bash VERIFY.sh
  ) > "$DIR/verify.log" 2>&1
  vrc=$?
  set -e
  if [ "$vrc" -eq 0 ]; then
    echo "PASS" > "$DIR/VERIFY_OUT.md"
  else
    echo "FAIL" > "$DIR/VERIFY_OUT.md"
    echo "$(date) gemini verify FAIL $DIR (exit $vrc)" >> "$Q/screen.log"
    if [ "$rc" -eq 0 ]; then rc=1; fi
  fi
fi

if [ ! -s "$DIR/RESULT.md" ] && [ ! -f "$DIR/TIMEOUT.md" ]; then
  write_missing_result FAILED "Runner exited without RESULT.md (exit ${rc:-1}). See gemini.log."
  if [ "${rc:-0}" -eq 0 ]; then rc=1; fi
fi

echo "$(date) gemini done $DIR (exit $rc)" >> "$Q/screen.log"
[ "${1:-}" != "--cmd" ] && _board_update done
exit "$rc"
