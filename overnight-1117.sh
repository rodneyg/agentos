#!/bin/bash
# Overnight serial screen queue, Nov 17-18 2026 (Rodney 8:01 PM ET: back to the old way; all done by 10:45 AM ET).
# Each job goes through screen.sh (FIFO lock, PAUSED flag, CUTOFF gate, playbook prepend). A failed job does not stop the chain.
LOG="$HOME/agent-queue/overnight-1117.log"
jobs=(
  "$HOME/jobs-apply-ashby-t325-1117"
  "$HOME/ig-reels-ep-20260916-1117"
  "$HOME/ig-reels-ep-20260923-1117"
  "$HOME/ig-reels-deferred-sweep-1117"
  "$HOME/ig-reels-verify-1117"
)
echo "$(date) overnight start" >> "$LOG"
for d in "${jobs[@]}"; do
  if [ -f "$d/RESULT.md" ] && head -1 "$d/RESULT.md" | grep -q "STATUS: SUCCESS"; then echo "$(date) skip $d" >> "$LOG"; continue; fi
  echo "$(date) enqueue $d" >> "$LOG"
  "$HOME/agent-queue/screen.sh" "$d"; rc=$?
  echo "$(date) finished $d rc=$rc $(head -1 "$d/RESULT.md" 2>/dev/null)" >> "$LOG"
  [ "$rc" = "75" ] && echo "$(date) deferred by cutoff: $d" >> "$LOG"
done
echo "$(date) overnight complete" >> "$LOG"
