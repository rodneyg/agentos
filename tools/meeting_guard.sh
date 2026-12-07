#!/bin/bash
# Meeting pause/resume guard. Run by launchd every 2 minutes
# (com.exampleowner.agentqueue.meetingguard).
# t1915u (Dec 2 2026): SCREEN-ONLY. A scheduled meeting holds only screen-intrusive
# work: screen.sh trees are SIGSTOPped (state/meeting-screen-pause.rec) and
# MEETING_SCREEN_HOLD is written. Headless Codex, Claude CLI and Codex Cloud keep
# running. PAUSED and MEETING_PAUSE are no longer written by this guard.
# t2028u/t2029u (Dec 3 2026, COS-269): pause only for VIDEO meetings (a Zoom, Meet,
# Teams, or similar join URL). COS-304 (Dec 4): also any event titled podcast, recording, call, interview, etc. even with no link. Previously: phone-only calls and in-person holds must not pause
# or stop the Mini. See rules/PRE_MEETING_PROTOCOL.md and tools/meeting_classify.py.
#
# If now is within [start-10min, end+5min] of a video meeting and this guard has
# not already paused the screen lane, pause screen jobs and write
# MEETING_SCREEN_HOLD. When no video window is active and MEETING_SCREEN_HOLD
# exists, resume and move the marker aside (never rm). Never resume a pause this
# guard did not create (for example a manual PAUSED from Rodney).
#
# t1830u overrun protection: after the window ends, resume only when the hold has
# created_by=meeting_guard, PAUSED has no source=manual, and desktop_guard.py resume-gate
# says no live call (Control Center mic/cam indicators, pmset call/mic assertions) and
# HID idle >= 180 s. Otherwise the hold is extended and re-checked every 2 minutes.
#
# Usage:
#   ~/agent-queue/tools/meeting_guard.sh
#   ~/agent-queue/tools/meeting_guard.sh --dry-run [--meetings FILE] [--now ISO] [--queue DIR]

set -euo pipefail

Q="${AGENT_QUEUE:-$HOME/agent-queue}"
DRY_RUN=0
NOW_OVERRIDE=""
MEETINGS=""

while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=1; shift ;;
    --meetings) MEETINGS="$2"; shift 2 ;;
    --now) NOW_OVERRIDE="$2"; shift 2 ;;
    --queue) Q="$2"; shift 2 ;;
    -h|--help)
      echo "Usage: meeting_guard.sh [--dry-run] [--meetings FILE] [--now ISO] [--queue DIR]"
      exit 0
      ;;
    *)
      echo "meeting_guard.sh: unknown argument: $1" >&2
      exit 2
      ;;
  esac
done

Q="$(cd "$Q" && pwd)"
MEETINGS="${MEETINGS:-$Q/MEETINGS.tsv}"
FLAG="$Q/PAUSED"
MARKER="$Q/MEETING_PAUSE"
LOG="$Q/screen.log"
GLOG="$Q/tools/meeting_guard.log"
# Idle heartbeat (Dec 4 2026): the guard logs only while an event is in its window, so the log mtime cannot prove it ran. comms_coverage reads this file.
[ "$DRY_RUN" -eq 1 ] || date +%s > "$Q/state/meeting-guard-last-run" 2>/dev/null || true
RESUME="$Q/resume.sh"
SELF="$(cd "$(dirname "$0")" && pwd)"
CLASSIFY="$SELF/meeting_classify.py"
[ -f "$CLASSIFY" ] || CLASSIFY="$Q/tools/meeting_classify.py"

mkdir -p "$Q/tools" "$Q/state" "$Q/state/cleared-flags" "$Q/state/meeting-holds"

log_both() {
  local msg="$1"
  local tag="meeting_guard"
  if [ "$DRY_RUN" -eq 1 ]; then
    tag="meeting_guard[dry-run]"
  fi
  local line
  line="$(TZ=America/Detroit date) $tag: $msg"
  if [ "$DRY_RUN" -eq 0 ]; then
    echo "$line" >> "$LOG"
  fi
  echo "$line" >> "$GLOG"
  echo "$line"
}

archive_flag() {
  local src="$1"
  local dest_dir="$2"
  local name="$3"
  if [ ! -e "$src" ]; then
    return 0
  fi
  mkdir -p "$dest_dir"
  local ts
  ts="$(date +%Y%m%d-%H%M%S)"
  mv "$src" "$dest_dir/${name}.ended-$ts"
}

