#!/bin/bash
# Claude Code headless lane for Rodney's Claude Max subscription (no API key, no --bare).
# Usage: ~/agent-queue/claude.sh <task-dir>
#        ~/agent-queue/claude.sh <task-dir> --cmd "shell command"
# Default model is Sonnet. tools/claude_difficulty.py routes to Opus only when the ticket is flagged hard (DIFFICULTY=hard or MODEL=opus, or an automatic score at or above the documented threshold). A prior Sonnet VERIFY failure is auto-escalated to one Opus retry.
# Experimental / do-not-merge PRs must be opened as drafts (DRAFT_PR file). Ordinary
# product PRs may be opened ready and squash-merged once CI is green, except Phantom
# Audio Lab. Gmail, Drive, and Stripe work use already-connected Mini MCP/CLI
# paths when TASK.md asks. Never print secrets. Do not use Linear; the Task Board is the source of truth.
#
# Honors TIMEOUT_MIN (default 60, cap 180) via tools/run_with_timeout.py, writes
# RESULT.md plus claude.log / claude.json, then runs VERIFY.sh when present.
# Never route job applications, purchases, or Rodney's everyday Chrome here.
# Never run interactive `claude` or `claude auth login` from this wrapper (those open a browser).
set -euo pipefail
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
DIR="${1:-}"
# T-15407: the dispatcher sends stderr to /dev/null, so a set -e exit before "claude start" was invisible.
# Log any early nonzero exit (rc and line) to screen.log until the start line is written.
CLAUDE_STARTED=0
trap '_rc=$?; if [ "$_rc" -ne 0 ] && [ "$_rc" -ne 75 ] && [ "$CLAUDE_STARTED" = 0 ]; then echo "$(date) claude prestart exit rc=$_rc line=${BASH_LINENO[0]:-?} ${DIR:-?}" >> "$Q/screen.log" 2>/dev/null || true; printf '%s\n' "claude prestart exit rc=$_rc line=${BASH_LINENO[0]:-?}" >> "$DIR/INFRA_FAIL" 2>/dev/null || true; fi' EXIT
shift || true
export PATH="$HOME/.local/bin:/opt/homebrew/bin:$PATH"

# Pin Node 22 for local JS installs (Products, 2026-11-29).
if [ -f "$Q/tools/js_env.sh" ]; then
  # shellcheck disable=SC1091
  . "$Q/tools/js_env.sh"
fi
# t1579u: cap local test/build fan-out. Claude inference is remote; these
# only matter when a code ticket runs npm/jest/expo locally. Keep nice too.
export JEST_MAX_WORKERS="${JEST_MAX_WORKERS:-2}"
export UV_THREADPOOL_SIZE="${UV_THREADPOOL_SIZE:-2}"
export WORKERS="${WORKERS:-2}"
export METRO_MAX_WORKERS="${METRO_MAX_WORKERS:-2}"
# Restricted Stripe key for read-only work. Load from the chmod 600 file the Mini
# already holds. Never echo, log, or pass the value as a --api-key flag.
if [ -z "${STRIPE_API_KEY:-}" ] && [ -f "$Q/.stripe-api-key" ]; then
  set +x
  STRIPE_API_KEY="$(/usr/bin/python3 -c 'import pathlib,sys; sys.stdout.write(pathlib.Path(sys.argv[1]).read_text().strip())' "$Q/.stripe-api-key" 2>/dev/null)" || STRIPE_API_KEY=""
  if [ -n "$STRIPE_API_KEY" ]; then
    export STRIPE_API_KEY
  else
    unset STRIPE_API_KEY
  fi
fi
CLAUDE="${CLAUDE_BIN:-$HOME/.local/bin/claude}"
QUOTA="$Q/tools/claude_quota.py"

