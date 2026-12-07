#!/bin/bash
# Close only windows this queue opened for finished screen jobs.
# Never close Luma, tmux, Terminal, or windows not recorded in the ledger.
# Rodney t768u, Nov 19 2026 5:39 PM ET.
#
# Usage:
#   screen_cleanup.sh start <task-dir>   # snapshot windows before a screen job
#   screen_cleanup.sh end <task-dir>     # ledger and close windows this job opened
#   screen_cleanup.sh watchdog           # close leftover ledger windows for finished jobs
#                                        # (skip if a live screen job holds the lock)

Q="${AGENT_QUEUE:-$HOME/agent-queue}"
WDIR="$Q/windows"
LEDGER="$WDIR/ledger.tsv"
SNAPDIR="$WDIR/snapshots"
STAMP="$WDIR/cleanup.stamp"
MODE="${1:-watchdog}"
TASK_DIR="${2:-}"

mkdir -p "$SNAPDIR"

ts() { TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET'; }

# desktop_guard (t1107u): AppleScript to Google Chrome or System Events can
# steal focus. Skip window inventory and closes while Rodney is at the Mac.
desktop_gui_ok() {
  if [ -f "$Q/tools/desktop_guard.py" ]; then
    /usr/bin/python3 "$Q/tools/desktop_guard.py" check >/dev/null 2>&1
    return $?
  fi
  return 0
}

log() { echo "$(ts) $*"; }

task_key() {
  local d="${1:-}"
  [ -n "$d" ] || { echo unknown; return; }
  basename "$d"
}

snap_path() {
  echo "$SNAPDIR/$(task_key "$1").txt"
}

lock_acquire() {
  local i=0
  while ! mkdir "$WDIR/ledger.lock" 2>/dev/null; do
    i=$((i + 1))
    if [ "$i" -gt 50 ]; then
      log "WARN could not acquire ledger lock"
      return 1
    fi
    sleep 0.1
  done
}

lock_release() {
  rmdir "$WDIR/ledger.lock" 2>/dev/null || true
}

# Returns 0 if this Chrome window has a Luma tab (must never be closed).
chrome_window_protected() {
  local wid="$1"
  desktop_gui_ok || return 1
  /usr/bin/osascript - "$wid" <<'APPLESCRIPT' 2>/dev/null
on run argv
  set wid to item 1 of argv as integer
  tell application "Google Chrome"
    if not (exists window id wid) then return "missing"
    repeat with t in tabs of window id wid
      set u to ""
      set n to ""
      try
        set u to URL of t
      end try
      try
        set n to title of t
      end try
      if u contains "luma.com" or u contains "lu.ma" or u contains "luma.page" then return "luma"
      if n contains "Luma" or n contains "luma" then return "luma"
    end repeat
  end tell
  return "ok"
end run
APPLESCRIPT
}

list_chrome_windows() {
  desktop_gui_ok || return 0
  /usr/bin/osascript <<'APPLESCRIPT' 2>/dev/null
tell application "Google Chrome"
  if not (exists) then return ""
  set out to ""
  repeat with w in every window
    set wid to id of w as text
    set t1 to ""
    set u1 to ""
    try
      if (count of tabs of w) > 0 then
        set t1 to title of tab 1 of w
        set u1 to URL of tab 1 of w
      end if
    end try
    set out to out & "chrome	" & wid & "	" & t1 & "	" & u1 & linefeed
  end repeat
  return out
end tell
APPLESCRIPT
}

list_preview_windows() {
  desktop_gui_ok || return 0
  /usr/bin/osascript <<'APPLESCRIPT' 2>/dev/null
tell application "System Events"
  if not (exists process "Preview") then return ""
  tell process "Preview"
    set out to ""
    repeat with w in every window
      set wid to ""
      set t1 to ""
      try
        set wid to (id of w) as text
      end try
      try
        set t1 to name of w as text
      end try
      if wid is not "" then set out to out & "preview	" & wid & "	" & t1 & "	" & linefeed
    end repeat
    return out
  end tell
end tell
APPLESCRIPT
}

list_all_windows() {
  { list_chrome_windows; list_preview_windows; } | sed '/^$/d'
}

window_ids_from_file() {
  local f="$1"
  [ -f "$f" ] || return 0
  awk -F '	' 'NF>=2 {print $1 ":" $2}' "$f"
}

is_recorded() {
  local app="$1" wid="$2" file="$3"
  [ -f "$file" ] || return 1
  awk -F '	' -v app="$app" -v wid="$wid" '$1==app && $2==wid {found=1} END{exit !found}' "$file"
}

close_chrome_window() {
  local wid="$1"
  desktop_gui_ok || return 1
  local prot
  prot="$(chrome_window_protected "$wid" | tr -d '\r')"
  case "$prot" in
    luma)
      log "SKIP chrome window $wid (Luma tab; never close)"
      return 1
      ;;
    missing)
      log "SKIP chrome window $wid (already gone)"
      return 2
      ;;
  esac
  /usr/bin/osascript - "$wid" <<'APPLESCRIPT' >/dev/null 2>&1
