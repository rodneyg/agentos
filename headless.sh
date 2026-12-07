#!/bin/bash
# Headless Codex job runner (no screen, no Chrome GUI, no computer-use). Runs in parallel with screen.sh.
# Usage: ~/agent-queue/headless.sh <task-dir>      (run it with nohup ... & )
#        ~/agent-queue/headless.sh <task-dir> --cmd "shell command"
# Obeys ~/agent-queue/CUTOFF via cutoff_check.py, prepends the job's playbook if $DIR/PLAYBOOK names one,
# and registers its pid in ~/agent-queue/headless/ so autopause.sh can SIGSTOP it and resume.sh can SIGCONT it.
Q="${AGENT_QUEUE:-$HOME/agent-queue}"; DIR="$1"; shift
CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex
[ -d "$DIR" ] || { echo "no dir $DIR"; exit 2; }
# t1669u: a hand-started runner registers itself (ledger row, dispatch-launched, claimed marker) so the dispatcher verifies and finishes it. No-op for dispatcher launches.
/usr/bin/python3 "${AGENT_QUEUE:-$HOME/agent-queue}/tools/direct_launch_register.py" "$DIR" "$(basename "$0")" $$ >> "${AGENT_QUEUE:-$HOME/agent-queue}/dispatch/direct-launch.log" 2>&1 || true
touch "$DIR/.metadata_never_index" 2>/dev/null  # keep job checkouts out of Spotlight (load fix, Nov 20)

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

# t1576u follow-up (Nov 27 2026): background niceness so a headless job cannot
# pin cores away from the screen lane, and cap jest/expo/metro worker fan-out
# (two SafeDose expo export jobs pushed 1-minute load into the 50s).
export JEST_MAX_WORKERS="${JEST_MAX_WORKERS:-2}"
export UV_THREADPOOL_SIZE="${UV_THREADPOOL_SIZE:-2}"
export npm_config_jobs="${npm_config_jobs:-2}"
export WORKERS="${WORKERS:-2}"
export METRO_MAX_WORKERS="${METRO_MAX_WORKERS:-2}"

# Pin Node 22 for local JS installs (Products, 2026-11-29).
if [ -f "$Q/tools/js_env.sh" ]; then
  # shellcheck disable=SC1091
  . "$Q/tools/js_env.sh"
fi
/usr/bin/renice 10 $$ >/dev/null 2>&1 || true
/usr/sbin/taskpolicy -b -p $$ >/dev/null 2>&1 || true
why="$(/usr/bin/python3 "$Q/cutoff_check.py" "$DIR" 2>&1)"
if [ $? = 3 ]; then
  echo "$(date) headless deferred $DIR ($why)" >> "$Q/screen.log"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') DEFERRED by cutoff, not started: $why" >> "$DIR/DEFERRED.md"
  exit 75
fi
PBTEXT=""
pb=""
if [ -f "$DIR/PLAYBOOK" ]; then pb="$Q/playbooks/$(head -1 "$DIR/PLAYBOOK" | tr -d '[:space:]')"; else
  case "$(basename "$DIR")" in
    jobs-ai-roles-*|*sourcing*) pb="$Q/playbooks/job-sourcing.md" ;;
    *greenhouse*) pb="$Q/playbooks/greenhouse-apply.md" ;;
    *ashby*) pb="$Q/playbooks/ashby-apply.md" ;;
    *vouch-live*) pb="$Q/playbooks/vouch-live-test.md" ;;
  esac
fi
if [ -n "$pb" ]; then
  [ -f "$pb" ] && PBTEXT="PLAYBOOK ($pb). Read it first. Before you exit, append one Run log entry (date/time ET, outcome, what went wrong, what fixed it, what would make the next run faster) and update Proven steps or Known failures if you found a better way. Never put secrets in it.
----- playbook start -----
$(head -c 14000 "$pb")
----- playbook end -----
"
fi
if [ "${CLOUD_PARENT:-}" = "1" ]; then
  : # cloud.sh already registered this job; do not also count it against the headless cap
