#!/bin/bash
# Resume screen.sh jobs previously stopped by pause.sh.
# Usage: ~/agent-queue/resume.sh
# Optional: AGENT_QUEUE=/path/to/queue ~/agent-queue/resume.sh
# Removes $AGENT_QUEUE/PAUSED, SIGCONTs the recorded process trees, and logs.
# Does not start new jobs, does not kill anything, and does not delete task files.

set -euo pipefail
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
Q="$(cd "$Q" && pwd)"
FLAG="$Q/PAUSED"
LOG="$Q/screen.log"
SCREEN_SH="$Q/screen.sh"
SELF="$(cd "$(dirname "$0")" && pwd)"
STAMP="$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET')"

if [ ! -f "$FLAG" ]; then
  echo "resume.sh: no PAUSED flag at $FLAG; nothing to resume."
  exit 0
fi

python3 "$SELF/resume_impl.py" "$Q" "$SCREEN_SH" "$FLAG" "$LOG" "$STAMP" </dev/null

rm -f "$FLAG"
echo "$(TZ=America/Detroit date) resumed (flag removed)" >> "$LOG"
echo "resume.sh: removed $FLAG at $STAMP"
