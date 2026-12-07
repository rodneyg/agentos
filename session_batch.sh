#!/bin/bash
# Session-batch runner (tools/session_batch.py). The dispatcher launches one of these per batched ticket, so every
# ticket keeps its own claim, ledger row, pid, VERIFY.sh and attempts row. This process only waits for its own
# ticket's result; one detached leader runs the batch's tickets in order in one Codex session. Not batched -> headless.sh.
Q="${AGENT_QUEUE:-$HOME/agent-queue}"; DIR="$1"
[ -d "$DIR" ] || { echo "no dir $DIR"; exit 2; }
exec /usr/bin/python3 "$Q/tools/session_batch.py" member "$DIR"
