#!/bin/zsh
# Detection only. No LLM, no auto-retry, no reassign, no dispatch.
# Recovery is handled by the hourly Agent task monitor and existing
# iMessage / screen.sh methods. Do not touch tmux session stripe-helper.
# If ~/agent-queue/PAUSED exists, do not mark local jobs DEAD or STALLED
# and do not suggest a restart. Paused screen.sh trees are intentionally stopped.
# Do not change Stripe or Vercel settings, do not delete files, never print secrets.
# --once is accepted for launchd compatibility; this script always runs one pass.

emulate -L zsh
setopt null_glob extended_glob

QUEUE="${WATCHDOG_QUEUE:-$HOME/agent-queue}"
TASKS="$QUEUE/TASKS.tsv"
EVENTS="$QUEUE/events.log"
ESC="$QUEUE/ESCALATIONS.md"
CONTACTS="$QUEUE/.contacts"
# Nov 20 9:05 PM ET (Rodney t1078u): launchd supervises three independent jobs, each
# running this same FDA-granted runner in a mode: full (detection, label watchdog),
# --dispatch-only (dispatcher, label dispatcher) and --guardian-only (capacity guardian
# = task refill/generator, label guardian). When dispatch/LAUNCHD_SPLIT exists the full
# pass skips the dispatch and guardian blocks (the other two launchd jobs own them);
# delete the marker to roll back to the old single-chain behaviour. Each mode has its
# own lock and a hard run limit so a hang is killed and launchd's next interval restarts it.
MODE=full
case "${1:-}" in
  --dispatch-only) MODE=dispatch ;;
  --guardian-only) MODE=guardian ;;
  --dwyw-fast) MODE=dwywfast ;;
  --agent-os-sync) MODE=agentossync ;;
esac
# t1634u: DWYW fast path. A tiny pass (its own launchd job, triggered on ready/ changes and by the app's Send)
# that only claims Do What You Want app tickets through dispatch_pass.py --dwyw-fast. It runs under this same
# runner so the screen job keeps the runner's existing permissions; nothing else in this script runs.
if [[ "$MODE" == dwywfast ]]; then
  [[ -e "$QUEUE/DISPATCH_ON" ]] || exit 0
  # Same events.log lines as the full pass (dispatch-claimed, dispatch-launched, dispatch-dwyw-fast).
  while IFS=$'\t' read -r fast_id fast_event fast_detail; do
    print -- "$(date '+%Y-%m-%d %H:%M:%S ET')	$fast_id	$fast_event	$fast_detail" >> "$EVENTS"
  done < <(/usr/bin/python3 "$QUEUE/dispatch_pass.py" "$QUEUE" --dwyw-fast)
  exit 0
fi
# MO-2 (Nov 27 2026): event driven rodneyg/agent-os sync. Its own launchd job (WatchPaths on infra paths, 10 minute
# throttle, daily run) runs this same FDA-granted runner in a tiny mode that only calls tools/agent_os_sync.py,
# which debounces itself, scans for secrets, and only ever opens a PR (never pushes main). Events go to events.log.
if [[ "$MODE" == agentossync ]]; then
  /usr/bin/renice 15 $$ >/dev/null 2>&1 || true
  /usr/sbin/taskpolicy -b -p $$ >/dev/null 2>&1 || true
  mkdir -p "$QUEUE/state/agent-os-sync"
  /usr/bin/python3 "$QUEUE/tools/agent_os_sync.py" >> "$QUEUE/state/agent-os-sync/launchd.out.log" 2>&1
  exit 0
fi
SPLIT=0
[[ -e "$QUEUE/dispatch/LAUNCHD_SPLIT" ]] && SPLIT=1
LOCKDIR="$QUEUE/watchdog.lock"
[[ "$MODE" == dispatch ]] && LOCKDIR="$QUEUE/dispatcher.lock"
[[ "$MODE" == guardian ]] && LOCKDIR="$QUEUE/guardian.lock"
case "$MODE" in full) LABEL=watchdog ;; dispatch) LABEL=dispatcher ;; guardian) LABEL=guardian ;; esac
# Background niceness so the screen lane stays responsive. Guardian scans and
# dispatch bookkeeping must not pin a core at nice 0 (Nov 27 2026 load 28-42).
case "$MODE" in
  guardian)
    /usr/bin/renice 15 $$ >/dev/null 2>&1 || true
    /usr/sbin/taskpolicy -b -p $$ >/dev/null 2>&1 || true
    ;;
  full)
    /usr/bin/renice 10 $$ >/dev/null 2>&1 || true
    /usr/sbin/taskpolicy -b -p $$ >/dev/null 2>&1 || true
    ;;
  dispatch)
    /usr/bin/renice 5 $$ >/dev/null 2>&1 || true
    ;;
esac
RUN_LIMIT="${AQ_RUN_LIMIT_SEC:-600}"
MSGDB="$HOME/Library/Messages/chat.db"

log_event() {
  print -- "$(date '+%Y-%m-%d %H:%M:%S ET')	$1	$2	$3" >> "$EVENTS"
}

if ! mkdir "$LOCKDIR" 2>/dev/null; then
  oldpid="$(cat "$LOCKDIR/pid" 2>/dev/null)"
  if [[ -n "$oldpid" ]] && kill -0 "$oldpid" 2>/dev/null; then
    log_event "$LABEL" "skip" "already running pid $oldpid"
    exit 0
  fi
  rm -f "$LOCKDIR/pid"
  rmdir "$LOCKDIR" 2>/dev/null
  mkdir "$LOCKDIR" || exit 0