else
  echo $$ > "$Q/headless/$(basename "$DIR").pid"
  # Nov 19 2026 8 PM ET (T-773 stale pid): always drop our pid file when this wrapper exits.
  trap 'rm -f "$Q/headless/$(basename "$DIR").pid"; /usr/bin/python3 "$Q/tools/chrome_reaper.py" --queue "$Q" --job-exit "$DIR" --force >> "$Q/handoffs/chrome-cleanup-1120.log" 2>&1 || true' EXIT
fi
# Model routing (t1446u): cheaper model is the default. Opt in with MODEL_TIER=high
# or model_tier: high in TASK.md. tools/codex_model.py is the single resolver.
# Allowlist still matches the Nov 18 verified ids (luna, terra, sol, astra).
ROUTE=(); RM=gpt-6-luna; RE=low
if [ -f "$Q/tools/codex_model.py" ]; then
  eval "$(/usr/bin/python3 "$Q/tools/codex_model.py" --dir "$DIR" --print-shell)"
  case "${ROUTE_MODEL:-}" in gpt-6-luna|gpt-6.1-terra|gpt-6.2-sol|gpt-6.2-astra) RM="$ROUTE_MODEL" ;; esac
  case "${ROUTE_EFFORT:-}" in low|medium|high|xhigh) RE="$ROUTE_EFFORT" ;; esac
fi
ROUTE=(-m "$RM" -c "model_reasoning_effort=\"$RE\"")
echo "$(date) headless start $DIR model=$RM effort=$RE" >> "$Q/screen.log"
# Board integrity (Dec 4 2026): stage the Board start/done update like claude.sh (board_task_update.py --event).
_board_update() { case "$(basename "$DIR")" in T-*) [ -f "$Q/tools/board_task_update.py" ] && /usr/bin/python3 "$Q/tools/board_task_update.py" --queue "$Q" --task "$DIR" --event "$1" --lane headless >/dev/null 2>&1 || true ;; esac; return 0; }
[ "${1:-}" != "--cmd" ] && _board_update start
# Hard timeout (Rodney t775u): default 60 min, TIMEOUT_MIN override cap 180.
# If browser-parallel.sh already wrapped this job, skip a second watchdog.
PROMPT_TAIL=" PR standard (rules/PR_STANDARD_RULE.md, Rodney Dec 4 2026): open and merge every PR in a Rodney repo with python3 ~/agent-queue/tools/ship_pr.py (title type(scope): summary; body Purpose, Alignment, Problem, Before, Now, Reasoning, then Proof and README lines; README What's new entry); never hand-write gh pr create. Finish and exit as soon as the completion criteria are met. Never poll an external status (scans, processing, reviews) for more than 5 minutes. Record it as a follow-up and exit. Hard wrapper timeouts kill overruns."
HL_PROMPT=""
read -r -d "" HL_PROMPT <<PROMPT_EOF || true
Read $HOME/agent-queue/TASK_RULES.md and TASK.md in this folder and do exactly what they say. Before debugging, run tools/postmortem.sh search <component/symptom> and read matching entries; append or update an entry when you find or resolve a bottleneck.  This is a HEADLESS job: no screen, no Chrome GUI, no computer-use, no Messages. Isolation: work only in this task folder and a temp dir you create under it with mktemp. Never edit shared files except by appending with a lock (python3 fcntl.flock, or flock if present) for logs, TSVs, and Sheets. Exception, always allowed: ~/agent-queue/apply-locks/ reservation files, NEW ~/agent-queue/resumes/<company>-<role-slug>/ folders, ~/playwright-flows/runs/, and any NEW file or shared-file change that TASK.md explicitly names (TASK.md wins when it lists allowed shared writes). If you need a browser, use headless Playwright or a separate profile per $HOME/agent-queue/NON_INTERRUPTING_BROWSER.md; never close, reuse, or focus other jobs' windows or tabs. Git work uses your own worktree or branch. No global installs or config changes mid-run. Pick a free random port. Consequential decisions rule (Rodney t1921u, permanent): never make a consequential change to his employment history or resume, money or payments, legal or IP commitments, relationships, sensitive personal information, or anything irreversible without his explicit approval (a RODNEY_APPROVAL file in this folder citing his message); general autonomy instructions are not approval. Never override a source of truth he designated or turn an assumption or inference into fact; on a conflict, write the evidence in RESULT.md as STATUS: BLOCKED and do not decide it. Ordinary engineering, research and maintenance continue normally. Standing rules (TASK_RULES.md Collective agent capability): keep the capability map current; try at least five materially different approaches, including other agents, before STATUS: BLOCKED and log them in ATTEMPTS.md (an agent-browser passkey or sign-in wall must first be retried in Rodney's regular Chrome or handed to a screen-lane recovery loop; unapproved pay, binding signature, or send still stays with Rodney); chain agents when that gets a better result; treat scores older than 30 days or from before a version update as STALE and never treat a stale failure as a hard no.${PROMPT_TAIL}
PROMPT_EOF
[ -f "$Q/tools/handoff_prompt.sh" ] && . "$Q/tools/handoff_prompt.sh" && HL_PROMPT="$(handoff_prompt_adjust "$DIR" "$HL_PROMPT")"
# Agent OS defaults (Rodney, Dec 2 2026, permanent): ambitious output + aggressive 24/7 operation, loaded from code.
if [ -f "$Q/tools/agent_os_defaults.py" ]; then
  _AOS_LINE="$(/usr/bin/python3 "$Q/tools/agent_os_defaults.py" prompt-line 2>/dev/null || true)"
  if [ -n "$_AOS_LINE" ]; then HL_PROMPT="${HL_PROMPT} ${_AOS_LINE}"; fi
