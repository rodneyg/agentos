#!/bin/bash
# Isolated fault-injection matrix for ~/agent-queue. Safe to run during the overnight run:
# sandboxes live under /tmp/aqft-*, launchd labels are com.exampleowner.agentqueue.ftest.*,
# providers and osascript are stubs, and all network goes to a blocked proxy.
#   ~/agent-queue/tests/fault_injection/run_faults.sh               # full matrix
#   ~/agent-queue/tests/fault_injection/run_faults.sh --only disk,holds
cd "$(dirname "$0")" && exec /usr/bin/python3 run_faults.py "$@"
