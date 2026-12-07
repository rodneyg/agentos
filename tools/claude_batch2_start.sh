#!/bin/bash
# One-shot evening window starter (Tue 2026-11-24 17:30 ET). Credits stay off.
export TZ=America/Detroit
export AGENT_QUEUE="${AGENT_QUEUE:-$HOME/agent-queue}"
export BROWSER=/usr/bin/true
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/bin:/bin"
LOG="$AGENT_QUEUE/dispatch/claude-batch2-start.log"
echo "$(TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET') batch2 starter" >> "$LOG"
# After today this is a no-op.
today="$(TZ=America/Detroit date '+%Y-%m-%d')"
if [ "$today" != "2026-11-24" ]; then
  echo "not 2026-11-24, exit" >> "$LOG"
  exit 0
fi
/usr/bin/python3 "$AGENT_QUEUE/tools/claude_pacer.py" --queue "$AGENT_QUEUE" tick >> "$LOG" 2>&1
exit $?