fi
# Efficiency (Rodney, voice, Dec 4 2026 7:32 PM ET): resume from a mid-task HANDOFF.md instead of restarting
# (tools/task_handoff.py, rules/HANDOFF_RULE.md); session-batch context when the leader runs this ticket
# (tools/session_batch.py); cached gh reads on PATH (tools/lookup_cache.py, AQ_CACHE_BYPASS=1 skips).
[ -d "$Q/tools/cache-bin" ] && [ "${AQ_CACHE_BYPASS:-}" != "1" ] && export PATH="$Q/tools/cache-bin:$PATH"
if [ -f "$Q/tools/task_handoff.py" ]; then
  _HO_LINE="$(/usr/bin/python3 "$Q/tools/task_handoff.py" prompt-line "$DIR" --tool codex 2>/dev/null || true)"
  if [ -n "$_HO_LINE" ]; then HL_PROMPT="${_HO_LINE} ${HL_PROMPT}"; fi
fi
if [ -n "${BATCH_ID:-}" ] && [ -f "$Q/tools/session_batch.py" ]; then
  _SB_LINE="$(/usr/bin/python3 "$Q/tools/session_batch.py" prompt-line "$DIR" 2>/dev/null || true)"
  if [ -n "$_SB_LINE" ]; then HL_PROMPT="${_SB_LINE} ${HL_PROMPT}"; fi
