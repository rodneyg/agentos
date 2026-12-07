#!/bin/bash
# Show whether the Mini is holding for a meeting, using the files the guard really writes (COS-284, Dec 4 2026).
# Since t1915u a VIDEO meeting writes MEETING_SCREEN_HOLD (screen lane only). PAUSED and MEETING_PAUSE are NOT written for
# meetings, so their absence does not mean the guard missed the meeting. Read-only.
Q="${AGENT_QUEUE:-$HOME/agent-queue}"
for f in MEETING_SCREEN_HOLD PAUSED MEETING_PAUSE; do
  if [ -f "$Q/$f" ]; then echo "$f: present"; sed 's/^/    /' "$Q/$f" | head -12; else echo "$f: absent"; fi
done
echo "last guard lines:"; tail -3 "$Q/tools/meeting_guard.log" | cut -c1-240
echo "resume gate:"; /usr/bin/python3 "$Q/tools/desktop_guard.py" resume-gate --queue "$Q" 2>/dev/null | tr -d '\n ' ; echo