on run argv
  set wid to item 1 of argv as integer
  tell application "Google Chrome"
    if exists window id wid then close window id wid
  end tell
end run
APPLESCRIPT
}

close_preview_window() {
  local wid="$1"
  desktop_gui_ok || return 1
  /usr/bin/osascript - "$wid" <<'APPLESCRIPT' >/dev/null 2>&1
on run argv
  set wid to item 1 of argv as integer
  tell application "System Events"
    if not (exists process "Preview") then return
    tell process "Preview"
      repeat with w in every window
        try
          if (id of w) as integer is wid then
            click button 1 of w
            return
          end if
        end try
      end repeat
    end tell
  end tell
end run
APPLESCRIPT
}

ensure_ledger_header() {
  if [ ! -s "$LEDGER" ]; then
    echo "opened_at	task	app	window_id	title	url	state	closed_at" > "$LEDGER"
  fi
}

ledger_append() {
  local opened="$1" task="$2" app="$3" wid="$4" title="$5" url="$6" state="$7" closed="$8"
  ensure_ledger_header
  # strip tabs/newlines from fields
  title="$(printf '%s' "$title" | tr '\t\n' '  ')"
  url="$(printf '%s' "$url" | tr '\t\n' '  ')"
  if ! lock_acquire; then
    return 1
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$opened" "$task" "$app" "$wid" "$title" "$url" "$state" "$closed" >> "$LEDGER"
  lock_release
}

ledger_mark_closed() {
  local app="$1" wid="$2" closed="$3"
  local tmp
  if ! lock_acquire; then
    return 1
  fi
  tmp="$WDIR/.ledger.tmp.$$"
  ensure_ledger_header
  awk -F '	' -v OFS='	' -v app="$app" -v wid="$wid" -v closed="$closed" '
    NR==1 {print; next}
    $3==app && $4==wid && $7=="open" {$7="closed"; $8=closed}
    {print}
  ' "$LEDGER" > "$tmp" && mv "$tmp" "$LEDGER"
  lock_release
}

ledger_open_rows() {
  [ -f "$LEDGER" ] || return 0
  awk -F '	' 'NR>1 && $7=="open" {print}' "$LEDGER"
}

task_finished() {
  local dir="$1"
  [ -n "$dir" ] || return 1
  if [ -f "$dir/RESULT.md" ] || [ -f "$dir/result.md" ] || [ -f "$dir/DEFERRED.md" ]; then
    return 0
  fi
  if [ -f "$Q/screen.log" ] && grep -Fq "done $dir (exit" "$Q/screen.log" && ! task_holds_lock "$dir"; then
    return 0
  fi
  return 1
}

screen_lock_held() {
  local pid
  [ -d "$Q/screen.lock" ] || return 1
  pid="$(cat "$Q/screen.lock/pid" 2>/dev/null || true)"
  [ -n "$pid" ] || return 1
  kill -0 "$pid" 2>/dev/null
}

task_holds_lock() {
  local dir="$1" locked
  [ -d "$Q/screen.lock" ] || return 1
  locked="$(cat "$Q/screen.lock/task" 2>/dev/null || true)"
  [ -n "$locked" ] && [ "$locked" = "$dir" ] && screen_lock_held
}

close_tracked_window() {
  local app="$1" wid="$2" title="$3" reason="$4"
  local rc=0
  case "$app" in
    chrome)
      close_chrome_window "$wid"
      rc=$?
      ;;
    preview)
      close_preview_window "$wid"
      rc=$?
      ;;
    *)
      log "SKIP $app window $wid (app not closable by this script)"
      return 1
      ;;
  esac
  if [ "$rc" -eq 0 ]; then
    log "CLOSED $app window $wid ($title) reason=$reason"
    ledger_mark_closed "$app" "$wid" "$(ts)"
    return 0
  fi
  if [ "$rc" -eq 2 ]; then
    ledger_mark_closed "$app" "$wid" "$(ts)"
  fi
  return "$rc"
}

do_start() {
  local dir="$1" snap
  if [ ! -d "$dir" ]; then
    log "START skip: task dir missing: $dir"
    return 0
  fi
  snap="$(snap_path "$dir")"
  list_all_windows > "$snap"
  log "START $(task_key "$dir") snapshot=$(wc -l < "$snap" | tr -d ' ') windows -> $snap"
}