fi
print -- $$ > "$LOCKDIR/pid"
RUN_START=$(date +%s)
cleanup() { [[ -n "$TIMER_PID" ]] && { pkill -KILL -P "$TIMER_PID" 2>/dev/null; kill -KILL "$TIMER_PID" 2>/dev/null; }; rm -f "$LOCKDIR/pid"; rmdir "$LOCKDIR" 2>/dev/null; }
trap cleanup EXIT
# Hard run limit: launchd never starts a second copy of a StartInterval job that is
# still running, so a hung pass would block recovery forever. Kill this job's process
# group (launched agent jobs run in their own sessions and are not touched).
TIMER_PID=""
PARENT_AT_START=$PPID
{
  sleep "$RUN_LIMIT"
  print -- "$(date '+%Y-%m-%d %H:%M:%S ET')	$LABEL	hung-killed	run exceeded ${RUN_LIMIT}s; killed pid $$ and its process group so launchd restarts it" >> "$EVENTS"
  _pg="$(ps -o pgid= -p $$ 2>/dev/null | tr -d ' ')"
  if [[ -n "$_pg" && "$_pg" == "$PARENT_AT_START" ]]; then
    kill -KILL -- "-$_pg" 2>/dev/null
  else
    kill_tree() { local c; for c in $(pgrep -P "$1" 2>/dev/null); do kill_tree "$c"; done; kill -KILL "$1" 2>/dev/null; }
    for _c in $(pgrep -P $$ 2>/dev/null); do kill_tree "$_c"; done
  fi
  kill -KILL $$ 2>/dev/null
} &!
TIMER_PID=$!

# COS audit Nov 20 2026: dispatch_pass.py is the single point of failure for launching AND for
# most discovery (headless_guard runs inside it). A crash used to log one dispatch-error per
# minute and nothing else (4:50 PM UnboundLocalError). Now: a failure streak is counted, from
# the 2nd consecutive failure the pass is re-run from the known-good snapshot (live files are
# never overwritten), and the 3rd raises ALERT-DISPATCH-CRASH once.
DISPATCH_FAIL_MARK="$QUEUE/dispatch/.dispatch-pass-failed"
DISPATCH_STREAK="$QUEUE/dispatch/dispatch-fail-streak"

dispatch_once() {
  local script="$1" tag="$2"
  rm -f "$DISPATCH_FAIL_MARK"
  while IFS=$'\t' read -r dispatch_id dispatch_event dispatch_detail; do
    log_event "$dispatch_id" "$dispatch_event" "$dispatch_detail"
  done < <(
    /usr/bin/python3 "$script" "$QUEUE" || {
      : > "$DISPATCH_FAIL_MARK"
      print -r -- $'watchdog\tdispatch-error\t'"$tag dispatch helper failed; see watchdog.stderr.log"
    }
  )
  [[ ! -e "$DISPATCH_FAIL_MARK" ]]
}

known_good_dispatch() {
  local snap kg_dir
  snap="$(cat "$QUEUE/known-good/LATEST" 2>/dev/null)"
  [[ -n "$snap" && -f "$QUEUE/known-good/$snap" ]] || return 1
  kg_dir="$QUEUE/tmp/known-good-run/${snap%.tgz}"
  if [[ ! -f "$kg_dir/dispatch_pass.py" ]]; then
    mkdir -p "$kg_dir" && tar xzf "$QUEUE/known-good/$snap" -C "$kg_dir" 2>/dev/null || return 1
  fi
  [[ -f "$kg_dir/dispatch_pass.py" ]] && print -r -- "$kg_dir/dispatch_pass.py"
}

run_dispatch() {
  if [[ -e "$QUEUE/DISPATCH_ON" ]]; then
    mkdir -p "$QUEUE/dispatch"
    if dispatch_once "$QUEUE/dispatch_pass.py" "live"; then
      if [[ -s "$DISPATCH_STREAK" ]]; then
        log_event "watchdog" "dispatch-recovered" "live dispatch_pass.py ok after $(cat "$DISPATCH_STREAK") failed passes"
        rm -f "$DISPATCH_STREAK"
        /usr/bin/python3 -c 'import sys; sys.path.insert(0, sys.argv[1] + "/tools"); import raise_alert, pathlib; raise_alert.clear_alert(pathlib.Path(sys.argv[1]), "DISPATCH-CRASH")' "$QUEUE" 2>/dev/null || true
      fi
      return 0
    fi
    local streak=$(( $(cat "$DISPATCH_STREAK" 2>/dev/null || print 0) + 1 ))
    print -r -- "$streak" > "$DISPATCH_STREAK"
    if (( streak == 3 )); then
      /usr/bin/python3 -c 'import sys; sys.path.insert(0, sys.argv[1] + "/tools"); import raise_alert, pathlib; raise_alert.raise_alert(pathlib.Path(sys.argv[1]), "DISPATCH-CRASH", "dispatch_pass.py failed 3 passes in a row; running from known-good snapshot. See watchdog.stderr.log", send_imsg=False)' "$QUEUE" 2>/dev/null || true
    fi
    if (( streak >= 2 )); then
      local kg
      kg="$(known_good_dispatch)"
      if [[ -n "$kg" ]]; then
        log_event "watchdog" "dispatch-fallback-known-good" "live dispatch_pass.py failed $streak passes; ran $kg"
        dispatch_once "$kg" "known-good" || true
      else
        log_event "watchdog" "dispatch-fallback-unavailable" "no known-good snapshot to run"
      fi
    fi
  fi
}