[ -n "$DIR" ] && [ -d "$DIR" ] || { echo "no dir $DIR" >&2; exit 2; }
DIR="$(cd "$DIR" && pwd)"
# t1669u: a hand-started runner registers itself (ledger row, dispatch-launched, claimed marker) so the dispatcher verifies and finishes it. No-op for dispatcher launches.
/usr/bin/python3 "${AGENT_QUEUE:-$HOME/agent-queue}/tools/direct_launch_register.py" "$DIR" "$(basename "$0")" $$ >> "${AGENT_QUEUE:-$HOME/agent-queue}/dispatch/direct-launch.log" 2>&1 || true
touch "$DIR/.metadata_never_index" 2>/dev/null || true
NAME="$(basename "$DIR")"

write_result() {
  local status="$1" reason="$2"
  if [ -s "$DIR/RESULT.md" ]; then
    board_update done
    return 0
  fi
  printf '%s\n' "STATUS: ${status}" "" "${reason}" "" "## How we verified" "- Wrapper preflight or early exit wrote this RESULT.md" "- See claude.log or this message for the reason" > "$DIR/RESULT.md"
  board_update done
}

board_update() {
  local ev="$1"
  if [ -f "$Q/tools/board_task_update.py" ]; then
    /usr/bin/python3 "$Q/tools/board_task_update.py" --queue "$Q" --task "$DIR" --event "$ev" --lane claude >/dev/null 2>&1 || true
  fi
}

if [ ! -x "$CLAUDE" ]; then
  echo "$(date) claude lane missing claude at $CLAUDE" >> "$Q/screen.log"
  echo "ERROR: Claude Code CLI is not installed at $CLAUDE." >&2
  write_result FAILED "Claude Code CLI is not installed at $CLAUDE."
  exit 2
fi

why="$(/usr/bin/python3 "$Q/cutoff_check.py" "$DIR" 2>&1)" || rc=$?
if [ "${rc:-0}" = "3" ]; then
  echo "$(date) claude deferred $DIR ($why)" >> "$Q/screen.log"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') DEFERRED by cutoff, not started: $why" >> "$DIR/DEFERRED.md"
  exit 75
fi

# Machine-pressure guard (Rodney 2026-11-24 12:55 ET): never freeze the Mini.
# Cloud parts of the job belong on CI or a Claude cloud session, not a heavy local build.
if [ -f "$Q/tools/claude_machine_guard.py" ]; then
  gwhy="$(/usr/bin/python3 "$Q/tools/claude_machine_guard.py" --queue "$Q" --task "$DIR" --log 2>&1)" || grc=$?
  if [ "${grc:-0}" = "3" ]; then
    echo "$(date) claude throttled $DIR ($gwhy)" >> "$Q/screen.log"
    echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') DEFERRED by machine guard, not started: $gwhy" >> "$DIR/DEFERRED.md"
    exit 75
  fi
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

mkdir -p "$Q/claude"
echo $$ > "$Q/claude/${NAME}.pid"
trap '_rc=$?; rm -f "$Q/claude/${NAME}.pid"; if [ "$_rc" -ne 0 ] && [ "$_rc" -ne 75 ] && [ "$CLAUDE_STARTED" = 0 ]; then echo "$(date) claude prestart exit rc=$_rc line=${BASH_LINENO[0]:-?} ${DIR:-?}" >> "$Q/screen.log" 2>/dev/null || true; printf '%s\n' "claude prestart exit rc=$_rc line=${BASH_LINENO[0]:-?}" >> "$DIR/INFRA_FAIL" 2>/dev/null || true; fi' EXIT

ADD=()
if [ -f "$DIR/REPO_DIR" ]; then
  rd="$(head -1 "$DIR/REPO_DIR" | tr -d '[:space:]')"
  if [ -d "$rd" ]; then
    ADD+=(--add-dir "$rd")
  fi
elif [ -d "$DIR/repo" ]; then
  ADD+=(--add-dir "$DIR/repo")
fi

MCP=()
if [ -f "$DIR/.mcp.json" ]; then
  MCP+=(--mcp-config "$DIR/.mcp.json")
elif [ -f "$DIR/mcp.json" ]; then
  MCP+=(--mcp-config "$DIR/mcp.json")
fi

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