do_end() {
  local dir="$1" snap current new_count=0 closed=0 skipped=0
  if [ ! -d "$dir" ]; then
    log "END skip: task dir missing: $dir"
    return 0
  fi
  snap="$(snap_path "$dir")"
  if [ ! -f "$snap" ]; then
    log "END $(task_key "$dir"): no start snapshot; closed nothing (conservative)"
    return 0
  fi
  current="$(mktemp "$WDIR/current.XXXXXX")"
  list_all_windows > "$current"
  # Nov 19 21:07: a disk-full END saw zero windows and leaked T-716's window.
  local tries=0
  while [ ! -s "$current" ] && [ -s "$snap" ] && [ "$tries" -lt 3 ]; do
    tries=$((tries + 1)); sleep 3; list_all_windows > "$current"
  done
  if [ ! -s "$current" ] && [ -s "$snap" ]; then
    mkdir -p "$WDIR/pending-end"; echo "$dir" > "$WDIR/pending-end/$(task_key "$dir")"
    log "END $(task_key "$dir"): ERROR window listing empty after retries; pending-end marker written"
    rm -f "$current"; return 0
  fi
  while IFS='	' read -r app wid title url; do
    [ -n "$app" ] && [ -n "$wid" ] || continue
    if is_recorded "$app" "$wid" "$snap"; then
      continue
    fi
    new_count=$((new_count + 1))
    if [ "$app" = "chrome" ]; then
      prot="$(chrome_window_protected "$wid" | tr -d '\r')"
      if [ "$prot" = "luma" ]; then
        log "END $(task_key "$dir"): left Luma chrome window $wid alone"
        skipped=$((skipped + 1))
        continue
      fi
    fi
    ledger_append "$(ts)" "$(task_key "$dir")" "$app" "$wid" "$title" "$url" "open" ""
    if close_tracked_window "$app" "$wid" "$title" "end-of-job $(task_key "$dir")"; then
      closed=$((closed + 1))
    else
      skipped=$((skipped + 1))
    fi
  done < "$current"
  rm -f "$current"
  log "END $(task_key "$dir"): new=$new_count closed=$closed skipped=$skipped"
}

do_watchdog() {
  local closed=0 skipped=0
  if screen_lock_held; then
    locked="$(cat "$Q/screen.lock/task" 2>/dev/null || echo unknown)"
    log "WATCHDOG skip: screen lock held by $locked; closed nothing"
    return 0
  fi
  touch "$STAMP"
  while IFS='	' read -r opened task app wid title url state closed_at; do
    [ -n "$app" ] && [ -n "$wid" ] || continue
    # Resolve task dir: home or ready or the original path if recorded as basename
    dir=""
    for cand in "$HOME/$task" "$Q/ready/$task" "$Q/done/$task"; do
      if [ -d "$cand" ]; then dir="$cand"; break; fi
    done
    if [ -z "$dir" ]; then
      # Cannot prove the owner is finished if its folder is not in a known path.
      skipped=$((skipped + 1))
      continue
    fi
    if task_holds_lock "$dir"; then
      skipped=$((skipped + 1))
      continue
    fi
    if ! task_finished "$dir"; then
      skipped=$((skipped + 1))
      continue
    fi
    if close_tracked_window "$app" "$wid" "$title" "watchdog finished-task $task"; then
      closed=$((closed + 1))
    else
      skipped=$((skipped + 1))
    fi
  done < <(ledger_open_rows)
  log "WATCHDOG closed=$closed skipped=$skipped"
}

case "$MODE" in
  start)
    if [ -z "$TASK_DIR" ]; then
      log "ERROR start requires a task dir"
      exit 0
    fi
    do_start "$TASK_DIR"
    ;;
  end)
    if [ -z "$TASK_DIR" ]; then
      log "ERROR end requires a task dir"
      exit 0
    fi
    do_end "$TASK_DIR"
    ;;
  watchdog)
    do_watchdog
    if [ -d "$WDIR/pending-end" ] && ls "$WDIR/pending-end" | grep -q .; then
      log "WATCHDOG pending-end markers (owner window not closed, review): $(ls "$WDIR/pending-end" | tr '\n' ' ')"
    fi
    ;;
  adopt)
    # screen_cleanup.sh adopt <task-dir> <chrome-window-id>
    wid="${3:-}"
    if [ -z "$TASK_DIR" ] || [ -z "$wid" ]; then log "ERROR adopt requires task dir and window id"; exit 0; fi
    ledger_append "$(ts)" "$(task_key "$TASK_DIR")" chrome "$wid" "adopted" "" "open" ""
    log "ADOPT chrome window $wid -> $(task_key "$TASK_DIR")"
    ;;
  *)
    log "ERROR unknown mode $MODE"
    ;;
esac
exit 0
