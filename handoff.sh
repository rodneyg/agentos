#!/bin/zsh
# Handoff helper for Codex, Instinct, and Dots.
# Usage:
#   ~/agent-queue/handoff.sh sent ISSUE AGENT [iso-time-ET]
#   ~/agent-queue/handoff.sh done ISSUE AGENT [iso-time-ET]
#   ~/agent-queue/handoff.sh sync
#
# Standard:
#   sent  -> comment "Sent to <agent>: <ISO time ET>", move to In Progress, no due date
#   done  -> comment "Done by <agent>: <ISO time ET> (took Xh Ym)", move to Done
# Clock starts at the first handoff. Refreshes do not reset it.
# Also updates ~/agent-queue/speed.csv (issue,agent,sent,done,minutes).
# Linear is not used (Rodney, Nov 20 2026 9:17 PM ET): speed.py records speed.csv only.

emulate -L zsh
QUEUE="${WATCHDOG_QUEUE:-$HOME/agent-queue}"
exec /usr/bin/python3 "$QUEUE/speed.py" "$@"
