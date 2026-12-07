#!/bin/bash
Q=/Users/exampleowner/agent-queue
if [ "$(date +%Y-%m-%d)" = "2026-11-25" ] && grep -q "rodney-call pause until 2026-11-25 20:30" "$Q/PAUSED" 2>/dev/null; then
  rm -f "$Q/PAUSED"; echo "$(date) PAUSED removed (scheduled 8:30 PM resume)" >> "$Q/unpause_2030.log"
fi
launchctl bootout gui/$(id -u)/com.exampleowner.agentqueue.unpause2030 2>/dev/null