run_guardian() {
  # COS audit Nov 20 2026: capacity_guardian.py appends its own events.log lines AND echoed
  # them to stdout, which this loop re-logged: every guardian event was written twice (154
  # capacity-retried lines for 77 retries at 7:53 PM), and the untabbed summary line became
  # blank-event rows. AQ_GUARDIAN_NO_ECHO=1 stops the echo; only real 3-field lines relay.
  if [[ -f "$QUEUE/tools/capacity_guardian.py" ]]; then
    while IFS=$'\t' read -r cg_id cg_event cg_detail; do
      [[ -n "$cg_id" && -n "$cg_event" ]] && log_event "$cg_id" "$cg_event" "$cg_detail"
    done < <(
      AQ_GUARDIAN_NO_ECHO=1 /usr/bin/python3 "$QUEUE/tools/capacity_guardian.py" --queue "$QUEUE" --tick 2>>"$QUEUE/capacity-guardian.stderr.log" ||
        print -r -- $'watchdog\tcapacity-error\tcapacity_guardian.py failed; see capacity-guardian.stderr.log'
    )
  fi
}

run_auto_answer() {
  # Nov 21 2026 t1100u: Instinct asked at 10:02:58 PM ET whether to keep past
  # employers on resumes and sat idle until 8:00 AM. Standing rules already
  # covered it. tools/agent_auto_answer.py replies from TASK_RULES.md and
  # application_answers.md with no Grok call; uncovered questions escalate.
  # Runs here so it stays up during ENDURANCE_NO_GROK.
  if [[ -f "$QUEUE/tools/agent_auto_answer.py" ]]; then
    /usr/bin/python3 "$QUEUE/tools/agent_auto_answer.py" --queue "$QUEUE" tick >> "$QUEUE/agent-auto-answer.log" 2>&1 ||
      log_event "watchdog" "agent-auto-answer-error" "agent_auto_answer.py failed; see agent-auto-answer.log"
  fi
  # Nov 27 2026 backup Chief of Staff: runs here (WatchdogRunner has Messages access for the Dots/Instinct
  # rungs). Exits in under 1 s when Grok holds the lease; its own worker.lock stops overlapping runs.
  if [[ -f "$QUEUE/tools/backup_coordinator.py" ]]; then
    BKC_RUNNER=watchdog /usr/bin/nice -n 10 /usr/bin/python3 "$QUEUE/tools/backup_coordinator.py" >> "$QUEUE/backup-coordinator.stdout.log" 2>> "$QUEUE/backup-coordinator.stderr.log" &
  fi
}

# Peer heartbeat (fault tests Nov 20 2026): a job launchd keeps restarting but that never
# finishes a pass is invisible to launchd. Each healthy job checks the others and raises one
# ALERT per outage (tools/heartbeat_check.py). Never restarts or edits anything.
run_heartbeat() {
  [[ -f "$QUEUE/tools/heartbeat_check.py" ]] || return 0
  while IFS=$'\t' read -r hb_id hb_event hb_detail; do
    [[ -n "$hb_id" ]] && log_event "$hb_id" "$hb_event" "$hb_detail"
  done < <(/usr/bin/python3 "$QUEUE/tools/heartbeat_check.py" --queue "$QUEUE" --self "$1" 2>>"$QUEUE/capacity-guardian.stderr.log")
}

# Mission Control keep-alive (Dec 6 2026, Rodney t2374u): restarts the dashboard or Tailscale if either is down.
run_mc_guard() {
  [[ -f "$QUEUE/tools/mc_guard.py" ]] || return 0
  while IFS=$'\t' read -r mc_id mc_event mc_detail; do
    [[ -n "$mc_id" ]] && log_event "$mc_id" "$mc_event" "$mc_detail"
  done < <(/usr/bin/python3 "$QUEUE/tools/mc_guard.py" 2>>"$QUEUE/capacity-guardian.stderr.log")
}

if [[ "$MODE" == dispatch ]]; then
  run_dispatch
  log_event "dispatcher" "launchd-pass" "mode=dispatch pid=$$ dur=$(( $(date +%s) - RUN_START ))s"
  exit 0
fi
if [[ "$MODE" == guardian ]]; then
  run_guardian
  run_auto_answer
  run_mc_guard
  run_heartbeat guardian
  log_event "guardian" "launchd-pass" "mode=guardian pid=$$ dur=$(( $(date +%s) - RUN_START ))s"
  exit 0
fi

