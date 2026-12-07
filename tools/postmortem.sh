#!/bin/bash
# Bottleneck and post-mortem log CLI.
#   postmortem.sh add [--json OBJ|@file|-] [--component C] [--symptom S] ...
#   postmortem.sh search <terms...>
#   postmortem.sh resolve <id> --fix "..." --guard-test "..."
#   postmortem.sh list --open
#   postmortem.sh observe [--sustain-seconds N]
# Search uses grep across fields. AQ_ROOT selects the queue; PM_PATH overrides the log file.
set -e
QUEUE="${AQ_ROOT:-$HOME/agent-queue}"
HERE="$(cd "$(dirname "$0")" && pwd)"
PY="$HERE/postmortem.py"
if [[ ! -f "$PY" ]]; then
  echo "postmortem: missing $PY" >&2
  exit 2
fi
export AQ_ROOT="$QUEUE"
exec /usr/bin/python3 "$PY" "$@"
