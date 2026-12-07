#!/bin/bash
# Keep the Mini awake for the Mon Dec 7 INST-W1-1204 send window.
# caffeinate needs no sudo. -i idle sleep, -s system sleep (AC power).
set -e
export TZ="${TZ:-America/Detroit}"
day="$(date +%Y-%m-%d)"
if [ "$day" = "2026-12-07" ]; then
  # 8:55 AM to 1:25 PM = 270 minutes
  exec /usr/bin/caffeinate -i -s -t 16200
fi
echo "inst_w1_1204_keep_awake: $day is not the target day; exiting"
exit 0
