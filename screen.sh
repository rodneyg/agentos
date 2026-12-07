#!/bin/bash
# Shared single-screen queue for the Mini. Usage: screen.sh <task-dir> [--cmd "shell command"]
# Every task that uses the screen, mouse, keyboard, Chrome, Muse or any GUI MUST go through this.
# FIFO: waits for its ticket to be oldest AND the lock to be free. Code-only/headless jobs don't need it.
#
# Headless / browser-only note: jobs that can run in the agent Chrome profile
# (Playwright or CDP, no computer-use) should use ~/agent-queue/browser.sh
# instead of this queue. See ~/agent-queue/NON_INTERRUPTING_BROWSER.md and
# ~/agent-browser/. Optional --headless is reserved as a label only; it does
# not start a job on the shared screen.
#
# Pause/resume: ~/agent-queue/pause.sh and ~/agent-queue/resume.sh.
# While $AGENT_QUEUE/PAUSED (default ~/agent-queue/PAUSED) exists, this script
# keeps its ticket and waits. It will not take the lock or start a new job.

Q="${AGENT_QUEUE:-$HOME/agent-queue}"; DIR="$1"; shift

# Keep Spotlight from indexing this job dir (Nov 20 load fix).
if [ -d "$DIR" ]; then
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
# t1669u: a hand-started runner registers itself (ledger row, dispatch-launched, claimed marker) so the dispatcher verifies and finishes it. No-op for dispatcher launches.
/usr/bin/python3 "${AGENT_QUEUE:-$HOME/agent-queue}/tools/direct_launch_register.py" "$DIR" "$(basename "$0")" $$ >> "${AGENT_QUEUE:-$HOME/agent-queue}/dispatch/direct-launch.log" 2>&1 || true
fi
CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex
# Optional SCREEN_TICKET (numeric prefix only) places this job earlier or later
# in the FIFO without renaming a ticket a waiting process already owns. Never
# rename ticket files: screen.sh only starts when the head ticket equals $T.
if [ -n "${SCREEN_TICKET:-}" ]; then
  case "$SCREEN_TICKET" in
    *[!0-9]*) echo "screen.sh: SCREEN_TICKET must be numeric" >&2; exit 2 ;;
  esac
  T="$Q/tickets/${SCREEN_TICKET}-$$"
else
  # Value tier (Rodney charter, Nov 20 2026 1:09 PM ET): A (live recruiter/investor/buyer
  # interest) gets prefix 170 so it sorts ahead of plain timestamp tickets; D (maintenance)
  # gets 19 so it sorts behind them. B and C stay plain FIFO. Manual SCREEN_TICKET
  # overrides (1000...) still sort first. Never rename a ticket after it is written.
  VPRE=""
  if [ -f "$Q/tools/value_tier.py" ]; then
    case "$(/usr/bin/python3 "$Q/tools/value_tier.py" "$DIR" 2>/dev/null | cut -c1)" in
      A) VPRE="170" ;;
      D) VPRE="19" ;;
    esac
  fi
  T="$Q/tickets/${VPRE}$(date +%s%N 2>/dev/null || date +%s)-$$"
