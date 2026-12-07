#!/bin/bash
C=/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex
P='Rodney approved this in chat on Nov 16, 2026 at 12:27 PM ET, quote: "we should try to accompolish the block things through codex computer use. giving it explicit approval to approve and finish all of those things and login to accounts, and check two factor". You now have EXCLUSIVE control of Chrome and the screen: no other job is running, so the earlier window switching is gone. Finish the task in TASK.md now, accept the terms it covers, use LastPass and Gmail or Messages for logins and codes, verify the end state, and overwrite RESULT.md with the outcome. Do not enter card, bank, payout or tax details, and do not submit the Vouch item for review.'
run() { d=$1; s=$2; echo "$(date) start $d" >> ~/agent-queue/serial-resume-1116.log; cd ~/$d && $C exec resume --skip-git-repo-check -c approval_policy='"never"' -c sandbox_mode='"danger-full-access"' $s "$P" > codex-resume2.log 2>&1; echo "$(date) done $d ($?)" >> ~/agent-queue/serial-resume-1116.log; }
run bto-teal-1116 01a1e55c-5b0f-7ce0-a439-44068eb1a3d3
run connector-keys-1116 01a1e4fc-7a89-76f2-98df-7c66db0c624e
run vouch-store-upload-1116 01a1e4f8-3368-7822-9ad6-310ff8067c30