if [ ! -f "$CLASSIFY" ]; then
  log_both "meeting_classify.py missing at $CLASSIFY; nothing to do"
  exit 0
fi

set +e
active_row="$(/usr/bin/python3 "$CLASSIFY" active --queue "$Q" --meetings "$MEETINGS" --upcoming "$Q/state/upcoming-meetings.json" --now "$NOW_OVERRIDE")"
py_rc=$?
set -e

if [ "$py_rc" -eq 2 ]; then
  log_both "failed to classify meetings"
  exit 0
fi

kind=""
join_type=""
start_iso=""
end_iso=""
title=""
window_start=""
window_end=""
join_url=""
phone=""
caller=""
if [ "$py_rc" -eq 0 ] && [ -n "$active_row" ]; then
  IFS=$'\t' read -r kind join_type start_iso end_iso title window_start window_end join_url phone caller <<EOF
$active_row
EOF
fi

SMARK="$Q/MEETING_SCREEN_HOLD"
SREC="$Q/state/meeting-screen-pause.rec"
SARCH="$Q/state/meeting-holds"

# VIDEO window: screen-only hold, same as t1915u, but only for computer meeting links.
if [ "$py_rc" -eq 0 ] && [ "$kind" = "VIDEO" ]; then
  if [ -f "$FLAG" ] && ! grep -q '^source=meeting_guard$' "$FLAG" 2>/dev/null; then
    log_both "in video window for: $title (guard window $window_start to $window_end) but PAUSED already exists and was not created by this guard; leaving it alone"
    exit 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    if [ -f "$SMARK" ]; then
      log_both "would keep screen-only hold for video meeting: $title (guard window $window_start to $window_end; join ${join_url:-none})"
    else
      log_both "would pause screen-lane jobs only for video meeting: $title ($start_iso to $end_iso; guard window $window_start to $window_end; join ${join_url:-none}), write MEETING_SCREEN_HOLD, and keep headless/Claude/cloud lanes running"
    fi
    exit 0
  fi
  STAMP_NOW="$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')"
  PAUSE_SOURCE=meeting_guard /usr/bin/python3 "$Q/pause_impl.py" "$Q" "$Q/screen.sh" "$SREC" "$LOG" "$STAMP_NOW" </dev/null >/dev/null 2>&1 || true
  if [ -f "$SMARK" ]; then
    log_both "screen-only hold active for video meeting: $title (guard window $window_start to $window_end); background lanes running"
    exit 0
  fi
  for dir in headless claude gemini; do
    for f in "$Q"/$dir/*.pid; do
      [ -e "$f" ] || continue
      pid="$(cat "$f" 2>/dev/null)"; [ -n "$pid" ] || continue
      kill -0 "$pid" 2>/dev/null || continue
      /usr/bin/renice -n 5 -p "$pid" >/dev/null 2>&1 || true
      for c in $(/usr/bin/pgrep -P "$pid" 2>/dev/null); do /usr/bin/renice -n 5 -p "$c" >/dev/null 2>&1 || true; done
    done
  done
  umask 077
  cat > "$SMARK" <<EOF
created_by=meeting_guard
scope=screen-only (t1915u)
pause_reason=video-meeting (COS-269)
paused_at=$STAMP_NOW
start_iso=$start_iso
end_iso=$end_iso
title=$title
join_type=$join_type
join_url=$join_url
window_start=$window_start
window_end=$window_end
EOF
  log_both "screen-only meeting hold for video meeting: $title ($start_iso to $end_iso; guard window $window_start to $window_end; join ${join_url:-none}); headless/Claude/cloud keep running at meeting cap"
  exit 0
fi

# Phone or other event is in the old [start-10, end+5] window: do not pause.
if [ "$py_rc" -eq 0 ] && [ "$kind" = "NOPAUSE" ]; then
  log_both "in window for $join_type event: $title ($start_iso to $end_iso) but not pausing computer use (no video link or recording/podcast/call keyword; ${phone:-no phone} ${caller:-})"
fi

# No active VIDEO window: end a screen-only hold this guard wrote, with overrun protection.
if [ -f "$SMARK" ]; then
  if ! grep -q '^created_by=meeting_guard$' "$SMARK" 2>/dev/null; then
    log_both "MEETING_SCREEN_HOLD was not written by this guard; leaving it"
    exit 0
  fi
  sgate_rc=0
  SGUARD_PY="$SELF/desktop_guard.py"
  [ -f "$SGUARD_PY" ] || SGUARD_PY="$Q/tools/desktop_guard.py"
  SGATE_JSON="$(/usr/bin/python3 "$SGUARD_PY" resume-gate --queue "$Q" 2>/dev/null)" || sgate_rc=$?
  if [ "$sgate_rc" -ne 0 ]; then
    sgate_why="$(printf '%s' "$SGATE_JSON" | /usr/bin/python3 -c 'import json,sys
try:
    d=json.load(sys.stdin); print("%s idle=%s signals=%s" % (d.get("reason"), d.get("idle_seconds"), ",".join(d.get("signals") or [])))
except Exception:
    print("gate-error")' 2>/dev/null)"
    log_both "video meeting window over but holding: ${sgate_why:-gate-error}; screen lane only, background lanes unaffected (overrun protection)"
    exit 0
  fi
  if [ "$DRY_RUN" -eq 1 ]; then
    log_both "would resume screen jobs paused by this guard and end MEETING_SCREEN_HOLD"
    exit 0
  fi
  mkdir -p "$SARCH"
  TS="$(date +%Y%m%d-%H%M%S)"
  if [ -f "$SREC" ]; then
    /usr/bin/python3 "$Q/resume_impl.py" "$Q" "$Q/screen.sh" "$SREC" "$LOG" "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')" </dev/null >/dev/null 2>&1 || true
    mv "$SREC" "$SARCH/meeting-screen-pause.rec.$TS"
  fi
  mv "$SMARK" "$SARCH/MEETING_SCREEN_HOLD.ended-$TS"
  log_both "resumed after video meeting (screen lane); ended MEETING_SCREEN_HOLD"
  exit 0
fi

# Legacy MEETING_PAUSE path (pre-t1915u). Still honor it, but never rm the flag.
if [ ! -f "$MARKER" ]; then
  exit 0
fi
if ! grep -q '^created_by=meeting_guard$' "$MARKER" 2>/dev/null; then
  log_both "MEETING_PAUSE was not written by this guard (manual hold); leaving PAUSED and MEETING_PAUSE for Rodney"
  exit 0
fi
if [ -f "$FLAG" ] && grep -q '^source=manual$' "$FLAG"; then
  if [ "$DRY_RUN" -eq 1 ]; then
    log_both "would end meeting hold but keep manual PAUSED"
    exit 0
  fi
  archive_flag "$MARKER" "$Q/state/cleared-flags" "MEETING_PAUSE"
  log_both "meeting hold ended; PAUSED has source=manual so it stays until Rodney resumes; moved MEETING_PAUSE aside"
  exit 0
fi
gate_rc=0
GUARD_PY="$SELF/desktop_guard.py"
[ -f "$GUARD_PY" ] || GUARD_PY="$Q/tools/desktop_guard.py"
GATE_JSON="$(/usr/bin/python3 "$GUARD_PY" resume-gate --queue "$Q" 2>/dev/null)" || gate_rc=$?
if [ "$gate_rc" -ne 0 ]; then
  gate_why="$(printf '%s' "$GATE_JSON" | /usr/bin/python3 -c 'import json,sys
try:
    d=json.load(sys.stdin); print("%s idle=%s signals=%s" % (d.get("reason"), d.get("idle_seconds"), ",".join(d.get("signals") or [])))
except Exception:
    print("gate-error")' 2>/dev/null)"
  log_both "meeting window over but holding: ${gate_why:-gate-error}; MEETING_PAUSE kept (overrun protection)"
  exit 0
fi
if [ "$DRY_RUN" -eq 1 ]; then
  log_both "would resume jobs previously paused by this guard and move MEETING_PAUSE aside"
  exit 0
fi
if [ -f "$FLAG" ]; then
  if [ ! -x "$RESUME" ]; then
    log_both "resume.sh is missing or not executable at $RESUME; leaving MEETING_PAUSE in place"
    exit 0
  fi
  /bin/bash "$RESUME"
  # resume.sh may have removed PAUSED; if a leftover remains and it was ours, move it.
  if [ -f "$FLAG" ] && grep -q '^source=meeting_guard$' "$FLAG" 2>/dev/null; then
    archive_flag "$FLAG" "$Q/state/cleared-flags" "PAUSED"
  fi
fi
archive_flag "$MARKER" "$Q/state/cleared-flags" "MEETING_PAUSE"
log_both "resumed after meeting; moved MEETING_PAUSE aside"
exit 0
