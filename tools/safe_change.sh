#!/bin/bash
# Safe self-improvement gate for core Mini tools (COS audit, Nov 20 2026, Rodney t1099u).
# Every change to core code goes through: stated problem, a test, run_regressions.sh
# passing, and a known-good snapshot with one-command restore.
#
#   safe_change.sh snapshot LABEL                 tar core files into known-good/ (no state)
#   safe_change.sh list                           list snapshots (newest last)
#   safe_change.sh restore [SNAP] [--to DIR]      restore core files from SNAP (default LATEST)
#   safe_change.sh apply --problem "..." --test TEST [--label L] SRC=DEST [SRC=DEST ...]
#        snapshot -> atomic copy of each SRC over DEST (relative to queue) -> run TEST and
#        run_regressions.sh -> on any failure restore exactly those files from the snapshot.
#   safe_change.sh check --problem "..." --test TEST [--snapshot SNAP] [--only FILE ...]
#        gate an edit already made in place. Concurrency rule (Nov 22 2026): a failing check NEVER
#        restores on its own. It restores only when the caller names its own pre-change snapshot
#        with --snapshot AND either lists the files with --only, or SNAP is still LATEST (nobody
#        else snapshotted since). A newer snapshot than SNAP means others are editing: refused.
#        apply never overwrites a destination that someone else changed after the copy.
# Log: known-good/CHANGES.tsv (time, action, label, problem, test, result, snapshot).
# Code only: queue state (ready/, dispatch/*.tsv, events.log, task folders) is never touched.
# (no set -u: macOS /bin/bash 3.2 treats empty arrays as unbound)
QUEUE="${AQ_ROOT:-$HOME/agent-queue}"
KG="${AQ_KNOWN_GOOD:-$QUEUE/known-good}"
LOCK="$KG/.lock"
CHANGES="$KG/CHANGES.tsv"
mkdir -p "$KG"
ts() { date '+%Y-%m-%d %H:%M:%S ET'; }
log_change() {
  _ts="$(ts)"
  if [[ -f "$QUEUE/tools/changes_log.py" ]] && /usr/bin/python3 "$QUEUE/tools/changes_log.py" --check "$1" "$2" "$3" "$4" "$5" "$6"; then
    printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$_ts" "$1" "$2" "$3" "$4" "$5" "$6" >> "$CHANGES"
    return 0
  fi
  if [[ -f "$QUEUE/tools/changes_log.py" ]]; then
    echo "safe_change: dropping a non-text or oversized CHANGES.tsv field" >&2
    if /usr/bin/python3 "$QUEUE/tools/changes_log.py" --append-safe "$CHANGES" "$_ts" "$1" "$2" "$3" "$4" "$5" "$6"; then
      return 0
    fi
  fi
  printf '%s\t%s\t%s\t%s\t%s\t%s\t%s\n' "$_ts" "$1" "$2" "$3" "$4" "$5" "$6" >> "$CHANGES"
}
lock() {
  local n=0
  until mkdir "$LOCK" 2>/dev/null; do
    if [[ -f "$LOCK/pid" ]] && ! kill -0 "$(cat "$LOCK/pid" 2>/dev/null)" 2>/dev/null; then rm -rf "$LOCK"; continue; fi
    n=$((n+1)); (( n > 60 )) && { echo "safe_change: lock busy ($LOCK)" >&2; exit 3; }
    sleep 1
  done
  echo $$ > "$LOCK/pid"
  trap 'rm -rf "$LOCK"' EXIT
}
core_list() {
  # Relative paths (to QUEUE) of the core operating code and rules.
  # Every top-level script (dispatch_pass.py, watchdog.sh, speed.py, cutoff_check.py, ...) plus rule files.
  ( cd "$QUEUE" && for f in *.py *.sh README.md TASK_RULES.md CAPABILITIES.tsv CAPABILITIES.md WatchdogRunner.c products.tsv; do
        [[ -f "$f" ]] || continue
        case "$f" in *.bak*|*bak-*) continue ;; esac
        echo "$f"; done
    find tools tests docs -type f \( -name '*.py' -o -name '*.sh' -o -name '*.md' -o -name '*.tsv' -o -name '*.mjs' \) \
      ! -name '*.bak*' ! -path '*bak-*' ! -path '*/__pycache__/*' ! -path 'docs/archive/*' 2>/dev/null | sort )
}
snapshot() {
  local label="${1:-manual}" stamp snap
  stamp="$(date '+%Y%m%d-%H%M%S')"
  snap="$KG/$stamp-${label//[^A-Za-z0-9_.-]/-}.tgz"
  local list; list="$(mktemp)"
  core_list > "$list"
  # LaunchAgent plists and the generated AGENTS.md are stored under extra/.
  local extra; extra="$(mktemp -d)"
  mkdir -p "$extra/extra/LaunchAgents"
  cp "$HOME"/Library/LaunchAgents/com.exampleowner.agentqueue.*.plist "$extra/extra/LaunchAgents/" 2>/dev/null || true
  [[ -f "$HOME/.codex/AGENTS.md" ]] && cp "$HOME/.codex/AGENTS.md" "$extra/extra/AGENTS.md"
  local raw="${snap%.tgz}.tar.tmp"
  if ! ( cd "$QUEUE" && tar cf "$raw" -T "$list" && tar rf "$raw" -C "$extra" extra && gzip -c "$raw" > "$snap.tmp" ); then
    rm -f "$raw" "$snap.tmp" "$list"; rm -rf "$extra"; echo "snapshot failed" >&2; return 1
  fi
  rm -f "$raw"
  mv "$snap.tmp" "$snap"
  ( cd "$QUEUE" && xargs shasum -a 256 < "$list" ) > "${snap%.tgz}.sha256" 2>/dev/null
  rm -f "$list"; rm -rf "$extra"
  ln -sfn "$(basename "$snap")" "$KG/LATEST"
  # Keep the newest 30 snapshots (each is about 1 MB).
  ls -1t "$KG"/*.tgz 2>/dev/null | tail -n +31 | while read -r old; do rm -f "$old" "${old%.tgz}.sha256"; done
  echo "$snap"
}
resolve_snap() {
  local s="${1:-LATEST}"
  [[ "$s" == LATEST ]] && s="$KG/$(readlink "$KG/LATEST" 2>/dev/null)"
  [[ -f "$s" ]] || s="$KG/$s"
  [[ -f "$s" ]] || { echo "no snapshot: ${1:-LATEST}" >&2; return 1; }
  echo "$s"
}
restore() {
  local snap="" to="$QUEUE" only=()
  while (( $# )); do
    case "$1" in
      --to) to="$2"; shift 2 ;;
      --only) only+=("$2"); shift 2 ;;
      *) snap="$1"; shift ;;
    esac
  done
  snap="$(resolve_snap "${snap:-LATEST}")" || return 1
  local tmp; tmp="$(mktemp -d)"
  tar xzf "$snap" -C "$tmp" || { rm -rf "$tmp"; return 1; }
  local files
  if (( ${#only[@]} )); then files="$(printf '%s\n' "${only[@]}")"; else files="$(cd "$tmp" && find . -type f ! -path './extra/*' | sed 's|^\./||')"; fi
  local n=0
  while IFS= read -r rel; do
    [[ -z "$rel" || ! -f "$tmp/$rel" ]] && continue
    mkdir -p "$to/$(dirname "$rel")"
    # New inode (copy then rename) so running scripts keep their open file.
    cp -p "$tmp/$rel" "$to/$rel.restore-tmp.$$" && mv -f "$to/$rel.restore-tmp.$$" "$to/$rel" && n=$((n+1))
  done <<< "$files"
  rm -rf "$tmp"
  echo "restored $n files from $(basename "$snap") into $to"
}
run_gate() {
  local test="$1" out rc=0
  out="$KG/last-gate.log"
  : > "$out"
  if [[ -n "$test" ]]; then
    echo "== test: $test" >> "$out"
    if [[ "$test" == *.sh ]]; then bash "$QUEUE/$test" >> "$out" 2>&1 || rc=1
    else (cd "$QUEUE/tools" && /usr/bin/python3 "$QUEUE/$test") >> "$out" 2>&1 || rc=1; fi
  fi
  echo "== run_regressions.sh" >> "$out"
  bash "$QUEUE/tests/regressions/run_regressions.sh" --quiet >> "$out" 2>&1 || rc=1
  return $rc
}
cmd="${1:-}"; shift || true
case "$cmd" in
  snapshot) lock; s="$(snapshot "${1:-manual}")" && log_change snapshot "${1:-manual}" "" "" ok "$(basename "$s")" && echo "$s" ;;
  list) ls -1tr "$KG"/*.tgz 2>/dev/null; echo "LATEST -> $(readlink "$KG/LATEST" 2>/dev/null)" ;;
  restore) lock; restore "$@" && log_change restore "${1:-LATEST}" "" "" ok "${1:-LATEST}" ;;
  apply|check)
    problem=""; test=""; label="change"; pairs=(); own_snap=""; only_files=()
    while (( $# )); do
      case "$1" in
        --snapshot) own_snap="$2"; shift 2 ;;
        --only) only_files+=("$2"); shift 2 ;;
        --problem) problem="$2"; shift 2 ;;
        --test) test="$2"; shift 2 ;;
        --label) label="$2"; shift 2 ;;
        *) pairs+=("$1"); shift ;;
      esac
    done
    [[ -z "$problem" ]] && { echo "refused: --problem is required (state the measurable problem)" >&2; exit 2; }
    [[ -z "$test" ]] && { echo "refused: --test is required (a test that shows the expected behavior)" >&2; exit 2; }
    [[ -f "$QUEUE/$test" ]] || { echo "refused: test not found: $test" >&2; exit 2; }
    lock
    if [[ "$cmd" == apply ]]; then
      (( ${#pairs[@]} )) || { echo "refused: no SRC=DEST pairs" >&2; exit 2; }
      snap="$(snapshot "pre-$label")" || exit 1
      dests=(); installed=()
      for p in "${pairs[@]}"; do
        src="${p%%=*}"; dest="${p#*=}"
        [[ -f "$src" ]] || { echo "refused: missing $src" >&2; exit 2; }
        mkdir -p "$QUEUE/$(dirname "$dest")"
        cp "$src" "$QUEUE/$dest.safe-tmp.$$" && mv -f "$QUEUE/$dest.safe-tmp.$$" "$QUEUE/$dest"
        dests+=("$dest"); installed+=("$(shasum -a 256 < "$QUEUE/$dest" | cut -d' ' -f1)")
      done
    else
      # check: never guess which snapshot is the caller's. LATEST may be someone else's.
      snap=""; dests=()
      if [[ -n "$own_snap" ]]; then snap="$(resolve_snap "$own_snap")" || { echo "refused: no such snapshot: $own_snap" >&2; exit 2; }; fi
    fi
    if run_gate "$test"; then
      log_change "$cmd" "$label" "$problem" "$test" pass "$(basename "$snap")"
      echo "PASS: change kept. Known-good before change: $(basename "$snap")"
      echo "Restore: tools/safe_change.sh restore $(basename "$snap")"
      exit 0
    fi
    if [[ "$cmd" == apply ]]; then
      # Restore only destinations still byte-identical to what this call installed. A file someone
      # else edited since (concurrent executor) is left alone.
      args=(); skipped=()
      for i in "${!dests[@]}"; do
        d="${dests[$i]}"
        cur="$(shasum -a 256 < "$QUEUE/$d" 2>/dev/null | cut -d' ' -f1)"
        if [[ "$cur" == "${installed[$i]}" ]]; then args+=(--only "$d"); else skipped+=("$d"); fi
      done
      (( ${#args[@]} )) && restore "$snap" "${args[@]}"
      (( ${#skipped[@]} )) && echo "left alone (changed by someone else after install): ${skipped[*]}" >&2
      log_change "$cmd" "$label" "$problem" "$test" "fail-restored" "$(basename "$snap")"
      echo "FAIL: gate failed, restored our files from $(basename "$snap"). See $KG/last-gate.log" >&2
      exit 1
    fi
    # check: report only unless the caller proved the snapshot is theirs.
    newer="$(ls -1t "$KG"/*.tgz 2>/dev/null | head -1)"
    if [[ -z "$snap" ]]; then
      log_change check "$label" "$problem" "$test" "fail-not-restored" "none"
      echo "FAIL: gate failed. NOT restoring (no --snapshot given; check never guesses). See $KG/last-gate.log" >&2
      exit 1
    fi
    if (( ${#only_files[@]} )); then
      args=(); for d in "${only_files[@]}"; do args+=(--only "$d"); done
      restore "$snap" "${args[@]}"
      log_change check "$label" "$problem" "$test" "fail-restored-only" "$(basename "$snap")"
      echo "FAIL: gate failed, restored only: ${only_files[*]} from $(basename "$snap")" >&2
      exit 1
    fi
    if [[ "$(basename "$newer")" != "$(basename "$snap")" ]]; then
      log_change check "$label" "$problem" "$test" "fail-refused-newer-snapshot" "$(basename "$snap")"
      echo "FAIL: gate failed. NOT restoring: $(basename "$newer") is newer than your snapshot, so others are editing. Use --only FILE." >&2
      exit 1
    fi
    restore "$snap"
    log_change check "$label" "$problem" "$test" "fail-restored" "$(basename "$snap")"
    echo "FAIL: gate failed, restored $(basename "$snap") (it is still LATEST). See $KG/last-gate.log" >&2
    exit 1 ;;
  *) sed -n '2,16p' "$0"; exit 2 ;;
esac