# Interview cutoff (see $QUEUE/CUTOFF, TASK_RULES.md "Deadline cutoff"). Safety net only:
# after autopause_at and before quiet_until, if PAUSED is missing, run autopause.sh (pause, never kill).
# After hard_end, log an overrun event if a screen job still holds the lock.
if [[ -f "$QUEUE/CUTOFF" ]]; then
  _ap="$(grep '^autopause_at=' "$QUEUE/CUTOFF" | cut -d= -f2)"
  _he="$(grep '^hard_end=' "$QUEUE/CUTOFF" | cut -d= -f2)"
  _qu="$(grep '^quiet_until=' "$QUEUE/CUTOFF" | cut -d= -f2)"
  _now=$(date +%s)
  _ape=$(date -j -f '%Y-%m-%d %H:%M' "$_ap" +%s 2>/dev/null || print 0)
  _hee=$(date -j -f '%Y-%m-%d %H:%M' "$_he" +%s 2>/dev/null || print 0)
  _que=$(date -j -f '%Y-%m-%d %H:%M' "$_qu" +%s 2>/dev/null || print 0)
  if (( _hee > 0 && _now >= _hee && _now < _que )) && [[ -d "$QUEUE/screen.lock" && ! -f "$QUEUE/PAUSED" ]]; then
    log_event "cutoff" "overrun" "screen job $(cat $QUEUE/screen.lock/task 2>/dev/null) still running after hard_end $_he"
  fi
  if (( _ape > 0 && _now >= _ape && _now < _que )) && [[ ! -f "$QUEUE/PAUSED" ]]; then
    log_event "cutoff" "autopause" "watchdog ran autopause.sh (launchd may have missed 10:55)"
    /bin/bash "$QUEUE/autopause.sh" --force >/dev/null 2>&1
  fi
fi

now_epoch() { date +%s }
now_stamp() { date '+%Y-%m-%d %H:%M ET' }

deadline_epoch() {
  date -j -f '%Y-%m-%d %H:%M' "$1" +%s 2>/dev/null || print -- 0
}

threshold_for() {
  local typ="$1" owner="$2"
  if [[ "$owner" == "Instinct" || "$owner" == "Dots" ]]; then
    print -- 3600; return
  fi
  case "$typ" in
    screen|writing) print -- 1800 ;;
    code|submit) print -- 2700 ;;
    research) print -- 3600 ;;
    *) print -- 2700 ;;
  esac
}

