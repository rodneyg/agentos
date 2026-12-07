#!/bin/bash
# Pause every running screen.sh job in this queue so Rodney can use the Mini.
# Usage: ~/agent-queue/pause.sh
# Optional: AGENT_QUEUE=/path/to/queue ~/agent-queue/pause.sh
# Creates $AGENT_QUEUE/PAUSED, SIGSTOPs each screen.sh process tree,
# appends a "paused at" line to each running task's CHECKPOINT.md, and logs.
# Does not resume, kill, or delete anything. Safe to run more than once.

set -euo pipefail
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
Q="$(cd "$Q" && pwd)"
FLAG="$Q/PAUSED"
LOG="$Q/screen.log"
SCREEN_SH="$Q/screen.sh"
SELF="$(cd "$(dirname "$0")" && pwd)"
mkdir -p "$Q"
STAMP="$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')"

python3 "$SELF/pause_impl.py" "$Q" "$SCREEN_SH" "$FLAG" "$LOG" "$STAMP" </dev/null

echo "$(TZ=America/Detroit date) paused flag=$FLAG" >> "$LOG"
echo "pause.sh: wrote $FLAG at $STAMP"