PROMPT_TAIL=" Finish and exit as soon as the completion criteria are met. Never poll an external status for more than 5 minutes. Record it as a follow-up and exit. Hard wrapper timeouts kill overruns."
# A DRAFT_PR file (Claude window / trial batches) overrides the ordinary-product merge line.
if [ -f "$DIR/DRAFT_PR" ]; then
  PROMPT_TAIL="${PROMPT_TAIL} This job requires every pull request to be opened as a draft (gh pr create --draft). Do not mark a PR ready for review and do not merge it, even if CI is green."
fi
HL_PROMPT="Read $Q/TASK_RULES.md and TASK.md in this folder and do exactly what they say. Before debugging, run tools/postmortem.sh search <component/symptom> and read matching entries; append or update an entry when you find or resolve a bottleneck.  This is a CLAUDE headless job: no screen, no Chrome GUI, no computer-use, no Messages, no job applications, no purchases, and no Chrome GUI (neither the agent-parallel profile nor Rodney's regular Chrome) or other signed-in website sessions. Isolation: work only in this task folder and a temp dir you create under it with mktemp. You may read a repo at ./repo or a path in REPO_DIR, but do not modify files outside this task folder except for append-only locked logs or paths TASK.md explicitly names. Git work uses your own worktree or branch. No global installs or config changes mid-run. Write RESULT.md in this task folder before you exit. First line of RESULT.md must be exactly STATUS: SUCCESS, STATUS: BLOCKED or STATUS: FAILED. Include counts, evidence paths, and a section headed exactly ## How we verified naming at least two independent checks. Never print secrets, tokens, or API keys. Gmail read and send are allowed when TASK.md asks, using the Mini's authorized read-only Gmail route (tools/gmail_read.py or /opt/homebrew/bin/node tools/econ_fetch_google.mjs via the isolated agent-parallel profile; no claude.ai Gmail OAuth login needed, never a Chrome GUI); never send the same email twice. Google Drive reads and sharing are allowed when TASK.md asks, using the already-connected Drive MCP or the Mini google_outbox path. Do not use Linear. The Agent Task Board is the source of truth for task status. Stripe refresh and read-only Stripe work are allowed using existing Mini Stripe CLI, MetaMCP, or chmod 600 key files; never print the key and do not start a browser login. If you open a GitHub pull request that is experimental, an onboarding or trial change, or that TASK.md says not to merge, open it as a draft (gh pr create --draft). Ordinary product PRs may be opened ready for review; the Mini may squash-merge them once CI is green, except Phantom Audio Lab PRs, which must not be merged. Use the signed-in gh CLI. Split the work into cloud parts and machine parts. Cloud parts run remotely: use GitHub Actions or other remote CI for full builds and full test suites, and use a Claude Code cloud session only if it can be started from this CLI without opening a browser or the desktop. Machine parts on the Mini must not freeze it: no heavy local builds, no full test suites, no large downloads, no npm ci of a whole monorepo. Run only small targeted tests locally if needed, keep CPU and memory moderate, and stop a local step that starts to lock the machine. Keep at least 10 GB free. Consequential decisions rule (Rodney t1921u, permanent): never make a consequential change to his employment history or resume, money or payments, legal or IP commitments, relationships, sensitive personal information, or anything irreversible without his explicit approval (a RODNEY_APPROVAL file in this folder citing his message); general autonomy instructions are not approval. Never override a source of truth he designated or turn an assumption or inference into fact; on a conflict, write the evidence in RESULT.md as STATUS: BLOCKED and do not decide it. Ordinary engineering, research and maintenance continue normally. Standing rules (TASK_RULES.md 'Collective agent capability'): keep the capability map current; try at least five materially different approaches, including other agents, before STATUS: BLOCKED and log them in ATTEMPTS.md (an agent-browser passkey or sign-in wall must first be retried in Rodney's regular Chrome or handed to a screen-lane recovery loop; unapproved pay, binding signature, or send still stays with Rodney); chain agents when that gets a better result; treat scores older than 30 days or from before a version update as STALE and never treat a stale failure as a hard no.${PROMPT_TAIL}"
# Agent OS defaults (Rodney, Dec 2 2026, permanent): ambitious output + aggressive 24/7 operation, loaded from code.
if [ -f "$Q/tools/agent_os_defaults.py" ]; then
  _AOS_LINE="$(/usr/bin/python3 "$Q/tools/agent_os_defaults.py" prompt-line 2>/dev/null || true)"
  if [ -n "$_AOS_LINE" ]; then HL_PROMPT="${HL_PROMPT} ${_AOS_LINE}"; fi
