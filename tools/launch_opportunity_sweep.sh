#!/bin/bash
# Launch one opportunity sweep on the screen lane (Codex in the Mini's agent browser, agent browser first, regular Chrome fallback if that profile is blocked).
# Usage: launch_opportunity_sweep.sh [TASK_ID]
#   No argument: folder ready/OS-YYYYMMDD-HHMM-opportunity-sweep, Board ID OS-YYYYMMDD-HHMM
#   (the run adds its own Board row as a child of recurring T-668).
# Skips (exit 0, prints SKIP) if a sweep is already queued or running.
# Standing approval: Rodney t759u (Nov 19, 2026 5:13 PM ET). Does not touch watchdog/dispatcher/cap.
set -euo pipefail
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
TPL="$Q/templates/opportunity-sweep"
[ -d "$TPL" ] || { echo "ERROR no template $TPL"; exit 1; }

# Already queued or running? (a live screen.sh ticket or lock for a sweep folder,
# or a screen.sh process for one)
busy=""
for f in "$Q"/tickets/* "$Q/screen.lock/task"; do
  [ -f "$f" ] || continue
  if grep -q 'opportunity-sweep' "$f" 2>/dev/null; then
    d="$(cat "$f")"
    if [ ! -f "$d/RESULT.md" ]; then busy="$d"; break; fi
  fi
done
# Only treat a sweep as busy if it belongs to this queue, so a live run in
# ~/agent-queue does not skip launches (or flake tests) for a temp AGENT_QUEUE.
if [ -z "$busy" ]; then
  busy="$(pgrep -fl "screen\.sh ${Q}/.*opportunity-sweep" 2>/dev/null | head -1 || true)"
fi
if [ -n "$busy" ]; then echo "SKIP sweep already queued or running: $busy"; exit 0; fi

# Rodney t1392u: one shared policy entry point for every launch path (pauses, disk floor, and his
# standing rule against agents using his everyday Chrome). Checked before any folder is created.
POLICY_OUT="$(/usr/bin/python3 "$(cd "$(dirname "$0")" && pwd)/policy.py" check --kind launch --manual --queue "$Q" --task-dir "$TPL" --caller launch_opportunity_sweep 2>/dev/null)" || {
  echo "SKIP policy hold: $POLICY_OUT"
  printf '%s\t%s\t%s\t%s\n' "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S') ET" "watchdog" "opportunity-sweep-policy-hold" "$(echo "$POLICY_OUT" | tr '\t\n' '  ' | cut -c1-200)" >> "$Q/events.log"
  exit 0
}

NOW_ET="$(TZ=America/Detroit date '+%Y-%m-%d %H:%M')"
if [ $# -ge 1 ] && [ -n "$1" ]; then ID="$1"; NAME="$ID-opportunity-sweep"; else
  ID="OS-$(TZ=America/Detroit date '+%Y%m%d-%H%M')"; NAME="$ID-opportunity-sweep"; fi
DEST="$Q/ready/$NAME"
[ -e "$DEST" ] && { echo "SKIP folder exists: $DEST"; exit 0; }

TMP="$(mktemp -d "$Q/.oppsweep-build.XXXX")"
cp -R "$TPL"/. "$TMP"/
sed -e "s/__TASK_ID__/$ID/g" -e "s/__APPROVED_AT__/$NOW_ET/g" "$TPL/TASK.md" > "$TMP/TASK.md"
sed -e "s/__TASK_ID__/$ID/g" -e "s/__APPROVED_AT__/$NOW_ET/g" "$TPL/APPROVED.template" > "$TMP/APPROVED"
rm -f "$TMP/APPROVED.template"
chmod +x "$TMP/VERIFY.sh"
mkdir -p "$TMP/shots"
mv "$TMP" "$DEST"

cd "$DEST"
nohup "$Q/screen.sh" "$DEST" > "$DEST/nohup-screen.out" 2>&1 < /dev/null &
echo "$NOW_ET ET launched $ID pid=$! (opportunity sweep)" >> "$Q/events.log"
echo "$DEST"
