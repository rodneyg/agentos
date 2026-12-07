#!/bin/bash
# Mini single-screen queue (restarted Nov 15 7:20 PM).
CODEX=/Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex
LOG=~/agent-queue/monday.log
busy(){ pgrep -f "codex exec.*-C [^ ]*(dots-|demo-pass|muse-task|jobs-1116)" >/dev/null; }
waitfree(){ while busy; do sleep 60; done; }
until_t(){ while [ "$(date +%s)" -lt "$(date -j -f '%Y-%m-%d %H:%M' "$1" +%s)" ]; do sleep 60; done; }
run(){ echo "$(date) start $1" >> $LOG; cd "$1" && "$CODEX" exec --skip-git-repo-check -s danger-full-access -c approval_policy='"never"' -C "$1" "Read TASK.md in this folder and do exactly what it says." > "$1/codex.log" 2>&1; echo "$(date) done $1" >> $LOG; }
waitfree
run ~/muse-task2
waitfree
run ~/muse-task3
waitfree
run ~/demo-pass-1116
until_t "2026-11-16 14:15"; waitfree
run ~/jobs-1116
