#!/bin/bash
set -u
Q="/Users/exampleowner/agent-queue"
PHASE="${1:-2035}"
LABEL="com.exampleowner.agentqueue.readiness-${PHASE}"

if [ "$(date +%Y-%m-%d)" = "2026-11-25" ]; then
  /usr/bin/python3 "$Q/tools/post_resume_readiness.py" --queue "$Q" --phase "$PHASE" >> "$Q/state/readiness-launchd.log" 2>&1
  RC=$?
  echo "$(date '+%Y-%m-%d %H:%M:%S %Z') phase=${PHASE} rc=${RC}" >> "$Q/state/readiness-launchd.log"
fi

launchctl bootout "gui/$(id -u)/${LABEL}" 2>/dev/null || true
exit 0
