#!/bin/bash
# COS-42: codex-independent runner for Instinct/Dots application handoffs (tools/handoff_runner.py).
DIR="$1"
cd "$DIR" || exit 2
# t1669u: a hand-started runner registers itself (ledger row, dispatch-launched, claimed marker) so the dispatcher verifies and finishes it. No-op for dispatcher launches.
/usr/bin/python3 "${AGENT_QUEUE:-$HOME/agent-queue}/tools/direct_launch_register.py" "$DIR" "$(basename "$0")" $$ >> "${AGENT_QUEUE:-$HOME/agent-queue}/dispatch/direct-launch.log" 2>&1 || true
/usr/bin/python3 "$HOME/agent-queue/tools/handoff_runner.py" "$DIR" >> "$DIR/handoff-runner.log" 2>&1
rc=$?
exit $rc
