#!/bin/bash
until grep -q 'done vouch-store-upload-1116' ~/agent-queue/serial-resume-1116.log; do sleep 30; done
cd ~/offer-bio-copy-1116b && /Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex exec --skip-git-repo-check -s danger-full-access -c approval_policy='"never"' -C ~/offer-bio-copy-1116b "Do the task in TASK.md exactly. You have exclusive control of the screen." > codex.log 2>&1
echo "$(date) done offer-bio-copy-1116b ($?)" >> ~/agent-queue/serial-resume-1116.log