fi
# Run a job argv in the background CPU class. Used when run_with_timeout is
# skipped (JOB_TIMEOUT_APPLIED or the fallback path).
run_niced() {
  /usr/sbin/taskpolicy -b /usr/bin/nice -n 10 "$@"
}
run_headless_job() {
  if [ "${JOB_TIMEOUT_APPLIED:-}" = "1" ]; then
    local cwd="" out="" stdin_file=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --cwd) cwd="$2"; shift 2 ;;
        --stdout) out="$2"; shift 2 ;;
        --stdin-file) stdin_file="$2"; shift 2 ;;
        --) shift; break ;;
        *) break ;;
      esac
    done
    if [ -n "$stdin_file" ]; then
      if [ -n "$cwd" ] && [ -n "$out" ]; then (cd "$cwd" && run_niced "$@" < "$stdin_file") > "$out" 2>&1
      elif [ -n "$cwd" ]; then (cd "$cwd" && run_niced "$@" < "$stdin_file")
      elif [ -n "$out" ]; then run_niced "$@" < "$stdin_file" > "$out" 2>&1
      else run_niced "$@" < "$stdin_file"; fi
    else
      if [ -n "$cwd" ] && [ -n "$out" ]; then (cd "$cwd" && run_niced "$@") > "$out" 2>&1
      elif [ -n "$cwd" ]; then (cd "$cwd" && run_niced "$@")
      elif [ -n "$out" ]; then run_niced "$@" > "$out" 2>&1
      else run_niced "$@"; fi
    fi
  elif [ -f "$Q/tools/run_with_timeout.py" ]; then
    /usr/sbin/taskpolicy -b /usr/bin/nice -n 10 /usr/bin/python3 "$Q/tools/run_with_timeout.py" --dir "$DIR" --default-min 60 --lane headless --queue "$Q" "$@"
  else
    local cwd="" out="" stdin_file=""
    while [ $# -gt 0 ]; do
      case "$1" in
        --cwd) cwd="$2"; shift 2 ;;
        --stdout) out="$2"; shift 2 ;;
        --stdin-file) stdin_file="$2"; shift 2 ;;
        --) shift; break ;;
        *) break ;;
      esac
    done
    if [ -n "$stdin_file" ]; then
      if [ -n "$cwd" ] && [ -n "$out" ]; then (cd "$cwd" && run_niced "$@" < "$stdin_file") > "$out" 2>&1
      elif [ -n "$cwd" ]; then (cd "$cwd" && run_niced "$@" < "$stdin_file")
      elif [ -n "$out" ]; then run_niced "$@" < "$stdin_file" > "$out" 2>&1
      else run_niced "$@" < "$stdin_file"; fi
    else
      if [ -n "$cwd" ] && [ -n "$out" ]; then (cd "$cwd" && run_niced "$@") > "$out" 2>&1
      elif [ -n "$cwd" ]; then (cd "$cwd" && run_niced "$@")
      elif [ -n "$out" ]; then run_niced "$@" > "$out" 2>&1
      else run_niced "$@"; fi
    fi
  fi
}
if [ "$1" = "--cmd" ]; then
  HL_CMD_MODE=1
  run_headless_job -- bash -c "$2"