fi

echo "$(date) claude start $DIR timeout_min=$TMIN" >> "$Q/screen.log"
CLAUDE_STARTED=1
board_update start

# Background priority so local Claude work does not freeze the desktop.
# taskpolicy -b is macOS background QoS; nice is the portable fallback.
claude_bg() {
  if command -v /usr/sbin/taskpolicy >/dev/null 2>&1; then
    /usr/sbin/taskpolicy -b /usr/bin/nice -n 15 "$@"
  else
    /usr/bin/nice -n 15 "$@"
  fi
}

run_claude_job() {
  local out="$1"; shift
  if [ -f "$Q/tools/run_with_timeout.py" ]; then
    claude_bg /usr/bin/python3 "$Q/tools/run_with_timeout.py" --dir "$DIR" --default-min "$TMIN" --lane claude --queue "$Q" --cwd "$DIR" --stdout "$out" "$@"
  else
    (cd "$DIR" && claude_bg "$@") > "$out" 2>&1
  fi
}

if [ "${1:-}" = "--cmd" ]; then
  run_claude_job "$DIR/claude-cmd.log" -- bash -c "$2"
  rc=$?
  echo "$(date) claude done $DIR (exit $rc cmd)" >> "$Q/screen.log"
  board_update done
  exit "$rc"
fi

# Preflight: never trigger a browser login from this wrapper.
# Unset a stray API key so the Max subscription stays in charge after sign-in.
unset ANTHROPIC_API_KEY || true

if [ -f "$Q/state/CLAUDE_AUTH_MISSING" ]; then
  echo "$(date) claude lane refused $DIR (CLAUDE_AUTH_MISSING)" >> "$Q/screen.log"
  write_result BLOCKED "Claude Code is not signed in (state/CLAUDE_AUTH_MISSING). Rodney must run: claude auth login (not --console). Then claude auth status should show authMethod claude.ai."
  exit 6
fi

auth_out="$DIR/claude-auth-status.json"
set +e
"$CLAUDE" auth status > "$auth_out" 2>"$DIR/claude-auth-status.err"
auth_rc=$?
set -e
if [ "$auth_rc" -ne 0 ]; then
  mkdir -p "$Q/state"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') not signed in" > "$Q/state/CLAUDE_AUTH_MISSING"
  echo "$(date) claude lane refused $DIR (not signed in, auth exit $auth_rc)" >> "$Q/screen.log"
  write_result BLOCKED "Claude Code is not signed in. Exact step for Rodney: in Terminal on the Mini, run claude auth login (defaults to --claudeai / Max). Do not use --console or an API key. Confirm with claude auth status."
  exit 6
fi

if [ -f "$QUOTA" ]; then
  if ! /usr/bin/python3 "$QUOTA" --queue "$Q" --task "$DIR" --preflight; then
    pre_rc=$?
    echo "$(date) claude preflight blocked $DIR (exit $pre_rc)" >> "$Q/screen.log"
    echo "ERROR: Claude lane preflight failed (quota blocked or not clear to start)." >&2
    exit 6
  fi
fi

# Optional per-task routing (Phase 2). Defaults stay dontAsk; allowed tools include MCP so Gmail, Drive, and similar connected servers work. Linear tools are not enabled.
PERM_MODE="dontAsk"
if [ -f "$DIR/PERMISSION_MODE" ]; then
  raw="$(head -1 "$DIR/PERMISSION_MODE" | tr -d "[:space:]")"
  case "$raw" in
    acceptEdits|auto|dontAsk|plan|manual) PERM_MODE="$raw" ;;
  esac
