#!/bin/bash
# Promote the next staged handoff task (lowest T-number) from handoffs/backlog/ into ready/.
# Keeps exactly one handoff waiting in ready/ so handoffs alternate Dots/Instinct and never fill more than one slot.
# No-op if a handoff is already waiting in ready/ or a handoff is running. Safe to call twice (mkdir lock).
# Called by each handoff task at the end and again by its VERIFY.sh (backstop if the task crashed).
Q="${AGENT_QUEUE:-$HOME/agent-queue}"; B="$Q/handoffs/backlog"; LOG="$Q/handoffs/chain.log"
stamp(){ TZ=America/Detroit date '+%Y-%m-%d %H:%M:%S ET'; }
mkdir "$Q/handoffs/.chain.lock" 2>/dev/null || { echo "$(stamp) busy-lock $*" >> "$LOG"; echo "LOCKED"; exit 0; }
trap 'rmdir "$Q/handoffs/.chain.lock"' EXIT
for d in "$Q"/ready/T-*; do
  [ -f "$d/PLAYBOOK" ] && grep -q '^agent-handoff' "$d/PLAYBOOK" && { echo "$(stamp) noop waiting=$(basename "$d") caller=$*" >> "$LOG"; echo "NOOP waiting $(basename "$d")"; exit 0; }
done
for p in "$Q"/headless/*handoff*.pid; do
  [ -e "$p" ] || continue
  pid=$(cat "$p" 2>/dev/null); if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null && [ "$(basename "$p" .pid)" != "${HANDOFF_SELF:-}" ]; then
    echo "$(stamp) noop running=$(basename "$p" .pid) caller=$*" >> "$LOG"; echo "NOOP running $(basename "$p" .pid)"; exit 0; fi
done
next=$(ls -1 "$B" 2>/dev/null | grep '^T-[0-9][0-9][0-9]-' | sort | head -1)
[ -n "$next" ] || { echo "$(stamp) backlog-empty caller=$*" >> "$LOG"; echo "EMPTY"; exit 0; }
mv "$B/$next" "$Q/ready/$next" && { echo "$(stamp) promoted $next caller=$*" >> "$LOG"; echo "PROMOTED $next"; }