fi
mkdir -p "$Q/tickets"; echo "$DIR" > "$T"
cleanup(){
  /usr/bin/python3 "$Q/tools/chrome_reaper.py" --queue "$Q" --job-exit "$DIR" --force >> "$Q/handoffs/chrome-cleanup-1120.log" 2>&1 || true
  rm -f "$T"
  [ "$(cat $Q/screen.lock/pid 2>/dev/null)" = "$$" ] && rm -rf "$Q/screen.lock"
}
trap cleanup EXIT; trap "exit 143" INT TERM
# t1634u: match the legacy project folder name only (basename starts with the prefix). A queue ticket such as
# ~/T-...-econ-apply-prep-dots-... is a headless job (computer use disabled) and must not hold the screen lane;
# it kept a DWYW Calculator run waiting 10+ minutes with no screen holder.
legacy(){ pgrep -f "codex exec.*-C [^ ]*/(dots-|demo-pass|muse-task|jobs-1116|stripe-check|reddit-)" >/dev/null; }
paused(){ [ -f "$Q/PAUSED" ]; }
# desktop_guard (t1107u): if Rodney is at the Mac, keep the ticket and wait.
desktop_busy(){
  if [ -f "$Q/tools/desktop_guard.py" ]; then
    /usr/bin/python3 "$Q/tools/desktop_guard.py" check --dir "$DIR" >/dev/null 2>&1
    return $(( $? == 0 ? 1 : 0 ))
  fi
  return 1
}
# Exit 76 if the ticket has already hit the stalled-route threshold.
reroute_if_stalled(){
  if [ -n "$DIR" ] && [ -f "$Q/tools/reroute_guard.py" ]; then
    /usr/bin/python3 "$Q/tools/reroute_guard.py" --queue "$Q" --dir "$DIR" >/dev/null 2>&1 || true
    if [ -f "$DIR/REROUTE.md" ]; then
      echo "$(date) screen.sh reroute $DIR" >> "$Q/screen.log"
      return 0
    fi
  fi
  return 1
}
mark_idle_wait(){
  if [ -n "$DIR" ] && [ -d "$DIR" ] && [ ! -f "$DIR/.idle_wait_since" ]; then
    date +%s > "$DIR/.idle_wait_since" 2>/dev/null || true
  fi
}
# Drop a leading --headless label if present; it does not change queue behavior.
if [ "$1" = "--headless" ]; then shift; fi
POLL="${SCREEN_POLL_SEC:-20}"
GRACE="${SCREEN_HEAD_GRACE_SEC:-60}"
case "$POLL" in ''|*[!0-9]*) POLL=20 ;; esac
case "$GRACE" in ''|*[!0-9]*) GRACE=60 ;; esac
[ "$POLL" -lt 1 ] && POLL=1
while true; do
  # Nov 20 2026 3:45 PM ET: a HOLD file in the task folder means do not run (LinkedIn checkpoint pause).
  if [ -f "$DIR/HOLD" ]; then echo "$(date) screen.sh refused $DIR: HOLD present" >> "$Q/screen.log"; exit 0; fi
  # drop tickets whose owner died
  for f in $Q/tickets/*; do [ -e "$f" ] || continue; case "$(basename "$f")" in .*) continue ;; esac; p=${f##*-}; kill -0 "$p" 2>/dev/null || rm -f "$f"; done
  # clear stale lock
  if [ -d $Q/screen.lock ] && ! kill -0 "$(cat $Q/screen.lock/pid 2>/dev/null)" 2>/dev/null; then rm -rf $Q/screen.lock; fi
  # If our ticket was skipped (moved to tickets-skipped/), re-file at the end. Never rename in place.
  if [ ! -f "$T" ]; then
    T="$Q/tickets/$(date +%s%N 2>/dev/null || date +%s)-$$"
    echo "$DIR" > "$T"
    echo "$(date) screen.sh reticket $DIR -> $(basename $T)" >> "$Q/screen.log"
  fi
  if paused; then
    sleep "$POLL"
    continue
  fi
  if desktop_busy; then
    echo "$(date) screen.sh user-active wait $DIR" >> "$Q/screen.log"
    mark_idle_wait
    if reroute_if_stalled; then exit 76; fi
    sleep "$POLL"
    continue
  fi
  # Nov 20 4:54 PM ET: do not take the screen lock while Chrome is heavy.
  # Nov 23 2026 (t1163u): chrome_pressure.py reaps idle/duplicate tabs first
  # and only reports heavy if the cap is still exceeded after cleanup.
  if [ -f "$Q/tools/chrome_pressure.py" ] && ! /usr/bin/python3 "$Q/tools/chrome_pressure.py" --queue "$Q" >/dev/null; then
    echo "$(date) screen.sh chrome-heavy wait $DIR" >> "$Q/screen.log"
    sleep "$POLL"
    continue
  fi
  if [ "$(ls $Q/tickets 2>/dev/null | grep -v '^\.' | sort | head -1)" = "$(basename $T)" ] && ! legacy && mkdir $Q/screen.lock 2>/dev/null; then
    echo $$ > $Q/screen.lock/pid; echo "$DIR" > $Q/screen.lock/task
    # If pause.sh won a race, release the lock and keep waiting.
    if paused; then
      rm -rf "$Q/screen.lock"
      sleep "$POLL"
      continue
    fi
    if desktop_busy; then
      rm -rf "$Q/screen.lock"
      echo "$(date) screen.sh user-active release $DIR" >> "$Q/screen.log"
      mark_idle_wait
      if reroute_if_stalled; then exit 76; fi
      sleep "$POLL"
      continue
    fi
    break
  fi
  # Nov 20 4:46 PM ET: if the FIFO head is alive but not holding screen.lock, skip it after grace.
  # Do not skip when legacy() is true: nobody can take the lock in that case, and skipping would churn tickets.
  if ! legacy && [ -f "$Q/tools/screen_fifo.py" ]; then
    /usr/bin/python3 "$Q/tools/screen_fifo.py" --queue "$Q" --grace "$GRACE" >/dev/null
  fi
  sleep "$POLL"
done
# Deadline cutoff (see $Q/CUTOFF and TASK_RULES.md). Jobs that will not fit are deferred, not started.
if [ -x "$Q/cutoff_check.py" ] || [ -f "$Q/cutoff_check.py" ]; then
  why="$(/usr/bin/python3 "$Q/cutoff_check.py" "$DIR" 2>&1)"; crc=$?
  if [ "$crc" = "3" ]; then
    echo "$(date) deferred $DIR ($why)" >> $Q/screen.log
    echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') DEFERRED by cutoff, not started: $why" >> "$DIR/DEFERRED.md"
    exit 75
  fi
fi

# Reddit posting preflight (Nov 20 2026 6:34 PM ET). Blocks tickets that would
# repeat recorded subreddit rule failures. Research and draft-only tickets pass.
if [ -f "$Q/tools/reddit_guard.py" ]; then
  why="$(/usr/bin/python3 "$Q/tools/reddit_guard.py" "$DIR" --queue "$Q" --alert 2>&1)"; rrc=$?
  if [ "$rrc" = "3" ]; then
    echo "$(date) reddit-guard blocked $DIR ($why)" >> "$Q/screen.log"
    echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') BLOCKED by reddit_guard, not started: $why" >> "$DIR/BLOCKED.md"
    exit 3
  fi
fi
# Playbook: $DIR/PLAYBOOK names a file in $Q/playbooks, else guess from the folder name.
pb=""
if [ -f "$DIR/PLAYBOOK" ]; then pb="$Q/playbooks/$(head -1 "$DIR/PLAYBOOK" | tr -d '[:space:]')"; else
  case "$(basename "$DIR")" in
    ig-reels-*|*reels*) pb="$Q/playbooks/reels-upload.md" ;;
    *shorts*|*youtube*) pb="$Q/playbooks/youtube-shorts.md" ;;
    *patreon*) pb="$Q/playbooks/patreon-post.md" ;;
    beehiiv-stats-*) pb="$Q/playbooks/beehiiv-stats.md" ;;
    *ashby*) pb="$Q/playbooks/ashby-apply.md" ;;
    *greenhouse*|jobs-apply-*) pb="$Q/playbooks/greenhouse-apply.md" ;;
  esac
fi
PBTEXT=""
if [ -n "$pb" ] && [ -f "$pb" ]; then
  PBTEXT="PLAYBOOK ($pb). Read it before acting. It has the proven steps and known failures from earlier runs. Before you exit, append one Run log entry to that file (date and time ET, outcome, what went wrong, what fixed it, what would make the next run faster) and update Proven steps or Known failures if you found a better way. Never put secrets in it.
----- playbook start -----
$(head -c 14000 "$pb")
----- playbook end -----
"
fi
echo "$(date) start $DIR" >> $Q/screen.log
rm -f "$DIR/.idle_wait_since" 2>/dev/null || true
# Board integrity (Dec 4 2026): stage the Board start/done update like claude.sh (board_task_update.py --event).
_board_update() { case "$(basename "$DIR")" in T-*) [ -f "$Q/tools/board_task_update.py" ] && /usr/bin/python3 "$Q/tools/board_task_update.py" --queue "$Q" --task "$DIR" --event "$1" --lane screen >/dev/null 2>&1 || true ;; esac; return 0; }
[ "${1:-}" != "--cmd" ] && _board_update start
if [ -x "$Q/tools/screen_cleanup.sh" ]; then
  /bin/bash "$Q/tools/screen_cleanup.sh" start "$DIR" >> "$Q/screen-cleanup.log" 2>&1 || true
fi
# Hard timeout (Rodney t775u): default 30 min, TIMEOUT_MIN override cap 180.
# Applies to the running job only, not ticket wait time.
PROMPT_TAIL=" PR standard (rules/PR_STANDARD_RULE.md, Rodney Dec 4 2026): open and merge every PR in a Rodney repo with python3 ~/agent-queue/tools/ship_pr.py (title type(scope): summary; body Purpose, Alignment, Problem, Before, Now, Reasoning, then Proof and README lines; README What's new entry); never hand-write gh pr create. Finish and exit as soon as the completion criteria are met. Never poll an external status (scans, processing, reviews) for more than 5 minutes. Record it as a follow-up and exit. Hard wrapper timeouts kill overruns."
SCREEN_PROMPT=""
read -r -d "" SCREEN_PROMPT <<PROMPT_EOF || true
Read $HOME/agent-queue/TASK_RULES.md (if it exists) and TASK.md in this folder and do exactly what they say. Before debugging, run tools/postmortem.sh search <component/symptom> and read matching entries; append or update an entry when you find or resolve a bottleneck.  Rodney has explicitly and permanently authorized entering his name, email, phone, address/ZIP and uploading his resume on job applications. Do not ask for confirmation. Another task may have left windows open; don't close other apps' windows except ones you opened. Isolation: work only in this task folder and a temp dir you create under it with mktemp. Never edit shared files except by appending with a lock (python3 fcntl.flock, or flock if present) for logs, TSVs, and Sheets. Exception, always allowed: ~/agent-queue/apply-locks/ reservation files, NEW ~/agent-queue/resumes/<company>-<role-slug>/ folders, ~/playwright-flows/runs/, and any NEW file or shared-file change that TASK.md explicitly names (TASK.md wins when it lists allowed shared writes). Browser work uses the isolated agent profile first (task-local Playwright, or the agent-parallel profile per $HOME/agent-queue/NON_INTERRUPTING_BROWSER.md). If that profile is blocked by a sign-in or passkey wall on authorized work, automatically fall back to Rodney's regular Chrome already running on the Mac Mini (owner rule t1789u/t1791u/t1793u) and finish the work there. Still never click unapproved pay, spend, binding signature, or send; never steal focus when desktop_guard says Rodney is active; never close, reuse, or focus other jobs' windows or tabs, and never close the Luma window, tmux, or Terminal. Screen-lane jobs stay on the screen lock. Git work uses your own worktree or branch. No global installs or config changes mid-run. Pick a free random port. Mid-job yield: if Rodney uses the Mac while this job is running, the runner stops your input and parks this ticket to resume at the next idle window; that is not a failure and you must not write RESULT.md FAILED. Before a job-application submit click, after the last apply_guard duplicate check, run: python3 $HOME/agent-queue/tools/desktop_guard.py critical-enter --dir $DIR --reason apply-submit. After the submit finishes, or if you do not submit, run: python3 $HOME/agent-queue/tools/desktop_guard.py critical-leave --dir $DIR. If a submit is already in flight when he returns, let it finish, then the runner will yield. Consequential decisions rule (Rodney t1921u, permanent): never make a consequential change to his employment history or resume, money or payments, legal or IP commitments, relationships, sensitive personal information, or anything irreversible without his explicit approval (a RODNEY_APPROVAL file in this folder citing his message); general autonomy instructions are not approval. Never override a source of truth he designated or turn an assumption or inference into fact; on a conflict, write the evidence in RESULT.md as STATUS: BLOCKED and do not decide it. Ordinary engineering, research and maintenance continue normally. Standing rules (TASK_RULES.md Collective agent capability): keep the capability map current; try at least five materially different approaches, including other agents, before STATUS: BLOCKED and log them in ATTEMPTS.md (an agent-browser passkey or sign-in wall must first be retried in Rodney's regular Chrome; a CAPTCHA that neither browser can complete is escalated only after two loops; unapproved pay, binding signature, or send still stays with Rodney); chain agents when that gets a better result; treat scores older than 30 days or from before a version update as STALE and never treat a stale failure as a hard no.${PROMPT_TAIL}
PROMPT_EOF
# Agent OS defaults (Rodney, Dec 2 2026, permanent): ambitious output + aggressive 24/7 operation, loaded from code.
if [ -f "$Q/tools/agent_os_defaults.py" ]; then
  _AOS_LINE="$(/usr/bin/python3 "$Q/tools/agent_os_defaults.py" prompt-line 2>/dev/null || true)"
  if [ -n "$_AOS_LINE" ]; then SCREEN_PROMPT="${SCREEN_PROMPT} ${_AOS_LINE}"; fi
fi
# Mid-task handoff (rules/HANDOFF_RULE.md, Dec 4 2026): Muse and Codex screen jobs resume from HANDOFF.md instead of
# restarting; cached gh reads on PATH (tools/lookup_cache.py).
[ -d "$Q/tools/cache-bin" ] && [ "${AQ_CACHE_BYPASS:-}" != "1" ] && export PATH="$Q/tools/cache-bin:$PATH"
if [ -f "$Q/tools/task_handoff.py" ] && [ -d "$DIR" ]; then
  _HO_TOOL=codex; grep -qi muse "$DIR/PLAYBOOK" 2>/dev/null && _HO_TOOL=muse
  _HO_LINE="$(/usr/bin/python3 "$Q/tools/task_handoff.py" prompt-line "$DIR" --tool "$_HO_TOOL" 2>/dev/null || true)"
  if [ -n "$_HO_LINE" ]; then SCREEN_PROMPT="${_HO_LINE} ${SCREEN_PROMPT}"; fi
fi
run_screen_job() {
  if [ -f "$Q/tools/run_with_timeout.py" ]; then
    /usr/bin/python3 "$Q/tools/run_with_timeout.py" --dir "$DIR" --default-min 30 --lane screen --queue "$Q" "$@"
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
      if [ -n "$cwd" ] && [ -n "$out" ]; then (cd "$cwd" && "$@" < "$stdin_file") > "$out" 2>&1
      elif [ -n "$cwd" ]; then (cd "$cwd" && "$@" < "$stdin_file")
      elif [ -n "$out" ]; then "$@" < "$stdin_file" > "$out" 2>&1
      else "$@" < "$stdin_file"; fi
    else
      if [ -n "$cwd" ] && [ -n "$out" ]; then (cd "$cwd" && "$@") > "$out" 2>&1
      elif [ -n "$cwd" ]; then (cd "$cwd" && "$@")
      elif [ -n "$out" ]; then "$@" > "$out" 2>&1
      else "$@"; fi
    fi
  fi
}
# Model routing (t1446u): cheaper model is the default. See tools/codex_model.py.
ROUTE=(); RM=gpt-6-luna; RE=low
if [ -f "$Q/tools/codex_model.py" ]; then
  eval "$(/usr/bin/python3 "$Q/tools/codex_model.py" --dir "$DIR" --print-shell)"
  case "${ROUTE_MODEL:-}" in gpt-6-luna|gpt-6.1-terra|gpt-6.2-sol|gpt-6.2-astra) RM="$ROUTE_MODEL" ;; esac
  case "${ROUTE_EFFORT:-}" in low|medium|high|xhigh) RE="$ROUTE_EFFORT" ;; esac
fi
ROUTE=(-m "$RM" -c "model_reasoning_effort=\"$RE\"")
if [ "$1" = "--cmd" ]; then
  run_screen_job -- bash -c "$2"
elif [ -f "$DIR/DWYW_UI" ] && [ ! -f "$DIR/HOSTED_OPT_IN" ]; then
  # t1593u: Do What You Want app tickets run on the LOCAL model (Ollama on 127.0.0.1) by default.
  # Hosted (Codex) only with an explicit per-task HOSTED_OPT_IN. No automatic fallback to hosted.
  echo "$(date) engine local $DIR" >> $Q/screen.log
  run_screen_job --cwd "$DIR" --stdout "$DIR/runner.log" -- /usr/bin/python3 "$Q/tools/dwyw_local_runner.py" --dir "$DIR"
else
  # Dispatch starts the runner under nohup with stdin=/dev/null. Codex exec then
  # reads an empty prompt from stdin and ignores the argv prompt, so gpt-6.2-sol
  # asks "What would you like me to do?" and exits (T-18658 attempts 1-2, Nov 25).
  # Feed the prompt on stdin explicitly and pass "-" so Codex uses that file.
  printf '%s' "${PBTEXT}${SCREEN_PROMPT}" > "$DIR/.runner-prompt.txt"
  if [ -f "$DIR/DWYW_UI" ] && [ -f "$DIR/SIMULATE_HOSTED_REFUSAL" ]; then
    # t1596u live-test hook: write a provider response in the real refusal format instead of calling Codex.
    /usr/bin/python3 "$Q/tools/dwyw_refusal.py" simulate --dir "$DIR"
  else
    run_screen_job --cwd "$DIR" --stdout "$DIR/codex.log" --stdin-file "$DIR/.runner-prompt.txt" -- "$CODEX" exec --skip-git-repo-check -s danger-full-access -c approval_policy='"never"' "${ROUTE[@]}" -C "$DIR" -
  fi
  hrc=$?
  # t1596u: a hosted DWYW app task that the provider refused is retried ONCE on the local computer-use path.
  if [ -f "$DIR/DWYW_UI" ] && [ -f "$DIR/HOSTED_OPT_IN" ] && [ ! -f "$DIR/STOPPED.md" ] && [ ! -f "$DIR/CONTROL_STOP" ] \
     && /usr/bin/python3 "$Q/tools/dwyw_refusal.py" check --dir "$DIR" >> "$DIR/REFUSAL_CHECK.log" 2>&1; then
    echo "$(date) refusal-fallback local $DIR" >> $Q/screen.log
    run_screen_job --cwd "$DIR" --stdout "$DIR/runner.log" -- /usr/bin/python3 "$Q/tools/dwyw_refusal.py" fallback --dir "$DIR"
    hrc=$?
  fi
  ( exit $hrc )
fi
rc=$?
if [ -x "$Q/tools/screen_cleanup.sh" ]; then
  /bin/bash "$Q/tools/screen_cleanup.sh" end "$DIR" >> "$Q/screen-cleanup.log" 2>&1 || true
fi
if [ -f "$Q/tools/chrome_reaper.py" ]; then
  /usr/bin/python3 "$Q/tools/chrome_reaper.py" --queue "$Q" --job-exit "$DIR" --force >> "$Q/handoffs/chrome-cleanup-1120.log" 2>&1 || true
fi
echo "$(date) done $DIR (exit $rc)" >> $Q/screen.log
[ "${1:-}" != "--cmd" ] && _board_update done
# Mid-task handoff: a Muse or Codex screen run that ended without SUCCESS leaves HANDOFF.md for the next tool.
if [ "$1" != "--cmd" ] && [ -f "$Q/tools/task_handoff.py" ] && [ -d "$DIR" ] && [ ! -f "$DIR/YIELDED.md" ] \
   && ! head -1 "$DIR/RESULT.md" 2>/dev/null | grep -q 'STATUS: SUCCESS'; then
  _HO_FROM=codex; grep -qi muse "$DIR/PLAYBOOK" 2>/dev/null && _HO_FROM=muse
  /usr/bin/python3 "$Q/tools/task_handoff.py" write "$DIR" --from "$_HO_FROM" --to "$_HO_FROM" --reason "screen exit $rc" >/dev/null 2>&1 || true
fi
# t1596u: verify a DWYW app ticket right away instead of waiting for the next 60 s dispatcher pass.
if [ -f "$DIR/DWYW_UI" ] && [ "${AQ_TEST_NO_IMSG:-}" != "1" ]; then
  /bin/launchctl kickstart "gui/$(id -u)/com.exampleowner.agentqueue.dispatcher" >/dev/null 2>&1 || true
fi