fi
TOOLS="Read,Edit,Write,Bash,Glob,Grep,WebSearch,WebFetch,mcp__claude_ai_Gmail__search_threads,mcp__claude_ai_Gmail__get_thread,mcp__claude_ai_Gmail__create_draft,mcp__claude_ai_Gmail__list_labels,mcp__claude_ai_Google_Drive__list_recent_files,mcp__claude_ai_Google_Drive__create_file,mcp__claude_ai_Google_Drive__share_file,mcp__claude_ai_Google_Drive__search,mcp__claude_ai_Google_Drive__get_file,mcp__claude_ai_Google_Drive__search_files,mcp__claude_ai_Google_Drive__read_file_content,mcp__claude_ai_Google_Drive__get_file_permissions,mcp__claude_ai_Google_Calendar__list_events,mcp__claude_ai_Google_Calendar__get_event,mcp__claude_ai_Claude_Docs__search"
if [ -f "$DIR/ALLOWED_TOOLS" ]; then
  raw="$(head -1 "$DIR/ALLOWED_TOOLS" | tr -d "\n")"
  if [ -n "$raw" ]; then TOOLS="$raw"; fi
fi
# Hybrid routing (Rodney 2026-11-24 1:41 PM ET): default Sonnet; Opus only when
# flagged hard (DIFFICULTY=hard / MODEL=opus, or tools/claude_difficulty.py score).
MODEL_ARGS=(--model sonnet)
CHOSEN_MODEL=sonnet
if [ -f "$Q/tools/claude_difficulty.py" ]; then
  /usr/bin/python3 "$Q/tools/claude_difficulty.py" --task "$DIR" --queue "$Q" --log --json-out "$DIR/claude-difficulty.json" || true
  if [ -f "$DIR/claude-difficulty.json" ]; then
    CHOSEN_MODEL="$(/usr/bin/python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("model","sonnet"))' "$DIR/claude-difficulty.json" 2>/dev/null || echo sonnet)"
    case "$CHOSEN_MODEL" in
      sonnet|opus|haiku|fable|claude-sonnet-5-5|claude-opus-5-5|claude-sonnet-4-6|claude-haiku-4-5|claude-sonnet-5|claude-opus-5)
        MODEL_ARGS=(--model "$CHOSEN_MODEL")
        ;;
      *)
        CHOSEN_MODEL=sonnet
        MODEL_ARGS=(--model sonnet)
        ;;
    esac
  fi
elif [ -f "$DIR/MODEL" ]; then
  m="$(head -1 "$DIR/MODEL" | tr -d "[:space:]")"
  case "$m" in
    sonnet|opus|haiku|fable|claude-sonnet-5-5|claude-opus-5-5|claude-sonnet-4-6|claude-haiku-4-5|claude-sonnet-5|claude-opus-5)
      CHOSEN_MODEL="$m"
      MODEL_ARGS=(--model "$m")
      ;;
  esac
fi

run_once() {
  local logf="$1"
  local prompt="$2"
  run_claude_job "$logf" -- "$CLAUDE" -p "$prompt" \
    --output-format json \
    --permission-mode "$PERM_MODE" \
    --allowedTools "$TOOLS" \
    ${MODEL_ARGS[@]+"${MODEL_ARGS[@]}"} \
    ${ADD[@]+"${ADD[@]}"} \
    ${MCP[@]+"${MCP[@]}"}
}

MAIN_PROMPT="${PBTEXT}${HL_PROMPT}"
set +e
run_once "$DIR/claude.log" "$MAIN_PROMPT"
rc=$?
set -e
cp -f "$DIR/claude.log" "$DIR/claude.json" 2>/dev/null || true

if [ -f "$QUOTA" ]; then
  if /usr/bin/python3 "$QUOTA" --queue "$Q" --task "$DIR" --check-logs "$DIR/claude.log"; then
    echo "$(date) claude quota exhausted after main $DIR" >> "$Q/screen.log"
    exit 6
  fi
fi

