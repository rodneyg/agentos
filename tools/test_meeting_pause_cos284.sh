#!/bin/bash
# COS-284 regression: a video interview triggers the screen pause 10 minutes before start, calls also pause (COS-304), a manual
# PAUSED is left alone. Uses meeting_guard.sh --dry-run against a throwaway queue (touches nothing live).
set -u
Q0="${AQ_ROOT:-$HOME/agent-queue}"
T="$(mktemp -d)"; mkdir -p "$T/tools" "$T/state"; cp "$Q0/tools/meeting_classify.py" "$Q0/tools/meeting_guard.sh" "$Q0/tools/desktop_guard.py" "$T/tools/"
printf '2026-12-04T15:30:00-05:00\t2026-12-04T16:00:00-05:00\tCompany-13 AI Platform Engineer interview with Donald Bauer Jr. (Zoom https://company-13.zoom.us/j/88105452228?pwd=x; video, pause Mini computer use)\n2026-12-04T18:00:00-05:00\t2026-12-04T18:30:00-05:00\tCall with Bob (phone only, +13135550100)\n' > "$T/MEETINGS.tsv"
fail=0
g() { /bin/bash "$T/tools/meeting_guard.sh" --dry-run --queue "$T" --meetings "$T/MEETINGS.tsv" --now "$1" 2>&1; }
t() { if echo "$2" | grep -q "$3"; then echo "PASS $1"; else echo "FAIL $1: $2"; fail=1; fi; }
t "video interview at T-9 min would pause the screen lane" "$(g 2026-12-04T15:21:00-05:00)" "would pause screen-lane jobs only for video meeting"
t "video interview at T-11 min does not pause yet" "$(g 2026-12-04T15:18:00-05:00)" "^$"
out="$(g 2026-12-04T17:55:00-05:00)"; t "phone-only call now pauses the screen lane (COS-304, t2171u)" "$out" "would pause screen-lane jobs"
echo "source=manual" > "$T/PAUSED"; t "manual PAUSED is left alone in a video window" "$(g 2026-12-04T15:25:00-05:00)" "leaving it alone"
# throwaway queue left in $TMPDIR (never delete files on the Mini; the OS clears it)
[ $fail -eq 0 ] && echo "meeting pause test PASS" || echo "meeting pause test FAIL"; exit $fail
