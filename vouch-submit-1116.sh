#!/bin/bash
CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex
while pgrep -f "phone-verify-1116.sh" >/dev/null; do sleep 30; done
echo "$(date) start vouch-submit" >> ~/agent-queue/vouch-submit-1116.log
$CODEX exec --skip-git-repo-check -s danger-full-access -c approval_policy='"never"' -C ~/vouch-submit-1116 "Do the task in TASK.md exactly. You have exclusive control of the screen." > ~/vouch-submit-1116/codex.log 2>&1
echo "$(date) done vouch-submit ($?)" >> ~/agent-queue/vouch-submit-1116.log