else
  # Dispatch starts the runner under nohup with stdin=/dev/null. Codex exec then
  # reads an empty prompt from stdin (T-18658, also headless econ jobs on gpt-6.2-sol).
  # Feed the prompt on stdin explicitly and pass "-" so Codex uses that file.
  printf '%s' "${PBTEXT}${HL_PROMPT}" > "$DIR/.runner-prompt.txt"
  if [ -n "${CODEX_RESUME_SESSION:-}" ]; then
    # Session batch (tools/session_batch.py): continue the batch's Codex session instead of a cold start.
    echo "$(date) headless resume $DIR session=$CODEX_RESUME_SESSION batch=${BATCH_ID:-}" >> "$Q/screen.log"
    run_headless_job --cwd "$DIR" --stdout "$DIR/codex.log" --stdin-file "$DIR/.runner-prompt.txt" -- "$CODEX" exec resume --disable computer_use --disable in_app_local_automation --skip-git-repo-check -c sandbox_mode='"danger-full-access"' -c approval_policy='"never"' \
      -c 'plugins."unified-computer-use@openai-bundled".enabled=false' -c 'plugins."computer-use@openai-bundled".enabled=false' \
      "${ROUTE[@]}" "$CODEX_RESUME_SESSION" -
  else
  run_headless_job --cwd "$DIR" --stdout "$DIR/codex.log" --stdin-file "$DIR/.runner-prompt.txt" -- "$CODEX" exec --disable computer_use --disable in_app_local_automation --skip-git-repo-check -s danger-full-access -c approval_policy='"never"' \
    -c 'plugins."unified-computer-use@openai-bundled".enabled=false' -c 'plugins."computer-use@openai-bundled".enabled=false' \
    "${ROUTE[@]}" -C "$DIR" -
  fi
  rc=$?
  # Continuation pass (added Nov 19 2026 8 PM ET, lesson from T-790): Codex sometimes ends its turn after
  # the first step with "still in progress" and no RESULT.md. If there is no RESULT.md and no TIMEOUT.md,
  # resume exactly once in the same folder, continuing from CHECKPOINT.md.
  # COS audit Nov 20 2026: a Codex usage-limit exit is not "stopped early". Record the flag
  # (dispatch then holds Codex launches until the reset) and skip the continuation run.
  CQ_RC=0
  if [ -f "$Q/tools/codex_quota.py" ]; then
    /usr/bin/python3 "$Q/tools/codex_quota.py" --queue "$Q" --check-dir "$DIR" >/dev/null 2>&1; CQ_RC=$?
  fi
  if [ "$CQ_RC" = 3 ]; then
    echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') Codex usage limit; continuation skipped (CODEX_QUOTA.txt)." >> "$DIR/CHECKPOINT.md"
  fi
  if [ "$CQ_RC" != 3 ] && [ ! -s "$DIR/RESULT.md" ] && [ ! -f "$DIR/TIMEOUT.md" ] && [ ! -f "$DIR/CONTINUED" ]; then
    echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET')" > "$DIR/CONTINUED"
    echo "$(date) headless continue $DIR (no RESULT.md after exit $rc)" >> "$Q/screen.log"
    echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') Runner exited without RESULT.md; continuation pass started." >> "$DIR/CHECKPOINT.md"
    CONT_PROMPT="You already started this task and stopped before finishing. Do not stop to report progress. Read CHECKPOINT.md, continue from the last completed step, finish the task, and write RESULT.md (first line exactly STATUS: SUCCESS, STATUS: BLOCKED or STATUS: FAILED) before you end your turn. ${HL_PROMPT}"
    printf '%s' "${PBTEXT}${CONT_PROMPT}" > "$DIR/.runner-prompt-continue.txt"
    run_headless_job --cwd "$DIR" --stdout "$DIR/codex-continue.log" --stdin-file "$DIR/.runner-prompt-continue.txt" -- "$CODEX" exec --disable computer_use --disable in_app_local_automation --skip-git-repo-check -s danger-full-access -c approval_policy='"never"' \
      -c 'plugins."unified-computer-use@openai-bundled".enabled=false' -c 'plugins."computer-use@openai-bundled".enabled=false' \
      "${ROUTE[@]}" -C "$DIR" -
    rc=$?
  fi
  (exit $rc)
fi
rc=$?
echo "$(date) headless done $DIR (exit $rc)" >> "$Q/screen.log"
[ "${1:-}" != "--cmd" ] && _board_update done
# Mid-task handoff (rules/HANDOFF_RULE.md): a run that ended without a SUCCESS result leaves HANDOFF.md so the retry,
# Muse or another lane resumes from it. Never for --cmd runs or finished tickets.
if [ "${HL_CMD_MODE:-0}" != "1" ] && [ -f "$Q/tools/task_handoff.py" ] && ! head -1 "$DIR/RESULT.md" 2>/dev/null | grep -q 'STATUS: SUCCESS'; then
  _HO_WHY="headless exit $rc"; [ -f "$DIR/TIMEOUT.md" ] && _HO_WHY="headless timeout (exit $rc)"
  /usr/bin/python3 "$Q/tools/task_handoff.py" write "$DIR" --from codex --to codex --reason "$_HO_WHY" >/dev/null 2>&1 || true
fi
if [ "${CLOUD_PARENT:-}" != "1" ]; then
  rm -f "$Q/headless/$(basename "$DIR").pid"
fi
