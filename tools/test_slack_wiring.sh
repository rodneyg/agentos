#!/bin/bash
# Gate test for Slack channel wiring (post, alerts watch, CI watch, needs-Rodney hook).
set -e
QUEUE="${AQ_ROOT:-$HOME/agent-queue}"
# Prefer the copy under the queue once installed; fall back to this script's directory.
HERE="$(cd "$(dirname "$0")" && pwd)"
if [[ -f "$QUEUE/tools/test_slack_post.py" ]]; then
  TOOLS="$QUEUE/tools"
else
  TOOLS="$HERE"
fi
export AQ_SLACK_NOTIFY="${AQ_SLACK_NOTIFY:-0}"
/usr/bin/python3 "$TOOLS/test_slack_post.py" -q
/usr/bin/python3 "$TOOLS/test_slack_alerts_watch.py" -q
/usr/bin/python3 "$TOOLS/test_slack_ci_watch.py" -q
/usr/bin/python3 "$TOOLS/test_needs_rodney_guard.py" -q
echo "slack wiring tests passed"
