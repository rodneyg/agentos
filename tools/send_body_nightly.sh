#!/bin/bash
# Nightly durable-body check (Rodney rule Nov 30 2026: an email must never be lost).
# Lists queued send-queue rows with a missing body file or a bad checksum. Report: state/send-body-nightly.json.
# Alerts (ALERT-SEND-BODY flag for Chief of Staff, events.log, state/send-body-alerts.jsonl) only when it finds something.
cd /Users/exampleowner/agent-queue || exit 2
PY=/opt/homebrew/bin/python3; [ -x "$PY" ] || PY=/usr/bin/python3
"$PY" tools/send_body_guard.py check-all
rc=$?
if [ $rc -gt 1 ]; then
  printf '%s\tsend-body-guard\tnightly-check-error\tcheck-all exited %s\n' "$(date '+%Y-%m-%d %H:%M:%S ET')" "$rc" >> events.log
fi
exit 0