if [ ! -s "$DIR/RESULT.md" ] && [ ! -f "$DIR/TIMEOUT.md" ] && [ ! -f "$DIR/CONTINUED" ]; then
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET')" > "$DIR/CONTINUED"
  echo "$(date) claude continue $DIR (no RESULT.md after exit $rc)" >> "$Q/screen.log"
  echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET') Runner exited without RESULT.md; continuation pass started." >> "$DIR/CHECKPOINT.md"
  CONT_PROMPT="You already started this task and stopped before finishing. Do not stop to report progress. Read CHECKPOINT.md, continue from the last completed step, finish the task, and write RESULT.md (first line exactly STATUS: SUCCESS, STATUS: BLOCKED or STATUS: FAILED) before you end your turn. ${HL_PROMPT}"
  set +e
  run_once "$DIR/claude-continue.log" "$CONT_PROMPT"
  rc=$?
  set -e
  if [ -f "$QUOTA" ]; then
    if /usr/bin/python3 "$QUOTA" --queue "$Q" --task "$DIR" --check-logs "$DIR/claude.log" "$DIR/claude-continue.log"; then
      echo "$(date) claude quota exhausted after continue $DIR" >> "$Q/screen.log"
      exit 6
    fi
  fi
fi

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
    echo "$(date) claude verify FAIL $DIR (exit $vrc)" >> "$Q/screen.log"
    if [ "$rc" -eq 0 ]; then rc=1; fi
    # Auto-escalate a failed Sonnet VERIFY to one Opus retry (Rodney 2026-11-24).
    if [ ! -f "$DIR/RETRIED_OPUS" ] && [ "${CHOSEN_MODEL:-sonnet}" = "sonnet" ]; then
      echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M ET')" > "$DIR/RETRIED_OPUS"
      if [ -s "$DIR/RESULT.md" ]; then
        mv -f "$DIR/RESULT.md" "$DIR/RESULT-sonnet.md"
      fi
      CHOSEN_MODEL=opus
      MODEL_ARGS=(--model opus)
      if [ -f "$Q/tools/claude_difficulty.py" ]; then
        /usr/bin/python3 "$Q/tools/claude_difficulty.py" --task "$DIR" --queue "$Q" --log --json-out "$DIR/claude-difficulty-retry.json" || true
      fi
      echo "$(date) claude opus-retry after VERIFY fail $DIR" >> "$Q/screen.log"
      RETRY_PROMPT="The previous Sonnet attempt failed VERIFY. Read RESULT-sonnet.md, VERIFY_OUT.md, and verify.log, fix the failures, and write a new RESULT.md (first line exactly STATUS: SUCCESS, STATUS: BLOCKED or STATUS: FAILED). ${HL_PROMPT}"
      set +e
      run_once "$DIR/claude-opus-retry.log" "$RETRY_PROMPT"
      rc=$?
      set -e
      if [ -f "$DIR/VERIFY.sh" ]; then
        set +e
        (
          cd "$DIR"
          /bin/bash VERIFY.sh
        ) > "$DIR/verify.log" 2>&1
        vrc=$?
        set -e
        if [ "$vrc" -eq 0 ]; then
          echo "PASS" > "$DIR/VERIFY_OUT.md"
          rc=0
        else
          echo "FAIL" > "$DIR/VERIFY_OUT.md"
          if [ "$rc" -eq 0 ]; then rc=1; fi
        fi
      fi
    fi
  fi
fi

if [ ! -s "$DIR/RESULT.md" ] && [ ! -f "$DIR/TIMEOUT.md" ]; then
  write_result FAILED "Runner exited without RESULT.md (exit ${rc:-1}). See claude.log."
  if [ "${rc:-0}" -eq 0 ]; then rc=1; fi
fi

if [ -f "$Q/tools/claude_difficulty.py" ]; then
  /usr/bin/python3 "$Q/tools/claude_difficulty.py" --task "$DIR" --queue "$Q" --finalize-cost || true
fi
echo "$(date) claude done $DIR (exit $rc)" >> "$Q/screen.log"
board_update done
exit "$rc"