newest_mtime() {
  local dir="$1" newest=0 m
  [[ -d "$dir" ]] || { print -- 0; return }
  for f in "$dir"/**/*(N.) "$dir"/*(N.); do
    [[ -f "$f" ]] || continue
    m=$(stat -f '%m' "$f" 2>/dev/null) || continue
    (( m > newest )) && newest=$m
  done
  print -- $newest
}

# Finished work: RESULT.md, OUTPUT*.md, or a done/DONE marker.
# Status DONE/ESCALATED is handled by the caller. File-age after a
# finished Muse or Codex job is not a stall.
is_finished_dir() {
  local dir="$1" f
  [[ -d "$dir" ]] || return 1
  for f in "$dir"/RESULT.md(N) "$dir"/RESULT.MD(N) "$dir"/result.md(N) \
           "$dir"/done(N) "$dir"/DONE(N) "$dir"/done.md(N) "$dir"/DONE.md(N); do
    [[ -e "$f" ]] && return 0
  done
  for f in "$dir"/OUTPUT.md(N) "$dir"/OUTPUT<->.md(N) "$dir"/OUTPUT*.md(N) \
           "$dir"/output.md(N); do
    [[ -f "$f" && -s "$f" ]] && return 0
  done
  return 1
}

process_alive() {
  local dir="$1" id="${2:-}" pid pf ticket tpid lane
  for pf in "$dir/pid" "$dir/codex.pid" "$dir/wrapper.pid"; do
    if [[ -f "$pf" ]]; then
      pid="$(<"$pf")"
      if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
        return 0
      fi
    fi
  done
  if [[ -f "$QUEUE/screen.lock/task" && "$(<"$QUEUE/screen.lock/task")" == "$dir" ]]; then
    pid="$(<"$QUEUE/screen.lock/pid" 2>/dev/null)"
    if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
      return 0
    fi
  fi
  for ticket in "$QUEUE/tickets"/*(N); do
    [[ -f "$ticket" ]] || continue
    if [[ "$(<"$ticket")" == "$dir" ]]; then
      tpid="${ticket##*-}"
      if [[ -n "$tpid" ]] && kill -0 "$tpid" 2>/dev/null; then
        return 0
      fi
    fi
  done
  # Headless/cloud/gemini runners keep their pid files under $QUEUE/<lane>/, not
  # in the task folder. A stale job_dir (still pointing at ready/ after launch)
  # must not mark a live job DEAD.
  if [[ -n "$id" ]]; then
    for lane in headless cloud gemini; do
      for pf in "$QUEUE/$lane/${id}"-*.pid(N) "$QUEUE/$lane/${id}.pid"(N); do
        [[ -f "$pf" ]] || continue
        pid="$(<"$pf")"
        if [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null; then
          return 0
        fi
      done
    done
  fi
  return 1
}

# Approved work sitting in ready/ is waiting for a dispatch slot, not dead.
# Require APPROVED so a bare ready/ folder with only TASK.md can still be DEAD
# (see tools/test_watchdog_held_handoff.py T-LOCAL).
is_queued_ready() {
  local dir="$1"
  [[ -n "$dir" && -d "$dir" ]] || return 1
  [[ "$dir" == "$QUEUE/ready/"* ]] || return 1
  [[ -f "$dir/TASK.md" && -f "$dir/APPROVED" ]] || return 1
  [[ ! -f "$dir/RESULT.md" && ! -f "$dir/result.md" ]] || return 1
  return 0
}


# Held/sent iMessage handoffs are alive until a reply or the deadline.
# Directory-based so a TASKS.tsv row missing linear_issue (owner shifts
# to "submit") cannot mark them DEAD as if they were local jobs.
held_handoff_dir_ok() {
  local dir="$1"
  [[ -n "$dir" && -d "$dir" ]] || return 1
  [[ -f "$dir/HOLD" ]] || return 1
  [[ -f "$dir/SENT.txt" || -f "$dir/message.txt" ]] || return 1
  return 0
}

is_held_handoff() {
  local id="$1" dir="$2" cand
  if held_handoff_dir_ok "$dir"; then
    return 0
  fi
  [[ -n "$id" ]] || return 1
  for cand in "$QUEUE/held/${id}"(N) "$QUEUE/held/${id}-"*(N); do
    if held_handoff_dir_ok "$cand"; then
      return 0
    fi
  done
  return 1
}


# Terminal work is not a stall. CANCELLED/SUPERSEDED rows, and rows whose
# next_action already records a cancellation, must leave the stall watch.
# Root cause Nov 20: D-1902/T2-T4/SAF-303 were cancelled Nov 18 as filler,
# then the watchdog overwrote status to STALLED because it only skipped
# DONE and ESCALATED (see tools/test_watchdog_held_handoff.py).
is_cancelled_or_terminal() {
  local st="${(L)1}" nextl="${(L)2}"
  case "$st" in
    done|escalated|cancelled|canceled|superseded) return 0 ;;
  esac
  nextl="${nextl##[[:space:]]#}"
  case "$nextl" in
    cancelled*|canceled*|superseded*) return 0 ;;
  esac
  return 1
}

# A prior events.log line for this id and event type. Used so each
# past-deadline row raises one deadline alert, not one per 15-minute pass.
already_event() {
  local id="$1" ev="$2"
  grep -F -q $'\t'"${id}"$'\t'"${ev}"$'\t' "$EVENTS" 2>/dev/null
}

# Read-only: last inbound iMessage unix time, or:
#   0 if none, -1 if the Messages DB is not readable (TCC).
# Never prints message bodies or phone numbers.
# Instinct/Dots progress via the read-only imsg-read.sh helper (FDA audit logged there).
# The cache MUST be filled in this shell, not inside $(...), which is a subshell.
IMSG_CACHE=""
IMSG_STATUS="ok"
load_imsg_cache() {
  local helper="$QUEUE/imsg-read.sh"
  if [[ ! -x "$helper" ]]; then
    IMSG_CACHE=$'instinct -1\ndots -1'
    IMSG_STATUS="missing-helper"
    return
  fi
  local since=$(( $(date +%s) - 7*24*3600 ))
  IMSG_CACHE="$("$helper" --last-inbound "$since" 2>/dev/null)"
  if [[ -z "$IMSG_CACHE" ]] || ! print -- "$IMSG_CACHE" | grep -q '^instinct '; then
    IMSG_CACHE=$'instinct -1\ndots -1'
    IMSG_STATUS="blocked"
  else
    IMSG_STATUS="ok"
  fi
}

last_inbound_epoch() {
  local key="$1" line
  if [[ -z "$IMSG_CACHE" ]]; then
    print -- -1
    return
  fi
  line="$(print -- "$IMSG_CACHE" | awk -v k="$key" '$1==k {print $2; exit}')"
  if [[ -z "$line" ]]; then
    print -- -1
    return
  fi
  print -- "$line"
}

already_escalated() {
  local id="$1"
  grep -F -q "| watchdog | ${id} |" "$ESC" 2>/dev/null
}

escalate_detect() {
  local id="$1" owner="$2" issue="$3" blocked="$4" needed="$5"
  if already_escalated "$id"; then
    return
  fi
  print -- "$(now_stamp) | watchdog | ${id} | ${issue:-$id} | $blocked | $needed" >> "$ESC"
  log_event "$id" "escalated" "$blocked"
}

# Optional TASKS.tsv is a Linear mirror, not a second source of truth.
# Detection may annotate status; Linear remains official.
update_row() {
  local id="$1"
  shift
  [[ -f "$TASKS" ]] || return
  local tmp="$TASKS.tmp.$$"
  : > "$tmp"
  local hdr=1
  local line
  local -a keys cols
  # Split on tabs with (@s:) so an empty linear_issue field is kept.
  # IFS=$'\t' read -A drops that empty field, shifts owner to "submit",
  # and later marks held Instinct handoffs DEAD.
  while IFS= read -r line || [[ -n "$line" ]]; do
    cols=("${(@s:	:)line}")
    if (( hdr )); then
      print -r -- "$line" >> "$tmp"
      keys=("${cols[@]}")
      hdr=0
      continue
    fi
    if [[ "${cols[1]}" == "$id" ]]; then
      local k v i
      for pair in "$@"; do
        k="${pair%%=*}"
        v="${pair#*=}"
        for i in {1..${#keys[@]}}; do
          if [[ "${keys[i]}" == "$k" ]]; then
            cols[i]="$v"
            break
          fi
        done
      done
      print -r -- "${(j:	:)cols}" >> "$tmp"
    else
      print -r -- "$line" >> "$tmp"
    fi
  done < "$TASKS"
  mv "$tmp" "$TASKS"
}

# COS audit Nov 20 2026: TASKS.tsv is a legacy mirror (docs/SOURCE_MAP.tsv). If it is ever
# removed, skip only the detection that reads it. The old `exit 0` here silently stopped the
# rest of the pass (screen cleanup, Chrome reaper, Spotlight guard, Distribution Log sync).
if [[ ! -f "$TASKS" ]]; then
  log_event "watchdog" "tasks-mirror-missing" "TASKS.tsv legacy mirror missing; row detection skipped, guards still run"
  mkdir -p "$QUEUE/tmp"
  TASKS="$QUEUE/tmp/TASKS.empty.tsv"
  print -r -- $'id\tlinear_issue\towner\ttype\tsuccess_condition\tproof_required\tnext_action\tdeadline\tattempts\tmax_attempts\tapproaches_tried\tfallback_owner\tverifier\tstatus\tjob_dir\tlast_checked\tdeadline_misses' > "$TASKS"
fi

now=$(now_epoch)
typeset -A COL
hdr=1
tmpin="$TASKS.snap.$$"
cp "$TASKS" "$tmpin"

# Fill the Messages cache in the parent shell once per pass.
load_imsg_cache
msg_blocked_logged=0
if [[ "$IMSG_STATUS" != "ok" ]]; then
  # launchd starts /bin/zsh and does not inherit Terminal's Full Disk Access,
  # so this same read-only sqlite3 query is denied on the 15-minute schedule
  # even though it works from Terminal. Log that once; do not skip deadlines.
  if ! already_event "watchdog" "MESSAGES_DB_BLOCKED"; then
    log_event "watchdog" "MESSAGES_DB_BLOCKED" "imsg-read.sh could not read chat.db from this process. The same read-only sqlite3 -readonly file:?mode=ro query works in Terminal (Full Disk Access). launchd agent com.exampleowner.agentqueue.watchdog runs /bin/zsh and does not inherit that grant, so scheduled Instinct/Dots checks stay blocked until the LaunchAgent executable is granted Full Disk Access or the watchdog is run from Terminal."
    escalate_detect "MESSAGES-DB" "watchdog" "SAF-183" "Messages chat.db is not readable from this process (TCC). Terminal Full Disk Access does not apply to the launchd /bin/zsh agent." "Grant Full Disk Access to the LaunchAgent executable, or run watchdog.sh from Terminal; do not treat a launchd deny as a stall of Instinct/Dots work"
    msg_blocked_logged=1
  fi
fi

finished_skipped=0
deadline_logged=0
stalled_logged=0
dead_logged=0
stalled_ids=()
dead_ids=()
deadline_ids=()

if [[ -f "$QUEUE/PAUSED" ]]; then
  log_event "watchdog" "paused" "PAUSED flag present; will not mark local jobs DEAD or STALLED"
fi

while IFS= read -r line || [[ -n "$line" ]]; do
  cols=("${(@s:	:)line}")
  if (( hdr )); then
    local_i=1
    for local_i in {1..${#cols[@]}}; do
      COL[${cols[local_i]}]=$local_i
    done
    hdr=0
    continue
  fi
  [[ -n "${cols[1]}" ]] || continue
  id="${cols[${COL[id]}]}"
  issue="${cols[${COL[linear_issue]}]}"
  owner="${cols[${COL[owner]}]}"
  typ="${cols[${COL[type]}]}"
  deadline="${cols[${COL[deadline]}]}"
  row_status="${cols[${COL[status]}]}"
  dir="${cols[${COL[job_dir]}]}"
  misses="${cols[${COL[deadline_misses]}]}"
  next_action=""
  if [[ -n "${COL[next_action]}" ]]; then
    next_action="${cols[${COL[next_action]}]}"
  fi

  st="${(L)row_status}"
  if is_cancelled_or_terminal "$row_status" "$next_action"; then
    # Restore CANCELLED when status was overwritten to STALLED/OPEN.
    if [[ "$st" != "done" && "$st" != "escalated" && "$st" != "cancelled" && "$st" != "canceled" && "$st" != "superseded" ]]; then
      if (( ${#cols[@]} == ${#COL} )); then
        update_row "$id" "status=CANCELLED" "last_checked=$(now_stamp)"
      fi
    elif (( ${#cols[@]} == ${#COL} )); then
      update_row "$id" "last_checked=$(now_stamp)"
    fi
    continue
  fi

  dl=$(deadline_epoch "$deadline")
  deadline_hit=0
  if (( dl > 0 && now >= dl )); then deadline_hit=1; fi
  th=$(threshold_for "$typ" "$owner")

  finished=0
  if is_finished_dir "$dir"; then finished=1; fi

  # Past-deadline open rows (not DONE/ESCALATED) raise one alert each,
  # even if Messages is unreadable or a result file already exists.
  if (( deadline_hit )); then
    if ! already_event "$id" "deadline"; then
      if [[ "$misses" != [0-9]* ]]; then misses=0; fi
      misses=$((misses + 1))
      log_event "$id" "deadline" "deadline $deadline passed (status=$row_status owner=$owner)"
      escalate_detect "$id" "$owner" "$issue" "$id deadline passed at $deadline (status=$row_status)" "Hourly monitor: check the row and recover, or mark DONE if the work already landed"
      update_row "$id" "last_checked=$(now_stamp)" "deadline_misses=$misses"
      deadline_ids+=("$id:$owner")
      deadline_logged=$((deadline_logged + 1))
    fi
  fi

  # Finished jobs are never STALLED or DEAD from file age or a dead pid.
  if (( finished )); then
    update_row "$id" "last_checked=$(now_stamp)"
    finished_skipped=$((finished_skipped + 1))
    continue
  fi

  # Held/sent iMessage handoffs wait for a reply or the deadline.
  # Skip DEAD/STALL even when TASKS.tsv owner or job_dir columns are wrong.
  # Deadline alerts still fire above.
  if is_held_handoff "$id" "$dir"; then
    if (( ${#cols[@]} == ${#COL} )); then
      update_row "$id" "last_checked=$(now_stamp)"
    fi
    continue
  fi

  # Instinct / Dots: progress comes from Messages DB, not local files alone.
  if [[ "$owner" == "Instinct" || "$owner" == "Dots" ]]; then
    key="instinct"
    [[ "$owner" == "Dots" ]] && key="dots"
    msg_epoch=$(last_inbound_epoch "$key")
    if (( msg_epoch < 0 )); then
      # Unreadable DB is not a stall. Deadline already handled above.
      update_row "$id" "last_checked=$(now_stamp)"
      continue
    fi
    # Stall is about missing inbound progress, not the deadline itself.
    # Deadline already raised one alert above.
    if (( msg_epoch > 0 && now - msg_epoch < th )); then
      update_row "$id" "last_checked=$(now_stamp)"
      continue
    fi
    if (( msg_epoch == 0 || now - msg_epoch >= th )); then
      reason="no inbound iMessage within ${th}s"
      update_row "$id" "status=STALLED" "last_checked=$(now_stamp)"
      if ! already_event "$id" "STALLED"; then
        log_event "$id" "STALLED" "$reason (owner=$owner)"
      fi
      escalate_detect "$id" "$owner" "$issue" "$id STALLED: $reason" "Hourly monitor: check the iMessage thread and recover with the existing handoff"
      stalled_ids+=("$id:$owner")
      stalled_logged=$((stalled_logged + 1))
    fi
    continue
  fi

  # Local jobs: process + file age
  if process_alive "$dir" "$id"; then
    if [[ "$st" == "dead" ]]; then
      update_row "$id" "status=OPEN" "last_checked=$(now_stamp)"
    else
      update_row "$id" "last_checked=$(now_stamp)"
    fi
    continue
  fi

  # Queued, approved ready/ jobs have no process yet. They are waiting, not DEAD.
  if is_queued_ready "$dir"; then
    if [[ "$st" == "dead" ]]; then
      update_row "$id" "status=OPEN" "last_checked=$(now_stamp)"
    else
      update_row "$id" "last_checked=$(now_stamp)"
    fi
    continue
  fi

  # Paused queue: stopped processes are intentional. Do not mark DEAD/STALLED
  # or ask the monitor to restart a job while Rodney has the Mini.
  if [[ -f "$QUEUE/PAUSED" ]]; then
    update_row "$id" "last_checked=$(now_stamp)"
    continue
  fi

  if [[ ! -f "$dir/RESULT.md" && ! -f "$dir/result.md" ]]; then
    update_row "$id" "status=DEAD" "last_checked=$(now_stamp)"
    if ! already_event "$id" "DEAD"; then
      log_event "$id" "DEAD" "process gone and no RESULT.md"
    fi
    escalate_detect "$id" "$owner" "$issue" "$id DEAD: process gone and no RESULT.md" "Hourly monitor: recover with the existing method (headless Codex or screen.sh)"
    dead_ids+=("$id")
    dead_logged=$((dead_logged + 1))
    continue
  fi

  newest=$(newest_mtime "$dir")
  age=$(( now - newest ))
  if (( newest == 0 )); then age=$((th + 1)); fi
  if (( age > th || deadline_hit )); then
    reason="file age ${age}s exceeds ${th}s"
    (( deadline_hit )) && reason="deadline passed"
    update_row "$id" "status=STALLED" "last_checked=$(now_stamp)"
    if ! already_event "$id" "STALLED"; then
      log_event "$id" "STALLED" "$reason"
    fi
    escalate_detect "$id" "$owner" "$issue" "$id STALLED: $reason" "Hourly monitor: recover with the existing method"
    stalled_ids+=("$id:$owner")
    stalled_logged=$((stalled_logged + 1))
  else
    update_row "$id" "last_checked=$(now_stamp)"
  fi
done < "$tmpin"
rm -f "$tmpin"

# Agent speed: first-handoff comments + ~/agent-queue/speed.csv. No due dates.
speed_sync="skipped"
if [[ -x "$QUEUE/handoff.sh" ]]; then
  speed_sync="$("$QUEUE/handoff.sh" sync 2>&1)" || speed_sync="error:${speed_sync}"
  speed_sync="$(print -r -- "$speed_sync" | tr '\n' ';')"
fi

log_event "watchdog" "pass" "split=$SPLIT dur=$(( $(date +%s) - RUN_START ))s detection-only imsg=$IMSG_STATUS deadlines=$deadline_logged stalled=$stalled_logged dead=$dead_logged finished_skipped=$finished_skipped speed=${speed_sync}"
(( SPLIT == 1 )) && run_heartbeat watchdog
run_mc_guard

# Nov 20 4:46 PM ET: stall/dead/deadline must reach Rodney and Chief of Staff, not only events.log
# or ESCALATIONS.md. raise_alert.py writes ALERT-*.flag (monitor brief) and texts Rodney
# with a 30-minute cooldown. Tests call the helper with --no-imsg or a mock sender.
if [[ -f "$QUEUE/tools/raise_alert.py" ]]; then
  if (( ${#stalled_ids[@]} > 0 )); then
    /usr/bin/python3 "$QUEUE/tools/raise_alert.py" --queue "$QUEUE" --kind STALL --reason "iMessage or local jobs stalled: ${(j:, :)stalled_ids}" || true
  fi
  if (( ${#dead_ids[@]} > 0 )); then
    /usr/bin/python3 "$QUEUE/tools/raise_alert.py" --queue "$QUEUE" --kind DEAD --reason "Jobs DEAD (process gone, no RESULT.md): ${(j:, :)dead_ids}" || true
  fi
  if (( ${#deadline_ids[@]} > 0 )); then
    /usr/bin/python3 "$QUEUE/tools/raise_alert.py" --queue "$QUEUE" --kind DEADLINE --reason "Deadlines passed: ${(j:, :)deadline_ids}" || true
  fi
fi

# The optional dispatch pass runs after the existing detection work (unless the
# dispatcher launchd job owns it: dispatch/LAUNCHD_SPLIT).
if (( SPLIT == 0 )); then run_dispatch; fi

# Nov 20 7:39 PM ET t1062u: capacity guardian (idle refill, one retry then park,
# lane health reroutes, measured caps, 5 AM top-up, 6:30 AM morning proof).
if (( SPLIT == 0 )); then run_guardian; run_auto_answer; fi

# Screen cleanup every ~15 minutes when no live screen job holds the lock.
# Rodney t768u, Nov 19 2026 5:39 PM ET. Conservative: the script only closes
# windows it can prove were opened by a finished agent screen job.
cleanup_script="$QUEUE/tools/screen_cleanup.sh"
cleanup_stamp="$QUEUE/windows/cleanup.stamp"
if [[ -x "$cleanup_script" ]]; then
  lock_held=0
  if [[ -d "$QUEUE/screen.lock" ]]; then
    spid="$(cat "$QUEUE/screen.lock/pid" 2>/dev/null)"
    if [[ -n "$spid" ]] && kill -0 "$spid" 2>/dev/null; then
      lock_held=1
    fi
  fi
  last=0
  [[ -f "$cleanup_stamp" ]] && last=$(stat -f '%m' "$cleanup_stamp" 2>/dev/null || print -- 0)
  now=$(date +%s)
  if (( lock_held == 0 && now - last >= 900 )); then
    /bin/bash "$cleanup_script" watchdog >> "$QUEUE/screen-cleanup.log" 2>&1 || true
  fi
fi

# Nov 20 4:58 PM ET: reap leaked automation browsers and over-cap agent tabs.
# chrome_reaper.py rate-limits itself to every 5 minutes and never closes
# everyday-Chrome tabs a live job is using, auth/forms, or the agent-parallel profile.
if [[ -f "$QUEUE/tools/chrome_reaper.py" ]]; then
  /usr/bin/python3 "$QUEUE/tools/chrome_reaper.py" --queue "$QUEUE" >> "$QUEUE/handoffs/chrome-cleanup-1120.log" 2>&1 || true
fi

# Nov 20 7:20 PM ET: keep Spotlight out of agent work roots, and alert if
# mds CPU stays above 100% for 10 minutes (Rodney + Chief of Staff).
if [[ -f "$QUEUE/tools/never_index.py" ]]; then
  /usr/bin/python3 "$QUEUE/tools/never_index.py" --apply >/dev/null 2>&1 || true
fi
# t1576u follow-up: rotate events.log when it is over 32 MiB, keeping a 20 MiB
# tail on the same path. The helper no-ops when the file is small or was
# rotated in the last 6 hours.
if [[ -f "$QUEUE/tools/rotate_events_log.py" ]]; then
  /usr/bin/python3 "$QUEUE/tools/rotate_events_log.py" --queue "$QUEUE" >/dev/null 2>&1 || true
fi
if [[ -f "$QUEUE/tools/spotlight_guard.py" ]]; then
  /usr/bin/python3 "$QUEUE/tools/spotlight_guard.py" --queue "$QUEUE" >> "$QUEUE/tools/spotlight-guard.log" 2>&1 || true
fi

# Distribution Log: rescan live queue piles and push TSV changes to the Sheet.
# TSV is the source of truth even when the Sheets token is missing.
if [[ -f "$QUEUE/tools/distribution_log.py" ]]; then
  /usr/bin/python3 "$QUEUE/tools/distribution_log.py" --queue "$QUEUE" watchdog-sync >> "$QUEUE/distribution-log-sync.log" 2>&1 || true
fi

# COS audit Nov 20 2026: Google writes (Distribution Log, Board updates, Needs Rodney tab, Proof
# Docs tab) go through tools/google_outbox.py: one batched signed-in Codex call at most every
# 30 minutes, detached so it never holds this pass, and ALERT-GSYNC if writes stop landing.
if [[ -f "$QUEUE/tools/google_outbox.py" ]]; then
  # Board integrity Dec 4 2026: one 15-row keyed Board batch took 280 s at load 45 and the 300 s kill (writer budget
  # 260 s, not checked during the first op) failed whole flushes. 420 s lets one heavy op finish; new keyed
  # batches are 8 rows. Undo: drop these two variables (defaults 300 and 15).
  GOOGLE_OUTBOX_CODE_TIMEOUT_SEC="${GOOGLE_OUTBOX_CODE_TIMEOUT_SEC:-420}" GOOGLE_OUTBOX_KEYED_BATCH_ROWS="${GOOGLE_OUTBOX_KEYED_BATCH_ROWS:-8}" \
    /usr/bin/python3 "$QUEUE/tools/google_outbox.py" --queue "$QUEUE" flush --detach >> "$QUEUE/google-outbox.log" 2>&1 </dev/null || true
fi
exit 0
